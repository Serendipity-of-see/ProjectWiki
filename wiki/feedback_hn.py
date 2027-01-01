"""Read one bounded Hacker News comment search page, retaining public leads only."""

import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings

from .import_contract import MAX_BYTES, snapshot_file

SOURCE_API = 1
RECORDS_ONLY = True
CHILD_LABEL = "Hacker News 评论"


def refresh(inputs):
    from .feedback_import import collect

    return collect(search_feedback, inputs)


def snapshot():
    return snapshot_file("hn") if (settings.LOCAL / "external-hn.json").exists() else []


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class _Excerpt(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_data(self, data):
        if not self.cdata_elem and not self.hidden:
            self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in ("blockquote", "pre", "code"):
            self.hidden += 1
        if tag in {"p", "br", "pre", "li"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("blockquote", "pre", "code") and self.hidden:
            self.hidden -= 1
            self.parts.append(" ")


def _plain(text, limit):
    parser = _Excerpt()
    parser.feed(text)
    parser.close()
    plain = "".join(c if c.isprintable() else " " for c in "".join(parser.parts))
    return " ".join(plain.split())[:limit]


def _lead(row):
    pk = row["objectID"]
    if not isinstance(pk, str) or not re.fullmatch("[1-9][0-9]{0,15}", pk):
        return None
    stamp = datetime.fromisoformat(row["created_at"])
    if stamp.tzinfo is None or not isinstance(row["comment_text"], str):
        return None
    text = _plain(row["comment_text"], 1600)
    if not text or text.lower() in ("[deleted]", "[dead]"):
        return None
    title = _plain(row.get("story_title") or "", 180)
    return {
        "url": f"https://news.ycombinator.com/item?id={pk}",
        "title": title or f"Hacker News 评论 #{pk}",
        "text": text,
        "published_at": stamp.astimezone(UTC).date().isoformat(),
    }


def search_feedback(query, limit):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("每次可搜索 1 至 50 条评论。")
    if (
        not isinstance(query, str)
        or not query.strip()
        or len(query) > 100
        or not query.isprintable()
    ):
        raise ValueError("请提供 1 至 100 字的单行检索词。")
    params = urlencode(dict(query=query.strip(), tags="comment", hitsPerPage=limit))
    req = Request(
        f"https://hn.algolia.com/api/v1/search?{params}",
        headers={"Accept": "application/json", "User-Agent": "ProjectWiki"},
    )
    try:
        with build_opener(_NoRedirect()).open(req, timeout=10) as response:
            raw = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        raise ValueError(f"Hacker News 搜索失败（HTTP {exc.code}）。") from None
    except OSError:
        raise ValueError("Hacker News 搜索连接失败。") from None
    if len(raw) > MAX_BYTES:
        raise ValueError("Hacker News 响应超过 1 MiB。")
    try:
        hits = json.loads(raw)["hits"]
        if not isinstance(hits, list) or len(hits) > limit:
            raise TypeError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("Hacker News 搜索响应无效。") from None
    unique = {}
    for hit in hits:
        try:
            lead = _lead(hit)
        except (ValueError, TypeError, KeyError, OverflowError):
            continue
        if lead:
            unique.setdefault(lead["url"], lead)
    if hits and not unique:
        raise ValueError("搜索结果没有可用的公开评论。")
    return list(unique.values())
