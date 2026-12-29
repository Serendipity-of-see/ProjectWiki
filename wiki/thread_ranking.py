"""Order leads for inspection, without treating search results as approved feedback."""

import re

from .thread_signals import usage_signal

PLUGIN_API = 1

_REASON = re.compile(
    r"\b(?:because|due to|owing to|as a result of)\s+\w|因为[^，。]|由于[^，。]|原因是[^，。]"
)
_PRIORITY = {"实际使用": 1, "持续使用": 2, "放弃使用": 2}


def _cue(text):
    label = usage_signal(text)
    if not label:
        return 0, ""
    if label == "放弃使用":
        # Do not infer a cause from an unrelated sentence in the same thread.
        for sentence in re.split(r"[.!?。！？\n]", text):
            if _REASON.search(sentence.casefold()) and usage_signal(sentence) == label:
                return 3, "放弃使用及原因"
    return _PRIORITY[label], label


def _priority(row, terms):
    title = row["title"].casefold()
    body = row["text"]
    excerpts = row["snippets"]
    searchable = "\n".join([title, body, *excerpts]).casefold()
    matches = sum(term in searchable for term in terms)
    reasons = []
    if matches:
        reasons.append(f"可见内容匹配 {matches}/{len(terms)} 个关键词")
    else:
        reasons.append("仅搜索命中，需复核相关性")

    # A participant's post has more context than a partial comment with unknown author.
    level, label = (0, "")
    if row["role"] == "participant":
        level, label = max(_cue(body), _cue(row["title"]))
    excerpt, hint = max((_cue(s) for s in excerpts), default=(0, ""))
    if level:
        reasons.append(f"主帖有{label}自述，待核实")
    elif excerpt:
        reasons.append(f"评论片段有{hint}线索，作者与上下文待核实")
    else:
        reasons.append("未识别到使用自述，需阅读原文")
    # Keep the search engine's order on ties. Repeated excerpts add no weight.
    key = matches, level, excerpt, sum(term in title for term in terms)
    return key, {"url": row["url"], "reasons": reasons}


def rank(candidates, query):
    """Return all candidate references, prioritizing query coverage then experience cues."""
    terms = set(query.casefold().split())
    ranked = [_priority(row, terms) for row in candidates]
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [result for _, result in ranked]
