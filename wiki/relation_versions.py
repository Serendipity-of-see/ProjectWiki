"""Versioned software relationships. The UUID and endpoints stay fixed across edits."""

from django.conf import settings
from django.db import models
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from .visibility import _current, readable

RELATION_KINDS = {"bundles": "实际随附", "reference": "开发参考"}


class RelationVersion(models.Model):
    relation = models.ForeignKey("Relation", models.PROTECT, related_name="versions")
    number = models.PositiveIntegerField()
    kind = models.CharField(max_length=40)
    title = models.CharField(max_length=180)
    evidence = models.ForeignKey("Revision", models.PROTECT)
    # Pre-versioning rows had neither an author nor a timestamp.
    author = models.ForeignKey(settings.AUTH_USER_MODEL, models.PROTECT, null=True)
    created_at = models.DateTimeField(default=timezone.now, null=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(number__gt=0), name="relation_number_positive"
            ),
            models.UniqueConstraint(fields=["relation", "number"], name="relation_version_number"),
        ]


def _software_relations():
    from .models import Relation

    return Relation.objects.filter(
        source__type_key="software",
        source__type_version=1,
        target__type_key="software",
        target__type_version=1,
    )


def _eligible(row, relation):
    return (
        row.entry.kind == "source"
        and row.entry.entity_id in (relation.source_id, relation.target_id)
        and row.entry.type_key in ("software.source", "core.source")
        and row.type_version == 1
        and not row.entry.simulated
    )


def _matches_head(version, relation):
    return (
        version.evidence_id == relation.evidence_id
        and version.kind == relation.kind
        and version.title == relation.title
    )


def revise_relation(user, relation_id, *, base, kind, title, evidence_id):
    """Validate the exact input and append a revision in the same write transaction."""
    from .inputs import PositiveInteger, Text
    from .models import Revision
    from .workflow import Conflict, _write

    if not user.is_authenticated or not user.is_active or not user.has_perm("wiki.edit_analysis"):
        raise PermissionDenied("没有维护软件关系的权限。")
    base = PositiveInteger().run_validation(base)
    evidence_id = PositiveInteger().run_validation(evidence_id)
    title = Text(max_length=180).run_validation(title)
    kind = Text(max_length=40).run_validation(kind)
    if kind not in RELATION_KINDS:
        raise ValidationError("请选择登记的关系类型。")
    with _write():
        relation = _software_relations().select_for_update().filter(pk=relation_id).first()
        if not relation:
            raise NotFound("未找到软件关系。")
        head = relation.versions.order_by("-number").first()
        if not head or head.number != base or not _matches_head(head, relation):
            raise Conflict()
        evidence = (
            Revision.objects.select_related("entry")
            .select_for_update()
            .filter(pk=evidence_id)
            .first()
        )
        if not evidence or not _eligible(evidence, relation) or not _current(evidence):
            raise ValidationError("请引用关系任一端当前可见、已核验的原始修订。")
        if (kind, title, evidence_id) == (head.kind, head.title, head.evidence_id):
            return head
        relation.kind, relation.title, relation.evidence = kind, title, evidence
        relation.save(update_fields=["kind", "title", "evidence"])
        return relation.versions.create(
            number=base + 1,
            kind=kind,
            title=title,
            evidence=evidence,
            author=user,
        )


def _versions(relations):
    newer = RelationVersion.objects.filter(
        relation_id=models.OuterRef("relation_id"), number__gt=models.OuterRef("number")
    )
    return (
        RelationVersion.objects.filter(relation__in=relations)
        .annotate(has_newer=models.Exists(newer))
        .select_related("relation__source", "relation__target", "evidence__entry", "author")
    )


def _public(versions, *, active_only):
    from .discovery.projection import citation

    for version in versions:
        relation, evidence = version.relation, version.evidence
        if not _eligible(evidence, relation) or not readable(evidence):
            continue
        current = not version.has_newer and _matches_head(version, relation)
        effective = current and _current(evidence)
        if active_only and not effective:
            continue
        yield {
            "id": str(relation.pk),
            "source": relation.source_id,
            "source_name": relation.source.name,
            "target": relation.target_id,
            "target_name": relation.target.name,
            "kind": version.kind,
            "title": version.title,
            "number": version.number,
            "author": version.author.get_username() if version.author_id else None,
            "created_at": version.created_at.isoformat() if version.created_at else None,
            "current": current,
            "effective": effective,
            "evidence": {**citation(evidence), "revision_id": evidence.pk},
        }


def public_history(relation_id):
    """Retained history is readable only while its original input remains public."""
    versions = _versions(_software_relations().filter(pk=relation_id)).order_by("-number")
    return list(_public(versions, active_only=False))


def current_relations(slugs):
    if not slugs:
        return []
    relations = _software_relations().filter(
        models.Q(source_id__in=slugs) | models.Q(target_id__in=slugs)
    )
    heads = (
        _versions(relations)
        .filter(has_newer=False)
        .order_by("relation__source_id", "relation__target_id", "relation_id")
    )
    return list(_public(heads, active_only=True))
