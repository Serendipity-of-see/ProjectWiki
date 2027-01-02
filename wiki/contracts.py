"""Check the minimum read contract before rendering a discovery provider's response."""

import re
from uuid import UUID

STATES = {"match", "candidate", "unknown", "fail"}


def _check_slug(value):
    if not isinstance(value, str) or not re.fullmatch(r"[-a-zA-Z0-9_]+", value):
        raise ValueError("Unroutable software slug")


def _check_citation(ref):
    if (
        not isinstance(ref, dict)
        or str(UUID(str(ref.get("entry_id")))) != str(ref["entry_id"])
        or type(ref.get("number")) is not int
        or ref["number"] < 1
    ):
        raise ValueError("Invalid citation")


def group_members(layout, feedback):
    """Render the input records only. Broken grouping must not hide original feedback."""
    if not isinstance(layout, (tuple, list)):
        raise TypeError("Invalid group list")
    allowed = {row.pk: row for row in feedback}
    seen = set()
    clean = []
    for name, members in layout:
        if not isinstance(name, str) or not name.strip() or not isinstance(members, (tuple, list)):
            raise ValueError("Invalid feedback group")
        keys = dict.fromkeys(row.pk for row in members)
        if keys:
            clean.append((name, [allowed[pk] for pk in keys]))
            seen.update(keys)
    if seen != allowed.keys():
        raise ValueError("Incomplete feedback layout")
    return clean


def candidates(rows):
    if not isinstance(rows, list):
        raise TypeError("Expected a candidate list")
    for row in rows:
        if (
            not isinstance(row, dict)
            or "slug" not in row
            or row.get("status") not in STATES
            or not isinstance(row.get("checks"), list)
            or not isinstance(row.get("counts"), dict)
            or not {"sources", "feedback"} <= row["counts"].keys()
        ):
            raise ValueError("Invalid discovery candidate")
        _check_slug(row["slug"])
        for check in row["checks"]:
            for ref in check["citations"]:
                _check_citation(ref)
    return rows


def results(data):
    if (
        not isinstance(data, dict)
        or not {"results", "total", "page", "pages", "relations", "unrecognized"} <= data.keys()
    ):
        raise ValueError("Incomplete discovery result")
    methods = data.get("methods", {})
    if not isinstance(methods, dict) or not all(isinstance(v, dict) for v in methods.values()):
        raise ValueError("Invalid discovery method metadata")
    for field in ("warnings", "method_notes"):
        notes = data.get(field, [])
        if not isinstance(notes, list) or not all(type(note) is str for note in notes):
            raise ValueError("Invalid discovery note")
    candidates(data["results"])
    if not isinstance(data["relations"], list) or not all(
        isinstance(rel, dict)
        and {"source", "target", "source_name", "target_name", "evidence"} <= rel.keys()
        for rel in data["relations"]
    ):
        raise ValueError("Invalid discovery relations")
    for relation in data["relations"]:
        for key in ("source", "target"):
            _check_slug(relation[key])
        _check_citation(relation["evidence"])
    return data


def detail(data, slug):
    items = results(data)["results"]
    if len(items) != 1 or items[0]["slug"] != slug:
        raise ValueError("Wrong discovery detail target")
    return data


OPINION_POLARITIES = ("positive", "negative", "neutral")


