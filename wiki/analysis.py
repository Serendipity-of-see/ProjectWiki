"""Suggestion-only orchestration. No model receives a request, ORM object or write capability."""

import json
from copy import deepcopy

from django.conf import settings
from django.core import signing
from django.utils.crypto import salted_hmac
from django.utils.module_loading import import_string

from . import ai_rules, runtime
from .collection import _write
from .models import Condition

API_VERSION = 1


def terms_snapshot():
    return list(Condition.objects.order_by("key").values("key", "label", "aliases"))


def _fingerprint(spec, task, payload):
    body = json.dumps(
        [API_VERSION, settings.DEMO, spec, task, payload], ensure_ascii=False, sort_keys=True
    )
    return salted_hmac("wiki.ai", body, algorithm="sha256").hexdigest()


def _read(path, key, task, payload):
    if not path.is_file():
        return None
    try:
        data = signing.loads(path.read_text(encoding="ascii"), salt=key)
        if task == "classify":
            start, end = data.pop("span")
            data["quote"] = payload["text"][start:end]
        elif task == "decompose":
            data = {
                "items": [
                    {"phrase": payload["text"][a:b], "required": required}
                    for a, b, required in data
                ]
            }
        return ai_rules.validate(task, payload, data)
    except (signing.BadSignature, ValueError, TypeError, KeyError, OSError):
        return None


def _span(text, quote):
    start = text.index(quote)
    return start, start + len(quote)


def _store(path, key, task, payload, result):
    # Keep the cache free of original questions, feedback and quoted text.
    data = deepcopy(result)
    if task == "classify":
        data["span"] = _span(payload["text"], data.pop("quote"))
    elif task == "decompose":
        data = [(*_span(payload["text"], i["phrase"]), i["required"]) for i in data["items"]]
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    _write(path, signing.dumps(data, salt=key).encode("ascii"))


class Session:
    """Only explicit management commands may spend inference budget."""

    def __init__(self, rules, *, use_models=False, read_cache=False):
        self.rules = rules
        self.use_models = use_models
        self.read_cache = read_cache or use_models
        self.failed = set()
        self.warnings = []
        self.producers = []
        self.calls = 0
        self.hits = 0

    def _model(self, task, payload):
        provider, model, version = settings.PROJECTWIKI_AI_TASKS.get(task, ("rules", "", "1"))
        if provider == "rules":
            return None
        path = settings.PROJECTWIKI_AI_PROVIDERS[provider]
        if not model.strip() or not version.strip():
            raise ValueError("Missing model or algorithm version")
        key = _fingerprint((path, provider, model, version), task, payload)
        cache = settings.LOCAL / "analysis" / f"{key}.json"
        result = _read(cache, key, task, payload)
        if result is not None:
            self.hits += 1
        elif self.use_models and task not in self.failed:
            invoke = import_string(path)
            self.calls += 1
            raw = invoke(task, deepcopy(payload), model=model)
            result = ai_rules.validate(task, payload, raw)
            try:
                _store(cache, key, task, payload, result)
            except OSError:
                self.warnings.append("无法保存分析缓存，仍可核对本次建议。")
        if result is not None:
            return result, f"{task}/{provider}/{model}@{version}"
        return None

    def cached_result(self, task, payload):
        """Strict cache-only access. Do not substitute offline rules on a miss."""
        if self.use_models:
            raise ValueError("Cache-only session required")
        answer = self._model(task, payload)
        return answer[0] if answer else None

    def run(self, task, payload):
        answer = None
        if self.read_cache:
            try:
                answer = self._model(task, payload)
            except runtime.PROPAGATE:
                raise
            except Exception:
                # Never include exception details, provider responses or user text in warnings.
                self.failed.add(task)
                self.warnings.append(f"{task} 模型不可用或结果无效，已改用离线规则。")
        if answer is None:
            try:
                raw = self.rules.analyze(task, deepcopy(payload), model="")
                name = "rules" if self.rules is ai_rules else self.rules.__name__
                version = getattr(self.rules, "ALGORITHM_VERSION", API_VERSION)
                answer = ai_rules.validate(task, payload, raw), f"{task}/{name}@{version}"
            except runtime.PROPAGATE:
                raise
            except Exception:
                if self.rules is ai_rules:
                    raise
                self.warnings.append(f"{task} 分析插件异常，已改用内置规则。")
                answer = (
                    ai_rules.analyze(task, payload),
                    f"{task}/rules@{ai_rules.ALGORITHM_VERSION}",
                )
        result, producer = answer
        if producer not in self.producers:
            self.producers.append(producer)
        return result, producer

    def prepare_alignment(self, items, terms):
        """Optional batch lookup before matching individual phrases."""

    def requirements(self, text):
        pieces, _ = self.run("decompose", {"text": text})
        if ai_rules.has_uncovered_text(text, pieces["items"]):
            self.warnings.append("拆分未覆盖全部原文，请核对是否遗漏限制或需求。")
        terms = terms_snapshot()
        self.prepare_alignment(pieces["items"], terms)
        labels = {t["key"]: t["label"] for t in terms}
        items = []
        for item in pieces["items"]:
            match, _ = self.run("align", {"phrase": item["phrase"], "terms": terms})
            key = match["key"]
            items.append({**item, "key": key, "label": labels.get(key, "")})
        if not items or any(not i["key"] for i in items):
            self.warnings.append("部分需求未能唯一对齐，请保留原文并人工核对。")
        return dict(mode="analysis", items=items, warnings=self.warnings, producers=self.producers)

    def classify(self, text):
        data, producer = self.run("classify", {"text": text})
        return {**data, "producer": producer}
