"""Bounded public thread discovery. Search hits are leads, never submissions."""

import json
import re
from datetime import UTC, datetime
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from . import github_comments, github_discussions
from .external_github import _NoRedirect
from .import_contract import MAX_BYTES
from .thread_meta import metadata

_ISSUES = 30
_DISCUSSIONS = 15
_SEARCH = """
query($q:String!, $size:Int!) {
  search(type:DISCUSSION, query:$q, first:$size) {
    discussionCount
    nodes {
      ... on Discussion {
        number title url body updatedAt authorAssociation
        author { __typename ... on User { databaseId } }
        repository { nameWithOwner visibility }
        comments(first:3) { totalCount nodes { body isMinimized } }
      }
    }
  }
}
"""


def validate(project, query):
    if (
        not isinstance(project, str)
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}", project)
        or project.split("/")[1] in {".", ".."}
    ):
        raise ValueError("请填写 GitHub 项目标识 owner/repo。")
    if (
        not isinstance(query, str)
        or not 1 <= len(query) <= 100
        or not re.fullmatch(r"[\w .+#/，、,\-]+", query)
        or not any(c.isalnum() for c in query)
        or any(
            term.upper() in {"AND", "OR", "NOT"} or term.startswith("-") for term in query.split()
        )
    ):
        raise ValueError("请填写 1 至 100 字的普通关键词，不使用搜索限定符或布尔运算符。")


def _issues(scope):
    params = urlencode({"q": f"is:issue {scope}", "per_page": _ISSUES})
    request = Request(
        f"https://api.github.com/search/issues?{params}",
        headers={
            "Accept": "application/vnd.github.text-match+json",
            "User-Agent": "ProjectWiki",
        },
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=10) as response:
            raw = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        if exc.code in (403, 429):
            raise ValueError("GitHub 搜索受限，请检查访问权限或稍后再试。") from None
        raise ValueError(f"GitHub 搜索失败（HTTP {exc.code}），请核对公开仓库和关键词。") from None
    except OSError:
        raise ValueError("GitHub 搜索连接失败。") from None
    if len(raw) > MAX_BYTES:
        raise ValueError("GitHub 搜索响应超过 1 MiB，请缩小范围。")
    data = json.loads(raw)
    return data["items"], data["total_count"], data["incomplete_results"]


def _candidate(row, project, terms, discussion):
    if "pull_request" in row:
        return None
    number = row["number"]
    if type(number) is not int or not 1 <= number < 10**10:
        return None
    if discussion:
        repo = row["repository"]
        if repo["visibility"] != "PUBLIC" or repo["nameWithOwner"].lower() != project:
            return None
        url = row["url"]
        author = row["author"]
        user = {"type": author["__typename"], "id": author.get("databaseId")} if author else None
        association = row["authorAssociation"]
        comments = row["comments"]["totalCount"]
        updated = row["updatedAt"]
        fragments = [
            c["body"]
            for c in row["comments"]["nodes"]
            if c["isMinimized"] is False and any(term in c["body"].casefold() for term in terms)
        ]
        path = "discussions"
        target = f"{project}!{number}"
    else:
        if row["repository_url"].lower() != f"https://api.github.com/repos/{project}":
            return None
        url = row["html_url"]
        user = row.get("user")
        association = row.get("author_association")
        comments = row["comments"]
        updated = row["updated_at"]
        fragments = [
            m["fragment"]
            for m in row.get("text_matches", [])
            if m.get("object_type") == "IssueComment" and m.get("property") == "body"
        ]
        path = "issues"
        target = f"{project}#{number}:comments"
    if (
        url.lower() != f"https://github.com/{project}/{path}/{number}"
        or type(comments) is not int
        or comments < 0
        or (not discussion and comments > github_comments.PAGE_SIZE * github_comments.MAX_PAGES)
        or not isinstance(row["title"], str)
        or not 1 <= len(row["title"].strip()) <= 180
        or not isinstance(row["body"], str)
        or not 1 <= len(row["body"].strip()) <= 10_000
    ):
        return None
    stamp = datetime.fromisoformat(updated)
    if stamp.tzinfo is None:
        return None
    return {
        "url": url,
        "title": row["title"],
        "text": row["body"],
        "snippets": [s[:600] for s in fragments[:5] if isinstance(s, str) and s.strip()],
        "role": metadata(url, user, association, path)["role"],
        "target": target,
        "comments": comments,
        "updated_at": stamp.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }


def search(project, query, *, discussions=False):
    """Fetch one best-match page per source and preserve partial coverage warnings."""
    validate(project, query)
    project = project.lower()
    scope = f"repo:{project} in:title,body,comments {query.strip()}"
    terms = query.casefold().split()
    candidates = {}
    warnings = []
    for discussion in [False, True] if discussions else [False]:
        label = "Discussions" if discussion else "Issue"
        limit = _DISCUSSIONS if discussion else _ISSUES
        try:
            if discussion:
                data = github_discussions._request(_SEARCH, {"q": scope, "size": limit})["search"]
                rows, total, incomplete = data["nodes"], data["discussionCount"], False
            else:
                rows, total, incomplete = _issues(scope)
            if (
                not isinstance(rows, list)
                or len(rows) > limit
                or type(total) is not int
                or total < len(rows)
            ):
                raise TypeError
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            message = str(exc) if type(exc) is ValueError else f"GitHub {label} 搜索响应无效。"
            if not discussion:
                raise ValueError(message) from None
            warnings.append(message)
            continue
        if total > len(rows) or incomplete:
            warnings.append(f"{label} 搜索结果不完整，本轮仅检查 {len(rows)} 条。")
        skipped = 0
        for row in rows:
            try:
                candidate = _candidate(row, project, terms, discussion)
            except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                candidate = None
            if candidate:
                candidates[candidate["target"]] = candidate
            else:
                skipped += 1
        if skipped:
            warnings.append(f"{label} 已跳过 {skipped} 条超出采集限制、归属或字段异常的结果。")
    return list(candidates.values()), warnings
