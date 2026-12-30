"""Offline analysis and a shared result contract. No storage or network access."""

import re

from django.conf import settings

from .discovery.types import normalize
from .thread_signals import _statements, usage_signal

PLUGIN_API = 1
ALGORITHM_VERSION = "1.1"
CHILD_API = ("SEMANTIC_API", 1, ("rank",))


def child_sources():
    return settings.PROJECTWIKI_SEMANTIC_PLUGINS


LABELS = ("实际使用", "持续使用", "放弃使用", "遇到问题")
_BREAK = re.compile(r"[，,；;、。！？!?\n]+|\.(?=\s|$)|并且|以及|同时还要|还要|\band\b", re.I)
_PREFERENCE = re.compile(
    r"最好|优先|偏好|可选|尽量|加分|有更好|非必需|非必须|希望|不是必须|不是必需|"
    r"\b(?:prefer(?:red|ably)?|optional|ideally|nice[ -]to[ -]have)\b",
    re.I,
)
_REQUIRED = re.compile(r"^(?:必须|务必|强制|要求|must\b|required\b)", re.I)
_NEGATIVE = re.compile(
    r"不|无需|没有|禁止|避免|排除|拒绝|不能|除外|别用|别再|切勿|禁用|"
    r"\b(?:no|not|without|never|avoid|exclude|cannot|forbid|disable)\b|n['’]t\b",
    re.I,
)
_ISSUE = re.compile(
    r"遇到问题|失败|崩溃|报错|闪退|无法|丢失|"
    r"\b(?:failed|fails|crashed|crashes|lost|error|errors|cannot|can't)\b",
    re.I,
)


def _parts(text, limit=8):
    start = count = 0
    for match in _BREAK.finditer(text):
        part = text[start : match.start()].strip()
        # Keep a shared modifier with its list, even if this prevents unique alignment.
        if match.group().lower() in {"、", "以及", "并且", "and"} and (
            _NEGATIVE.search(part) or _PREFERENCE.search(part)
        ):
            continue
        if part:
            yield part
            count += 1
        start = match.end()
        if count == limit - 1:
            break
    yield text[start:].strip()


def intact_phrase(text, phrase):
    """Do not accept excerpts cutting a negation or preference off a matching clause."""
    if not isinstance(phrase, str) or not phrase.strip() or len(phrase) > 600 or phrase not in text:
        return False
    matches = iter(re.finditer(re.escape(phrase), text))
    start, end = next(matches).span()
    cursor = 0
    for part in _parts(text, limit=0):
        left = text.index(part, cursor)
        cursor = left + len(part)
        if left >= end:
            break
        if (
            cursor > start
            and (left < start or cursor > end)
            and (_NEGATIVE.search(part) or _PREFERENCE.search(part))
        ):
            while start < cursor:
                match = next(matches, None)
                if match is None:
                    return False
                start, end = match.span()
    return True


def independent_clause(text, phrase):
    """An exact substring can still have a platform or exclusion in another clause."""
    if any(c in text for c in "?？❌✗×≤≥≠"):
        return False
    parts = [part for part in _parts(text, limit=0) if part]
    return phrase in parts and all(
        part == phrase or _PREFERENCE.match(part) or _REQUIRED.match(part) for part in parts
    )


def _decompose(text):
    items = {}
    for phrase in _parts(text):
        if phrase:
            items.setdefault(phrase, {"phrase": phrase, "required": not _PREFERENCE.search(phrase)})
    return {"items": list(items.values())}


def has_uncovered_text(text, items):
    for item in items:
        text = text.replace(item["phrase"], "", 1)
    return bool(_BREAK.sub("", text).strip())


def _align(phrase, terms):
    phrase = normalize(phrase)
    matches = set()
    for term in terms:
        for value in (term["key"], term["label"], *term.get("aliases", ())):
            alias = normalize(value)
            if not alias or alias not in phrase:
                continue
            pattern = re.escape(alias)
            if alias.isascii():
                pattern = rf"(?<![a-z0-9]){pattern}(?![a-z0-9])"
            match = re.search(pattern, phrase)
            if match and not _NEGATIVE.search(
                phrase[: match.start()] + " " + phrase[match.end() :]
            ):
                matches.add(term["key"])
    return {"key": matches.pop() if len(matches) == 1 else ""}


