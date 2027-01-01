"""Single-page, unauthenticated repository discovery. Results are leads only."""

import json
import re
from datetime import UTC, datetime
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from .external_github import _NoRedirect, research_project
from .import_contract import MAX_BYTES, checked
from .inputs import source_identity


def _page(query, limit):
    params = urlencode({"q": query.strip(), "per_page": limit})
    request = Request(
        f"https://api.github.com/search/repositories?{params}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "ProjectWiki"},
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=10) as response:
            raw = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        if exc.code in (403, 429):
            raise ValueError("GitHub 搜索受限，请稍后再试。") from None
        raise ValueError(f"GitHub 仓库搜索失败（HTTP {exc.code}）。") from None
    except OSError:
        raise ValueError("GitHub 搜索连接失败。") from None
    if len(raw) > MAX_BYTES:
        raise ValueError("GitHub 搜索响应超过 1 MiB，请减少返回数量。")
    try:
        data = json.loads(raw)
        rows = data["items"]
        if (
            not isinstance(rows, list)
            or len(rows) > limit
            or type(data["incomplete_results"]) is not bool
        ):
            raise TypeError
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ValueError("GitHub 仓库搜索响应无效。") from None
    if data["incomplete_results"]:
        raise ValueError("GitHub 搜索未完成，请缩小搜索范围后重试。")
    return rows


def _lead(row):
    name, url = row["full_name"], row["html_url"]
    if (
        row["private"] is not False
        or row.get("visibility", "public") != "public"
        or row.get("disabled")
        or not isinstance(name, str)
        or not name
        or url != f"https://github.com/{name}"
        or research_project(url) != name
    ):
        raise ValueError
    stamp = datetime.fromisoformat(row["updated_at"])
    if stamp.tzinfo is None:
        raise ValueError
    description = row.get("description") or ""
    summary = " ".join("".join(c if c.isprintable() else " " for c in description).split())
    summary = summary or "仓库未提供简介"
    if row.get("archived"):
        summary = "已归档 · " + summary
    tags = row.get("topics", [])
    if not isinstance(tags, list):
        raise ValueError
    if row.get("language"):
        tags = [*tags, row["language"]]
    return checked(
        [
            dict(
                name=name,
                url=url,
                summary=summary[:600],
                tags=tags,
                updated_at=stamp.astimezone(UTC).date().isoformat(),
            )
        ]
    )[0]


def search(query, limit):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("每次可搜索 1 至 50 个仓库。")
    if (
        not isinstance(query, str)
        or not re.fullmatch(r"[\w .+#/，、,\-]{1,100}", query)
        or not any(c.isalnum() for c in query)
        or any(w.upper() in {"AND", "OR", "NOT"} or w.startswith("-") for w in query.split())
    ):
        raise ValueError("请填写 1 至 100 字的普通关键词，不使用搜索限定符或布尔运算符。")
    rows = _page(query, limit)
    unique = {}
    for row in rows:
        try:
            lead = _lead(row)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
        unique.setdefault(source_identity(lead["url"]), lead)
    if rows and not unique:
        raise ValueError("搜索结果没有可验证的公开仓库。")
    return list(unique.values())
