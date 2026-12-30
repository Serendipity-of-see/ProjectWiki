"""Conservative reading hints for unreviewed community snapshots, never user counts."""

import re
from collections import defaultdict

PLUGIN_API = 1

_STOP = re.compile(
    r"i(?: have|'ve)? (?:stopped using|quit using|gave up using|switched away from|"
    r"no longer use)\b|我(?:已经|已|最后|最终)?(?:放弃使用|停止使用|停用|不再使用|不用它了)"
)
_USE = re.compile(
    r"i(?: have|'ve)? (?:been using|used|use)\b|i(?: am|'m)? (?:still )?using\b|"
    r"i (?:still|currently|regularly) use\b|"
    r"我(?:已经|已|目前|现在)?(?:一直|仍然|还|每天)?(?:在)?(?:使用|用了|用着|用)"
)
_DURATION = re.compile(
    r"\bfor (?:the (?:last|past) )?(?:(?:a|one|two|three|several|many|[1-9]\d*) )?"
    r"(?:months|years)\b|\bfor (?:a|one|1) (?:month|year)\b|\bsince (?:19|20)\d{2}\b|"
    r"(?<![0-9零〇一二两三四五六七八九十])(?:[一二两三四五六七八九十几数半多]{1,3}|[1-9]\d?)(?:个多?月|多?年)(?!份|发布|更新|版)"
)
_UNCERTAIN = re.compile(
    r"\b(?:if|unless|would|might|never|not|haven't|without|plan to|want to)\b|"
    r"如果|要是|打算|计划|准备|想要|没有|还没|并非|能否|是否|用不了|不能用|[?？]"
)
_SENTENCE = re.compile(r"(?<=[.!?。！？])(?!(?<=\d\.)\d)\s*")
_CAUSE = re.compile(r"\b(?:because|due to|owing to|as a result of)\b|因为|由于|原因是")


def _statements(text):
    # Ignore whole quoted paragraphs (including lazy continuation lines).
    fence = None
    quoted = False
    for line in text.splitlines():
        stripped = line.strip()
        if fence:
            if stripped.startswith(fence):
                fence = None
            continue
        if stripped.startswith(("```", "~~~")):
            fence = stripped[:3]
            continue
        if not stripped:
            quoted = False
        if stripped.startswith((">", "＞")):
            quoted = True
        if quoted or line.startswith(("    ", "\t")):
            continue
        for sentence in _SENTENCE.split(stripped):
            # Negation in the explanation can be the reason for stopping use.
            claim = _CAUSE.split(sentence, 1)[0] if _STOP.match(sentence) else sentence
            if sentence and not _UNCERTAIN.search(claim) and not sentence.endswith(("?", "？")):
                yield sentence


def usage_signal(text):
    """Identify a reading cue in a single statement, independent of its author."""
    text = text.casefold().replace("’", "'")
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.DOTALL)
    text = re.sub(r'"[^"]*"|“[^”]*”|「[^」]*」', " ", text)
    if any(marker in text for marker in ("<blockquote", "<pre", "<!--", "“", '"', "「")):
        return None
    result = None
    for sentence in _statements(text):
        if _STOP.match(sentence):
            return "放弃使用"
        if match := _USE.match(sentence):
            if sentence.startswith("我") and re.search(
                r"[，,；;]\s*(?:我)?(?:已|已经|最终|现在)?(?:不再使用|放弃使用|停用|停止使用)",
                sentence,
            ):
                return "放弃使用"
            # Do not attach a duration in a later clause to the act of using the product.
            clause = re.split(
                r"[,;，；]|\b(?:but|and|because|with|issue|bug|error|problem)\b|但是|问题|故障|报错",
                sentence,
            )[0]
            if _DURATION.search(clause, match.end(), match.end() + 90):
                result = "持续使用"
            elif not result:
                result = "实际使用"
    return result


def summarize(records):
    """One project per call. Link distinct dated statements without inferring retention."""
    groups = defaultdict(list)
    for record in records:
        thread = record.get("thread") or {}
        if thread.get("role") != "participant" or not thread.get("author"):
            continue
        text = record["text"].casefold().replace("’", "'")
        if label := usage_signal(text):
            identity = re.sub(r"[\W_]+", "", text)
            groups[thread["author"]].append(
                (record.get("published_at") or "", record["url"], label, identity)
            )

    hints = {}
    for group in groups.values():
        seen = set()
        previous = []
        for day, url, label, identity in sorted(group, key=lambda item: (not item[0], *item[:2])):
            if identity in seen:
                continue
            seen.add(identity)
            related = []
            if day:
                earlier = [link for date, link in previous if date < day and link != url]
                if earlier:
                    related = list(dict.fromkeys([earlier[0], earlier[-1]]))
                if label != "放弃使用":
                    previous.append((day, url))
            if label == "持续使用":
                reason = "自述使用时长，请核对所指产品和实际周期。"
            elif label == "放弃使用":
                reason = "自述停止使用，请核对所指产品和原因。"
            elif related:
                label = "后续回访"
                reason = "同一账号跨日提到使用，不能据此断定持续使用。"
            else:
                continue
            hints[url] = {"label": label, "reason": reason, "related": related}
    return hints