def _classify(text):
    empty = {"labels": [], "quote": ""}
    # Do not turn quoted examples or log lines into a user's experience.
    signal = usage_signal(text)
    if not signal and any(
        tag in text.casefold() for tag in ("<blockquote", "<pre", "<!--", "“", '"', "「")
    ):
        return empty
    for sentence in _statements(text):
        if len(sentence) > 240:
            continue
        issue = _ISSUE.search(sentence) and not re.search(
            r"没|未曾|未遇|不会|从不|从未|\b(?:no|never|without|not|zero)\b", sentence, re.I
        )
        if signal and usage_signal(sentence) == signal:
            return {"labels": [signal, "遇到问题"] if issue else [signal], "quote": sentence}
        if not signal and issue and re.match(r"^(?:我|I\b|my\b)", sentence, re.I):
            return {"labels": ["遇到问题"], "quote": sentence}
    return empty


def _fields(value, *names):
    if not isinstance(value, dict) or value.keys() != set(names):
        raise ValueError("分析字段不符合约定。")


def _text(payload):
    value = payload.get("text")
    if not isinstance(value, str) or not value.strip() or len(value) > 10_000:
        raise ValueError("需要非空原文。")
    return value


def validate(task, payload, result):
    """Require source-backed suggestions from any provider, never executable actions."""
    if task == "decompose":
        _fields(result, "items")
        items = result["items"]
        if not isinstance(items, list) or len(items) > 8:
            raise ValueError("最多允许八个需求片段。")
        text = _text(payload)
        if len(text) > 600:
            raise ValueError("需求原文过长。")
        clean = {}
        for row in items:
            _fields(row, "phrase", "required")
            phrase = row["phrase"]
            if (
                not isinstance(phrase, str)
                or not phrase.strip()
                or not intact_phrase(text, phrase.strip())
                or phrase.strip() in clean
                or type(row["required"]) is not bool
                or (row["required"] and _PREFERENCE.search(phrase))
                or (
                    not row["required"]
                    and _REQUIRED.match(phrase.strip())
                    and not _PREFERENCE.search(phrase)
                )
            ):
                raise ValueError("需求片段重复、缺少出处或必选标记无效。")
            clean[phrase.strip()] = {"phrase": phrase.strip(), "required": row["required"]}
        if clean:
            for part in _parts(text):
                if (_NEGATIVE.search(part) or _PREFERENCE.search(part)) and not any(
                    part in phrase for phrase in clean
                ):
                    raise ValueError("拆分丢失了否定或偏好的适用范围。")
        return {"items": list(clean.values())}
    if task == "align":
        _fields(result, "key")
        key = result["key"]
        if (
            not isinstance(key, str)
            or len(key) > 80
            or (key and sum(t["key"] == key for t in payload["terms"]) != 1)
            or (
                key
                and _NEGATIVE.search(payload.get("phrase", ""))
                and _align(payload["phrase"], payload["terms"])["key"] != key
            )
        ):
            raise ValueError("条件标识不在当前候选中或有歧义。")
        return {"key": key}
    if task == "classify":
        _fields(result, "labels", "quote")
        labels, quote = result["labels"], result["quote"]
        if (
            not isinstance(labels, list)
            or len(labels) > len(LABELS)
            or any(v not in LABELS for v in labels)
            or len(set(labels)) != len(labels)
            or not isinstance(quote, str)
            or len(quote) > 240
            or quote not in _text(payload)
            or (not labels and quote)
            or (labels and not quote.strip())
        ):
            raise ValueError("反馈分类或原文摘录无效。")
        return {"labels": list(labels), "quote": quote}
    raise ValueError("未知的分析任务。")


def analyze(task, payload, *, model=""):
    if task == "decompose":
        result = _decompose(_text(payload))
    elif task == "align":
        result = _align(payload["phrase"], payload["terms"])
    elif task == "classify":
        result = _classify(_text(payload))
    else:
        raise ValueError("未知的分析任务。")
    return validate(task, payload, result)
