"""Turn trusted adapters' snapshot rows into selectable, unreviewed source proposals."""

import hashlib
import json
from collections import defaultdict
from uuid import uuid4

from django.db import IntegrityError, OperationalError, transaction
from rest_framework.exceptions import APIException

from . import workflow
from .entry_types import legacy_adapter
from .inputs import Original, source_identity
from .models import Entry, Revision, Software


class IntakeError(Exception):
    """A user-facing import error. Never expose private revisions or owner information."""


def _owners(discovery):
    homes = defaultdict(set)
    if legacy_adapter(discovery):
        for slug, url in Software.objects.exclude(homepage="").values_list("slug", "homepage"):
            homes[source_identity(url)].add(slug)
    return homes


def _materials(rows, discovery):
    homes = _owners(discovery)
    for row in rows:
        home = source_identity(row["url"])
        owners = homes.get(home, set())
        software = next(iter(owners)) if len(owners) == 1 else ""
        # A repository snapshot date does not tell us when its introduction was published.
        overview = {
            "title": row["name"],
            "text": row["summary"],
            "url": row["url"],
            "tags": [tag for tag in row.get("tags", []) if len(tag) <= 40][:20],
        }
        for record in (overview, *row.get("records", [])):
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
            raw = json.dumps([home, item], sort_keys=True, separators=(",", ":"))
            yield hashlib.sha256(raw.encode()).hexdigest(), item


def _reserved(identities):
    # Rejection of a first submission releases its unique identity for manual correction.
    # An adapter must not silently reopen it on its next refresh.
    rejected = Revision.objects.filter(status="rejected", entry__identity=None).exclude(url="")
    reserved = {source_identity(url) for url in rejected.values_list("url", flat=True).iterator()}
    reserved.update(
        Entry.objects.filter(identity__in=identities).values_list("identity", flat=True)
    )
    return reserved


def _plan(rows, discovery):
    items = []
    seen = set()
    for key, item in _materials(rows, discovery):
        preview = {"software": "", "source_type": "core.source", "tags": [], **item, "key": key}
        adapter = legacy_adapter(discovery) if item.get("software") else None
        try:
            if adapter:
                adapter.parse(item)
            else:
                Original().run_validation(item)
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
    reserved = _reserved(seen)
    for preview, item, identity in items:
        if identity in reserved:
            preview.update(status="blocked", reason="已有记录或不可导入，请核对出处。")
        yield preview, item


def preview(rows, discovery=True):
    """Read-only. No user-provided entry IDs, revisions or payloads are accepted at POST."""
    return [info for info, _ in _plan(rows, discovery)]


def submit(user, rows, keys, discovery=True):
    """Rebuild the selection inside the site's IMMEDIATE transaction and submit once."""
    if (
        not isinstance(keys, (list, tuple))
        or not 1 <= len(keys) <= 10
        or not all(isinstance(key, str) for key in keys)
        or len(set(keys)) != len(keys)
    ):
        raise IntakeError("请勾选 1 至 10 条不重复的新资料。")
    conflict = "资料或归属已变化，请刷新预览后重新选择。"
    try:
        with transaction.atomic():
            available = {
                info["key"]: item
                for info, item in _plan(rows, discovery)
                if info["status"] == "new"
            }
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
