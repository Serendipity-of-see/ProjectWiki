"""ProjectWiki v1 client. Account actions require interactive credentials."""

import argparse
import getpass
import http.client
import json
import re
import sys
import warnings
from datetime import date, datetime
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4

MAX_RESPONSE = 4 * 1024 * 1024
MAX_ITEMS = 20
HISTORY_KINDS = ("software", "condition", "feedback", "artifact")
RECEIPT_STATUSES = ("pending", "published", "reused", "rejected", "superseded", "withdrawn")
COMMON = ("kind", "title", "text", "version", "object_id", "base")
CORE_SOURCE = ("type_key", "type_version", "entity", "url", "published_at")
EXTRA = {
    "source": ("software", "url", "source_type", "published_at", "tags"),
    "claim": ("software", "condition", "path", "verdict", "evidence"),
}
SOURCE_TYPES = ("release", "proposal", "docs", "feedback", "experience")
SENSITIVE_KEYS = {
    "token",
    "access_token",
    "accesstoken",
    "refresh_token",
    "id_token",
    "key",
    "api_key",
    "apikey",
    "sig",
    "signature",
    "x_amz_signature",
    "x_goog_signature",
    "password",
    "passwd",
    "secret",
    "client_secret",
}


class ClientError(Exception):
    """Only safe, local diagnostics may be shown in the terminal."""


class ResearchUnavailable(ClientError):
    """Only a missing research endpoint can fall back to the same site's basic search."""


def site_origin(value):
    match = re.fullmatch(r"(https?)://([a-z0-9.-]+|\[::1\])(?::([0-9]{1,5}))?/?", value.lower())
    if not match or not value.isascii():
        raise argparse.ArgumentTypeError("站点只填写协议、域名和可选端口，不带凭据或路径。")
    scheme, host, port = match.groups()
    if host != "[::1]" and (
        len(host) > 253
        or any(
            not 1 <= len(label) <= 63 or label.startswith("-") or label.endswith("-")
            for label in host.split(".")
        )
    ):
        raise argparse.ArgumentTypeError("站点域名无效。")
    if port and not 1 <= int(port) <= 65535:
        raise argparse.ArgumentTypeError("端口无效。")
    if scheme == "http":
        if host not in ("127.0.0.1", "localhost", "[::1]"):
            raise argparse.ArgumentTypeError("远端站点必须使用 HTTPS。")
        if host == "localhost":
            host = "127.0.0.1"
    if port and int(port) == (443 if scheme == "https" else 80):
        port = None
    return f"{scheme}://{host}" + (f":{int(port)}" if port else "")


def serialize(data):
    # Escape terminal controls and bidi overrides in both the preview and the wire body.
    result = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)
    return re.sub(
        r"[\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]",
        lambda match: json.dumps(match[0])[1:-1],
        result,
    )


def request(site, endpoint, *, body=None, token=None):
    # Direct connection: no proxy discovery, implicit redirects, retries or cookie jar.
    origin = urlsplit(site)
    connection = (
        http.client.HTTPSConnection if origin.scheme == "https" else http.client.HTTPConnection
    )
    client = connection(origin.hostname, origin.port, timeout=10)
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Token {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        client.request("POST" if body is not None else "GET", "/api/v1/" + endpoint, body, headers)
        response = client.getresponse()
        if 300 <= response.status < 400:
            raise ClientError("拒绝重定向，请核对指定站点。")
        if endpoint == "research" and response.status == 404:
            raise ResearchUnavailable("站点未提供调研接口。")
        if not 200 <= response.status < 300:
            reason = {
                400: "检查输入字段、来源和依据。",
                401: "检查该站的贡献账号令牌。",
                403: "当前账号无权操作。",
                404: "未找到可访问的对象、回执或接口。",
                409: "任务已更新，请重新打开后再操作。"
                if endpoint.startswith("research-tasks")
                else "存在冲突，请查当前修订和原回执，重新核对差异。",
            }.get(response.status, "站点请求失败。")
            raise ClientError(f"HTTP {response.status}，{reason}")
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE or response.headers.get_content_type() != "application/json":
            raise ClientError("响应过大或不是 JSON。")
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or (token and token in serialize(data)):
            raise ClientError("响应异常，已阻止显示。")
        if (endpoint == "search" or endpoint.startswith("software/")) and not isinstance(
            data.get("results"), list
        ):
            raise ClientError("查询响应缺少结果列表，请核对站点接口。")
        if endpoint.startswith("relations/") and not isinstance(data.get("versions"), list):
            raise ClientError("响应缺少关系版本列表。")
        return data
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
        raise ClientError("站点不可达、超时或返回无效数据。") from exc
    finally:
        client.close()


def positive(value):
    return type(value) is int and 0 < value < 2**63


def checkpoint(data, site):
    """Only the original server can verify the signature. Check format before sending."""
    if not isinstance(data, dict) or not isinstance(data.get("site"), str):
        raise ClientError("调研记录缺少站点地址。")
    try:
        origin = site_origin(data["site"])
    except argparse.ArgumentTypeError as exc:
        raise ClientError("调研记录中的站点无效。") from exc
    if origin != site:
        raise ClientError("调研记录与指定站点不符。")
    value = data.get("checkpoint")
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,3800}", value):
        raise ClientError("调研记录缺少有效的 checkpoint。")
    return value