def _opinion_index(positive, negative):
    total = positive + negative
    return (positive * 100 + total // 2) // total if total else None


def _opinion_count(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f"Invalid opinion {label}")
    return value


def _opinion_text(row, name):
    value = getattr(row, name, "")
    if hasattr(value, "isoformat"):
        value = value.isoformat()
    return "" if value is None else str(value)


def opinions(data, feedback):
    """Render opinions against the input records only, with quotes traceable to text."""
    if not isinstance(data, dict):
        raise TypeError("Opinion plugin must return a dictionary")
    counts = {
        key: _opinion_count(data.get(key), key)
        for key in (
            "total",
            "unique",
            "opinion_count",
            "positive",
            "negative",
            "mixed",
            "neutral",
            "unknown",
        )
    }
    allowed = {str(row.entry_id): row for row in feedback}
    if counts["total"] != len(feedback) or not 0 < counts["unique"] <= counts["total"]:
        raise ValueError("Invalid opinion totals")
    if (
        counts["positive"]
        + counts["negative"]
        + counts["mixed"]
        + counts["neutral"]
        + counts["unknown"]
        != counts["unique"]
    ):
        raise ValueError("Inconsistent opinion categories")
    index = data.get("index")
    expected = _opinion_index(
        counts["positive"] + counts["mixed"], counts["negative"] + counts["mixed"]
    )
    if index != expected:
        raise ValueError("Invalid overall opinion index")

    groups = data.get("groups")
    features = data.get("features")
    if not isinstance(groups, list) or not isinstance(features, list):
        raise ValueError("Invalid opinion groups or features")
    clean_groups, polarities, reason_features, seen_reasons = [], set(), set(), set()
    for group in groups:
        if (
            not isinstance(group, dict)
            or group.get("polarity") not in OPINION_POLARITIES
            or group["polarity"] in polarities
        ):
            raise ValueError("Invalid opinion polarity group")
        polarity = group["polarity"]
        polarities.add(polarity)
        count = _opinion_count(group.get("count"), "group count")
        floor = (
            counts[polarity] + counts["mixed"]
            if polarity in ("positive", "negative")
            else counts["neutral"]
        )
        if not 0 < max(floor, 1) <= count <= counts["unique"]:
            raise ValueError("Invalid opinion group count")
        reasons = group.get("reasons")
        if not isinstance(reasons, list) or not reasons:
            raise ValueError("Empty opinion reason list")
        clean_reasons = []
        for reason in reasons:
            if not isinstance(reason, dict):
                raise ValueError("Invalid opinion reason")
            feature, label, refs = reason.get("feature"), reason.get("reason"), reason.get("refs")
            if (
                type(feature) is not str
                or not feature.strip()
                or len(feature) > 80
                or not feature.isprintable()
                or type(label) is not str
                or not label.strip()
                or len(label) > 120
                or not label.isprintable()
            ):
                raise ValueError("Invalid opinion feature or reason")
            key = polarity, feature, label
            if key in seen_reasons or not isinstance(refs, list) or not refs:
                raise ValueError("Duplicate or empty opinion reason")
            seen_reasons.add(key)
            reason_count = _opinion_count(reason.get("count"), "reason count")
            if not 0 < reason_count <= count or len(refs) < reason_count:
                raise ValueError("Inconsistent opinion reason count")
            clean_refs, seen_refs = [], set()
            for ref in refs:
                if not isinstance(ref, dict):
                    raise ValueError("Invalid opinion reference")
                entry_id = ref.get("entry_id")
                row = allowed.get(entry_id) if type(entry_id) is str else None
                quote = ref.get("quote")
                if (
                    row is None
                    or type(ref.get("number")) is not int
                    or ref["number"] != row.number
                    or type(quote) is not str
                    or not quote
                    or quote not in _opinion_text(row, "text")
                ):
                    raise ValueError("Untraceable opinion reference")
                citation = entry_id, row.number, quote
                if citation in seen_refs:
                    raise ValueError("Duplicate opinion reference")
                seen_refs.add(citation)
                clean_refs.append(
                    {
                        "entry_id": entry_id,
                        "number": row.number,
                        "quote": quote,
                        "title": _opinion_text(row, "title"),
                        "url": _opinion_text(row, "url"),
                        "published_at": _opinion_text(row, "published_at"),
                        "version": _opinion_text(row, "version"),
                    }
                )
            reason_features.add(feature)
            clean_reasons.append(
                dict(feature=feature, reason=label, count=reason_count, refs=clean_refs)
            )
        clean_groups.append(dict(polarity=polarity, count=count, reasons=clean_reasons))
    for polarity in OPINION_POLARITIES:
        expected_present = counts[polarity] + (counts["mixed"] if polarity != "neutral" else 0) > 0
        group = next((item for item in clean_groups if item["polarity"] == polarity), None)
        if polarity == "neutral":
            if counts["neutral"] and not group:
                raise ValueError("Missing neutral opinion group")
            if group and group["count"] < counts["neutral"]:
                raise ValueError("Inconsistent neutral opinion group")
        elif expected_present != (group is not None):
            raise ValueError("Missing or unexpected opinion group")
        elif (
            group and polarity != "neutral" and group["count"] != counts[polarity] + counts["mixed"]
        ):
            raise ValueError("Inconsistent opinion group count")

    clean_features, feature_names = [], set()
    for item in features:
        if not isinstance(item, dict):
            raise ValueError("Invalid opinion feature")
        name = item.get("feature")
        if (
            type(name) is not str
            or not name.strip()
            or len(name) > 80
            or not name.isprintable()
            or name in feature_names
        ):
            raise ValueError("Invalid or duplicate opinion feature")
        feature_names.add(name)
        positive = _opinion_count(item.get("positive"), "feature positive")
        negative = _opinion_count(item.get("negative"), "feature negative")
        neutral = _opinion_count(item.get("neutral"), "feature neutral")
        if (
            not positive + negative + neutral
            or max(positive, negative, neutral) > counts["unique"]
            or item.get("index") != _opinion_index(positive, negative)
        ):
            raise ValueError("Inconsistent opinion feature counts")
        clean_features.append(
            dict(
                feature=name,
                positive=positive,
                negative=negative,
                neutral=neutral,
                index=_opinion_index(positive, negative),
            )
        )
    if reason_features != feature_names:
        raise ValueError("Feature summary does not match reasons")

    producers = data.get("producers", [])
    if not isinstance(producers, (list, tuple)) or len(producers) > 5:
        raise ValueError("Invalid opinion producers")
    clean_producers = []
    for producer in producers:
        if (
            type(producer) is not str
            or not producer.strip()
            or len(producer) > 120
            or not producer.isprintable()
        ):
            raise ValueError("Invalid opinion producer")
        clean_producers.append(producer)
    return {
        **counts,
        "index": index,
        "groups": clean_groups,
        "features": clean_features,
        "producers": clean_producers,
    }
