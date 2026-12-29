"""Only the management command contacts GitHub, without credentials or redirects."""

import json
import re
from datetime import UTC, datetime
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .import_contract import MAX_BYTES, snapshot_file

SOURCE_API = 1
CHILD_LABEL = "GitHub 公开仓库与问题"
_TARGET = re.compile(
    r"([a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100})"
    r"(?:#([1-9][0-9]{0,9})(?:@([a-zA-Z0-9][a-zA-Z0-9_.+-]{0,79}))?(:feedback)?)?"
)


def snapshot():
    return snapshot_file("github")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _targets(inputs):
    if not 1 <= len(inputs) <= 20:
        raise ValueError("每批仅接受 1 至 20 个仓库或问题标识。")
    repos = {}
    for value in inputs:
        match = _TARGET.fullmatch(value)
        if not match or match[1].split("/")[1] in {".", ".."}:
            raise ValueError(
                "请使用 owner/repo 或 owner/repo#编号，可选 @版本，仅一手反馈追加 :feedback。"
            )
        issues = repos.setdefault(match[1].lower(), {})
        if match[2]:
            number, version = int(match[2]), match[3] or ""
            prior_version, prior_feedback = issues.get(number, ("", False))
            if version and prior_version and version != prior_version:
                raise ValueError("同一问题指定了不同版本。")
            issues[number] = (version or prior_version, prior_feedback or bool(match[4]))
    return repos


def _fetch(opener, path):
    req = Request(
        f"https://api.github.com/repos/{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "ProjectWiki"},
    )
    with opener.open(req, timeout=10) as response:
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("响应超过 1 MiB")
    return json.loads(data)


def _issue(opener, name, number, version, feedback):
    path = f"{name}/issues/{number}"
    info = _fetch(opener, path)
    url = f"https://github.com/{path}"
    if "pull_request" in info or info["number"] != number or info["html_url"] != url:
        raise ValueError("仅接受当前仓库的公开 Issue，不接受拉取请求或其他来源。")
    if not info.get("body") or not info["body"].strip():
        raise ValueError("问题没有正文，无法导入。")
    return {
        "title": info["title"],
        "text": info["body"],
        "url": url,
        "source_type": "feedback" if feedback else "docs",
        "version": version,
        "published_at": datetime.fromisoformat(info["created_at"]).date().isoformat(),
        "tags": ["GitHub Issue"],
    }


def refresh(inputs):
    repos = _targets(inputs)
    opener = build_opener(_NoRedirect())
    rows = []
    for repo, issues in repos.items():
        info = _fetch(opener, repo)
        name = info["full_name"]
        if name.lower() != repo or info["private"] is not False:
            raise ValueError("仓库身份不符或非公开仓库")
        summary = " ".join((info.get("description") or "仓库未提供简介").split())
        if info["archived"]:
            summary = "已归档 · " + summary
        tags = list(info.get("topics", []))
        if "sync" in name.lower() or "sync" in tags or re.search(r"\bsync\b", summary, re.I):
            tags.append("同步")
        rows.append(
            {
                "name": name,
                "url": f"https://github.com/{name}",
                "summary": summary[:600],
                "tags": tags,
                "updated_at": datetime.now(UTC).date().isoformat(),
                "records": [
                    _issue(opener, name, number, version, feedback)
                    for number, (version, feedback) in issues.items()
                ],
            }
        )
    return rows
