"""HTML adapters. All writes go through the same services as the API."""

import json
import uuid
from itertools import groupby

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from rest_framework.exceptions import APIException

from . import basic, contracts, preferences, profiles, runtime, visibility, workflow
from .core_views import error_text
from .discovery import selection
from .discovery.types import Source
from .forms import ContributionForm
from .models import Condition, Relation, Software
from .presentation import (
    SOURCE_LABELS,
    STATES,
    current_for,
    is_catalog_entry,
    public_revision,
    revisions,
    source_status,
)


def _filters(request):
    params = request.GET
    must = list(dict.fromkeys(params.getlist("must")[:30]))
    return {
        "preset": params.get("preset")
        if params.get("preset") in ("user", "developer")
        else profiles.library(request)["view"],
        "must": must,
        "prefer": [key for key in params.getlist("prefer")[:30] if key not in must],
        "q": params.get("q", "")[:240].strip(),
    }


def explore(request):
    filters = _filters(request)
    page = request.GET.get("page", "1")
    data = runtime.call(
        request,
        "discovery",
        "explore",
        validate=contracts.results,
        **filters,
        page=int(page) if page.isdecimal() and len(page) <= 5 else 1,
        category=request.GET.get("category", "").strip()[:80],
        sort=request.GET.get("sort", "relevance"),
    )
    if data is None:
        return basic.index(request)
    selected = list(dict.fromkeys(request.GET.getlist("compare")))[:4]
    compare = runtime.call(
        request,
        "discovery",
        "compare",
        selected,
        filters["must"],
        filters["prefer"],
        validate=contracts.candidates,
    )
    if compare is None:
        return basic.index(request)
    pipeline = getattr(request, "_wiki_pipeline", None)
    if pipeline:
        # Explicit comparisons may have evaluated additional, off-page products.
        data.update(pipeline.metadata())
    data["warnings"] = data.get("warnings", []) + selection.warnings(request)
    sections = [
        (key, list(items)) for key, items in groupby(data["results"], key=lambda row: row["status"])
    ]
    params = request.GET.copy()
    params.pop("page", None)
    params.pop("compare", None)
    page_slugs = {row["slug"] for row in data["results"]}
    return render(
        request,
        "wiki/explore.html",
        {
            **filters,
            **data,
            "sections": sections,
            "search_hint": selection.search_hint(request, data.get("methods", {})),
            "conditions": pipeline.data.conditions if pipeline else Condition.objects.all(),
            "selected": selected,
            "compare": compare,
            "params": params.urlencode(),
            "nav": "explore",
            "offpage": [row["slug"] for row in compare if row["slug"] not in page_slugs],
        },
    )


def _context_row(row, conditions):
    row.condition = conditions.get(row.attributes.get("condition"))
    row.label = source_status(row)
    row.category = SOURCE_LABELS.get(
        row.attributes.get("source_type"), "原始资料" if row.entry.kind == "source" else "分析"
    )
    row.usable = visibility.effective(row) if row.entry.kind == "claim" else True
    return row


def _opinion_source(row):
    return Source(
        entry_id=str(row.entry_id),
        revision_id=row.pk,
        number=row.number,
        title=row.title,
        text=row.text,
        version=row.version,
        url=row.url,
        published_at=row.published_at.isoformat() if row.published_at else "",
        source_type=row.attributes.get("source_type", ""),
        tags=tuple(row.attributes.get("tags", ())),
    )


