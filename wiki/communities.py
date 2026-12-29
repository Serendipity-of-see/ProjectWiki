"""Group a single product's feedback by tagged subject and related discussions."""

import re
from collections import defaultdict
from urllib.parse import urlsplit

from .discovery.types import normalize
from .field_notes import discussion_key
from .inputs import source_identity

PLUGIN_API = 1

# Status and platform tags describe context, not the functionality being discussed.
_CONTEXT = {
    "实际使用",
    "遇到问题",
    "持续使用",
    "后续回访",
    "放弃使用",
    "安卓",
    "android",
    "obsidian",
}
_TOPICS = {
    "同步冲突": "冲突",
    "配置冲突": "冲突",
    "文件冲突": "冲突",
    "附件同步": "附件",
    "闪退": "应用退出",
    "崩溃": "应用退出",
    "webdav": "WebDAV 同步",
    "s3": "S3 同步",
    "ftp": "FTP 同步",
    "onedrive": "OneDrive 同步",
}
_REPOST = re.compile(r"(?:转载自|转自|转载来源|原帖链接)\s*[:：]?\s*(https?://[^\s，。；）)】>]+)")


def _topics(row):
    labels = {normalize(tag) for tag in row.tags} - _CONTEXT - {""}
    if len(labels) > 1:
        labels.discard("笔记同步")
    return {_TOPICS.get(tag, tag) for tag in labels} or {"其他反馈"}


def _keys(row):
    if row.url and urlsplit(row.url).hostname:
        yield "discussion", discussion_key(row)
        yield "url", source_identity(row.url)
    if body := normalize(row.text):
        yield "text", body
    for url in _REPOST.findall(row.text):
        try:
            if urlsplit(url).hostname:
                yield "url", source_identity(url)
        except ValueError:
            continue  # Free-text repost markers may contain malformed URLs.


def _groups(rows):
    """Merge overlapping sets, including repost chains, without dropping a reference."""
    by_key = {}
    roots = {}

    def find(key):
        while roots[key] != key:
            roots[key] = roots[roots[key]]
            key = roots[key]
        return key

    for row in rows:
        roots[row.entry_id] = row.entry_id
        for key in _keys(row):
            previous = by_key.setdefault(key, row.entry_id)
            roots[find(previous)] = row.entry_id
    groups = defaultdict(list)
    for row in rows:
        groups[find(row.entry_id)].append(row.entry_id)
    return list(groups.values())


def aggregate(feedback):
    """Domains describe observed locations only. Neither domains nor groups count people."""
    topics = defaultdict(dict)
    for row in feedback:
        for topic in _topics(row):
            topics[topic][row.entry_id] = row
    result = []
    for topic, refs in topics.items():
        rows = sorted(refs.values(), key=lambda row: (row.published_at or "9999", row.entry_id))
        hosts = {urlsplit(row.url).hostname for row in rows}
        result.append(
            {
                "topic": topic,
                "communities": sorted(hosts - {None}),
                "groups": _groups(rows),
            }
        )
    return sorted(result, key=lambda item: (-len(item["communities"]), item["topic"]))