def _read_record(path):
    try:
        if not path.is_file():
            raise ClientError("请指定上次调研结果的 JSON 文件。")
        with path.open("rb") as stream:
            raw = stream.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ClientError("调研记录超过 4 MiB。")
        data = json.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ClientError("无法读取调研记录，请检查路径与 UTF-8 JSON 格式。") from exc
    return data


def read_checkpoint(path, site):
    return checkpoint(_read_record(path), site)


def _valid_similar(rows, phrases):
    return (
        isinstance(rows, list)
        and len(rows) <= 24
        and all(
            isinstance(row, dict)
            and row.keys() == {"phrase", "source", "id", "reused", "reason"}
            and isinstance(row["phrase"], str)
            and row["phrase"] in phrases
            and valid_text(row["source"], 600)
            and valid_uuid(row["id"])
            and str(UUID(row["id"])) == row["id"]
            and type(row["reused"]) is bool
            and valid_text(row["reason"], 180)
            for row in rows
        )
    )


def _history_row(row, kind):
    if not isinstance(row, dict) or row.keys() != {
        "kind",
        "id",
        "title",
        "excerpt",
        "href",
        "software",
        "revision_ids",
        "producer",
    }:
        return False
    href = row["href"]
    return (
        row["kind"] in HISTORY_KINDS
        and (kind == "all" or row["kind"] == kind)
        and valid_text(row["id"], 100)
        and valid_text(row["title"], 240)
        and (row["excerpt"] == "" or valid_text(row["excerpt"], 600))
        and valid_text(href, 512)
        and href.startswith("/")
        and not href.startswith("//")
        and not re.search(r"[\s\\\x00-\x1f\x7f-\x9f]", href)
        and isinstance(row["software"], str)
        and re.fullmatch(r"[A-Za-z0-9_-]{0,100}", row["software"])
        and isinstance(row["revision_ids"], list)
        and all(positive(key) for key in row["revision_ids"])
        and (row["producer"] == "" or valid_text(row["producer"], 220))
    )


def history(site, query, kind):
    """Display public leads only. Links and excerpts never initiate follow-up requests."""
    if not valid_text(query, 240):
        raise ClientError("请提供 1 至 240 字的公开检索词。")
    data = request(site, "history", body=serialize({"q": query, "kind": kind}).encode("utf-8"))
    return _history_response(data, kind)


def _history_response(data, kind):
    if (
        not isinstance(data, dict)
        or data.keys() != {"mode", "results", "warnings"}
        or data["mode"] != "history"
        or not isinstance(data["results"], list)
        or len(data["results"]) > 30
        or not all(_history_row(row, kind) for row in data["results"])
        or not isinstance(data["warnings"], list)
        or not all(valid_text(message) for message in data["warnings"])
    ):
        raise ClientError("历史检索响应格式无效，已阻止显示。")
    return data


def analyze(site, text, *, similar=False):
    """Read suggestions only. Never chain model output into a query or contribution."""
    if not valid_text(text, 600):
        raise ClientError("请提供 1 至 600 字的公开需求。")
    payload = {"text": text}
    if similar:
        payload["include_similar"] = True
    data = request(site, "analyze", body=serialize(payload).encode("utf-8"))
    return _analysis_response(data, text, similar=similar)


def _analysis_response(data, text, *, similar=False, prior=()):
    if not isinstance(data, dict):
        raise ClientError("需求分析响应格式无效，请手动核对。")
    expected = {"mode", "items", "warnings", "producers"}
    if similar and "similar" in data:
        expected.add("similar")
    if (
        data.keys() != expected
        or data["mode"] != "analysis"
        or not isinstance(data["items"], list)
        or len(data["items"]) > 8
        or any(
            not isinstance(messages, list)
            or len(messages) > 32
            or not all(valid_text(message, 600) for message in messages)
            for messages in (data["warnings"], data["producers"])
        )
    ):
        raise ClientError("需求分析响应格式无效，请手动核对。")
    for item in data["items"]:
        if (
            not isinstance(item, dict)
            or item.keys() != {"phrase", "required", "key", "label"}
            or not valid_text(item["phrase"])
            or (text is not None and item not in prior and item["phrase"] not in text)
            or type(item["required"]) is not bool
            or not isinstance(item["key"], str)
        ):
            raise ClientError("无法核对需求片段或条件标识，请手动核对。")
        if item["key"]:
            valid = bool(
                re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,79}", item["key"])
            ) and valid_text(item["label"], 180)
        else:
            valid = item["label"] in ("", item["phrase"])
        if not valid:
            raise ClientError("响应中的条件标识或名称无效，请手动核对。")
    if similar and not _valid_similar(
        data.get("similar", []), {item["phrase"] for item in data["items"]}
    ):
        raise ClientError("相似需求引用无效，请手动核对。")
    return data


def research(site, query, since):
    body = dict(query)
    if since is not None:
        body["since"] = read_checkpoint(since, site)
    try:
        data = request(site, "research", body=serialize(body).encode("utf-8"))
    except ResearchUnavailable:
        fallback = {**query, "mode": "basic"}
        target = fallback.pop("target_version", None)
        basic = serialize(fallback).encode("utf-8")
        data = request(site, "search", body=basic)
        if data.get("mode") != "basic":
            raise ClientError("站点未返回所请求的基础词条。") from None
        if target:
            data["unapplied_target_version"] = target
        return data
    return _research_response(data, site)


def _research_response(data, site):
    if (
        not isinstance(data, dict)
        or data.get("mode") != "research"
        or not isinstance(data.get("results"), list)
        or not isinstance(data.get("evidence"), list)
    ):
        raise ClientError("调研响应缺少候选或证据列表。")
    checkpoint(data, site)
    return data