def detail(request, slug):
    providers = runtime.active(request)
    if "discovery" not in providers:
        return redirect("explore")
    software = get_object_or_404(Software, pk=slug)
    filters = _filters(request)
    result = runtime.call(
        request,
        "discovery",
        "search",
        validate=lambda data: contracts.detail(data, slug),
        must=filters["must"],
        prefer=filters["prefer"],
        candidates=[slug],
        preset=filters["preset"],
    )
    if result is None:
        return basic.index(request)
    pipeline = getattr(request, "_wiki_pipeline", None)
    conditions = (
        {term.key: term for term in pipeline.data.conditions}
        if pipeline
        else Condition.objects.in_bulk()
    )
    current = [
        _context_row(row, conditions) for row in current_for(software) if visibility.readable(row)
    ]
    feedback = [
        row
        for row in current
        if not row.entry.simulated
        and row.attributes.get("source_type") in ("feedback", "experience")
    ]
    if feedback and "analysis" in providers:
        from .analysis_artifacts import reusable

        suggestions = reusable(software, "classify")
        for row in feedback:
            row.shared_analysis = suggestions.get(row.pk, [])
    opinions = (
        runtime.call(
            request,
            "opinions",
            "summarize",
            tuple(_opinion_source(row) for row in feedback),
            validate=lambda data: contracts.opinions(data, feedback),
        )
        if feedback and "opinions" in providers
        else None
    )
    groups = []
    if "grouping" in providers:
        groups = (
            runtime.call(
                request,
                "grouping",
                "groups",
                feedback,
                preferences.current(request)["grouping"],
                validate=lambda layout: contracts.group_members(layout, feedback),
            )
            or []
        )
    links = []
    for rel in result["relations"]:
        other = "target" if rel["source"] == slug else "source"
        links.append((rel, {"pk": rel[other], "name": rel[other + "_name"]}))
    repair_links = []
    if filters["preset"] == "developer" and request.user.has_perm("wiki.edit_analysis"):
        # A stale relation is absent from recommendations. Keep its repair route reachable.
        active_ids = [row["id"] for row in result["relations"] if row.get("id")]
        pending = (
            Relation.objects.filter(Q(source_id=slug) | Q(target_id=slug))
            .filter(
                source__type_key="software",
                target__type_key="software",
                source__type_version=1,
                target__type_version=1,
            )
            .select_related("source", "target")
        )
        repair_links = [
            {
                "pk": link.pk,
                "other_name": link.target.name if link.source_id == slug else link.source.name,
            }
            for link in pending
            if str(link.pk) not in active_ids
        ]
    methods = result.get("methods", {})
    statistics = methods.get("statistics", {})
    # Section sizes describe all displayed records, including those a custom counter excludes.
    show_section_counts = not statistics or (
        statistics.get("state") == "active" and statistics.get("id") == "default"
    )
    return render(
        request,
        "wiki/detail.html",
        {
            **filters,
            "software": software,
            "selected": list(dict.fromkeys(request.GET.getlist("compare")))[:4],
            "item": result["results"][0],
            "show_section_counts": show_section_counts,
            "warnings": result.get("warnings", []) + selection.warnings(request),
            "method_notes": result.get("method_notes", []),
            "sources": [
                row for row in current if row.entry.kind == "source" and row not in feedback
            ],
            "claims": [row for row in current if row.entry.kind == "claim"],
            "feedback": feedback,
            "opinions": opinions,
            "groups": groups,
            "links": links,
            "repair_links": repair_links,
            "params": request.GET.urlencode(),
            "nav": "explore",
        },
    )


def _can_edit(user, row):
    if row.entry.kind == "source":
        return workflow.can_correct(user, row)
    return user.has_perm("wiki.edit_analysis") or (
        not row.trusted and user.pk == row.entry.owner_id
    )


def record(request, object_id):
    if (
        "discovery" not in runtime.active(request)
        or request.GET.get("mode") == "basic"
        or not is_catalog_entry(object_id)
    ):
        return basic.record(request, object_id)
    row = _context_row(
        public_revision(object_id, request.GET.get("revision")), Condition.objects.in_bulk()
    )
    history = [
        rev
        for rev in revisions().filter(entry=row.entry).order_by("-number")
        if visibility.readable(rev)
    ]
    return render(
        request,
        "wiki/record.html",
        {
            "row": row,
            "history": history,
            "software": row.entry.entity,
            "nav": "explore",
            "can_edit": _can_edit(request.user, row),
        },
    )


def _initial(software, kind, request, row):
    data = {"request_id": uuid.uuid4(), "path": "default", "verdict": "unknown"}
    if row:
        data.update(
            title=row.title,
            text=row.text,
            version=row.version,
            source_type=row.attributes.get("source_type"),
            url=row.url,
            tags="，".join(row.attributes.get("tags", [])),
            published_at=row.published_at,
            base=row.number,
            condition=row.attributes.get("condition"),
            path=row.attributes.get("path", "default"),
            verdict=row.attributes.get("verdict"),
            evidence=[ref.pk for ref in row.evidence.all()],
        )
    elif kind == "claim":
        data.update(
            evidence=request.GET.getlist("evidence"), condition=request.GET.get("condition")
        )
    elif (
        settings.DEMO
        and software.pk == "joplin-backup"
        and request.GET.get("sample") in {"S31", "S30"}
    ):
        sample = settings.BASE_DIR / "skills/projectwiki/references/backup.json"
        data.update(
            json.loads(sample.read_text(encoding="utf-8"))["items"][
                0 if request.GET["sample"] == "S31" else 1
            ]
        )
    return data


@login_required
def compose(request, slug, kind, object_id=None):
    if "discovery" not in runtime.active(request):
        raise Http404
    if kind not in {"claim", "source"}:
        raise Http404
    software = get_object_or_404(Software, pk=slug)
    row = public_revision(object_id) if object_id else None
    if row:
        if row.entry.entity_id != slug or row.entry.kind != kind:
            raise Http404
        if not _can_edit(request.user, row):
            raise PermissionDenied
    form = ContributionForm(
        software,
        kind,
        request.POST if request.method == "POST" else None,
        initial=_initial(software, kind, request, row),
    )
    if request.method == "POST" and form.is_valid():
        if request.POST.get("confirmed") != "yes":
            form.add_error(None, "请核对并确认公开内容。")
        else:
            try:
                result = workflow.submit(request.user, form.payload(object_id))
            except APIException as exc:
                form.add_error(None, error_text(exc.detail))
            else:
                item = result["items"][0]
                label = STATES.get(item["status"], item["status"])
                messages.success(
                    request, ("已沿用现有记录 · " if item.get("reused") else "") + label
                )
                return redirect("mine")
    return render(
        request,
        "wiki/compose.html",
        {
            "software": software,
            "kind": kind,
            "row": row,
            "form": form,
            "nav": "mine",
        },
    )
