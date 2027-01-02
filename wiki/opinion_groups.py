"""Deterministic opinion aggregation for a single product's public feedback."""

import re
from collections import defaultdict
from urllib.parse import urlsplit

from . import opinion_rules
from .inputs import source_identity

PLUGIN_API = 1
ALGORITHM_VERSION = "1"
POLARITIES = ("positive", "negative", "neutral")
# Only explicit repost markers merge two records. Same wording alone may be independent.
_REPOST = re.compile(r"(?:转载自|转自|转载来源|原帖链接)\s*[:：]?\s*(https?://[^\s，。；）)】>]+)")


def _url_identity(value):
    if not isinstance(value, str) or not value or not urlsplit(value).hostname:
        return None
    return source_identity(value)


def _identities(row):
    yield "entry", str(row["entry_id"])
    if key := _url_identity(row.get("url", "")):
        yield "url", key
    for url in _REPOST.findall(row.get("text", "")):
        if key := _url_identity(url):
            yield "url", key


def _clusters(rows):
    """Union records sharing a stable source or an explicit repost link.

    Thread membership or identical wording never merges two records on its own.
    """
    parent = list(range(len(rows)))
    seen = {}

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, row in enumerate(rows):
        for key in _identities(row):
            previous = seen.setdefault(key, i)
            parent[root(i)] = root(previous)
    return [root(i) for i in range(len(rows))]


def _index(positive, negative):
    # Integer percentage rounded half up. Neutral and unknown have no direction.
    total = positive + negative
    return (positive * 100 + total // 2) // total if total else None


def _check(opinion, text):
    if type(opinion) is not dict:
        raise ValueError("观点格式无效。")
    polarity = opinion.get("polarity")
    feature = opinion.get("feature")
    reason = opinion.get("reason")
    quote = opinion.get("quote")
    if polarity not in POLARITIES:
        raise ValueError("观点方向无效。")
    if not all(type(value) is str and value.strip() for value in (feature, reason, quote)):
        raise ValueError("观点缺少功能、原因或摘录。")
    if quote not in text:
        raise ValueError("观点摘录与原始反馈不一致。")
    return polarity, feature, reason, quote


def aggregate(rows):
    """Count comments and opinions at two levels without mixing their denominators.

    Overall: each source cluster is exactly one of positive, negative, mixed,
    neutral or unknown. A mixed review holds both positive and negative opinions.
    The index counts mixed reviews on both sides, so it stays 50% for one mixed
    review and 33% for one mixed plus one negative.

    Feature: each cluster counts at most once per (feature, polarity). A review
    may contribute both sides to the same feature. opinion_count counts unique
    (cluster, polarity, feature, reason) tuples. Each citation retains its own
    entry, revision number and quote even when records were merged as reposts.
    """
    rows = list(rows)
    clusters = _clusters(rows)
    unique = len(set(clusters))
    polarities = defaultdict(set)
    overall = defaultdict(set)
    features = defaultdict(lambda: defaultdict(set))
    votes = defaultdict(set)
    citations = defaultdict(set)
    for row, cluster in zip(rows, clusters, strict=True):
        text = row.get("text", "")
        for opinion in row.get("opinions", ()):
            polarity, feature, reason, quote = _check(opinion, text)
            polarities[cluster].add(polarity)
            overall[polarity].add(cluster)
            features[feature][polarity].add(cluster)
            key = polarity, feature, reason
            votes[key].add(cluster)
            citations[key].add((str(row["entry_id"]), row["number"], quote))

    counts = dict.fromkeys(("positive", "negative", "mixed", "neutral", "unknown"), 0)
    for polarity_set in polarities.values():
        positive, negative = "positive" in polarity_set, "negative" in polarity_set
        if positive and negative:
            counts["mixed"] += 1
        elif positive:
            counts["positive"] += 1
        elif negative:
            counts["negative"] += 1
        elif "neutral" in polarity_set:
            counts["neutral"] += 1
        else:
            counts["unknown"] += 1
    counts["unknown"] += unique - len(polarities)

    reasons = defaultdict(list)
    for key in sorted(votes, key=lambda item: (-len(votes[item]), item)):
        polarity, feature, reason = key
        refs = [
            dict(entry_id=pk, number=number, quote=quote)
            for pk, number, quote in sorted(citations[key])
        ]
        reasons[polarity].append(
            dict(feature=feature, reason=reason, count=len(votes[key]), refs=refs)
        )
    return dict(
        total=len(rows),
        unique=unique,
        opinion_count=sum(map(len, votes.values())),
        **counts,
        index=_index(counts["positive"] + counts["mixed"], counts["negative"] + counts["mixed"]),
        groups=[
            dict(polarity=polarity, count=len(overall[polarity]), reasons=reasons[polarity])
            for polarity in POLARITIES
            if overall[polarity]
        ],
        features=[
            dict(
                feature=name,
                positive=len(values.get("positive", ())),
                negative=len(values.get("negative", ())),
                neutral=len(values.get("neutral", ())),
                index=_index(len(values.get("positive", ())), len(values.get("negative", ()))),
            )
            for name, values in sorted(features.items())
        ],
    )


def summarize(feedback):
    """Plugin entry point. Input records are public, read-only source snapshots."""
    rows = [
        dict(
            entry_id=str(row.entry_id),
            number=row.number,
            url=row.url or "",
            text=row.text or "",
            opinions=opinion_rules.extract(row.text or "")["opinions"],
        )
        for row in feedback
    ]
    result = aggregate(rows)
    result["producers"] = [
        f"观点摘录规则 v{opinion_rules.ALGORITHM_VERSION}",
        f"去重汇总 v{ALGORITHM_VERSION}",
    ]
    return result
