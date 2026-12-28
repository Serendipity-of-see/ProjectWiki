"""Convert the v1 software API into typed revisions without exposing model fields."""

from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from .inputs import Item, PositiveInteger, Source, Text
from .models import Condition, Software


class SoftwareSource(Source):
    software = Text(max_length=100)
    source_type = serializers.ChoiceField(
        choices=["release", "proposal", "docs", "feedback", "experience"]
    )
    tags = serializers.ListField(child=Text(max_length=40), max_length=20, default=list)

    def validate(self, attrs):
        super().validate(attrs)
        if attrs["source_type"] == "experience":
            if attrs["url"]:
                raise serializers.ValidationError("站内原创无需链接，引用外站请选原始反馈。")
        elif not attrs["url"]:
            raise serializers.ValidationError("请补充可定位到具体原始记录的公开链接。")
        attrs["tags"] = sorted(set(attrs["tags"]))
        return attrs


class Claim(Item):
    software = Text(max_length=100)
    kind = serializers.ChoiceField(choices=["claim"])
    condition = Text(max_length=80)
    path = Text(max_length=80, default="default")
    verdict = serializers.ChoiceField(choices=["yes", "no", "unknown"])
    evidence = serializers.ListField(child=PositiveInteger(), allow_empty=False, max_length=20)

    def validate_evidence(self, value):
        if len(set(value)) != len(value):
            raise serializers.ValidationError("请勿重复引用同一修订。")
        return sorted(value)


def parse(data):
    source = data["kind"] == "source"
    fields = (SoftwareSource if source else Claim)().run_validation(data)
    keys = ("source_type", "tags") if source else ("condition", "path", "verdict")
    return {
        "_legacy": True,
        "type_key": "software." + fields["kind"],
        "type_version": 1,
        "entity": fields.pop("software"),
        "attributes": {key: fields.pop(key) for key in keys},
        **fields,
    }


def validate_entity(entity_id, item):
    entity = Software.objects.filter(pk=entity_id).first()
    if entity is None:
        raise ValidationError("未找到所选软件。")
    if item["kind"] == "claim":
        attrs = item["attributes"]
        if attrs["path"] not in entity.paths:
            raise ValidationError("该软件没有所选用法。")
        if not Condition.objects.filter(pk=attrs["condition"]).exists():
            raise ValidationError("未知的判断条件。")


def validate_change(current, fields):
    if current and current.attributes.keys() - {"source_type", "tags"}:
        raise ValidationError("专属字段超出本版可识别范围，请只更正公共字段。")
    if current and fields["attributes"]["source_type"] != current.attributes.get("source_type"):
        raise ValidationError("原始记录类型不能更换。")


def evidence_scope():
    return {"entry__type_key__in": ("software.source", "core.source"), "type_version": 1}


def valid_source(row):
    if row.type_version != 1 or not isinstance(row.attributes, dict):
        return False
    fields = {
        "kind": "source",
        "software": row.entry.entity_id,
        "title": row.title,
        "text": row.text,
        "version": row.version,
        "url": row.url,
        "published_at": row.published_at.isoformat() if row.published_at else None,
    }
    if row.attributes.keys() != {"source_type", "tags"}:
        return False
    validate_change(row.entry.current, {"attributes": row.attributes})
    return (
        parse(fields | row.attributes)["attributes"] == row.attributes
        and row.entry.entity is not None
        and row.entry.entity.type_key == "software"
        and row.entry.entity.type_version == 1
    )
