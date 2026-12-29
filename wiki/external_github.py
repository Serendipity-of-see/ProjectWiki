"""Only the management command contacts GitHub, without credentials or redirects."""

import json
import re
from datetime import UTC, datetime
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .external import MAX_BYTES, snapshot_file

SOURCE_API = 1


def snapshot():
    return snapshot_file("github")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def refresh(inputs):
    repos = list(dict.fromkeys(value.lower() for value in inputs))
    if not 1 <= len(repos) <= 20 or any(
        not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9_.-]{1,100}", repo)
        or repo.split("/")[1] in {".", ".."}
        for repo in repos
    ):
        raise ValueError("请提供 1 至 20 个 owner/repo 标识")
    opener = build_opener(_NoRedirect())
    rows = []
    for repo in repos:
        req = Request(
            f"https://api.github.com/repos/{repo}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "ProjectWiki"},
        )
        with opener.open(req, timeout=10) as response:
            data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("响应超过 1 MiB")
        info = json.loads(data)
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
            }
        )
    return rows
