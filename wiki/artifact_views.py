"""Read published versions and accept explicit editor actions, never computed payloads."""

from collections import defaultdict
from datetime import datetime
from uuid import UUID

from django.contrib import messages
from django.core.exceptions import BadRequest, PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import APIException

from . import artifacts, runtime
from .core_views import error_text
from .models import Artifact, Software
from .preferences import GROUPERS

LABELS = {
    "wiki.by_feature": "按功能分组",
    "wiki.by_source": "按来源分组",
    "manual": "人工分组",
}
STATES = {"active": "可复用", "stale": "待复查", "withdrawn": "已撤销", "superseded": "历史版本"}
TASKS = {"classify": "反馈归类", "decompose": "需求拆解", "align": "功能对齐"}
FIELDS = {
    "classify": {"revision"},
    "withdraw_analysis": {"artifact"},
    "publish": {"choice", "base"},
    "manual": {"artifact", "base", "names"},
    "withdraw": {"artifact"},
}


def _uuid(value):
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise BadRequest from exc


def _apply_analysis(request, software, rows):
    rules = runtime.active(request).get("analysis")
    if not rules:
        raise Http404
    from . import analysis_artifacts, feedback_artifacts

    if request.POST["action"] == "classify":
        value = request.POST["revision"]
        if not (
            value.isascii() and value.isdigit() and len(value) <= 19 and 0 < int(value) < 2**63
        ):
            raise BadRequest
        revision = get_object_or_404(feedback_artifacts.current_feedback(software), pk=int(value))
        analysis_artifacts.share(request.user, revision, task="classify", rules=rules)
        return "已共享反馈归类。相同输入和算法可直接复用。"
    target = _uuid(request.POST["artifact"])
    comparisons = analysis_artifacts.compare(software, rows=rows)
    if not any(row["id"] == target for group in comparisons for row in group["rows"]):
        raise Http404
    artifacts.withdraw(request.user, target)
    return "已撤销这项分析，停止复用。"


def _apply(request, software, adapter, rows, hidden_heads):
    data = request.POST
    action = data.get("action")
    if (
        action not in FIELDS
        or data.keys() - {"action", "csrfmiddlewaretoken"} != FIELDS[action]
        or any(len(values) != 1 for key, values in data.lists() if key != "names")
        or request.FILES
    ):
        raise BadRequest
    if action in ("classify", "withdraw_analysis"):
        return _apply_analysis(request, software, rows)
    if action != "withdraw" and not adapter:
        raise Http404
    base = _uuid(data["base"]) if data.get("base") else None
    if action == "publish":
        choice = data["choice"]
        info = adapter.descriptor(choice) if choice in GROUPERS else None
        if not info:
            raise BadRequest
        base = base or hidden_heads.get((info[0], ""))
        adapter.publish_groups(request.user, software, choice, base=base)
        return "已保存分组与统计。相同结果沿用原版本。"

    target = _uuid(data["artifact"])
    if not any(row["id"] == target and row["kind"] == "feedback.groups" for row in rows):
        raise Http404
    if action == "withdraw":
        artifacts.withdraw(request.user, target)
        return "已撤销这套分组。依赖它的统计需要复查。"
    group = get_object_or_404(Artifact, entity=software, pk=target)
    base = base or hidden_heads.get(("manual", str(group.series)))
    names = data.getlist("names")
    if len(names) == 1:
        names = names[0].splitlines()
    adapter.manual_groups(request.user, group, names, base=base)
    return "已另存人工分组，保留原分组和引用。"


def _options(adapter, heads):
    seen = set()
    for choice in sorted(GROUPERS, key=lambda key: key == "default"):
        option = GROUPERS[choice]
        descriptor = adapter.descriptor(choice)
        if not descriptor or descriptor in seen:
            continue
        seen.add(descriptor)
        producer, _ = descriptor
        yield {
            "choice": choice,
            "label": LABELS.get(producer, option["label"]),
            "base": heads.get((producer, ""), ""),
        }


def _groups(item, totals):
    """Unknown or malformed plugin output still has browsable provenance."""
    if item["scope"].get("schema") != 1:
        return []
    inputs = {ref["entry_id"]: ref for ref in item["inputs"]}
    try:
        return [
            {
                "name": group["name"],
                "refs": [inputs[key] for key in group["members"]],
                "size": totals[index] if index < len(totals) else None,
            }
            for index, group in enumerate(item["payload"]["groups"])
        ]
    except (KeyError, TypeError):
        return []


