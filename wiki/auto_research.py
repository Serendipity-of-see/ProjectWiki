"""Local evidence first. Only a verified condition may enter the existing coverage policy."""

import re

from django.http import Http404
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from . import (
    candidate_selection,
    children,
    history_lookup,
    research,
    research_rounds,
    runtime,
    semantic_reuse,
    task_changes,
)
from .agent_analysis import AgentSession
from .analysis import terms_snapshot
from .inputs import StrictSerializer, Text


class Question(StrictSerializer):
    text = Text(max_length=600, allow_blank=True, default="")
    remove = serializers.ListField(child=Text(max_length=80), max_length=8, default=list)
    exclude = serializers.ListField(child=Text(max_length=100), max_length=256, default=list)
    restore = serializers.ListField(child=Text(max_length=100), max_length=256, default=list)
    previous = Text(max_length=43, allow_blank=True, default="")
    candidate = Text(max_length=100, allow_blank=True, default="")
    target_version = Text(max_length=100, allow_blank=True, default="")

    def validate(self, attrs):
        edits = [attrs[k] for k in ("remove", "exclude", "restore")]
        if any(edits):
            if not attrs["previous"] or any(len(v) != len(set(v)) for v in edits):
                raise ValidationError("编辑需要有效的上一轮，且不能重复指定同一项。")
        elif not attrs["text"] and not (
            attrs["previous"] and (attrs["candidate"] or attrs["target_version"])
        ):
            raise ValidationError("请填写需求或选择要修改的项目。")
        slug = attrs["candidate"]
        if (slug and not re.fullmatch("[A-Za-z0-9_-]+", slug)) or (
            attrs["target_version"] and not slug and not attrs["previous"]
        ):
            raise ValidationError("核对版本时需要指定一个准确的软件标识。")
        return attrs


def require_plugins(request):
    active = runtime.active(request)
    if (
        not {"research", "analysis", "discovery"} <= active.keys()
        or getattr(active["discovery"], "METHOD_API", None) != 1
    ):
        raise Http404
    return active["analysis"]


def _scope(state, candidate, target_version):
    for key, value in (("candidate", candidate), ("target_version", target_version)):
        if state.get(key) and value and state[key] != value:
            raise ValidationError("已限定的软件或版本不能跨轮替换，请开始新调研。")
    candidate = candidate or state.get("candidate", "")
    if target_version and not candidate:
        raise ValidationError("指定版本需要限定软件。")
    return candidate, target_version or state.get("target_version", "")


def _edit(state, remove, exclude, restore, candidate, target_version):
    old = state.get("items", [])
    blocked = set(state.get("excluded", []))
    if not set(remove) <= {i["key"] for i in old}:
        raise ValidationError("只能撤销上轮已有条件。")
    if (
        not set(exclude) <= set(state.get("candidates", []))
        or not set(restore) <= blocked
        or set(exclude) & (blocked | set(restore))
    ):
        raise ValidationError("只能淘汰上轮候选，或恢复之前淘汰的软件。")
    blocked = (blocked - set(restore)) | set(exclude)
    if len(blocked) > 256:
        raise ValidationError("最多保留 256 个淘汰标识。")
    if candidate in blocked:
        if candidate != state.get("candidate") or candidate not in exclude:
            raise ValidationError("请先恢复该候选再单独核对。")
        candidate = target_version = ""
    return [i for i in old if i["key"] not in remove], sorted(blocked), candidate, target_version


def _history(request, text, added, prior, state, candidate, excluded):
    saved = {}
    ids = {}
    active = {i["phrase"][:240] for i in prior}
    for kind, groups in state.get("matches", {}).items():
        saved[kind] = {q: group for q, group in groups.items() if q in active}
        ids[kind] = list(dict.fromkeys(pk for group in saved[kind].values() for pk in group))
    parts = [i["phrase"][:240] for i in added]
    history = history_lookup.lookup(
        request,
        text[:240],
        "all",
        parts=parts,
        candidate=candidate,
        prior=ids,
        excluded=excluded,
        saved=saved,
    )
    return history, saved


