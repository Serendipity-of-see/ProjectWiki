"""Only the management command contacts GitHub, without credentials or redirects."""

import hashlib
import json
import re
from datetime import UTC, datetime
from urllib.error import HTTPError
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


def validate_targets(inputs):
    """Validate operator-supplied public identities without contacting GitHub."""
    if not isinstance(inputs, list) or not all(isinstance(value, str) for value in inputs):
        raise ValueError("请填写公开仓库或问题标识列表。")
    _targets(inputs)
    return inputs


def _fingerprint(row):
    # An HTTP validator describes the remote fields, not annotations or other endpoints.
    data = {
        key: value
        for key, value in row.items()
        if key not in {"records", "updated_at", "version", "source_type"}
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


_CONDITIONS = {"ETag": "If-None-Match", "Last-Modified": "If-Modified-Since"}


def _validator(headers):
    for name in _CONDITIONS:
        value = headers.get(name)
        if (
            isinstance(value, str)
            and value.isascii()
            and value.isprintable()
            and 0 < len(value) <= 512
        ):
            return {name: value}
    return {}


class _Client:
    def __init__(self, previous, validators):
        self.opener = build_opener(_NoRedirect())
        self.reused = 0
        self.cached = {}
        self.validators = {}
        for project in previous:
            for row in (project, *project.get("records", [])):
                key = row["url"].removeprefix("https://github.com/").lower()
                state = validators.get(key)
                if not isinstance(state, dict) or state.get("digest") != _fingerprint(row):
                    continue
                if _validator(state):
                    self.cached[key] = row
                    self.validators[key] = state

    def fetch(self, path, convert):
        key = path.lower()
        header = _validator(self.validators.pop(key, {}))
        req = Request(
            f"https://api.github.com/repos/{path}",
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "ProjectWiki",
                **{_CONDITIONS[k]: v for k, v in header.items()},
            },
        )
        try:
            response = self.opener.open(req, timeout=10)
        except HTTPError as exc:
            if exc.code != 304:
                exc.close()
                raise
            response = exc
        with response:
            if getattr(response, "status", 200) == 304:
                if not header:
                    raise ValueError("没有对应快照，无法复用 GitHub 返回的 304。")
                row = self.cached[key].copy()
                self.reused += 1
            else:
                data = response.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError("响应超过 1 MiB")
                row = convert(json.loads(data), path)
                header = _validator(getattr(response, "headers", {}))
        if header:
            self.validators[key] = {**header, "digest": _fingerprint(row)}
        return row


def _issue(info, path):
    url = f"https://github.com/{path}"
    if (
        "pull_request" in info
        or str(info["number"]) != path.split("/")[-1]
        or info["html_url"] != url
    ):
        raise ValueError("仅接受当前仓库的公开 Issue，不接受拉取请求或其他来源。")
    if not info.get("body") or not info["body"].strip():
        raise ValueError("问题没有正文，无法导入。")
    return {
        "title": info["title"].strip(),
        "text": info["body"].strip(),
        "url": url,
        "published_at": datetime.fromisoformat(info["created_at"]).date().isoformat(),
        "tags": ["GitHub Issue"],
    }


def _repository(info, repo):
    name = info["full_name"]
    if name.lower() != repo or info["private"] is not False:
        raise ValueError("仓库身份不符或非公开仓库")
    summary = " ".join((info.get("description") or "仓库未提供简介").split())
    if info["archived"]:
        summary = "已归档 · " + summary
    tags = list(info.get("topics", []))
    if "sync" in name.lower() or "sync" in tags or re.search(r"\bsync\b", summary, re.I):
        tags.append("同步")
    return {
        "name": name,
        "url": f"https://github.com/{name}",
        "summary": summary[:600].strip(),
        "tags": tags,
        "updated_at": datetime.now(UTC).date().isoformat(),
    }


def collect(inputs, previous, validators):
    """Return only requested endpoints. A repository 304 never implies its Issues are current."""
    repos = _targets(inputs)
    client = _Client(previous, validators)
    rows = []
    for repo, issues in repos.items():
        row = client.fetch(repo, _repository)
        records = []
        for number, (version, feedback) in issues.items():
            record = client.fetch(f"{row['name']}/issues/{number}", _issue)
            record.update(version=version, source_type="feedback" if feedback else "docs")
            records.append(record)
        rows.append({**row, "records": records})
    return rows, client.validators, client.reused


def refresh(inputs):
    return collect(inputs, [], {})[0]
