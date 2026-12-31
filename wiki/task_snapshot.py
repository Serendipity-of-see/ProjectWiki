"""JSON-only private baselines. Persist known provider shapes, not whole reports."""

import json

from django.conf import settings
from rest_framework.exceptions import ValidationError

from .discovery.types import Finding

SCHEMA = 1
MAX_BYTES = 2 * 1024 * 1024
FIELDS = (
    "baseline",
    "excluded_versions",
    "items",
    "candidate",
    "target_version",
    "candidates",
    "excluded",
    "known",
)


def _encode(key, value, provider):
    stage = key[0]
    if (
        stage == "finding"
        and provider
        and provider[:2]
        in (
            ("wiki.discovery.decisions", "decide"),
            ("wiki.discovery.decisions", "corroborated"),
        )
        and isinstance(value, Finding)
        # An unknown vote with citations can also contain an author's text.
        and not (value.verdict == "unknown" and value.claims)
    ):
        return dict(
            key=value.key,
            verdict=value.verdict,
            claims=list(value.claims),
            reason=value.reason if value.verdict == "unknown" else "",
        )
    if stage == "coverage" and provider and provider[1] == "wiki.coverage_policy":
        return value
    if stage == "classify" and provider is None:
        return {"labels": value["labels"]}
    return None


def freeze(state):
    data = {k: state[k] for k in FIELDS if k in state}
    data.update(schema=SCHEMA, build=settings.PROJECTWIKI_VERSION, cells=[])
    for key, (digest, value, provider) in state["cells"].items():
        encoded = _encode(key, value, provider)
        if encoded is not None:
            data["cells"].append([list(key), digest, encoded, provider])
    return bounded(data)


def bounded(data):
    if len(json.dumps(data, ensure_ascii=False).encode()) > MAX_BYTES:
        data["cells"] = []
        if len(json.dumps(data, ensure_ascii=False).encode()) > MAX_BYTES:
            raise ValidationError("任务过大，请缩小候选范围后再保存。")
    return data


def thaw(data):
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValidationError("任务格式不兼容，请重新调研。")
    state = {k: data[k] for k in FIELDS if k in data}
    cells = state["cells"] = {}
    if data.get("build") == settings.PROJECTWIKI_VERSION:
        for key, digest, value, provider in data["cells"]:
            if key[0] == "finding":
                value = Finding(
                    value["key"], value["verdict"], value["reason"], tuple(value["claims"])
                )
            cells[tuple(key)] = (digest, value, tuple(provider) if provider else None)
    return state
