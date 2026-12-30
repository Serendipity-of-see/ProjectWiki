"""Local evidence first. Only a verified condition may enter the existing coverage policy."""

import re

from django.http import Http404
from rest_framework.exceptions import ValidationError

from . import children, history_lookup, research, runtime, semantic_reuse
from .agent_analysis import AgentSession
from .analysis import terms_snapshot
from .inputs import StrictSerializer, Text


class Question(StrictSerializer):
    text = Text(max_length=600)
    candidate = Text(max_length=100, allow_blank=True, default="")
    target_version = Text(max_length=100, allow_blank=True, default="")

    def validate(self, attrs):
        slug = attrs["candidate"]
        if (slug and not re.fullmatch("[A-Za-z0-9_-]+", slug)) or (
            attrs["target_version"] and not slug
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


def _candidates(pipeline, text, history, conditions):
    keys = set(conditions["must"] + conditions["prefer"])
    # Exact claims survive index outages, even if the product name never matched.
    direct = [p.slug for p in pipeline.data.products if any(c.condition in keys for c in p.claims)]
    hits = [row["software"] for row in history["results"] if row["software"]]
    scores = pipeline.scores(text)
    return list(dict.fromkeys([*hits, *direct, *sorted(scores, key=scores.get, reverse=True)]))


def run(request, *, text, candidate="", target_version=""):
    rules = require_plugins(request)
    session = AgentSession(rules, rankers=children.active("analysis", request), request=request)
    try:
        analysis = session.requirements(text)
    except ValueError as exc:
        raise ValidationError("需求无法拆解，请核对原文。") from exc
    items = analysis["items"]
    parts = [i["phrase"][:240] for i in items]
    history = history_lookup.lookup(request, text[:240], "all", parts=parts, candidate=candidate)
    warnings = []
    result = dict(mode="auto", analysis=analysis, history=history, report=None, warnings=warnings)
    conditions = semantic_reuse.verified_conditions(text, items, terms_snapshot())
    pipeline = research.pipeline_for(request)
    if candidate and not any(p.slug == candidate for p in pipeline.data.products):
        raise ValidationError("未找到准确的软件标识。")
    if not conditions:
        warnings.append("原文有未确认的条件、偏好或范围。仅保留检索线索，请核对后再判断证据。")
        return result
    candidates = [candidate] if candidate else _candidates(pipeline, text, history, conditions)
    if not candidates:
        warnings.append("尚未找到相关候选，请补充软件标识或继续发现项目。")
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
    page = research.report(request, query, {}, compact=True, review_hits=hits)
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
    return result