def _slug(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value))


def _round(data, site):
    state = data.get("round") if isinstance(data, dict) else None
    fields = {"token", "candidate", "target_version", "reused", "evaluated"}
    if (
        not isinstance(state, dict)
        or state.keys() not in (fields, fields | {"excluded", "site"})
        or not isinstance(state["token"], str)
        or not re.fullmatch(r"(?:[A-Za-z0-9_-]{43})?", state["token"])
        or (state["token"] and data.get("report") is None and "site" not in state)
        or not isinstance(state["candidate"], str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{0,100}", state["candidate"])
        or (
            state["target_version"] != ""
            and (not state["candidate"] or not valid_text(state["target_version"], 100))
        )
        or any(type(state[k]) is not int or state[k] < 0 for k in ("reused", "evaluated"))
    ):
        raise ClientError("调研轮次无效，请从完整的同站记录续查。")
    if "site" in state:
        excluded = state["excluded"]
        if (
            state["site"] != site
            or not isinstance(excluded, list)
            or not all(_slug(k) for k in excluded)
            or len(set(excluded)) != len(excluded)
            or state["candidate"] in excluded
        ):
            raise ClientError("调研站点或排除列表无效。")
    return state


def auto_research(
    site, text, candidate, target, previous=None, *, remove=(), exclude=(), restore=()
):
    """Make exactly one request, preserving the report with locally checked directions."""
    changes = {
        key: values
        for key, values in (("remove", remove), ("exclude", exclude), ("restore", restore))
        if values
    }
    if changes and previous is None:
        raise ClientError("请使用 --previous 指定要调整的上轮记录。")
    scope_only = previous is not None and (candidate or target)
    if not ((changes or scope_only) and text == "") and not valid_text(text, 600):
        raise ClientError("请提供 1 至 600 字的公开需求。")
    prior = ()
    payload = changes.copy()
    excluded = set()
    require_scope = bool(changes)
    if previous is not None:
        record = _read_record(previous)
        state = _round(record, site)
        require_scope = require_scope or "site" in state
        old_candidate, old_version = state["candidate"], state["target_version"]
        if (
            not state["token"]
            or (old_candidate and candidate and candidate != old_candidate)
            or (old_version and target and target.strip() != old_version)
        ):
            raise ClientError("上轮不可续查或范围已改变，请重新开始。")
        excluded = set(state.get("excluded", []))
        _auto_response(record, site, None, old_candidate, old_version, excluded=excluded)
        items = record["analysis"]["items"]
        if (
            any(
                len(set(values)) != len(values) or not all(_slug(k) for k in values)
                for values in changes.values()
            )
            or not set(remove) <= {item["key"] for item in items}
            or not set(restore) <= excluded
            or set(exclude) & excluded
        ):
            raise ClientError("请检查需要删除的条件和排除或恢复的软件标识。")
        excluded = (excluded - set(restore)) | set(exclude)
        prior = [item for item in items if item["key"] not in remove]
        if not prior and not text:
            raise ClientError("至少保留一项需求，或输入替代条件。")
        candidate = candidate or old_candidate
        if candidate in excluded and candidate != old_candidate:
            raise ClientError("不能指定已排除的候选。")
        target = target or old_version
        payload["previous"] = state["token"]
    if candidate and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", candidate):
        raise ClientError("请提供单个软件标识。")
    if target and (not candidate or not valid_text(target, 100)):
        raise ClientError("核对版本时请提供一个候选和有效版本。")
    target = target.strip()
    payload.update(text=text, candidate=candidate, target_version=target)
    data = request(site, "auto-research", body=serialize(payload).encode("utf-8"))
    if candidate in excluded:
        candidate = target = ""
    return _auto_response(
        data,
        site,
        text,
        candidate,
        target,
        prior,
        continuing=previous is not None,
        excluded=excluded,
        require_scope=require_scope,
        replacing=bool(remove),
    )


def _auto_response(
    data,
    site,
    text,
    candidate,
    target,
    prior=(),
    *,
    continuing=False,
    excluded=(),
    require_scope=False,
    replacing=False,
):
    fields = {"mode", "analysis", "history", "report", "warnings"}
    if text is None and "round" in data and "changes" in data:
        fields.add("changes")
    if "round" in data or continuing:
        state = _round(data, site)
        fields.add("round")
        if (require_scope and "site" not in state) or set(state.get("excluded", [])) != set(
            excluded
        ):
            raise ClientError("排除列表与请求不一致。")
        if state["candidate"] != candidate or state["target_version"] != target:
            raise ClientError("本轮调研范围与请求不符。")
    if (
        data.keys() != fields
        or data["mode"] != "auto"
        or not isinstance(data["warnings"], list)
        or not all(valid_text(w) for w in data["warnings"])
    ):
        raise ClientError("自动调研响应格式无效。")
    items = _analysis_response(data["analysis"], text, prior=prior)["items"]
    if sum(len(i["phrase"]) for i in items) > 600 or any(i not in items for i in prior):
        raise ClientError("累计需求超长或上轮条件发生变化。")
    _history_response(data["history"], "all")
    if any(row["software"] in excluded for row in data["history"]["results"]):
        raise ClientError("历史结果含已排除的候选。")
    if data["report"] is not None:
        if replacing and text:
            remaining = text
            for phrase in sorted({i["phrase"] for i in items}, key=len, reverse=True):
                remaining = remaining.replace(phrase, "", 1)
            if re.sub(
                r"[，,；;、。！!\s]+|并且|以及|同时还要|还要|\band\b", "", remaining, flags=re.I
            ):
                raise ClientError("替换后的条件未覆盖完整原文，请检查限制及偏好。")
        report = _research_response(data["report"], site)
        if report.get("target_version", "") != target:
            raise ClientError("调研报告与指定版本不符。")
        expected = {}
        for item in data["analysis"]["items"]:
            key = item["key"]
            expected[key] = item["required"] or expected.get(key, False)
        if not expected or "" in expected or report.get("unrecognized") or not report["results"]:
            raise ClientError("调研报告缺少明确的需求或候选。")
        for row in report["results"]:
            checks = row.get("checks") if isinstance(row, dict) else None
            if (
                not isinstance(checks, list)
                or len(checks) != len(expected)
                or any(
                    not isinstance(c, dict)
                    or not isinstance(c.get("key"), str)
                    or type(c.get("required")) is not bool
                    for c in checks
                )
                or {c["key"]: c["required"] for c in checks} != expected
            ):
                raise ClientError("报告中的条件与需求不一致。")
        plan = research_plan(report, target)
        for row, checked in zip(report["results"], plan["results"], strict=True):
            if (
                not _slug(row.get("slug"))
                or row["slug"] in excluded
                or (candidate and row.get("slug") != candidate)
            ):
                raise ClientError("调研报告与指定候选不符。")
            row["follow_up"] = checked["follow_up"]
        report["warnings"] = plan["warnings"]
    if "changes" in data:
        _check_changes(data, excluded)
    return data


def _decision(value):
    return (
        isinstance(value, dict)
        and value.keys() == {"verdict", "action"}
        and value["verdict"] in ("yes", "no", "unknown")
        and value["action"] in ("stop", "search", "review", "unknown")
    )


def _check_changes(data, excluded):
    """Compare against the sanitized plan. Summary hints never authorize an action."""
    summary = data["changes"]
    lists = ("evidence", "decisions", "reconsider")
    if (
        not isinstance(summary, dict)
        or summary.keys() != {"version", "comparable", "incomplete", "missing", *lists}
        or not positive(summary["version"])
        or type(summary["missing"]) is not int
        or summary["missing"] < 0
        or type(summary["comparable"]) is not bool
        or type(summary["incomplete"]) is not bool
        or not all(isinstance(summary[k], list) for k in lists)
        or (not summary["comparable"] and (summary["missing"] or any(summary[k] for k in lists)))
    ):
        raise ClientError("任务变化摘要格式无效。")
    report = data["report"] or {}
    evidence = {
        ref["entry_id"]: ref["number"]
        for ref in report.get("evidence", [])
        if isinstance(ref, dict) and valid_uuid(ref.get("entry_id")) and positive(ref.get("number"))
    }
    for row in report.get("results", []):
        for step in row["follow_up"]:
            for ref in step.get("review_sources", []):
                evidence.setdefault(ref["entry_id"], ref["number"])
    for ref in summary["evidence"]:
        if (
            not isinstance(ref, dict)
            or ref.keys() != {"entry_id", "number", "previous"}
            or not valid_uuid(ref["entry_id"])
            or not positive(ref["number"])
            or evidence.get(ref["entry_id"]) != ref["number"]
            or type(ref["previous"]) is not int
            or ref["previous"] < 0
            or ref["previous"] == ref["number"]
        ):
            raise ClientError("变化证据与当前报告不符。")
    directions = {
        (row["slug"], row["path"], step["key"]): step
        for row in report.get("results", [])
        if valid_text(row.get("path"))
        for step in row["follow_up"]
    }
    for change in summary["decisions"]:
        if (
            not isinstance(change, dict)
            or change.keys() != {"slug", "path", "key", "before", "after"}
            or not _decision(change["before"])
            or not _decision(change["after"])
            or not all(valid_text(change[k]) for k in ("slug", "path", "key"))
            or not (step := directions.get((change["slug"], change["path"], change["key"])))
            or change["after"]["verdict"] != step.get("verdict")
            or change["after"]["action"] not in ("unknown", step["action"])
        ):
            raise ClientError("变化结论与当前调研计划不符。")
    keys = {item["key"] for item in data["analysis"]["items"]}
    for hint in summary["reconsider"]:
        if (
            not isinstance(hint, dict)
            or hint.keys() != {"slug", "key", "reason", "entry_id", "number"}
            or not _slug(hint["slug"])
            or hint["slug"] not in excluded
            or not valid_text(hint["key"])
            or hint["key"] not in keys
            or hint["reason"] not in ("support", "changed", "feedback")
            or not valid_uuid(hint["entry_id"])
            or not positive(hint["number"])
        ):
            raise ClientError("候选复核提示与排除列表或需求不符。")


def _fields(row, names):
    return {key: row[key] for key in names.split() if key in row}


def _direction(check, step, refs, target):
    """Incomplete advice never grants permission to skip or expand a search."""
    keys = step.get("evidence")
    action = step.get("action")
    need = step.get("need")
    ids = check.get("evidence", [])
    linked = (
        isinstance(keys, list)
        and isinstance(ids, list)
        and all(isinstance(k, str) for k in ids)
        and all(isinstance(k, str) and k in refs and k in ids for k in keys)
    )
    valid = (
        linked
        and valid_text(step.get("reason"))
        and (
            (action == "review" and need == "review")
            or (
                action == "search"
                and valid_text(target)
                and need in ("missing", "continued", "failure", "version")
            )
            or (
                action == "stop"
                and need == "covered"
                and check.get("verdict") in ("yes", "no")
                and valid_text(target)
                and keys
                and sorted(keys) == sorted(ids)
                and all(refs[k].get("version") == target for k in keys)
            )
        )
    )
    item = _fields(check, "key label required verdict")
    if valid:
        item.update(_fields(step, "action need reason evidence"))
        if action == "search":
            item.update(_fields(step, "source project query"))
        if action == "review" and isinstance(step.get("review_sources"), list):
            item["review_sources"] = [
                _fields(ref, "entry_id number title url version checked_at")
                for ref in step["review_sources"][:5]
                if isinstance(ref, dict)
                and valid_uuid(ref.get("entry_id"))
                and positive(ref.get("number"))
            ]
    else:
        item.update(
            action="review",
            need="review",
            reason="计划缺失或依据不完整，请核对原文。",
            evidence=[k for k in ids if isinstance(k, str) and k in refs]
            if isinstance(ids, list)
            else [],
        )
    return item


def _plan_reference(ref):
    """Keep optional classification hints separate from the direction decision."""
    result = _fields(ref, "entry_id number title url version checked_at state")
    hint = ref.get("analysis")
    if not isinstance(hint, dict) or hint.keys() != {"state", "ids", "labels"}:
        return result
    state, ids, labels = hint["state"], hint["ids"], hint["labels"]
    if (
        isinstance(ids, list)
        and len(ids) <= 8
        and all(valid_uuid(key) and str(UUID(key)) == key for key in ids)
        and len(set(ids)) == len(ids)
        and isinstance(labels, list)
        and len(labels) <= 4
        and all(label in ("实际使用", "持续使用", "放弃使用", "遇到问题") for label in labels)
        and len(set(labels)) == len(labels)
        and (
            (state == "shared" and ids)
            or (state == "offline" and not ids)
            or (state == "conflict" and len(ids) >= 2 and not labels)
            or (state == "unresolved" and not ids and not labels)
        )
    ):
        result["analysis"] = hint
    return result


def research_plan(data, requested_version):
    """Local projection only. Do not fetch suggested links, run commands or forward prose."""
    plan = _fields(
        data,
        "mode site checkpoint page pages target_version unapplied_target_version unapplied unrecognized",
    )
    messages = data.get("warnings") or []
    if not isinstance(messages, list):
        raise ClientError("调研警告格式无效。")
    warnings = list(messages)
    plan.update(results=[], evidence=[], warnings=warnings)
    if data.get("mode") != "research" or not data["results"]:
        warnings.append("没有可用的调研计划，请人工核对候选和条件。")
        return plan
    target = plan.get("target_version", "")
    if target != requested_version:
        raise ClientError("调研计划与请求版本不一致，请人工核对。")
    refs = {
        ref["entry_id"]: ref
        for ref in data["evidence"]
        if isinstance(ref, dict) and valid_uuid(ref.get("entry_id")) and positive(ref.get("number"))
    }
    used = set()
    for row in data["results"]:
        if not isinstance(row, dict):
            raise ClientError("调研候选格式无效。")
        advice = row.get("follow_up") or []
        checks = row.get("checks") or []
        if not isinstance(advice, list) or not isinstance(checks, list):
            raise ClientError("调研计划格式无效，请人工核对。")
        steps = {s["key"]: s for s in advice if isinstance(s, dict) and valid_text(s.get("key"))}
        if len(steps) != len(advice):
            steps = {}
        tasks = [
            _direction(c, steps.get(c["key"], {}), refs, target)
            for c in checks
            if isinstance(c, dict) and valid_text(c.get("key"))
        ]
        if not tasks:
            warnings.append("候选缺少明确条件，请人工核对。")
        for task in tasks:
            used.update(task["evidence"])
        plan["results"].append({**_fields(row, "slug path path_label"), "follow_up": tasks})
    plan["evidence"] = [_plan_reference(ref) for k, ref in refs.items() if k in used]
    return plan


def valid_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def valid_text(value, limit=None):
    return (
        isinstance(value, str)
        and bool(value.strip())
        and (limit is None or len(value) <= limit)
        and not re.search(r"[\x00\ud800-\udfff]", value)
    )


def public_url(value):
    if not valid_text(value, 1000) or re.search(r"[\s\\\x00-\x1f\x7f-\x9f]", value):
        return False
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").rstrip(".")
        if (
            not host
            or parts.scheme not in ("https", "http")
            or parts.username is not None
            or parts.port == 0
        ):
            return False
    except ValueError:
        return False
    for params in (parts.query, parts.fragment.replace("?", "&")):
        for key, _ in parse_qsl(params.replace(";", "&")):
            if key.strip().lower().replace("-", "_") in SENSITIVE_KEYS:
                return False
    try:
        return ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".local", ".localhost", ".internal"))


