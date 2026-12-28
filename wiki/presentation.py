"""Web and API share the same visibility checks and source metadata."""

from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404

from . import visibility
from .models import Entry, Revision

SOURCE_LABELS = {
    "docs": "官方资料",
    "release": "发行记录",
    "proposal": "功能提案",
    "feedback": "用户反馈",
    "experience": "站内体验",
}
VERDICTS = {"yes": "有依据", "no": "有冲突", "unknown": "待验证"}
STATES = {
    "published": "已发布",
    "pending": "待核验",
    "rejected": "已拒绝",
    "superseded": "已有新版",
    "withdrawn": "已撤回",
    "reused": "已沿用",
}


def is_catalog_entry(object_id):
    return Entry.objects.filter(
        pk=object_id,
        type_key__in=("software.source", "software.claim"),
        entity__type_key="software",
        entity__type_version=1,
        current__type_version=1,
    ).exists()


def revisions():
    return Revision.objects.select_related("entry__entity", "author").prefetch_related(
        "reviews", "evidence__entry"
    )


def current_for(software):
    return (
        revisions()
        .filter(
            entry__entity=software,
            entry__type_key__in=("software.source", "software.claim", "core.source"),
            type_version=1,
            entry__visible=True,
            entry__current_id=F("id"),
            status="published",
        )
        .order_by("-pk")
    )


def public_revision(object_id, number=None):
    query = revisions().filter(
        entry_id=object_id,
        entry__visible=True,
        entry__type_key__in=("software.source", "software.claim"),
        type_version=1,
    )
    if number is None:
        query = query.filter(pk=F("entry__current_id"))
    else:
        try:
            number = int(number)
        except (ValueError, TypeError):
            raise Http404 from None
        if not 0 < number <= 2147483647:
            raise Http404
        query = query.filter(number=number)
    row = get_object_or_404(query)
    if not visibility.readable(row):
        raise Http404
    return row


def source_status(row):
    if row.entry.kind == "claim":
        return "站点分析" if row.trusted else "个人分析"
    if row.status == "pending":
        return "待核验"
    events = list(row.reviews.all())
    if any(review.action == "verify" for review in events):
        return "已独立复核"
    if any(review.action == "accept" and review.user_id == row.author_id for review in events):
        return "本人审核"
    return "来源已核对"


def serialize_revision(row):
    is_claim = row.entry.kind == "claim"
    data = {
        "object_id": str(row.entry_id),
        "revision_id": row.pk,
        "number": row.number,
        "current": row.pk == row.entry.current_id,
        "entity": row.entry.entity_id,
        "type_key": row.entry.type_key,
        "type_version": row.type_version,
        "software": row.entry.entity_id,
        "kind": row.entry.kind,
        "title": row.title,
        "text": row.text,
        "version": row.version,
        "simulated": row.entry.simulated,
        "status": row.status,
        "label": source_status(row),
        "created_at": row.created_at,
    }
    if is_claim:
        data.update(
            condition=row.attributes.get("condition"),
            path=row.attributes.get("path", "default"),
            verdict=row.attributes.get("verdict"),
            effective=visibility.effective(row),
            trusted=row.trusted,
            evidence=[
                {
                    "revision_id": ref.id,
                    "object_id": str(ref.entry_id),
                    "number": ref.number,
                    "current": ref.pk == ref.entry.current_id,
                    "url": ref.url,
                    "title": ref.title,
                }
                for ref in row.evidence.all()
            ],
        )
    else:
        data.update(
            url=row.url,
            source_type=row.attributes.get("source_type"),
            published_at=row.published_at,
            checked_at=row.checked_at,
            tags=row.attributes.get("tags", []),
        )
    return data
