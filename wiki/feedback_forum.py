"""Public Discourse search excerpts for later review, never authenticated requests."""

import json
import re
from datetime import UTC, datetime
from html import unescape
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings

from .import_contract import MAX_BYTES, snapshot_file

SOURCE_API = 1
RECORDS_ONLY = True
CHILD_LABEL = "Discourse 公开论坛"
FORUMS = {
    "joplin": "https://discourse.joplinapp.org",
    "syncthing": "https://forum.syncthing.net",
    "obsidian": "https://forum.obsidian.md",
}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def snapshot():
    return snapshot_file("forum") if (settings.LOCAL / "external-forum.json").exists() else []


def refresh(inputs):
    from .feedback_import import collect

    return collect(search_feedback, inputs)


def _plain(value):
    if not isinstance(value, str):
        return ""
    value = " ".join(unescape(value).split())
    value = re.sub(r"<[^<>]{1,500}>", " ", value)
    value = re.sub(r"https?://\S+|[\w.+-]*@[\w.-]+", " ", value)
    return " ".join("".join(c for c in value if c.isprintable()).split())


def _page(origin, words):
    request = Request(
        origin + "/search.json?" + urlencode({"q": words}),
        headers={"Accept": "application/json", "User-Agent": "ProjectWiki"},
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=10) as stream:
            raw = stream.read(MAX_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        raise ValueError(f"论坛检索失败（HTTP {exc.code}），请稍后重试。") from None
    except OSError:
        raise ValueError("论坛连接失败。") from None
    if len(raw) > MAX_BYTES:
        raise ValueError("论坛响应超过 1 MiB。")
    try:
        data = json.loads(raw)
        posts, topics = data["posts"], data["topics"]
        if not isinstance(posts, list) or not isinstance(topics, list):
            raise TypeError
    except (KeyError, ValueError, TypeError, RecursionError):
        raise ValueError("论坛检索响应无效。") from None
    return posts, topics


def _positive(n):
    return type(n) is int and 0 < n < 2**63


def search_feedback(query, limit):
    """Accept forum:keywords, returning only the first page of public post snippets."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("论坛检索数量须为 1 至 50。")
    if not isinstance(query, str) or not query.isprintable():
        raise ValueError("论坛检索词无效。")
    site, _, words = query.partition(":")
    words = words.strip()
    if (
        site not in FORUMS
        or not re.fullmatch(r"[\w .+\-]{1,100}", words)
        or not any(c.isalnum() for c in words)
    ):
        raise ValueError("请用 joplin、syncthing 或 obsidian 加冒号和普通检索词。")
    origin = FORUMS[site]
    posts, topics = _page(origin, words)
    titles = {
        topic["id"]: _plain(topic.get("title"))[:180]
        for topic in topics
        if isinstance(topic, dict)
        and _positive(topic.get("id"))
        and topic.get("visible") is True
        and topic.get("archetype") == "regular"
    }
    results = {}
    for post in posts:
        if not isinstance(post, dict):
            continue
        topic, number = post.get("topic_id"), post.get("post_number")
        if not _positive(topic) or not _positive(number) or not titles.get(topic):
            continue
        try:
            stamp = datetime.fromisoformat(post["created_at"])
            if stamp.tzinfo is None:
                continue
            date = stamp.astimezone(UTC).date().isoformat()
        except (TypeError, KeyError, ValueError, OverflowError):
            continue
        if text := _plain(post.get("blurb"))[:600]:
            url = f"{origin}/t/-/{topic}/{number}"
            results.setdefault(
                url, dict(url=url, title=titles[topic], text=text, published_at=date)
            )
        if len(results) >= limit:
            break
    if posts and not results:
        raise ValueError("论坛结果中没有可验证的公开帖子。")
    return list(results.values())
