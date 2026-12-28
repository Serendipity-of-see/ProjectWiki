"""Trusted grouping methods. Only public metadata crosses the callable boundary."""

import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.conf import settings
from django.utils.module_loading import import_string

from .preferences import GROUPERS
from .runtime import PROPAGATE
from .visibility import _current

PLUGIN_API = 1
SCOPE = {"coverage": "当前全部公开反馈", "unit": "原始词条", "schema": 1}
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Feedback:
    id: str
    number: int
    source: str
    tags: tuple[str, ...]


def by_source(records):
    result = defaultdict(list)
    for record in records:
        result[record.source or "站内反馈"].append(record.id)
    return dict(result)


def by_feature(records):
    result = defaultdict(list)
    for record in records:
        for tag in record.tags:
            try:
                name = clean_name(tag)
            except ValueError:
                # Ignore one legacy label; _resolve retains records without a valid tag.
                continue
            result[name].append(record.id)
    return dict(result)


by_source.api_version = by_feature.api_version = 1
by_source.producer_id = "wiki.by_source"
by_feature.producer_id = "wiki.by_feature"
by_source.algorithm_version = by_feature.algorithm_version = "1.0.0"


def provider(choice):
    path = GROUPERS[choice]["provider"]
    if path is None:
        path = getattr(settings, "FEEDBACK_GROUPER", "")
    if not path:
        return None
    method = import_string(path)
    version = getattr(method, "api_version", None)
    if not callable(method) or type(version) is not int or version != PLUGIN_API:
        raise ValueError("反馈分组插件版本不兼容")
    return method


def identity(method):
    """Legacy methods remain available for display only."""
    name = getattr(method, "producer_id", None)
    version = getattr(method, "algorithm_version", None)
    if (
        type(name) is str
        and 0 < len(name) <= 120
        and name != "manual"
        and type(version) is str
        and 0 < len(version) <= 80
        and re.fullmatch(r"[\w.+:-]+", name)
        and re.fullmatch(r"[\w.+:-]+", version)
    ):
        return name, version
    return None


def clean_name(value):
    if type(value) is not str or not value.isprintable() or not 1 <= len(value.strip()) <= 255:
        raise ValueError("组名须为 1 至 255 个可显示字符。")
    return value.strip()


def _resolve(layout, visible, *, complete=False):
    if type(layout) is not dict:
        raise TypeError("分组插件须返回名称到成员列表的映射")
    result, seen = {}, set()
    for label, ids in layout.items():
        name = clean_name(label)
        if name in result or type(ids) is not list or any(type(key) is not str for key in ids):
            raise ValueError("反馈分组格式不正确")
        # Repeat membership across groups is allowed. Unknown IDs invalidate the output.
        members = [visible[key] for key in dict.fromkeys(ids)]
        if members:
            result[name] = members
            seen.update(ids)
    missing = [row for key, row in visible.items() if key not in seen]
    if missing:
        if complete:
            raise ValueError("已存分组未覆盖全部输入。")
        result.setdefault("未分组", []).extend(missing)
    return list(result.items())


def restore(payload, visible):
    """A stored layout never supplies its own feedback records or their current text."""
    groups = payload["groups"]
    layout = {group["name"]: group["members"] for group in groups}
    if len(layout) != len(groups):
        raise ValueError("已存分组有重名。")
    return _resolve(layout, visible, complete=True)


def _stored(visible, producer, version):
    from . import artifacts

    first = next(iter(visible.values()))
    saved = artifacts.head(first.entry.entity_id, "feedback.groups", producer)
    if (
        saved
        and saved.algorithm_version == version
        and saved.scope == SCOPE
        and saved.collection == "software.feedback"
        and {row.pk for row in visible.values()} == set(saved.inputs.values_list("pk", flat=True))
        and artifacts.usable(saved)
    ):
        return restore(saved.payload, visible)
    return None


def arrange(method, visible):
    if info := identity(method):
        saved = _stored(visible, *info)
        if saved is not None:
            return saved
    records = tuple(
        Feedback(
            key, row.number, urlsplit(row.url).hostname or "", tuple(row.attributes.get("tags", []))
        )
        for key, row in visible.items()
    )
    return _resolve(method(records), visible)


def groups(revisions, choice="default"):
    """Read a matching snapshot or compute a temporary layout, never write during GET."""
    visible = {
        str(row.entry_id): row
        for row in revisions
        if _current(row)
        and row.entry.kind == "source"
        and row.entry.type_key == "software.source"
        and row.type_version == 1
        and row.attributes.get("source_type") in ("feedback", "experience")
    }
    if not visible:
        return []
    try:
        method = provider(choice)
        if method is not None:
            return arrange(method, visible)
    except PROPAGATE:
        raise
    except Exception:
        logger.warning("反馈分组失败，已回退到基础列表。", exc_info=True)
    return [("全部反馈", list(visible.values()))]
