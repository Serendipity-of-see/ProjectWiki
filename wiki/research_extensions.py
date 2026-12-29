"""Check optional research output against the public snapshot before displaying it."""

from copy import deepcopy
from dataclasses import replace
from urllib.parse import urlsplit

from django.core.validators import URLValidator

from . import children, runtime


def leads(request, query, products):
    if query["candidates"] or query["page"] != 1 or not query["q"].strip():
        return []
    slugs = {p.slug for p in products}
    validate_url = URLValidator(schemes=["https"])

    def validate(rows):
        if not isinstance(rows, list) or len(rows) > 12:
            raise ValueError("Invalid external projects")
        clean = []
        for row in rows:
            fields = ("name", "url", "origin", "summary", "slug")
            if not all(isinstance(row[k], str) for k in fields):
                raise ValueError("Invalid external fields")
            validate_url(row["url"])
            if urlsplit(row["url"]).username is not None or (
                row["slug"] and row["slug"] not in slugs
            ):
                raise ValueError("Invalid external link")
            clean.append(
                {**{k: row[k] for k in fields}, "updated_at": str(row.get("updated_at", ""))}
            )
        return clean

    provider = runtime.active(request).get("external")
    options = (
        {"adapters": children.active("external", request)}
        if getattr(provider, "CHILD_API", None)
        else {}
    )
    return (
        runtime.call(
            request, "external", "discover", query["q"], products, validate=validate, **options
        )
        or []
    )


def topics(request, feedback):
    allowed = {s.entry_id: urlsplit(s.url).hostname for s in feedback}

    def validate(rows):
        clean = []
        for row in rows:
            title, groups = row["topic"], row["groups"]
            if (
                not isinstance(title, str)
                or not title.strip()
                or not isinstance(groups, list)
                or not groups
            ):
                raise ValueError("Invalid feedback topic")
            if not all(isinstance(group, list) and group for group in groups):
                raise ValueError("Invalid discussion group")
            ids = [key for group in groups for key in group]
            if len(ids) != len(set(ids)):
                raise ValueError("Repeated feedback")
            hosts = sorted({allowed[key] for key in ids} - {None})
            clean.append({"topic": title, "groups": groups, "communities": hosts})
        return clean

    return runtime.call(request, "community", "aggregate", tuple(feedback), validate=validate) or []


def applicability(request, version, target):
    if not target:
        return "unspecified"

    def validate(value):
        if value not in {"exact", "unknown", "different", "unspecified"}:
            raise ValueError("Invalid version applicability")
        return value

    return runtime.call(request, "coverage", "applicability", version, target, validate=validate)


def scoped(request, product, target):
    """Only filter judgment inputs. Keep historical feedback and check conflicts separately."""
    return replace(
        product,
        claims=tuple(
            c
            for c in product.claims
            if applicability(request, c.scope or "", target) != "different"
        ),
    )


def assess(request, product, row, sources, target):
    """Never promote a historical verdict when the applicable evidence is missing."""
    checks = row["checks"]
    current = {s.entry_id: s for s in product.sources}
    scopes = {k: applicability(request, s.version, target) for k, s in current.items()}

    def validate(rows):
        clean = []
        for item, check in zip(rows, checks, strict=True):
            state, reason, refs = item["state"], item["reason"], item["evidence"]
            if item["key"] != check["key"] or state not in {"enough", "gap", "recheck"}:
                raise ValueError("Unexpected assessment")
            cited = {ref["entry_id"]: ref for ref in check["citations"]}
            if (
                not isinstance(reason, str)
                or not reason.strip()
                or not isinstance(refs, list)
                or not set(refs) <= cited.keys()
            ):
                raise ValueError("Unsupported assessment")
            if state == "enough" and (
                not target
                or not refs
                or check["verdict"] not in {"yes", "no"}
                or set(refs) != set(cited)
                or any(
                    current[k].number != cited[k]["number"]
                    or current[k].version.strip() != target.strip()
                    or scopes[k] != "exact"
                    for k in refs
                )
            ):
                raise ValueError("No evidence to pause")
            clean.append(
                {
                    "key": item["key"],
                    "label": check["label"],
                    "state": state,
                    "reason": reason,
                    "evidence": refs,
                }
            )
        return clean

    for source in sources:
        source["applicability"] = scopes[source["entry_id"]]
    advice = runtime.call(
        request,
        "coverage",
        "evaluate",
        product,
        deepcopy(checks),
        target,
        row["path"],
        validate=validate,
    )
    row["coverage"] = advice or []
    uncertain = not advice or any(
        c["required"] and a["state"] != "enough" for c, a in zip(checks, advice, strict=True)
    )
    if row["status"] == "fail" and row["alternatives"]:
        uncertain = True
    if target and row["status"] in {"match", "fail"} and uncertain:
        row["status"] = "unknown"
        row["reason"] = "现有判断不足以确认目标版本。下列原始判断和其他用法仅供对照。"
