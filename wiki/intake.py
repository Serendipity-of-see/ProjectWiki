"""Turn trusted adapters' snapshot rows into selectable, unreviewed source proposals."""

import hashlib
import json
from collections import defaultdict
from uuid import uuid4

from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Prefetch
from rest_framework.exceptions import APIException

from . import workflow
from .entry_types import legacy_adapter
from .follow_up import home_keys
from .inputs import Original, source_identity
from .models import Entry, Revision, Software


class IntakeError(Exception):
    """A user-facing import error. Never expose private revisions or owner information."""


FEEDBACK_LABELS = ("实际使用", "持续使用", "放弃使用", "后续回访", "遇到问题")


def owners(discovery):
    homes = defaultdict(set)
    if legacy_adapter(discovery):
        for slug, url in Software.objects.exclude(homepage="").values_list("slug", "homepage"):
            for identity in home_keys(url):
                homes[identity].add(slug)
    return homes


def _materials(rows, discovery, homes=None):
    if homes is None:
        homes = owners(discovery)
    for row in rows:
        home = source_identity(row["url"])
        matches = homes.get(home, set())
        software = next(iter(matches)) if len(matches) == 1 else ""
        # A repository snapshot date does not tell us when its introduction was published.
        overview = {
            "title": row["name"],
            "text": row["summary"],
            "url": row["url"],
            "tags": [tag for tag in row.get("tags", []) if len(tag) <= 40][:20],
        }
        records = row.get("records", [])
        if row.get("_records_only") and (not software or software != row["name"]):
            raise ValueError("来源快照对应的软件已变更，请重新采集。")
        for record in records if row.get("_records_only") else (overview, *records):
            if row.get("_records_only") and source_identity(record["url"]) in homes:
                raise ValueError("资料链接与已登记的项目主页冲突。")
            # Explicit allowlist. An adapter cannot propose claims, revisions or private fields.
            item = {
                "kind": "source",
                "title": record["title"],
                "text": record["text"],
                "url": record["url"],
                "version": record.get("version", ""),
                "published_at": record.get("published_at") or None,
            }
            if software:
                item.update(
                    software=software,
                    source_type=record.get("source_type", "docs"),
                    tags=record.get("tags", []),
                )
            thread = record.get("thread")
            raw = json.dumps([home, item, thread], sort_keys=True, separators=(",", ":"))
            yield hashlib.sha256(raw.encode()).hexdigest(), item, thread


def _reserved(identities, detect_updates):
    # Rejection of a first submission releases its unique identity for manual correction.
    # An adapter must not silently reopen it on its next refresh.
    rejected = Revision.objects.filter(status="rejected", entry__identity=None).exclude(url="")
    reserved = {}
    rejected_content = defaultdict(set)
    fields = ("url", "title", "text") if detect_updates else ("url",)
    for url, *content in rejected.values_list(*fields).iterator():
        identity = source_identity(url)
        if identity in identities:
            reserved[identity] = None
            if detect_updates:
                rejected_content[identity].add(tuple(content))
    entries = Entry.objects.filter(identity__in=identities)
    if detect_updates:
        history = Revision.objects.exclude(status="published").only(
            "entry_id", "status", "title", "text", "version", "published_at", "attributes"
        )
        entries = entries.select_related("current").prefetch_related(
            Prefetch("revisions", queryset=history, to_attr="history")
        )
        for entry in entries:
            # A manually corrected resubmission may now own a formerly rejected URL.
            reserved[entry.identity] = entry
    else:
        reserved.update(dict.fromkeys(entries.values_list("identity", flat=True)))
    return reserved, rejected_content


def _fields(row, software):
    data = {
        "title": row.title,
        "text": row.text,
        "version": row.version,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }
    if software:
        data["tags"] = sorted(row.attributes.get("tags", []))
    return data


def _display(value):
    return "、".join(value) if isinstance(value, list) else value or ""


def _compare(info, item, entry, rejected_content):
    """Only a current public source of the same type and owner can be compared."""
    current = entry.current
    software = item.get("software")
    if (
        not current
        or current.entry_id != entry.pk
        or current.status != "published"
        or current.checked_at is None
        or not current.url
        or not entry.visible
        or entry.simulated
        or current.type_version != 1
        or entry.kind != "source"
        or entry.entity_id != software
        or entry.type_key != ("software.source" if software else "core.source")
        or any(rev.status == "pending" for rev in entry.history)
    ):
        return
    if (
        software
        and (info.get("thread") or info.get("records_only"))
        and item["source_type"] == "docs"
        and current.attributes.get("source_type") == "feedback"
    ):
        # A prior reviewer may have classified this comment as first-hand feedback.
        item["source_type"] = "feedback"
    if software and (
        current.attributes.keys() != {"source_type", "tags"}
        or current.attributes["source_type"] != item["source_type"]
    ):
        return
    previous = _fields(current, software)
    # Absence in a snapshot is not an instruction to clear curated metadata.
    for key in ("version", "published_at"):
        item[key] = item[key] or previous[key]
    if software:
        item["tags"] = sorted(set(previous["tags"]).union(item["tags"]))
        if len(item["tags"]) > 20:
            return
    changed = [key for key, value in previous.items() if item[key] != value]
    # A redacted predecessor cannot be checked for replay. We can still
    # recognize a snapshot identical to the visible current revision.
    if changed and any(rev.status == "withdrawn" for rev in entry.history):
        return
    if changed and (item["title"], item["text"]) in rejected_content:
        return
    replay_fields = [k for k in changed if k in ("title", "text")] or changed
    for revision in entry.history:
        old = _fields(revision, software)
        # Compare content together. An old title alone cannot invalidate a new body.
        if replay_fields and all(item[k] == old[k] for k in replay_fields):
            return
    labels = {
        "title": "标题",
        "text": "正文",
        "version": "版本",
        "published_at": "发布日期",
        "tags": "标签",
    }
    changes = [
        {"field": labels[k], "before": _display(previous[k]), "after": _display(item[k])}
        for k in changed
    ]
    info.update(item, current_number=current.number, current_id=str(entry.pk), changes=changes)
    if not changed:
        info.update(status="unchanged", reason="与当前公开修订一致，跳过。")
        return
    item.update(object_id=str(entry.pk), base=current.number)
    raw = json.dumps([info["key"], item], sort_keys=True, separators=(",", ":"))
    info.update(
        key=hashlib.sha256(raw.encode()).hexdigest(),
        status="changed",
        reason="快照与公开修订有差异，核对原文后可提出更正。",
    )


