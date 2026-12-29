"""Default research provider. Group feedback by discussion, never infer users from URLs."""

import re
from collections import defaultdict
from urllib.parse import urlsplit

PLUGIN_API = 1
SIGNALS = ("持续使用", "遇到问题", "放弃使用", "后续回访", "实际使用")


def discussion_key(source):
    parts = urlsplit(source.url)
    host = parts.hostname or ""
    if match := re.fullmatch(r"/t/(?:(?!\d+/)[^/]+/)?(\d+)(?:/\d+)?/?", parts.path):
        return host, "topic", match[1]
    if host == "github.com" and re.fullmatch(
        r"/[^/]+/[^/]+/(issues|pull|discussions)/\d+/?", parts.path
    ):
        return host, parts.path.casefold().rstrip("/")
    # Other locations may distinguish comments via fragments or query parameters.
    return source.url or source.entry_id


def summarize(feedback):
    """Refer only to input IDs. The caller owns text, revision numbers and links."""
    signals, threads = defaultdict(list), defaultdict(list)
    for row in sorted(feedback, key=lambda s: s.published_at, reverse=True):
        threads[discussion_key(row)].append(row)
        for label in SIGNALS:
            if label in row.tags:
                signals[label].append(row.entry_id)
    discussions = [
        [row.entry_id for row in sorted(rows, key=lambda s: (s.published_at or "9999", s.entry_id))]
        for rows in threads.values()
    ]
    return {label: signals[label] for label in SIGNALS if label in signals}, discussions
