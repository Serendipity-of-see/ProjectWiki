"""Run trusted, independently replaceable methods against a request-local snapshot."""

import logging

from django.conf import settings
from django.utils.module_loading import import_string

from ..runtime import PROPAGATE
from .methods import SLOTS, choices_for
from .types import Dataset, Decision, Finding, Product, Requirement, normalize
from .validation import validate_counts, validate_decisions

logger = logging.getLogger(__name__)

FALLBACK = {
    "identity": "仅按准确标识匹配候选。",
    "classification": "本次不按分类筛选。",
    "retrieval": "仅在标识和名称中查找连续文字。",
    "judgment": "本次无法确认条件是否满足。",
    "statistics": "资料与反馈数量未统计。",
}


class Pipeline:
    """Own method results for one read. A second configuration may reuse the same data."""

    def __init__(self, data: Dataset, choices: dict[str, str] | None = None):
        self.data = data
        self._ids = frozenset(item.slug for item in data.products)
        self._choices = {**settings.PROJECTWIKI_METHOD_DEFAULTS, **(choices or {})}
        self._providers = {}
        self._cache = {}
        self._used = {}
        self.round_memo = None
        self.candidate_order = None

    def begin(self):
        """Reset response diagnostics while retaining computations for this snapshot."""
        self._used.clear()

    def _provider(self, slot):
        if slot not in self._providers:
            chosen = self._choices.get(slot, "default")
            label = ""
            try:
                label = choices_for(slot)[chosen]
                method = None
                state = "off"
                if chosen != "off":
                    path = settings.PROJECTWIKI_METHODS[slot][chosen][1]
                    method = import_string(path)
                    version = getattr(method, "api_version", None)
                    if not callable(method) or type(version) is not int or version != 1:
                        raise ValueError("Incompatible method interface")
                    state = "active"
            except PROPAGATE:
                raise
            except Exception:
                logger.warning("Cannot load discovery method: %s", slot, exc_info=True)
                state, method = "failed", None
                if not label:
                    chosen, label = "", "未配置"
            self._providers[slot] = method, dict(id=chosen, label=label, state=state)
        return self._providers[slot]

    def _run(self, slot, execute, fallback, key=()):
        cache_key = slot, key
        if cache_key not in self._cache:
            method, info = self._provider(slot)
            if method is not None:
                try:
                    result = execute(method)
                except PROPAGATE:
                    raise
                except Exception:
                    logger.warning("Invalid discovery result: %s", slot, exc_info=True)
                    info = {**info, "state": "failed"}
            if info["state"] != "active":
                result = fallback()
            self._cache[cache_key] = result, info
        result, info = self._cache[cache_key]
        # A later successful product must not mask a failed judgment on the same page.
        if self._used.get(slot, {}).get("state") != "failed":
            self._used[slot] = info
        return result

    def metadata(self):
        warnings, notes = [], []
        methods = {}
        for slot, title in SLOTS.items():
            info = self._used.get(slot, {"id": "", "label": "", "state": "unused"})
            methods[slot] = info.copy()
            if info["state"] in {"off", "failed"}:
                state = "已停用" if info["state"] == "off" else "暂不可用"
                if slot == "judgment" and info["state"] == "failed":
                    warnings.append("部分条件判断不可用，受影响的软件已标为待验证。")
                else:
                    warnings.append(f"{title}{state}，{FALLBACK[slot]}")
            elif info["state"] == "active" and info["id"] != "default":
                notes.append(f"{title}使用「{info['label']}」")
        return {"methods": methods, "warnings": warnings, "method_notes": notes}

    def _complete(self, result):
        if type(result) is not dict or result.keys() != self._ids:
            raise ValueError("Expected exactly one result per product")

    def categories(self):
        def classify(method):
            labels = method(self.data)
            self._complete(labels)
            if any(type(v) is not str or v.strip() != v or len(v) > 80 for v in labels.values()):
                raise ValueError("Invalid category")
            return {key: value or "未分类" for key, value in labels.items()}

        return self._run("classification", classify, lambda: {})

    def counts(self):
        def statistics(method):
            groups = method(self.data)
            self._complete(groups)
            result = {}
            for item in self.data.products:
                members = groups[item.slug]
                validate_counts(item, members)
                result[item.slug] = {
                    "sources": len(set(members.sources)),
                    "feedback": len(set(members.feedback)),
                }
            return result

        return self._run("statistics", statistics, lambda: {})

    def decisions(self, product: Product, requirements: tuple[Requirement, ...]):
        def judge(method):
            if self.round_memo is not None and getattr(method, "round_api", None) == 1:
                decisions = method(product, requirements, memo=self.round_memo.for_provider(method))
            else:
                decisions = method(product, requirements)
            validate_decisions(product, requirements, decisions)
            return decisions

        def unknown():
            checks = tuple(Finding(r.key, "unknown", FALLBACK["judgment"]) for r in requirements)
            return tuple(Decision(path, checks) for path, _ in product.paths)

        if not requirements:
            return unknown()
        return self._run("judgment", judge, unknown, (product.slug, requirements))

    def identify(self, candidates):
        # Direct links and comparisons use stable IDs, never aliases or relevance scores.
        if not candidates:
            return self._ids
        exact = self._ids.intersection(candidates)
        other = tuple(dict.fromkeys(value for value in candidates if value not in exact))
        if not other:
            return exact

        def align(method):
            matches = method(self.data, other)
            if (
                type(matches) is not dict
                or not matches.keys() <= set(other)
                or not all(type(slug) is str and slug in self._ids for slug in matches.values())
            ):
                raise ValueError("Unknown identity")
            return frozenset(matches.values())

        return exact | self._run("identity", align, frozenset, other)

    def hints(self, item, q):
        """A retrieval method may explain its hits, never a condition verdict."""
        if self._used.get("retrieval", {}).get("state") != "active":
            return ()
        explain = getattr(self._provider("retrieval")[0], "matches", None)
        if not callable(explain):
            return ()
        try:
            hints = explain(item, q, self.data.conditions)
            if isinstance(hints, (list, tuple)) and all(
                isinstance(word, str) and word in normalize(q) for word in hints[:6]
            ):
                return tuple(hints[:6])
        except PROPAGATE:
            raise
        except Exception:
            logger.warning("Retrieval explanation unavailable", exc_info=True)
        return ()

    def scores(self, q: str):
        query = normalize(q)
        if not query:
            if self.candidate_order is not None:
                return {
                    slug: len(self.candidate_order) - i
                    for i, slug in enumerate(self.candidate_order)
                }
            return dict.fromkeys(self._ids, 1)

        def retrieve(method):
            scores = method(self.data, q)
            if (
                type(scores) is not dict
                or not scores.keys() <= self._ids
                or not all(type(score) is int and score > 0 for score in scores.values())
            ):
                raise ValueError("Invalid retrieval scores")
            return scores.copy()

        def basic():
            return {
                p.slug: 1
                for p in self.data.products
                if query in normalize(p.slug) or query in normalize(p.name)
            }

        return self._run("retrieval", retrieve, basic, q)
