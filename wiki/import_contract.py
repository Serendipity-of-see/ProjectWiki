"""Shared v1 snapshot format for adapters, administrative refresh and submission."""

import json
from datetime import date
from pathlib import Path

from django.conf import settings
from rest_framework import serializers

from .inputs import Source, Text
from .thread_meta import validate_thread

MAX_BYTES = 1024 * 1024


class Record(Source):
    source_type = serializers.ChoiceField(choices=["docs", "feedback", "release"], default="docs")
    tags = serializers.ListField(child=Text(max_length=40), max_length=20, default=list)


def _record(raw):
    if not isinstance(raw, dict) or raw.keys() & {"kind", "object_id", "base"}:
        raise ValueError("只接受新原始资料")
    payload = {**raw, "kind": "source"}
    payload.pop("thread", None)
    item = Record(data=payload)
    if not item.is_valid() or not item.validated_data["url"].startswith("https://"):
        raise ValueError("原始资料字段或公开链接无效")
    data = dict(item.data)
    data.pop("kind")
    if "thread" in raw:
        data["thread"] = validate_thread(raw["thread"], data["url"])
    return data


def read_json(path):
    if not path.is_file():
        raise ValueError("需要 JSON 文件")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("清单超过 1 MiB")
    return json.loads(data.decode("utf-8-sig"))


def snapshot_file(key):
    path = settings.LOCAL / f"external-{key}.json"
    if not path.exists():
        path = Path(__file__).with_name(f"external_{key}.json")
    return read_json(path)


def _text(value, limit):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or not value.isprintable()
    ):
        raise ValueError("字段为空、过长或包含控制字符")
    return value.strip()


def checked(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise ValueError("每个来源需要 1 至 500 个项目")
    clean = []
    total = len(rows)
    for row in rows:
        if not isinstance(row, dict) or row.keys() - {
            "name",
            "summary",
            "url",
            "tags",
            "updated_at",
            "records",
        }:
            raise ValueError("清单字段不符合约定")
        url = _text(row["url"], 1000)
        source = Source()
        try:
            source.validate_url(source.fields["url"].run_validation(url))
        except serializers.ValidationError as exc:
            raise ValueError("需要公开项目链接") from exc
        if not url.startswith("https://"):
            raise ValueError("项目链接不能包含凭据或反斜杠")
        tags = row.get("tags", [])
        if not isinstance(tags, list) or len(tags) > 32:
            raise ValueError("标签格式无效")
        stamp = row.get("updated_at", "")
        records = row.get("records", [])
        if not isinstance(records, list) or total + len(records) > 1000:
            raise ValueError("每个来源最多提供 1000 条项目及原始资料")
        total += len(records)
        clean.append(
            {
                "name": _text(row["name"], 160),
                "url": url,
                "summary": _text(row["summary"], 600),
                "tags": [_text(tag, 64) for tag in tags],
                "updated_at": date.fromisoformat(stamp).isoformat() if stamp != "" else "",
                "records": [_record(item) for item in records],
            }
        )
    return clean