def plan(rows, discovery, detect_updates, *, homes=None):
    items = []
    seen = set()
    records_only = bool(rows) and all(row.get("_records_only") for row in rows)
    for key, item, thread in _materials(rows, discovery, homes):
        preview = {"software": "", "source_type": "core.source", "tags": [], **item, "key": key}
        if records_only:
            preview["records_only"] = True
        if thread:
            preview["thread"] = {k: thread[k] for k in ("url", "role", "kind")}
        adapter = legacy_adapter(discovery) if item.get("software") else None
        try:
            if adapter:
                clean = adapter.parse(item)
                item["tags"] = clean["attributes"]["tags"]
            else:
                clean = Original().run_validation(item)
            for name in ("title", "text", "version"):
                item[name] = clean[name]
            preview.update(item)
        except APIException:
            preview.update(url="", status="blocked", reason="来源或字段不符合投稿要求。")
            items.append((preview, None, None))
            continue
        identity = source_identity(item["url"])
        if identity in seen:
            preview.update(status="duplicate", reason="本批已有相同出处。")
        else:
            seen.add(identity)
            preview.update(status="new", reason="送审后由审核人核对。")
        items.append((preview, item, identity))
    reserved, rejected_content = _reserved(seen, detect_updates)
    for preview, item, identity in items:
        if identity in reserved:
            first = preview["status"] == "new"
            preview.update(status="blocked", reason="已有记录或不可导入，请核对出处。")
            if first and reserved[identity]:
                _compare(preview, item, reserved[identity], rejected_content.get(identity, ()))
        if (
            (
                preview["status"] == "new"
                or (preview["status"] == "changed" and preview["source_type"] == "feedback")
            )
            and preview["software"]
            and (records_only or preview.get("thread", {}).get("role") == "participant")
            and preview["source_type"] in ("docs", "feedback")
        ):
            preview["feedback_options"] = FEEDBACK_LABELS
        yield preview, item


def preview(rows, discovery=True, *, detect_updates=False):
    """Read-only. No user-provided entry IDs, revisions or payloads are accepted at POST."""
    return [info for info, _ in plan(rows, discovery, detect_updates)]


def submit(user, rows, keys, discovery=True, *, detect_updates=False, labels=None):
    """Rebuild the selection inside the site's IMMEDIATE transaction and submit once."""
    if (
        not isinstance(keys, (list, tuple))
        or not 1 <= len(keys) <= 10
        or not all(isinstance(key, str) for key in keys)
        or len(set(keys)) != len(keys)
    ):
        raise IntakeError("请勾选 1 至 10 条不重复的资料或更正。")
    conflict = "资料或归属已变化，请刷新预览后重新选择。"
    labels = labels or {}
    if not isinstance(labels, dict) or labels.keys() - set(keys):
        raise IntakeError(conflict)
    try:
        with transaction.atomic():
            available = {}
            for info, item in plan(rows, discovery, detect_updates):
                key = info["key"]
                if key not in keys or info["status"] not in {"new", "changed"}:
                    continue
                if key in labels:
                    if labels[key] not in info.get("feedback_options", ()):
                        raise IntakeError(conflict)
                    item["source_type"] = "feedback"
                    item["tags"] = sorted(
                        set(item["tags"]).difference(FEEDBACK_LABELS) | {labels[key]}
                    )
                available[key] = item
            if not set(keys) <= available.keys():
                raise IntakeError(conflict)
            receipt = workflow.submit(
                user,
                {"request_id": str(uuid4()), "items": [available[key] for key in keys]},
                discovery=discovery,
            )
            if any(r["status"] != "pending" or r["reused"] for r in receipt["items"]):
                raise IntakeError(conflict)
    except (APIException, IntegrityError) as exc:
        raise IntakeError("无法送审，请检查登录状态和最新预览。") from exc
    except OperationalError as exc:
        if "locked" not in str(exc).lower():
            raise
        raise IntakeError("写入繁忙，请稍后重新预览。") from exc
    return len(keys)