def _cards(rows, heads):
    # Counts from another run, even in the same series, cannot describe this version.
    statistics = defaultdict(list)
    for row in rows:
        if row["kind"] == "feedback.counts" and len(row["parents"]) == 1:
            statistics[row["parents"][0]].append(row)
    by_id = {row["id"]: row for row in rows}
    for item in rows:
        if item["kind"] != "feedback.groups":
            continue
        counts = statistics[item["id"]]
        current = next(
            (
                row
                for row in counts
                if row["state"] == "active"
                and row["producer"] == "wiki.group_counts"
                and row["scope"].get("schema") == 1
            ),
            None,
        )
        totals = current["payload"].get("counts", []) if current else []
        groups = _groups(item, totals)
        manual_base = heads.get(("manual", item["series"]), "")
        manual = by_id.get(manual_base)
        names = groups
        if manual and manual["state"] == "active" and manual["origin_id"] == item["id"]:
            names = _groups(manual, []) or groups
        yield {
            **item,
            "label": LABELS.get(item["producer"], "站点分组"),
            "status": STATES[item["state"]],
            "time": datetime.fromisoformat(item["created_at"]),
            "groups": groups,
            "current_stats": current,
            "stats": [{**row, "status": STATES[row["state"]]} for row in counts],
            "origin": by_id.get(item["origin_id"]),
            "previous": by_id.get(item["previous_id"]),
            "manual_base": manual_base,
            "editable_groups": names,
            "can_withdraw": item["state"] in {"active", "stale"},
        }


def _comparisons(software, rows):
    from . import analysis_artifacts

    for group in analysis_artifacts.compare(software, rows=rows):
        yield {
            **group,
            "label": TASKS.get(group["task"], group["task"]),
            "rows": [
                {
                    **row,
                    "status": STATES[row["state"]],
                    "can_withdraw": row["state"] in {"active", "stale"},
                    "time": datetime.fromisoformat(row["created_at"]),
                }
                for row in group["rows"]
            ],
        }


def _read_page(software, adapter):
    heads = {}
    if adapter:
        heads = {
            (item.producer, item.branch): str(item.pk)
            for item in Artifact.objects.filter(
                entity=software, kind="feedback.groups", superseded_at__isnull=True
            ).only("producer", "branch")
        }
    rows = artifacts.public_results(software)
    # Hidden history still has a concurrency token, never send it to the browser.
    visible_ids = {row["id"] for row in rows}
    hidden_heads = {key: pk for key, pk in heads.items() if pk not in visible_ids}
    return rows, {key: pk for key, pk in heads.items() if pk in visible_ids}, hidden_heads


@never_cache
@require_http_methods(["GET", "POST"])
def results(request, slug):
    providers = runtime.active(request)
    if "discovery" not in providers:
        raise Http404
    software = get_object_or_404(Software, pk=slug)
    can_edit = request.user.is_active and request.user.has_perm("wiki.edit_analysis")
    if request.method == "POST" and not can_edit:
        raise PermissionDenied
    adapter = None
    if can_edit and "grouping" in providers:
        from . import grouping

        if providers["grouping"] is grouping:
            from . import feedback_artifacts as adapter

    rows, heads, hidden_heads = _read_page(software, adapter)
    error, status = "", 200
    if request.method == "POST":
        try:
            message = _apply(request, software, adapter, rows, hidden_heads)
        except APIException as exc:
            error, status = error_text(exc.detail), exc.status_code
            # A publication can lose a race against withdrawal. Discard the initial view.
            rows, heads, _ = _read_page(software, adapter)
        else:
            messages.success(request, message)
            return redirect("artifact_results", slug=slug)

    analysis = "analysis" in providers
    sources = []
    if analysis and can_edit:
        from .feedback_artifacts import current_feedback

        sources = list(current_feedback(software).values("pk", "title", "number"))
    return render(
        request,
        "wiki/artifacts.html",
        {
            "software": software,
            "nav": "explore",
            "can_edit": can_edit,
            "can_publish": bool(adapter),
            "has_feedback": bool(
                sources if analysis else adapter and adapter.current_feedback(software).exists()
            ),
            "analysis_sources": sources,
            "comparisons": list(_comparisons(software, rows)) if analysis else [],
            "choices": list(_options(adapter, heads)) if adapter else [],
            "cards": list(_cards(rows, heads)),
            "error": error,
        },
        status=status,
    )
