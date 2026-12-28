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
