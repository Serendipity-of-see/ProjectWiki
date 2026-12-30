"""Transactional publication and targeted invalidation of shared derived results."""

import json
import re
from uuid import UUID

from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from .artifact_graph import (
    Graph,
    collection_members,
    collection_sources,
    context_matches,
    current_sources,
    public_results,
    usable,
)
from .index_updates import schedule
from .models import Artifact, Entity
from .workflow import Conflict, _digest, _write

__all__ = ["head", "public_results", "publish", "require_editor", "usable", "withdraw"]


def require_editor(user):
    if not user.is_authenticated or not user.is_active or not user.has_perm("wiki.edit_analysis"):
        raise PermissionDenied("没有维护共享加工结果的权限。")


def head(entity, kind, producer, branch=""):
    """The newest version remains the concurrency token even after withdrawal."""
    return Artifact.objects.filter(
        entity=entity,
        kind=kind,
        producer=producer,
        branch=branch,
        superseded_at=None,
    ).first()


def _invalidate(query, now):
    """Visit only live reverse edges. Earlier stale nodes already stopped their descendants."""
    live = Artifact.objects.filter(stale_at=None, superseded_at=None, withdrawn_at=None)
    pending = query.filter(stale_at=None, superseded_at=None, withdrawn_at=None)
    while pending_rows := set(pending.values_list("pk", "kind")):
        ids = {pk for pk, _ in pending_rows}
        schedule(pending_rows)
        live.filter(pk__in=ids).update(stale_at=now)
        pending = live.filter(parents__pk__in=ids)


def inputs_changed(entry, previous_id, current_id):
    """Called inside the original publication/withdrawal transaction, even in basic mode."""
    if not entry.entity_id:
        return
    now = timezone.now()
    affected = Artifact.objects.filter(entity_id=entry.entity_id)
    if previous_id:
        _invalidate(affected.filter(inputs__pk=previous_id), now)
    if current_id:
        # Snapshot-of-all producers also depend on newly admitted collection members.
        names = (
            affected.filter(superseded_at=None, stale_at=None, withdrawn_at=None)
            .exclude(collection="")
            .values_list("collection", flat=True)
            .distinct()
        )
        for name in list(names):
            members = collection_sources(entry.entity_id, name)
            # Missing providers suspend reads. Only a known membership change is permanent.
            if members is not None and members.filter(pk=current_id).exists():
                _invalidate(affected.filter(collection=name), now)


def _uuid(value):
    try:
        return UUID(str(value))
    except ValueError as exc:
        raise ValidationError("无效的加工结果标识。") from exc


def _metadata(kind, producer, version, branch, collection, scope, payload):
    for value, limit, optional in (
        (kind, 100, False),
        (producer, 120, False),
        (version, 80, False),
        (branch, 120, True),
        (collection, 100, True),
    ):
        if optional and value == "":
            continue
        if (
            not isinstance(value, str)
            or len(value) > limit
            or not re.fullmatch(r"[\w.+:-]+", value)
        ):
            raise ValidationError("结果类型、生产者、版本或范围标识无效。")
    if type(scope) is not dict or type(payload) is not dict:
        raise ValidationError("适用范围和结果须为 JSON 对象。")
    try:
        json.dumps([scope, payload], allow_nan=False, sort_keys=True)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationError("结果无法存为标准 JSON。") from exc


def _validate_inputs(entity, input_ids, parents, origin, collection, previous):
    if not input_ids and not parents:
        raise ValidationError("请引用至少一项公开输入。")
    if input_ids:
        actual = current_sources(entity.pk).filter(pk__in=input_ids)
        if actual.count() != len(input_ids):
            raise Conflict("原始修订不属于当前对象、已更新或不可见，请重新计算。")
    if collection and collection_members(entity.pk, collection) != input_ids:
        raise Conflict("输入集合已变化，请重新生成。")
    needed = parents | ({origin} if origin else set())
    if not needed:
        return
    graph = Graph(entity.pk, needed)
    if not needed <= graph.active:
        raise Conflict("上游结果已变更或不可用。")
    if previous and graph.depends_on(parents, previous.pk):
        raise Conflict("不能用即将失效的结果生成它自己的新版。")


def publish(
    user,
    *,
    entity,
    kind,
    producer,
    algorithm_version,
    scope,
    payload,
    base,
    branch="",
    collection="",
    input_ids=(),
    parent_ids=(),
    origin_id=None,
):
    """Append an immutable version or reuse identical active content on the same branch."""
    require_editor(user)
    _metadata(kind, producer, algorithm_version, branch, collection, scope, payload)
    input_ids = tuple(input_ids)
    if any(type(key) is not int or not 0 < key < 2**63 for key in input_ids):
        raise ValidationError("原文必须使用正式修订编号。")
    inputs = set(input_ids)
    parents = {_uuid(value) for value in parent_ids}
    origin = _uuid(origin_id) if origin_id is not None else None
    expected = _uuid(base) if base is not None else None
    digest = _digest(
        [algorithm_version, scope, payload, collection, sorted(inputs), sorted(parents), origin]
    )
    with _write():
        # Serialize concurrent first publications as well as changes to an existing branch.
        Entity.objects.select_for_update().get(pk=entity.pk)
        previous = head(entity, kind, producer, branch)
        _validate_inputs(entity, inputs, parents, origin, collection, previous)
        if not context_matches(scope, {}):
            raise Conflict("加工所依赖的上下文已变化或不可用。")
        if previous and previous.fingerprint == digest and usable(previous):
            return previous
        if expected != (previous.pk if previous else None):
            raise Conflict()
        fields = {}
        if previous:
            now = timezone.now()
            Artifact.objects.filter(pk=previous.pk).update(superseded_at=now)
            _invalidate(previous.dependents.all(), now)
            fields["series"] = previous.series
        result = Artifact.objects.create(
            entity=entity,
            kind=kind,
            producer=producer,
            algorithm_version=algorithm_version,
            number=previous.number + 1 if previous else 1,
            previous=previous,
            author=user,
            branch=branch,
            collection=collection,
            scope=scope,
            payload=payload,
            fingerprint=digest,
            origin_id=origin,
            **fields,
        )
        result.inputs.add(*inputs)
        result.parents.add(*parents)
        schedule([(row.pk, kind) for row in (result, previous) if row])
        return result


def withdraw(user, artifact_id):
    require_editor(user)
    with _write():
        item = Artifact.objects.select_for_update().filter(pk=_uuid(artifact_id)).first()
        if item is None:
            raise NotFound("找不到此版本。")
        if item.superseded_at or item.withdrawn_at:
            raise Conflict()
        item.withdrawn_at, item.withdrawn_by = timezone.now(), user
        item.save(update_fields=["withdrawn_at", "withdrawn_by"])
        schedule([(item.pk, item.kind)])
        _invalidate(item.dependents.all(), item.withdrawn_at)
        return item
