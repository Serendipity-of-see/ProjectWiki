"""Public GitHub REST reads. Discussions use a separate GraphQL client."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import github_comments
from .import_contract import MAX_BYTES, snapshot_file
from .inputs import source_identity
from .thread_meta import metadata

SOURCE_API = 1
CHILD_LABEL = "GitHub 公开仓库与问题"
_TARGET = re.compile(
    r"([a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100})"
    r"(?:#([1-9][0-9]{0,9})(?:@([a-zA-Z0-9][a-zA-Z0-9_.+-]{0,79}))?"
    r"(:feedback)?(:comments)?|!([1-9][0-9]{0,9}))?"
)


@dataclass
class _Targets:
    issues: dict[int, tuple[str, bool, bool]] = field(default_factory=dict)
    discussions: set[int] = field(default_factory=set)


def snapshot():
    return snapshot_file("github")


def research_project(home):
    project = home.removeprefix("https://github.com/")
    match = _TARGET.fullmatch(project)
    if match and project == match[1] and project.split("/")[1] not in (".", ".."):
        return project
    return ""


def validate_discovery(project, query):
    from .github_search import validate

    validate(project, query)


def search_projects(query, limit):
    from .repo_search import search

    return search(query, limit)


def discover_threads(project, query, *, discussions=False):
    from .github_search import search

    return search(project, query, discussions=discussions)


def discovery_target(project, candidate, previous):
    """Bind the result to the requested repository and keep curated Issue annotations."""
    target = candidate["target"]
    match = _TARGET.fullmatch(target)
    if (
        not match
        or match[1].lower() != project.lower()
        or match[3]
        or match[4]
        or not (match[5] or match[6])
        or list(complete_threads([target])) != [source_identity(candidate["url"])]
    ):
        raise ValueError("搜索结果与采集目标不一致。")
    if match[5] and previous:
        version = previous.get("version", "")
        suffix = f"@{version}" if version else ""
        if previous.get("source_type") == "feedback":
            suffix += ":feedback"
        target = f"{project}#{match[2]}{suffix}:comments"
        validate_targets([target])
    return target


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _targets(inputs):
    if not 1 <= len(inputs) <= 20:
        raise ValueError("每批仅接受 1 至 20 个仓库、问题或讨论标识。")
    repos = {}
    for value in inputs:
        match = _TARGET.fullmatch(value)
        if not match or match[1].split("/")[1] in {".", ".."}:
            raise ValueError(
                "请使用 owner/repo、owner/repo#编号[@版本][:feedback][:comments] 或 owner/repo!讨论编号。"
            )
        targets = repos.setdefault(match[1].lower(), _Targets())
        if match[6]:
            targets.discussions.add(int(match[6]))
        if match[2]:
            number, version = int(match[2]), match[3] or ""
            prior_version, prior_feedback, prior_comments = targets.issues.get(
                number, ("", False, False)
            )
            if version and prior_version and version != prior_version:
                raise ValueError("同一问题指定了不同版本。")
            targets.issues[number] = (
                version or prior_version,
                prior_feedback or bool(match[4]),
                prior_comments or bool(match[5]),
            )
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
    # Re-fetch pre-thread Issue snapshots once to obtain author context.
    if "text" in row:
        data["format"] = "issue-with-thread-v1"
    # v0.10 cached Issues had no author context. Refresh those once.
    return hashlib.sha256(b"threads-v1:" + json.dumps(data, sort_keys=True).encode()).hexdigest()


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
        self.comments = github_comments.PageCache(previous, validators)
        for project in previous:
            for row in (project, *project.get("records", [])):
                key = row["url"].removeprefix("https://github.com/").lower()
                state = validators.get(key)
                if not isinstance(state, dict) or state.get("digest") != _fingerprint(row):
                    continue
                if _validator(state):
                    self.cached[key] = row
                    self.validators[key] = state

    def request(self, path, state):
        header = _validator(state)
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
                self.reused += 1
                return None, header, True, False
            data = response.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("响应超过 1 MiB")
            headers = getattr(response, "headers", {})
            return (
                json.loads(data),
                _validator(headers),
                False,
                'rel="next"' in headers.get("Link", ""),
            )

    def fetch(self, path, convert):
        key = path.lower()
        data, header, reused, _ = self.request(path, self.validators.pop(key, {}))
        row = self.cached[key].copy() if reused else convert(data, path)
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
    record = {
        "title": info["title"].strip(),
        "text": info["body"].strip(),
        "url": url,
        "published_at": datetime.fromisoformat(info["created_at"]).date().isoformat(),
        "tags": ["GitHub Issue"],
    }
    if "user" in info:
        record["thread"] = metadata(url, info["user"], info.get("author_association"), "issue")
    return record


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
    for repo, targets in repos.items():
        row = client.fetch(repo, _repository)
        records = []
        for number, (version, feedback, comments) in targets.issues.items():
            path = f"{row['name']}/issues/{number}"
            record = client.fetch(path, _issue)
            if record.get("thread", {}).get("role") in {"bot", "maintainer"}:
                feedback = False
            record.update(version=version, source_type="feedback" if feedback else "docs")
            records.append(record)
            if comments:
                records.extend(client.comments.fetch(path, client.request))
        if targets.discussions:
            from . import github_discussions

            for number in sorted(targets.discussions):
                records.extend(github_discussions.fetch(row["name"], number))
        rows.append({**row, "records": records})
    return rows, {**client.validators, **client.comments.validators}, client.reused


def complete_threads(inputs):
    """Only a successful full traversal can retire previously seen comments."""
    for repo, targets in _targets(inputs).items():
        for number, (_, _, comments) in targets.issues.items():
            if comments:
                yield f"https://github.com/{repo}/issues/{number}"
        for number in targets.discussions:
            yield f"https://github.com/{repo}/discussions/{number}"


def refresh(inputs):
    return collect(inputs, [], {})[0]