def run(
    request,
    *,
    text="",
    candidate="",
    target_version="",
    previous="",
    continuable=True,
    remove=(),
    exclude=(),
    restore=(),
    saved_state=None,
):
    rules = require_plugins(request)
    state = saved_state if saved_state is not None else research_rounds.resume(request, previous)
    candidate, target_version = _scope(state, candidate, target_version)
    excluded_versions = dict(state.get("excluded_versions", {}))
    if candidate in exclude and target_version:
        excluded_versions[candidate] = target_version
    for slug in restore:
        excluded_versions.pop(slug, None)
    prior, excluded, candidate, target_version = _edit(
        state, remove, exclude, restore, candidate, target_version
    )
    if not prior and not text:
        raise ValidationError("请保留至少一项需求，或同时输入替换条件。")
    analysis = dict(mode="analysis", items=[], warnings=[], producers=[])
    if text:
        session = AgentSession(rules, rankers=children.active("analysis", request), request=request)
        try:
            analysis = session.requirements(text)
        except ValueError as exc:
            raise ValidationError("需求无法拆解，请核对原文。") from exc
    added = analysis["items"]
    items = prior + [item for item in added if item not in prior]
    if len(items) > 8 or sum(len(i["phrase"]) for i in items) > 600:
        raise ValidationError("累计需求不能超过 8 项或 600 字。")
    analysis["items"] = items
    terms = terms_snapshot()
    conditions = semantic_reuse.verified_conditions(text, added, terms)
    if prior and (not text or conditions):
        if any(
            not any(t["key"] == i["key"] and t["label"] == i["label"] for t in terms) for i in prior
        ):
            raise ValidationError("上轮功能定义已变化，请重新调研。")
        conditions = semantic_reuse.verified_conditions(
            "，".join(i["phrase"] for i in items), items, terms
        )
    # Long-lived tasks may outlast an index rebuild. Refresh local recall only,
    # keeping the evidence baseline and dependency-checked cells below.
    if saved_state is not None:
        history, matches = _history(request, "", items, [], {}, candidate, excluded)
    else:
        history, matches = _history(request, text, added, prior, state, candidate, excluded)
    warnings = []
    result = dict(mode="auto", analysis=analysis, history=history, report=None, warnings=warnings)
    progress = dict(
        token="",
        candidate=candidate,
        target_version=target_version,
        reused=0,
        evaluated=0,
        excluded=excluded,
        site=request.build_absolute_uri("/").rstrip("/"),
    )
    if continuable:
        result["round"] = progress
    pipeline = research.pipeline_for(request)
    # report() narrows claims on the request pipeline to the active candidate's version.
    unfiltered = pipeline.data
    if candidate and not any(p.slug == candidate for p in pipeline.data.products):
        raise ValidationError("未找到准确的软件标识。")
    if not conditions:
        warnings.append("原文有未确认的条件、偏好或范围。仅保留检索线索，请核对后再判断证据。")
        return result
    if candidate:
        candidates = [candidate]
    else:
        selected = candidate_selection.select(
            pipeline, "，".join(i["phrase"] for i in items), history, conditions
        )
        current = {p.slug for p in pipeline.data.products}
        retained = (
            [] if remove else [slug for slug in state.get("candidates", []) if slug in current]
        )
        candidates = [
            slug for slug in dict.fromkeys([*selected, *retained]) if slug not in excluded
        ]
    memo = research_rounds.Memo(state, target_version, pipeline.data.conditions)
    known = state.get("known", {})

    def persist():
        baseline = task_changes.capture(
            result["report"], unfiltered, excluded, items, excluded_versions
        )
        if saved_state is not None:
            result["changes"] = task_changes.compare(
                state.get("baseline"), baseline, state["saved_version"]
            )
        snapshot = dict(
            baseline=baseline,
            excluded_versions=excluded_versions,
            items=items,
            candidates=list(
                dict.fromkeys(
                    [
                        *(row["slug"] for row in (result["report"] or {}).get("results", [])),
                        *candidates,
                    ]
                )
            )[:256],
            candidate=candidate,
            target_version=target_version,
            known=known,
            matches=matches,
            cells=memo.snapshot(),
            excluded=excluded,
        )
        progress["token"] = research_rounds.save(request, snapshot)
        if not progress["token"]:
            warnings.append("本轮未能保存，无法续查。")
        if len(candidates) > 256:
            warnings.append("仅保留前 256 个候选，续轮仍会重新查找相关项目。")

    if not candidates:
        warnings.append("尚未找到相关候选，请补充软件标识或继续发现项目。")
        if state and continuable:
            persist()
        return result
    query = dict(
        q="",
        candidates=candidates,
        page=1,
        preset="user",
        target_version=target_version,
        **conditions,
    )
    hits = {revision for row in history["results"] for revision in row["revision_ids"]}
    pipeline.round_memo = memo
    pipeline.candidate_order = candidates
    page = research.report(request, query, state.get("known", {}), compact=False, review_hits=hits)
    if not page or not page["results"] or page["unrecognized"]:
        warnings.append("未能核对候选或条件，请先检查站内资料。")
        return result
    if candidate and [r["slug"] for r in page["results"]] != [candidate]:
        raise ValidationError("候选与请求不一致。")
    expected = {k: k in conditions["must"] for k in conditions["must"] + conditions["prefer"]}
    for row in page["results"]:
        checks = {check["key"]: check["required"] for check in row["checks"]}
        if (
            checks != expected
            or len(row["checks"]) != len(expected)
            or row["slug"] not in candidates
        ):
            warnings.append("候选或条件与已确认需求不符，未生成补查计划。")
            return result
    if page["pages"] > 1:
        warnings.append("只列出首批候选，可用软件标识单独核对。")
    if not target_version:
        warnings.append("指定单个候选和目标版本后，才能判断哪些方向可停止或补查。")
    if not all(r["follow_up"] for r in page["results"]):
        warnings.append("部分候选缺少证据评估，请人工核对。")
    result["report"] = page
    if continuable:
        progress["reused"], progress["evaluated"] = memo.counts(page["results"])
        latest = {ref["entry_id"]: ref["number"] for ref in page["evidence"]}
        for key, number in known.items():
            if len(latest) >= 512:
                break
            latest.setdefault(key, number)
        known = latest
        persist()
    return result
