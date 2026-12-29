"""Bounded Issue comment reads with per-page validators bound to snapshot rows."""

import hashlib
import json
from datetime import datetime

from .thread_meta import metadata

PAGE_SIZE = 30
MAX_PAGES = 6


def _record(info, path):
    issue = f"https://github.com/{path}"
    if not isinstance(info, dict) or not isinstance(info.get("body"), str):
        raise ValueError("评论正文格式有误。")
    number = info.get("id")
    url = f"{issue}#issuecomment-{number}"
    if (
        type(number) is not int
        or number <= 0
        or info.get("html_url") != url
        or info.get("issue_url") != f"https://api.github.com/repos/{path}"
        or not info["body"].strip()
    ):
        raise ValueError("评论缺少正文或归属与目标 Issue 不一致。")
    repo, issue_number = path.split("/issues/")
    return {
        "title": f"{repo} #{issue_number} · 评论 {number}",
        "url": url,
        "text": info["body"].strip(),
        "published_at": datetime.fromisoformat(info["created_at"]).date().isoformat(),
        "source_type": "docs",
        "version": "",
        "tags": ["GitHub Issue 评论"],
        "thread": metadata(issue, info.get("user"), info.get("author_association"), "comment"),
    }


def _digest(rows, more):
    return hashlib.sha256(json.dumps([rows, more], sort_keys=True).encode()).hexdigest()


class PageCache:
    def __init__(self, previous, validators):
        self.index = {r["url"]: r for row in previous for r in row.get("records", [])}
        self.validators = {
            k: v
            for k, v in validators.items()
            if "/comments?per_page=" in k and isinstance(v, dict)
        }

    def _restore(self, state, issue):
        urls = state.get("urls")
        more = state.get("more")
        if not isinstance(urls, list) or len(urls) > PAGE_SIZE or not isinstance(more, bool):
            return None
        rows = []
        for url in urls:
            if (
                not isinstance(url, str)
                or not url.startswith(issue + "#issuecomment-")
                or url not in self.index
            ):
                return None
            rows.append(self.index[url])
        if state.get("digest") == _digest(rows, more):
            return rows
        return None

    def fetch(self, path, request):
        result = []
        seen = set()
        for page in range(1, MAX_PAGES + 2):
            endpoint = f"{path}/comments?per_page={PAGE_SIZE}&page={page}"
            key = endpoint.lower()
            state = self.validators.pop(key, {})
            cached = self._restore(state, f"https://github.com/{path}")
            data, header, reused, more = request(endpoint, state if cached is not None else {})
            if reused:
                rows, more = cached, state["more"]
            else:
                if not isinstance(data, list) or len(data) > PAGE_SIZE:
                    raise ValueError("评论页格式有误。")
                rows = [_record(info, path) for info in data]
            if page > MAX_PAGES and (rows or more):
                raise ValueError(f"评论超过 {MAX_PAGES * PAGE_SIZE} 条，本轮未保存。")
            urls = [r["url"] for r in rows]
            if len(set(urls)) != len(urls) or seen.intersection(urls):
                raise ValueError("评论分页有重复，稍后重新采集。")
            seen.update(urls)
            if header:
                self.validators[key] = {
                    **header,
                    "urls": urls,
                    "more": more,
                    "digest": _digest(rows, more),
                }
            result.extend(rows)
            # A full last page may still return 304 after a new page is added.
            if not more and len(rows) < PAGE_SIZE:
                break
        return result
