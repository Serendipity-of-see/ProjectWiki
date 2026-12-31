"""Check optional research output against the public snapshot before displaying it."""

from copy import deepcopy
from dataclasses import replace
from urllib.parse import urlsplit

from django.core.validators import URLValidator

from . import children, runtime
from .coverage_policy import ISSUES, UNPINNED
from .discovery.projection import citation
from .discovery.types import normalize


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


def review_local(request, product, row, target, terms, hits):
    """Unincorporated wording can prompt review, never prove a claim or authorize search."""
    if not row["coverage"]:
        return
    words = {
        term.key: tuple(normalize(v) for v in (term.label, *term.aliases) if v.strip())
        for term in terms
    }
    for step, check in zip(row["coverage"], row["checks"], strict=True):
        if step["action"] not in {"search", "stop"}:
            continue
        matches = []
        for source in product.sources:
            if (
                source.entry_id in step["evidence"]
                or source.source_type not in {"feedback", "experience"}
                or source.version.strip() != target.strip()
                or (step["action"] == "stop" and not ISSUES.intersection(source.tags))
            ):
                continue
            body = normalize(f"{source.title} {source.text}")
            if (
                any(word in body for word in words.get(step["key"], ()))
                and applicability(request, source.version, target) == "exact"
            ):
                matches.append(source)
        if matches:
            if (
                step["action"] == "stop"
                and check["required"]
                and row["status"] in {"match", "fail"}
            ):
                row.update(
                    status="unknown", reason="同版本还有未纳入判断的问题反馈，请先核对原文。"
                )
            matches.sort(key=lambda src: src.revision_id not in hits)
            step.update(
                action="review",
                need="review",
                state="recheck",
                reason="同版本反馈提到此功能，尚未纳入判断。请先核对原文。",
                review_sources=[citation(source) for source in matches[:5]],
            )


def _action(item, check, target):
    """Legacy policies provide advice only. A gap alone never authorizes search."""
    state = item["state"]
    if "action" not in item and "need" not in item:
        return ("stop", "covered") if state == "enough" else ("review", "review")
    action, need = item["action"], item["need"]
    if state == "enough" and (action, need) == ("stop", "covered"):
        return action, need
    if state != "enough" and (action, need) == ("review", "review"):
        return action, need
    if action != "search" or target.strip().casefold() in UNPINNED or not check.get("known", True):
        raise ValueError("Unsupported scope for search")
    if (state, need) in {("gap", "missing"), ("recheck", "version")} or (
        state == "gap"
        and (check["verdict"], need)
        in {("yes", "continued"), ("unknown", "continued"), ("no", "failure")}
    ):
        return action, need
    raise ValueError("Invalid research action")


def assess(request, product, row, sources, target, *, memo=None):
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
                target.strip().casefold() in UNPINNED
                or not check.get("known", True)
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
            action, need = _action(item, check, target)
            # Keep unincorporated reports distinct from the verdict's citations.
            review_sources = []
            if action == "review" and check.get("known", True):
                review_sources = [
                    citation(s)
                    for s in current.values()
                    if s.entry_id not in refs
                    and s.source_type in {"experience", "feedback"}
                    and {check["key"], check["label"]}.intersection(s.tags)
                    and scopes[s.entry_id] in {"exact", "unknown", "unspecified"}
                ]
                review_sources.sort(key=lambda ref: scopes[ref["entry_id"]] != "exact")
            clean.append(
                {
                    "review_sources": review_sources[:5],
                    "action": action,
                    "need": need,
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
    provider = runtime.active(request).get("coverage")
    kwargs = (
        {"memo": memo.for_provider(provider)}
        if memo is not None and getattr(provider, "ROUND_API", None) == 1
        else {}
    )
    advice = runtime.call(
        request,
        "coverage",
        "evaluate",
        product,
        deepcopy(checks),
        target,
        row["path"],
        validate=validate,
        **kwargs,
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