def validate_source(item, prefix, *, core):
    if core:
        version = item.get("type_version")
        if item.get("type_key") != "core.source" or type(version) is not int or version != 1:
            raise ClientError(f"{prefix}请使用 core.source 与整数类型版本 1。")
        if "entity" in item and not (
            isinstance(item["entity"], str)
            and re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", item["entity"])
        ):
            raise ClientError(f"{prefix}的 entity 应填写站内对象标识，无关联时省略。")
    elif item.get("source_type") not in SOURCE_TYPES:
        raise ClientError(f"{prefix}的 source_type 无效。")
    url = item.get("url", "")
    if item.get("source_type") == "experience":
        if url != "":
            raise ClientError(f"{prefix}为站内原创，请去掉链接或改为外部反馈。")
    elif not public_url(url):
        raise ClientError(f"{prefix}需要无凭据的公开 HTTP(S) 出处。")
    if item.get("published_at") is not None:
        try:
            if date.fromisoformat(item["published_at"]).isoformat() != item["published_at"]:
                raise ValueError
        except (TypeError, ValueError) as exc:
            raise ClientError(f"{prefix}的 published_at 请用 YYYY-MM-DD。") from exc
    tags = item.get("tags", [])
    if not isinstance(tags, list) or len(tags) > 20 or not all(valid_text(tag, 40) for tag in tags):
        raise ClientError(f"{prefix}的 tags 需为至多 20 个短标签。")


