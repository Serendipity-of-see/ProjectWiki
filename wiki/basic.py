"""Public records, with no dependency on a discovery or presentation plugin."""

from itertools import batched

from django.core.paginator import Paginator
from django.db.models import Case, Exists, F, IntegerField, OuterRef, Q, Value, When
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_safe

from . import workflow
from .entry_types import registry
from .models import Entity, Review, Revision

PAGE_SIZE = 12


def _sources():
    # Losing proposals also become superseded. Only checked revisions were ever public.
    return Revision.objects.filter(
        entry__kind="source",
        entry__visible=True,
        entry__simulated=False,
        checked_at__isnull=False,
    )


def _current():
    return _sources().filter(status="published", pk=F("entry__current_id"))


def _history(object_id):
    return _sources().filter(
        Q(status="published", pk=F("entry__current_id"))
        | Q(status="superseded", number__lt=F("entry__current__number")),
        entry_id=object_id,
        entry__current__entry_id=F("entry_id"),
        entry__current__status="published",
        entry__current__checked_at__isnull=False,
    )


def _source_data(rows):
    reviews = Review.objects.filter(revision_id=OuterRef("pk"))
    return rows.values(
        "title",
        "text",
        "url",
        "number",
        "status",
        "version",
        "created_at",
        "published_at",
        "checked_at",
        "type_version",
        revision_id=F("pk"),
        object_id=F("entry_id"),
        type_key=F("entry__type_key"),
        entity=F("entry__entity_id"),
        entity_name=F("entry__entity__name"),
        entity_type=F("entry__entity__type_key"),
        kind=Value("source"),
        label=Case(
            When(Exists(reviews.filter(action="verify")), then=Value("已独立复核")),
            When(
                Exists(reviews.filter(action="accept", user_id=OuterRef("author_id"))),
                then=Value("本人审核"),
            ),
            default=Value("来源已核对"),
        ),
    )


def _matches(q):
    objects, sources = Entity.objects.all(), _current()
    if q:
        objects = objects.filter(Q(name__icontains=q) | Q(homepage__icontains=q))
        sources = sources.filter(
            Q(title__icontains=q)
            | Q(text__icontains=q)
            | Q(url__icontains=q)
            | Q(entry__entity__name__icontains=q)
        )
    # Page by title across both tables before reading the full texts.
    entities = objects.values(
        "type_key",
        "type_version",
        title=F("name"),
        url=F("homepage"),
        entity=F("slug"),
        revision_id=Value(None, output_field=IntegerField()),
    )
    records = sources.annotate(
        type_key=F("entry__type_key"), entity=F("entry__entity_id"), revision_id=F("pk")
    ).values("type_key", "type_version", "title", "url", "entity", "revision_id")
    return entities.union(records, all=True).order_by("title", "entity", "revision_id")


def _results(rows):
    ids = [row["revision_id"] for row in rows if row["revision_id"] is not None]
    sources = {row["revision_id"]: row for row in _source_data(_current().filter(pk__in=ids))}
    results = []
    for row in rows:
        if row["revision_id"] is None:
            results.append(
                {
                    "kind": "software" if row["type_key"] == "software" else "entity",
                    "object_id": row["entity"],
                    "type_key": row["type_key"],
                    "type_version": row["type_version"],
                    "title": row["title"],
                    "url": row["url"],
                }
            )
        elif source := sources.get(row["revision_id"]):
            results.append(_public_source(source))
    return results


def _public_source(row):
    row["object_id"] = str(row["object_id"])
    if row["entity_type"] == "software":
        row.update(software=row["entity"], software_name=row["entity_name"])
    return row


def search(q="", page=1):
    q = q.strip()[:240]
    pager = Paginator(_matches(q), PAGE_SIZE)
    current = pager.get_page(page)
    return {
        "mode": "basic",
        "q": q,
        "results": _results(current.object_list),
        "total": pager.count,
        "page": current.number,
        "pages": pager.num_pages,
    }


def object_data(object_id, number=None, *, include_fields=False):
    rows = _source_data(_history(object_id))
    if number is None:
        rows = rows.filter(status="published")
    else:
        try:
            number = int(number)
        except (ValueError, TypeError):
            raise Http404 from None
        if not 0 < number <= 2147483647:
            raise Http404
        rows = rows.filter(number=number)
    row = get_object_or_404(rows)
    row["current"] = row["status"] == "published"
    if include_fields:
        values, _ = _public_fields(row)
        if values:
            row["attributes"] = values
    return _public_source(row)


def _public_fields(row, stored=None):
    schema = registry().get((row["type_key"], row["type_version"]))
    if not schema or not schema.fields:
        return {}, []
    if stored is None:
        stored = get_object_or_404(
            _history(row["object_id"]).values("attributes"), pk=row["revision_id"]
        )["attributes"]
    if not isinstance(stored, dict):
        return {}, []
    values = {
        field.key: stored[field.key]
        for field in schema.fields
        if isinstance(stored.get(field.key), str)
    }
    return values, [
        (field.label, values[field.key]) for field in schema.fields if field.key in values
    ]


@require_safe
def index(request):
    data = search(request.GET.get("q", ""), request.GET.get("page", 1))
    return render(request, "wiki/core/index.html", data)


@require_safe
def record(request, object_id):
    row = object_data(object_id, request.GET.get("revision"))
    history = _history(object_id).order_by("-number").values("number", "title", "created_at")
    revision = get_object_or_404(_history(object_id).select_related("entry"), pk=row["revision_id"])
    _, fields = _public_fields(row, revision.attributes)
    return render(
        request,
        "wiki/core/record.html",
        {
            "row": row,
            "history": history,
            "fields": fields,
            "mode": "basic",
            "can_edit": workflow.can_correct(request.user, revision),
        },
    )


@require_safe
def export(request):
    q = request.GET.get("q", "").strip()[:240]
    batches = batched(_matches(q).iterator(), 500)
    results = [row for batch in batches for row in _results(batch)]
    return JsonResponse(
        {"mode": "basic", "q": q, "results": results},
        json_dumps_params={"ensure_ascii": False, "indent": 2},
        headers={"Content-Disposition": 'attachment; filename="projectwiki-entries.json"'},
    )
