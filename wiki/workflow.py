"""Shared writes for the website and the optional client."""

import hashlib
import json
from contextlib import contextmanager
from uuid import UUID

from django.db import OperationalError, transaction
from django.db.models import F, Max
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, PermissionDenied, ValidationError

from .entry_types import (
    clean_fields,
    editable_schema,
    fingerprint_fields,
    legacy_adapter,
    valid_attributes,
)
from .index_updates import revision_changed
from .inputs import Contribution, Source, source_identity
from .models import Entity, Entry, Review, Revision, Submission


class Conflict(APIException):
    status_code = 409
    default_detail = "记录已变更，请刷新后重新比较。"


class Busy(APIException):
    status_code = 503
    default_detail = "写入繁忙，请稍后用相同的请求标识重试。"
    wait = 1


@contextmanager
def _write():
    # SQLite opens IMMEDIATE transactions in this project. Keep parsing and I/O outside.
    try:
        with transaction.atomic():
            yield
    except OperationalError as exc:
        if "locked" not in str(exc).lower():
            raise
        raise Busy() from exc


def _require_account(user):
    if not user.is_authenticated or not user.is_active:
        raise PermissionDenied("请先登录有效账号。")


def _digest(values):
    data = json.dumps(values, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(data.encode()).hexdigest()


def _receipt(submission):
    revisions = Revision.objects.in_bulk(item["revision_id"] for item in submission.items)
    items = []
    for item in submission.items:
        revision = revisions[item["revision_id"]]
        status = revision.status
        if item["reused"] and status == "published" and item["already_published"]:
            status = "reused"
        items.append(
            {
                "object_id": str(revision.entry_id),
                "revision_id": revision.pk,
                "number": revision.number,
                "status": status,
                "reused": item["reused"],
            }
        )
    return {"request_id": str(submission.request_id), "items": items}


def receipt(user, request_id):
    _require_account(user)
    try:
        record = Submission.objects.get(user=user, request_id=UUID(str(request_id)))
    except (ValueError, Submission.DoesNotExist) as exc:
        raise NotFound("未找到本账号的提交回执。") from exc
    return _receipt(record)


def submit(user, payload, *, discovery=None):
    _require_account(user)
    data = Contribution(data=payload, context={"discovery": discovery})
    data.is_valid(raise_exception=True)
    request_id = data.validated_data["request_id"]
    digest = _digest(payload["items"])
    with _write():
        record, created = Submission.objects.get_or_create(
            user=user, request_id=request_id, defaults={"digest": digest}
        )
        if record.digest != digest:
            raise Conflict("该请求标识已用于其他内容，请重新预览并生成新标识。")
        if created:
            record.items = [
                _submit_item(user, item, discovery) for item in data.validated_data["items"]
            ]
            record.save(update_fields=["items"])
        return _receipt(record)


def _submit_item(user, item, discovery):
    adapter = legacy_adapter(discovery) if item.pop("_legacy", False) else None
    entity_id = item.pop("entity", None)
    if adapter:
        adapter.validate_entity(entity_id, item)
    elif entity_id and not Entity.objects.filter(pk=entity_id).exists():
        raise ValidationError("找不到关联对象。")
    kind, key = item.pop("kind"), item.pop("type_key")
    object_id, base = item.pop("object_id", None), item.pop("base", 0)
    identity = source_identity(item["url"]) if item.get("url") else None
    entries = Entry.objects.select_related("current")
    if object_id:
        entry = entries.filter(pk=object_id).first()
        if not entry or not entry.visible:
            raise NotFound("词条不存在或不可见。")
        if (entry.kind, entry.type_key, entry.entity_id, entry.identity) != (
            kind,
            key,
            entity_id,
            identity,
        ):
            raise ValidationError("修订不能更换词条类型、关联对象或原始出处。")
        if not entry.current or entry.current.number != base:
            raise Conflict()
    else:
        entry = entries.filter(identity=identity).first() if identity else None
        if entry and (not entry.visible or entry.entity_id != entity_id or entry.type_key != key):
            raise Conflict("该出处已有其他归属、类型或不可用，请核对来源。")
        if not entry:
            entry = Entry.objects.create(
                kind=kind, type_key=key, owner=user, entity_id=entity_id, identity=identity
            )

    if entry.current and entry.current.type_version != item["type_version"]:
        raise ValidationError("不能在纠错时变更类型版本。")
    if kind == "source":
        if adapter:
            adapter.validate_change(entry.current, item)
        else:
            _prepare_attributes(entry, item, base)
        revision, reused = _propose_source(user, entry, item, base)
    else:
        revision, reused = _publish_claim(user, entry, item, base, adapter.evidence_scope())
    return {
        "revision_id": revision.pk,
        "reused": reused,
        "already_published": revision.status == "published",
    }


def _next_number(entry):
    # Rejections and competing proposals still occupy their revision numbers.
    return (entry.revisions.aggregate(last=Max("number"))["last"] or 0) + 1


def _prepare_attributes(entry, item, base):
    # A common-field correction never reconstructs unknown data from client input.
    if base and "attributes" not in item:
        item["attributes"] = entry.current.attributes
        return
    schema = editable_schema(entry.type_key, item["type_version"], entry.current)
    if schema is None:
        raise ValidationError("该类型版本暂不可用，仅能更正公开词条的公共字段。")
    attributes = item.get("attributes", {})
    if base and isinstance(attributes, dict):
        # Omitted values survive partial updates. An explicit blank clears an optional field.
        attributes = entry.current.attributes | attributes
    item["attributes"] = clean_fields(schema, attributes)


def can_correct(user, row):
    return (
        user.is_authenticated
        and user.is_active
        and row.entry.kind == "source"
        and row.status == "published"
        and row.checked_at is not None
        and row.entry.visible
        and not row.entry.simulated
        and row.entry.current_id == row.pk
        and (bool(row.url) or row.entry.owner_id == user.pk)
    )


def _propose_source(user, entry, fields, base):
    current = entry.current
    if current and not can_correct(user, current):
        raise PermissionDenied("没有更正此词条的权限。")
    content = {key: value for key, value in fields.items() if key != "url"}
    if current:
        old = {key: getattr(current, key) for key in content}
        if content == old:
            return current, True
        if not base:
            raise Conflict(f"该出处已有正式修订，请先核对 {entry.pk} 第 {current.number} 版。")
    fingerprint = _digest(fingerprint_fields(entry, content))
    pending = entry.revisions.filter(status="pending", base=base, fingerprint=fingerprint).first()
    if pending:
        return pending, True
    return Revision.objects.create(
        entry=entry,
        author=user,
        number=_next_number(entry),
        base=base,
        fingerprint=fingerprint,
        **fields,
    ), False


def _publish_claim(user, entry, fields, base, scope):
    can_edit = user.has_perm("wiki.edit_analysis")
    current = entry.current
    if current and not can_edit and (entry.owner_id != user.pk or current.trusted):
        raise PermissionDenied("没有维护该分析的权限。")
    ids = fields.pop("evidence")
    evidence = list(
        Revision.objects.select_related("entry").filter(
            pk__in=ids,
            status="published",
            checked_at__isnull=False,
            entry__current_id=F("pk"),
            entry__visible=True,
            entry__kind="source",
            entry__entity_id=entry.entity_id,
            **scope,
        )
    )
    if len(evidence) != len(ids):
        raise ValidationError("依据必须是同一对象当前可见、已核验且类型匹配的原始修订。")
    fingerprint = _digest(fingerprint_fields(entry, {**fields, "evidence": ids}))
    if current and current.fingerprint == fingerprint:
        return current, True
    revision = Revision.objects.create(
        entry=entry,
        author=user,
        number=_next_number(entry),
        base=base,
        status="published",
        trusted=current.trusted if current else can_edit,
        fingerprint=fingerprint,
        **fields,
    )
    revision.evidence.set(evidence)
    simulated = entry.simulated or any(source.entry.simulated for source in evidence)
    _replace_current(entry, revision, simulated=simulated)
    return revision, False


def _redact(revisions):
    revisions.update(
        status="withdrawn",
        title="已撤回",
        text="",
        url="",
        attributes={},
        version="",
        published_at=None,
        fingerprint="",
    )


def _replace_current(entry, revision, *, keep_old=True, **changes):
    changed = Entry.objects.filter(
        pk=entry.pk,
        visible=True,
        current_id=entry.current_id,
    ).update(current=revision, **changes)
    if not changed:
        raise Conflict()
    if entry.current_id:
        previous = Revision.objects.filter(pk=entry.current_id)
        if keep_old:
            previous.update(status="superseded")
        else:
            _redact(previous)
    if entry.kind == "source":
        from .artifacts import inputs_changed

        inputs_changed(entry, entry.current_id, revision.pk)
    revision_changed(entry, revision.pk)
    # Do not leave an unreviewable proposal in the active queue.
    entry.revisions.filter(status="pending", base=revision.base).update(status="superseded")


def can_accept(row, *, discovery=None):
    """A missing schema can never authorize new data or silently erase old fields."""
    current = row.entry.current
    if row.status != "pending" or row.base != (current.number if current else 0):
        return False
    if current and current.type_version != row.type_version:
        return False
    raw = {
        "kind": "source",
        "title": row.title,
        "text": row.text,
        "version": row.version,
        "url": row.url,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }
    try:
        Source().run_validation(raw)
        if row.entry.identity != (source_identity(row.url) if row.url else None):
            return False
        if not row.url and row.author_id != row.entry.owner_id:
            return False
        if current and row.attributes == current.attributes:
            return True
        return valid_attributes(row, discovery)
    except ValidationError:
        return False


def review(user, revision_id, action, *, reason="", keep_old=True, discovery=None):
    _require_account(user)
    if not user.has_perm("wiki.review_source"):
        raise PermissionDenied("没有核验原始资料的权限。")
    if action not in ("accept", "reject", "verify", "withdraw") or type(keep_old) is not bool:
        raise ValidationError("无效的审核操作。")
    if not isinstance(reason, str) or len(reason) > 2000:
        raise ValidationError("请填写不超过 2000 字的原因。")
    reason = reason.strip()
    if action in ("reject", "withdraw") and not reason:
        raise ValidationError("拒绝或撤回时请填写原因。")
    with _write():
        revision = (
            Revision.objects.select_related("entry__current", "entry__entity")
            .filter(
                pk=revision_id,
                entry__kind="source",
                entry__visible=True,
            )
            .first()
        )
        if not revision:
            raise NotFound("未找到可核验的原始资料。")
        if action in ("accept", "reject"):
            _decide(revision, action, keep_old, discovery)
        else:
            _review_current(user, revision, action)
        Review.objects.create(
            revision=revision,
            user=user,
            action=action,
            reason=reason,
            keep_old=False if action == "withdraw" else keep_old,
        )
        revision.refresh_from_db()
        return revision


def _decide(revision, action, keep_old, discovery):
    entry = revision.entry
    if revision.status != "pending" or revision.base != (
        entry.current.number if entry.current else 0
    ):
        raise Conflict()
    changes = {"status": "rejected"}
    if action == "accept":
        if not can_accept(revision, discovery=discovery):
            raise ValidationError("来源或专属字段无法核验，请检查对应类型和版本。")
        changes = {"status": "published", "checked_at": timezone.now()}
    if not Revision.objects.filter(pk=revision.pk, status="pending").update(**changes):
        raise Conflict()
    if action == "accept":
        _replace_current(entry, revision, keep_old=keep_old)
    elif entry.identity and entry.current_id is None:
        # Keep rejected revisions and their receipts, without reserving a misattributed URL.
        Entry.objects.filter(pk=entry.pk, current__isnull=True).exclude(
            revisions__status="pending"
        ).update(identity=None)


def _review_current(user, revision, action):
    entry = revision.entry
    if revision.status != "published" or entry.current_id != revision.pk:
        raise Conflict()
    if action == "withdraw":
        if not Entry.objects.filter(pk=entry.pk, current=revision, visible=True).update(
            visible=False
        ):
            raise Conflict()
        _redact(entry.revisions.all())
        from .artifacts import inputs_changed

        inputs_changed(entry, revision.pk, None)
        revision_changed(entry, None)
        return
    if user.pk == revision.author_id or revision.reviews.filter(user=user).exists():
        raise PermissionDenied("请由提交人和既有审核人以外的人员独立复核。")
    if not revision.reviews.filter(action="accept").exists():
        raise Conflict("缺少初审核验记录。")
    if not Revision.objects.filter(pk=revision.pk, status="published").update(
        checked_at=timezone.now()
    ):
        raise Conflict()