def validate_claim(item, prefix):
    if not valid_text(item.get("condition"), 80) or not valid_text(item.get("path", "default"), 80):
        raise ClientError(f"{prefix}需给出条件和有效用法，condition 和 path 各限 80 字。")
    if item.get("verdict") not in ("yes", "no", "unknown"):
        raise ClientError(f"{prefix}的 verdict 应为 yes、no 或 unknown。")
    ids = item.get("evidence")
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 20
        or not all(map(positive, ids))
        or len(set(ids)) != len(ids)
    ):
        raise ClientError(f"{prefix}需要有效依据。先核验原文，再列出互不重复的正式 revision_id。")


def public_item(item, number):
    """Rebuild typed fields locally. Extra fields are never silently submitted."""
    prefix = f"第 {number} 项"
    if not isinstance(item, dict) or item.get("kind") not in ("source", "claim"):
        raise ClientError(f"{prefix}需指定 kind 为 source 或 claim。")
    core = item["kind"] == "source" and "type_key" in item
    fields = COMMON + (CORE_SOURCE if core else EXTRA[item["kind"]])
    if item.keys() - set(fields):
        raise ClientError(f"{prefix}含非公开或不支持的字段，请分离私人资料。")
    if not core and not valid_text(item.get("software"), 100):
        raise ClientError(f"{prefix}的 software 缺失或格式不符。")
    for key, limit in (("title", 180), ("text", 10000), ("version", 80)):
        if key == "version" and item.get(key, "") == "":
            continue
        if not valid_text(item.get(key), limit):
            raise ClientError(f"{prefix}的 {key} 缺失或格式不符。")
    if re.search(r"[\x00-\x1f\x7f-\x9f]", item.get("version", "")):
        raise ClientError(f"{prefix}的 version 含控制字符。")
    if ("object_id" in item or "base" in item) and not (
        valid_uuid(item.get("object_id")) and positive(item.get("base"))
    ):
        raise ClientError(f"{prefix}修改需同时给出对象 UUID 和正式修订号 base。")
    if item["kind"] == "source":
        validate_source(item, prefix, core=core)
    else:
        validate_claim(item, prefix)
    return {key: item[key] for key in fields if key in item}


