"""Versioned source types supplied by trusted, site-configured modules."""

import logging
import re
from dataclasses import dataclass
from importlib import import_module

from django.conf import settings
from rest_framework.exceptions import ValidationError

from .runtime import PROPAGATE

logger = logging.getLogger(__name__)
TYPE_KEY = re.compile(r"[a-z][a-z0-9_-]*(?:\.[a-z][a-z0-9_-]*)+")
FIELD_KEY = re.compile(r"[a-z][a-z0-9_]{0,39}")
INVALID_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")


def _check_label(label):
    if (
        not isinstance(label, str)
        or not label.strip()
        or len(label) > 100
        or INVALID_TEXT.search(label)
    ):
        raise ValueError("Invalid display label")


@dataclass(frozen=True)
class Attribute:
    key: str
    label: str
    max_length: int = 160
    required: bool = False

    def __post_init__(self):
        if not isinstance(self.key, str) or not FIELD_KEY.fullmatch(self.key):
            raise ValueError("Invalid attribute key")
        _check_label(self.label)
        if type(self.max_length) is not int or not 1 <= self.max_length <= 2000:
            raise ValueError("Invalid attribute length")
        if type(self.required) is not bool:
            raise ValueError("Invalid required flag")


@dataclass(frozen=True)
class EntryType:
    key: str
    version: int
    label: str
    fields: tuple[Attribute, ...] = ()

    def __post_init__(self):
        if not isinstance(self.key, str) or len(self.key) > 80 or not TYPE_KEY.fullmatch(self.key):
            raise ValueError("Invalid entry type key")
        if type(self.version) is not int or not 1 <= self.version <= 32767:
            raise ValueError("Invalid type version")
        _check_label(self.label)
        if (
            not isinstance(self.fields, tuple)
            or len(self.fields) > 20
            or not all(isinstance(field, Attribute) for field in self.fields)
            or len({field.key for field in self.fields}) != len(self.fields)
        ):
            raise ValueError("Invalid or duplicate attributes")

    def clean(self, attributes: object) -> dict[str, str]:
        """Validate a complete set of public attributes, never accepting implicit conversions."""
        if not isinstance(attributes, dict) or attributes.keys() - {f.key for f in self.fields}:
            raise ValidationError("请仅提交当前词条类型允许的专属字段。")
        clean = {}
        for field in self.fields:
            value = attributes.get(field.key, "")
            if not isinstance(value, str) or INVALID_TEXT.search(value):
                raise ValidationError(f"「{field.label}」须为单行文本。")
            value = value.strip()
            if field.required and not value:
                raise ValidationError(f"请填写「{field.label}」。")
            if len(value) > field.max_length:
                raise ValidationError(f"「{field.label}」不能超过 {field.max_length} 字。")
            if value:
                clean[field.key] = value
        return clean


CORE = EntryType("core.source", 1, "普通原始资料")


def registry() -> dict[tuple[str, int], EntryType]:
    """Look up exact versions. Ambiguous versions remain unavailable in any load order."""
    types = {(CORE.key, CORE.version): CORE}
    conflicts = set()
    for path in getattr(settings, "PROJECTWIKI_ENTRY_TYPES", ()):
        try:
            definitions = import_module(path).ENTRY_TYPES
            if not isinstance(definitions, tuple) or not all(
                isinstance(item, EntryType) and not item.key.startswith(("core.", "software."))
                for item in definitions
            ):
                raise ValueError("Invalid or reserved entry types")
        except PROPAGATE:
            raise
        except Exception:
            logger.warning("Cannot load entry types from %s", path, exc_info=True)
            continue
        for item in definitions:
            key = (item.key, item.version)
            if key in types:
                logger.warning("Conflicting entry type %s v%s disabled", *key)
                del types[key]
                conflicts.add(key)
            elif key not in conflicts:
                types[key] = item
    return types


def latest() -> dict[str, EntryType]:
    """Only new submissions default to the newest available schema."""
    result = {}
    for item in registry().values():
        if item.key not in result or item.version > result[item.key].version:
            result[item.key] = item
    return result


def clean_fields(schema, raw):
    """An unavailable validator can block a write but must not take down the queue."""
    try:
        cleaned = schema.clean(raw)
        if not isinstance(cleaned, dict) or cleaned != EntryType.clean(schema, cleaned):
            raise ValueError("Invalid provider output")
        return cleaned
    except PROPAGATE:
        raise
    except Exception as exc:
        logger.warning("Cannot validate %s v%s", schema.key, schema.version, exc_info=True)
        raise ValidationError("该类型校验器暂不可用，请稍后重试。") from exc


def legacy_adapter(discovery):
    """Only the pre-existing, flat software envelope needs a domain-specific adapter."""
    if discovery is False or "discovery" not in settings.PROJECTWIKI_PLUGINS:
        return None
    from . import software_types

    return software_types


def editable_schema(key, version, current=None):
    schema = registry().get((key, version))
    if current and schema:
        known = {field.key for field in schema.fields}
        if not isinstance(current.attributes, dict) or current.attributes.keys() - known:
            return None
    return schema


def valid_attributes(row, discovery):
    key = row.entry.type_key
    if key == "software.source":
        adapter = legacy_adapter(discovery)
        return bool(adapter and adapter.valid_source(row))
    schema = editable_schema(key, row.type_version, row.entry.current)
    return bool(schema and row.url and clean_fields(schema, row.attributes) == row.attributes)


def fingerprint_fields(entry, content):
    # Match the exact flat v0.2 representation, even for corrections without the provider.
    if entry.type_key in ("software.source", "software.claim") and content["type_version"] == 1:
        common = {k: v for k, v in content.items() if k not in {"type_version", "attributes"}}
        return common | content["attributes"]
    return content
