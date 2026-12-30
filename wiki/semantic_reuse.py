"""Rankers propose text only. The host owns provenance and equivalence checks."""

from collections import defaultdict
from copy import deepcopy

from django.conf import settings

from . import ai_rules, analysis_artifacts, runtime

# Only full phrases in this finite grammar can be substituted. Extra qualifiers
# (platform, version, quantity, exclusion etc.) deliberately do not disappear.
_PREFIXES = {
    True: (
        "",
        "必须",
        "需要",
        "要求",
        "必须支持",
        "需要支持",
        "must ",
        "must support ",
        "require ",
    ),
    False: (
        "最好",
        "优先",
        "偏好",
        "希望",
        "尽量",
        "最好支持",
        "prefer ",
        "preferably ",
        "ideally ",
    ),
}


def _vocabulary(terms):
    """Allow wording changes only within a reviewed set, anchored to a current term."""
    signatures = defaultdict(set)
    vocabulary = deepcopy(terms)
    for term in vocabulary:
        key = term["key"]
        words = {term["label"], *term.get("aliases", ())}
        approved = set(settings.PROJECTWIKI_EQUIVALENT_PHRASES.get(key, ()))
        if not words.intersection(approved):
            approved.clear()
        term["aliases"] = sorted((words | approved) - {term["label"]})
        for word in words | approved:
            if not word:
                continue
            family = min(approved) if word in approved else word
            for required, prefixes in _PREFIXES.items():
                for prefix in prefixes:
                    signatures[prefix + word].add((key, family, required))
    return vocabulary, {
        phrase: next(iter(values)) for phrase, values in signatures.items() if len(values) == 1
    }


def verified_conditions(text, items, terms):
    """Only advance complete, unambiguous clauses with the original modality."""
    if (
        not items
        or ai_rules.has_uncovered_text(text, items)
        or any(c in text for c in "?？❌✗×≤≥≠")
    ):
        return None
    _, signatures = _vocabulary(terms)
    permitted = {
        term["key"]: {term["label"], *settings.PROJECTWIKI_AUTO_PHRASES.get(term["key"], ())}
        for term in terms
    }
    result = {"must": [], "prefer": []}
    for item in items:
        phrase = item["phrase"]
        match = signatures.get(phrase)
        wording = phrase
        if not match:
            for prefix in (
                "我想找一款支持",
                "我想找一个支持",
                "我想要",
                "我需要",
                "我希望",
                "支持",
                "想要",
            ):
                if phrase.startswith(prefix):
                    remainder = phrase.removeprefix(prefix)
                    if prefix.startswith("我想找"):
                        remainder = remainder.removesuffix("的软件")
                    wording = "希望" + remainder if prefix == "我希望" else remainder
                    match = signatures.get(wording)
                    break
        if not match or match[0] != item["key"] or match[2] != item["required"]:
            return None
        if not any(
            wording == prefix + word
            for prefix in _PREFIXES[match[2]]
            for word in permitted[match[0]]
        ):
            return None
        bucket = result["must" if match[2] else "prefer"]
        if match[0] not in bucket:
            bucket.append(match[0])
    return result


def _rank(plugins, phrase, pool, vocabulary, warnings):
    ranked = []
    for name, plugin in plugins.items():
        try:
            result = plugin.rank(phrase, list(pool), deepcopy(vocabulary))
            if (
                type(result) is not list
                or len(result) > 8
                or any(type(value) is not str or value not in pool for value in result)
                or len(set(result)) != len(result)
            ):
                raise ValueError
            ranked.extend(result)
        except runtime.PROPAGATE:
            raise
        except Exception:
            warning = f"相似需求检索插件 {name} 不可用，已跳过。"
            if warning not in warnings:
                warnings.append(warning)
    return list(dict.fromkeys(ranked))


def _reason(target, previous, required):
    if not target or not previous:
        return "无法确认否定、适用范围或措辞等价，请按本次原文核对。"
    if target[2] != required or previous[2] != required:
        return "必选与偏好不同或无法确认，保留本次要求。"
    if target != previous:
        return "仅检索到相关表达，尚未确认功能等价。"
    return ""


def suggest(plugins, text, items, terms, exact, warnings, *, indexed=None):
    missing = [item for item in items if not exact.get(item["phrase"])]
    if not plugins or not missing:
        return {}, []
    vocabulary, signatures = _vocabulary(terms)
    indexed = indexed or {}
    recent = (
        analysis_artifacts.lookup("align", terms=terms, recent=128)
        if any(not indexed.get(i["phrase"]) for i in missing)
        else {}
    )
    if not recent and not any(indexed.values()):
        return {}, []
    # A detached clause can constrain a later one. Do not infer scope across it.
    uncertain = (
        ai_rules.has_uncovered_text(text, items)
        or any(i["phrase"] not in signatures for i in items)
        or any(c in text for c in "?？❌✗×≤≥≠")
    )
    wanted = {signatures.get(i["phrase"]) for i in missing}
    # Verify the entire equivalence class, including variants outside the ranking window.
    variants = {p for p, s in signatures.items() if s in wanted}
    # Known equivalent forms can predate the recent free-text window.
    known = analysis_artifacts.lookup("align", terms=terms, phrases=sorted(variants))
    rankings = {}
    for item in missing:
        phrase = item["phrase"]
        pool = dict.fromkeys([*known, *(indexed.get(phrase) or recent)])
        rankings[phrase] = _rank(plugins, phrase, pool, vocabulary, warnings)
    selected = {old for ranked in rankings.values() for old in ranked}
    if not selected:
        return {}, []
    all_rows = analysis_artifacts.lookup("align", terms=terms, phrases=sorted(variants | selected))
    by_signature = defaultdict(set)
    for phrase, rows in all_rows.items():
        if phrase in variants:
            by_signature[signatures[phrase]].update(r["payload"]["key"] for r in rows)
    reuse = {}
    suggestions = []
    for item in missing:
        phrase = item["phrase"]
        target = signatures.get(phrase)
        ranked = rankings[phrase]
        choices = []
        for old in ranked:
            candidates = all_rows.get(old)
            if not candidates or old == phrase:
                continue
            previous = signatures.get(old)
            reason = _reason(target, previous, item["required"])
            if not reason and uncertain:
                reason = "本次需求可能还有其他限制，请核对完整原文。"
            if not reason and by_signature[target] != {target[0]}:
                reason = "等价表达的对齐结果存在分歧或缺少确认。"
            row = next((r for r in candidates if r["standalone"]), candidates[0])
            if not reason and not row["standalone"]:
                reason = "旧短语来自更长的原文，请先核对上下文。"
            if not reason:
                try:
                    ai_rules.validate("align", {"phrase": phrase, "terms": terms}, row["payload"])
                except ValueError:
                    reason = "本次措辞含有未确认的限制，请按原文核对。"
            accepted = not reason and phrase not in reuse
            if accepted:
                reuse[phrase] = [row]
            if accepted or reason:
                choices.append(
                    dict(
                        phrase=phrase,
                        source=old,
                        id=row["id"],
                        reused=accepted,
                        reason=reason or "功能等价、必选属性一致，未发现额外范围限制。",
                    )
                )
        if choices and phrase not in reuse:
            warnings.append(f"「{phrase[:60]}」的相似结果仅供参考，已按本次原文单独匹配。")
        suggestions.extend(sorted(choices, key=lambda c: not c["reused"])[:3])
    return reuse, suggestions