def read_draft(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        raise ClientError("无法读取本地草稿，请检查路径与 UTF-8 JSON 格式。") from exc
    if not isinstance(data, dict) or data.keys() != {"items"}:
        raise ClientError("草稿顶层只允许 items。")
    if not isinstance(data["items"], list) or not 1 <= len(data["items"]) <= MAX_ITEMS:
        raise ClientError(f"items 需为 1 至 {MAX_ITEMS} 项的数组。")
    return [public_item(item, i) for i, item in enumerate(data["items"], 1)]


def read_token(site):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            token = getpass.getpass(f"{site} 贡献账号令牌（隐藏输入）：")
        except (getpass.GetPassWarning, OSError) as exc:
            raise ClientError("无法保证隐藏输入，已停止。请使用网站。") from exc
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", token):
        raise ClientError("令牌为空或格式无效。")
    return token


def _valid_task(row):
    if (
        not isinstance(row, dict)
        or row.keys() != {"id", "title", "version", "updated_at"}
        or not valid_uuid(row["id"])
        or str(UUID(row["id"])) != row["id"]
        or not valid_text(row["title"], 120)
        or not positive(row["version"])
        or not valid_text(row["updated_at"], 64)
        or "T" not in row["updated_at"]
    ):
        return False
    try:
        datetime.fromisoformat(row["updated_at"])
    except ValueError:
        return False
    return True


def _task_round(data, site):
    state = _round(data, site)
    _auto_response(
        data,
        site,
        None,
        state["candidate"],
        state["target_version"],
        excluded=state.get("excluded", []),
    )
    if not state["token"]:
        raise ClientError("此轮没有有效的续查标记。")
    return state["token"]


def task_request(args):
    endpoint = "research-tasks"
    body = None
    if args.action == "save-task":
        title = args.title.strip()
        if not valid_text(title, 120):
            raise ClientError("请提供 1 至 120 字的任务标题。")
        if (args.task is None) != (args.version is None) or (
            args.version is not None and not positive(args.version)
        ):
            raise ClientError("更新任务需同时提供 --task 和正整数 --version。")
        payload = {"previous": _task_round(_read_record(args.file), args.site), "title": title}
        if args.task is not None:
            payload.update(id=str(args.task), version=args.version)
        body = serialize(payload).encode("utf-8")
    elif args.action == "resume-task":
        endpoint += f"/{args.task}/resume"
        body = b"{}"
    print(f"任务操作 {args.action} · 目标站点 {args.site}", file=sys.stderr)
    data = request(args.site, endpoint, body=body, token=read_token(args.site))
    if args.action == "tasks":
        if (
            data.keys() != {"tasks"}
            or not isinstance(data["tasks"], list)
            or not all(map(_valid_task, data["tasks"]))
        ):
            raise ClientError("任务列表格式无效。")
    elif args.action == "save-task":
        row = data.get("task")
        if (
            data.keys() != {"task"}
            or not _valid_task(row)
            or row["title"] != title
            or row["version"] != (args.version or 0) + 1
            or (args.task is not None and row["id"] != str(args.task))
        ):
            raise ClientError("保存结果与请求不符，请先核对任务列表。")
    else:
        _task_round(data, args.site)
    print(serialize(data))


def valid_receipt_item(row):
    return (
        isinstance(row, dict)
        and valid_uuid(row.get("object_id"))
        and positive(row.get("revision_id"))
        and positive(row.get("number"))
        and isinstance(row.get("reused"), bool)
        and row.get("status") in RECEIPT_STATUSES
        and (row["status"] != "reused" or row["reused"])
    )


def check_receipt(data, request_id, count=None):
    items = data.get("items") if isinstance(data, dict) else None
    if (
        not isinstance(items, list)
        or not 1 <= len(items) <= MAX_ITEMS
        or not valid_uuid(request_id)
        or data.get("request_id") != request_id
        or (count is not None and len(items) != count)
        or not all(map(valid_receipt_item, items))
    ):
        raise ClientError("回执与请求不符或不完整。")
    print(serialize(data))


def request_receipt(site, request_id, *, body=None, count=None):
    token = read_token(site)
    endpoint = "contributions" if body is not None else "contributions/" + request_id
    try:
        data = request(site, endpoint, body=body, token=token)
        check_receipt(data, request_id, count)
    except (ClientError, KeyboardInterrupt) as exc:
        print(f"未取得有效回执。请先用 receipt {request_id} 查询，不会自动重传。", file=sys.stderr)
        if isinstance(exc, KeyboardInterrupt):
            raise ClientError("请求中断，状态未知。") from exc
        raise


def contribute(args):
    items = read_draft(args.file)
    if args.site:
        print(f"目标站点 {args.site}。账号由该站贡献令牌决定。请仅选择可公开发布的内容。")
    else:
        print("离线预览，未指定站点。")
    print("原始资料需审核，分析可署名发布。新增项可能已有记录，最终以回执为准。")
    selected = []
    for i, item in enumerate(items, 1):
        action = f"修改第 {item['base']} 版" if "base" in item else "新增"
        print(f"\n第 {i} 项 · {action}\n{serialize(item)}")
        if item["kind"] == "claim":
            print("请核对上述依据均为同一软件已核验的现行原文。未发布或本批新增原文不能充当依据。")
        if args.action == "submit":
            choice = input("公开这一项？[y 选择 / 回车跳过 / q 取消全部] ").strip().lower()
            if choice == "q":
                print("已取消，没有提交。")
                return
            if choice == "y":
                selected.append(item)
    if args.action == "preview" or not selected:
        print("仅在本地查看，没有提交。")
        return
    request_id = str(args.request_id or uuid4())
    body = serialize({"request_id": request_id, "items": selected}).encode("utf-8")
    print(f"\n将向 {args.site}/api/v1/contributions 公开以下 {len(selected)} 项")
    print(body.decode("utf-8"))
    print(f"请保留请求编号 {request_id}。如需修改，请取消后重新预览。")
    if input("确认用该站贡献账号分享以上内容，请输入 SEND，其他输入取消：") != "SEND":
        print("已取消，没有提交。")
        return
    request_receipt(args.site, request_id, body=body, count=len(selected))


def parse_args(argv):
    parser = argparse.ArgumentParser(description="ProjectWiki 公开查询、本地预览与交互贡献")
    parser.add_argument(
        "--site", type=site_origin, help="站点根地址，远端仅限 HTTPS。离线 preview 可省略"
    )
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("tasks", help="列出本人已保存的调研任务")
    save = commands.add_parser("save-task", help="保存同站 auto 记录，更新时须指定任务编号和版本")
    save.add_argument("file", type=Path)
    save.add_argument("--title", required=True)
    save.add_argument("--task", type=UUID)
    save.add_argument("--version", type=int)
    resume = commands.add_parser("resume-task", help="读取本人任务并输出可续查的 auto JSON")
    resume.add_argument("task", type=UUID)
    auto = commands.add_parser("auto", help="一次请求查看需求拆解、历史线索和可用的调研报告")
    auto.add_argument("text", nargs="?", default="", help="公开需求，续轮仅调整条件或候选时可省略")
    for key, desc in (
        ("remove", "移除条件标识"),
        ("exclude", "排除软件标识"),
        ("restore", "恢复软件标识"),
    ):
        auto.add_argument("--" + key, action="append", default=[], help=desc + "，仅续轮，可重复")
    auto.add_argument("--candidate", default="", help="限定一个软件标识")
    auto.add_argument("--target-version", default="", help="指定候选的版本")
    auto.add_argument(
        "--previous", type=Path, help="同站上轮完整 auto JSON 文件，本次仅输入新增需求"
    )
    lookup = commands.add_parser("history", help="匿名检索站内公开记录，仅显示线索")
    lookup.add_argument("q", help="1 至 240 字的公开检索词")
    lookup.add_argument("--kind", choices=("all", *HISTORY_KINDS), default="all")
    analysis = commands.add_parser("analyze", help="向指定站点请求拆分公开需求，仅返回条件建议")
    analysis.add_argument("text", help="1 至 600 字的公开需求")
    analysis.add_argument("--similar", action="store_true", help="列出相似的公开需求和复用说明")
    search = commands.add_parser("search", help="匿名查询，只输入公开条件")
    report = commands.add_parser("research", help="匿名查找候选、使用反馈和待补证据")
    for reader in (search, report):
        reader.add_argument("q", nargs="?", default="")
        for key in ("must", "prefer", "candidate"):
            reader.add_argument("--" + key, action="append", default=[])
        reader.add_argument("--preset", choices=("user", "developer"), default="user")
        reader.add_argument("--page", type=int, default=1)
    report.add_argument("--since", type=Path, help="上次同站调研的 JSON 文件，仅发送 checkpoint")
    report.add_argument("--target-version", help="核对具体版本，须用 --candidate 限定一个软件")
    report.add_argument(
        "--plan-only", action="store_true", help="仅输出分方向调研计划与引用，不访问站外来源"
    )
    results = commands.add_parser("results", help="查看软件的共享分组、统计与修订来源")
    results.add_argument("slug", help="软件标识")
    relation = commands.add_parser("relation", help="按 UUID 查阅关系历史")
    relation.add_argument("id", type=UUID)
    obj = commands.add_parser("object", help="匿名取回对象或指定修订")
    obj.add_argument("id", type=UUID)
    obj.add_argument("--revision", type=int)
    for reader in (search, obj):
        reader.add_argument("--basic", action="store_true", help="只取基础词条，不使用增强检索")
    for command, help_text in (("preview", "只做本地预览"), ("submit", "本地逐项选择，确认后提交")):
        draft = commands.add_parser(command, help=help_text)
        draft.add_argument("file", type=Path)
        if command == "submit":
            draft.add_argument("--request-id", type=UUID, help="查回执后手动重发相同请求时指定")
    receipt = commands.add_parser("receipt", help="用本人令牌查回执")
    receipt.add_argument("request_id", type=UUID)
    args = parser.parse_args(argv)
    if args.action != "preview" and not args.site:
        parser.error("联网操作须用 --site 明确指定目标站点。")
    if args.action in ("research", "search") and not 1 <= args.page <= 100000:
        parser.error("页码须在 1 至 100000 之间。")
    if args.action == "results" and not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", args.slug):
        parser.error("仅接受软件标识。")
    if args.action == "object" and args.revision is not None and not positive(args.revision):
        parser.error("修订号必须为正整数。")
    return args


def main(argv=None):
    args = parse_args(argv)
    try:
        if args.action in ("submit", "receipt") and not all(
            stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)
        ):
            raise ClientError(
                "需要用户直接操作交互终端。可用 preview 离线核对，或前往网站手动操作。"
            )
        if args.action in ("tasks", "save-task", "resume-task"):
            if (
                not sys.stdin.isatty()
                or not sys.stderr.isatty()
                or (args.action != "resume-task" and not sys.stdout.isatty())
            ):
                raise ClientError("任务操作需要用户本人在交互终端输入令牌。")
            task_request(args)
        elif args.action == "auto":
            print(
                serialize(
                    auto_research(
                        args.site,
                        args.text,
                        args.candidate,
                        args.target_version,
                        args.previous,
                        remove=args.remove,
                        exclude=args.exclude,
                        restore=args.restore,
                    )
                )
            )
        elif args.action == "history":
            print(serialize(history(args.site, args.q, args.kind)))
        elif args.action == "analyze":
            print(serialize(analyze(args.site, args.text, similar=args.similar)))
        elif args.action in ("research", "search"):
            query = {
                "q": args.q,
                "must": args.must,
                "prefer": args.prefer,
                "preset": args.preset,
                "candidates": args.candidate,
                "page": args.page,
            }
            if args.action == "research":
                if args.target_version:
                    if (
                        len(args.candidate) != 1
                        or not args.target_version.strip()
                        or len(args.target_version) > 100
                    ):
                        raise ClientError("核对版本时请限定一个候选，并填写有效版本。")
                    query["target_version"] = args.target_version.strip()
                data = research(args.site, query, args.since)
                if args.plan_only:
                    data = research_plan(data, query.get("target_version", ""))
            else:
                if args.basic:
                    query["mode"] = "basic"
                data = request(args.site, "search", body=serialize(query).encode("utf-8"))
            print(serialize(data))
        elif args.action == "results":
            print(serialize(request(args.site, f"software/{args.slug}/results")))
        elif args.action == "relation":
            print(serialize(request(args.site, f"relations/{args.id}")))
        elif args.action == "object":
            endpoint = f"objects/{args.id}"
            if args.revision:
                endpoint += f"?revision={args.revision}"
            if args.basic:
                endpoint += ("&" if args.revision else "?") + "mode=basic"
            print(serialize(request(args.site, endpoint)))
        elif args.action == "receipt":
            request_receipt(args.site, str(args.request_id))
        else:
            contribute(args)
        return 0
    except ClientError as exc:
        print(str(exc), file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        print("操作已中止。", file=sys.stderr)
    except (ValueError, RecursionError):
        print("输入或响应无法安全显示。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
