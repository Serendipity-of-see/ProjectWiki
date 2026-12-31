"""Assemble a read-only page from the discovery snapshot and cite exact source revisions."""

from dataclasses import replace
from urllib.parse import urlsplit
from uuid import UUID

from django.conf import settings
from django.core import signing

from . import contracts, follow_up, preferences, research_extensions, runtime
from .discovery import selection
from .discovery.methods import choices_for
from .discovery.projection import citation

SALT = "projectwiki.research.v1"
MAX_AGE = 30 * 86400
MAX_SOURCES = 8
FEEDBACK = {"feedback", "experience"}


def previous(token):
    if not token:
        return {}
    if len(token) > 3800:
        raise signing.BadSignature
    return signing.loads(token, salt=SALT, max_age=MAX_AGE)


def _validate_page(page):
    for item in contracts.results(page)["results"]:
        if not all(isinstance(item.get(k), str) for k in ("name", "reason", "path_label", "path")):
            raise ValueError("Incomplete research candidate")
        if not isinstance(item.get("alternatives"), list) or not all(
            isinstance(check.get(k), str) and isinstance(check.get("required"), bool)
            for check in item["checks"]
            for k in ("label", "verdict", "key")
        ):
            raise ValueError("Incomplete candidate checks")
    for link in page["relations"]:
        if link.get("id") and str(UUID(str(link["id"]))) != str(link["id"]):
            raise ValueError("Invalid relation id")
    return page


def _validate_summary(result, feedback):
    signals, threads = result
    allowed = {row.entry_id for row in feedback}
    if not isinstance(signals, dict) or len(signals) > 24 or not isinstance(threads, (tuple, list)):
        raise ValueError("Invalid feedback summary")
    for label, ids in signals.items():
        if (
            not isinstance(label, str)
            or not label.strip()
            or len(label) > 60
            or not isinstance(ids, (tuple, list))
            or not ids
            or not set(ids) <= allowed
            or len(ids) != len(set(ids))
        ):
            raise ValueError("Unknown feedback reference")
    if any(not isinstance(ids, (tuple, list)) or not ids for ids in threads):
        raise ValueError("Invalid thread")
    refs = [key for thread in threads for key in thread]
    if set(refs) != allowed or len(refs) != len(allowed):
        raise ValueError("Incomplete or duplicate thread assignment")
    return signals, threads


def _source(row, known, compact):
    old = known.get(row.entry_id)
    state = "new" if old is None else "unchanged" if old == row.number else "changed"
    data = {
        **citation(row),
        "kind": row.source_type or "source",
        "published_at": row.published_at,
        "state": state,
        "tags": list(row.tags),
        "domain": urlsplit(row.url).hostname or "站内",
    }
    if not compact or state != "unchanged":
        data["text"] = row.text[:600]
        data["truncated"] = len(row.text) > 600
    return data


def _gaps(item, feedback, complete, signals, threads):
    gaps = [check["label"] for check in item["checks"] if check["verdict"] == "unknown"]
    if not complete:
        gaps.append("本页仅摘选部分资料，请到软件详情核对其余原文。")
    if not feedback:
        gaps.append("缺少实际使用反馈，先找部署经历和放弃原因。")
    else:
        issues = set(signals.get("遇到问题", ()))
        followups = set(signals.get("后续回访", ()))
        for thread in threads:
            if issues.intersection(thread) and not followups.intersection(thread):
                example = next(s for s in feedback if s.entry_id in issues and s.entry_id in thread)
                gaps.append(f"「{example.title}」所在讨论，本页未见回访标记，需补查后续处理。")
                break
        if not any("持续使用" in row.tags for row in feedback):
            gaps.append("未标出持续使用记录，优先核对使用时长与后续回访。")
        if any(not row.version for row in feedback):
            gaps.append("有反馈未注明版本，需确认当前版本和设备是否仍适用。")
    return gaps


def _select(sources, checks):
    # Required decisions outrank preferences, even for older sources.
    ordered = sorted(sources, key=lambda s: (s.published_at, s.revision_id), reverse=True)
    index = {s.entry_id: s for s in ordered}
    picked = {}
    for check in sorted(checks, key=lambda c: not c.get("required")):
        for ref in check["citations"]:
            key = ref["entry_id"]
            if key in index and index[key].number == ref["number"]:
                picked[key] = index[key]
    docs = [s for s in ordered if s.source_type not in FEEDBACK]
    feedback = [s for s in ordered if s.source_type in FEEDBACK]
    for source in (*docs[:2], *feedback, *docs[2:]):
        picked.setdefault(source.entry_id, source)
    chosen = list(picked.values())[:MAX_SOURCES]
    return (
        [s for s in chosen if s.source_type in FEEDBACK],
        [s for s in chosen if s.source_type not in FEEDBACK],
    )


def _candidate(request, item, product, grouped, known, compact):
    picked, docs = _select(product.sources, item["checks"])
    signals, threads = {}, [[s.entry_id] for s in picked]
    if grouped and picked:
        result = runtime.call(
            request,
            "research",
            "summarize",
            tuple(picked),
            validate=lambda value: _validate_summary(value, picked),
        )
        if result is not None:
            signals, threads = result
    fields = (
        "slug",
        "name",
        "status",
        "path",
        "path_label",
        "checks",
        "alternatives",
        "reason",
        "counts",
    )
    sources = [_source(s, known, compact) for s in (*picked, *docs)]
    return (
        {
            **{key: item[key] for key in fields},
            "homepage": product.homepage,
            "summary": product.summary,
            "signals": signals,
            "topics": research_extensions.topics(request, picked) if grouped and picked else [],
            "threads": threads,
            "documents": [s.entry_id for s in docs],
            "gaps": _gaps(
                item,
                [s for s in product.sources if s.source_type in FEEDBACK],
                len(sources) == len(product.sources),
                signals,
                threads,
            ),
        },
        sources,
        picked,
    )


def pipeline_for(request):
    defaults = {}
    if settings.PROJECTWIKI_METHOD_DEFAULTS.get(
        "retrieval"
    ) == "default" and "needs" in choices_for("retrieval"):
        defaults["retrieval"] = "needs"
    return runtime.discovery_pipeline(request, defaults=defaults)


def report(request, query, known, *, compact=False, review_hits=None):
    query = dict(query)
    target = query.pop("target_version", "")
    if "research" not in runtime.active(request):
        return None
    if getattr(runtime.active(request)["discovery"], "METHOD_API", None) != 1:
        return None
    pipeline = pipeline_for(request)
    by_slug = {p.slug: p for p in pipeline.data.products}
    if target and "coverage" in runtime.active(request):
        pipeline.data = replace(
            pipeline.data,
            products=tuple(
                research_extensions.scoped(request, p, target) for p in by_slug.values()
            ),
        )
    page = runtime.call(request, "discovery", "search", validate=_validate_page, **query)
    if page is None:
        return None
    external = research_extensions.leads(request, query, pipeline.data.products)
    grouped = (
        "grouping" in runtime.active(request) and preferences.current(request)["grouping"] != "off"
    )
    results, evidence = [], {}
    feedback = []
    routes = follow_up.routes(request, by_slug.values())
    for item in page["results"]:
        product = by_slug.get(item["slug"])
        if product is None:
            continue
        row, sources, picked = _candidate(request, item, product, grouped, known, compact)
        feedback.extend(picked)
        research_extensions.assess(request, product, row, sources, target, memo=pipeline.round_memo)
        if review_hits is not None and target:
            research_extensions.review_local(
                request, product, row, target, pipeline.data.conditions, review_hits
            )
        row["follow_up"] = follow_up.plan(row, routes.get(product.slug))
        row["matched"] = pipeline.hints(product, query["q"])
        results.append(row)
        evidence.update((ref["entry_id"], ref) for ref in sources)
    warnings = page.get("warnings", []) + selection.warnings(request)
    if rules := runtime.active(request).get("analysis"):
        from .agent_analysis import annotate

        warnings.extend(annotate(rules, feedback, evidence, memo=pipeline.round_memo))
    for option in runtime.resolve(request)[1]:
        if option["key"] in {"coverage", "community", "external"} and option["state"] == "加载失败":
            warnings.append(f"{option['slot'].title}不可用，请核对原始资料。")
    if target and "coverage" not in runtime.active(request):
        warnings.append("版本判断未生效，请手动核查。")
    if "research" not in runtime.active(request):
        warnings.append("反馈聚合失败，未处理的反馈逐条列出。")
    elif not grouped:
        warnings.append("反馈分组已关闭，以下反馈逐条展示。")
    revisions = {key: row["number"] for key, row in evidence.items()}
    return {
        "mode": "research",
        "target_version": target,
        "external": external,
        "site": request.build_absolute_uri("/").rstrip("/"),
        "checkpoint": signing.dumps(revisions, salt=SALT, compress=True),
        "results": results,
        "evidence": list(evidence.values()),
        "warnings": warnings,
        **{
            key: page.get(key)
            for key in (
                "methods",
                "method_notes",
                "preset",
                "total",
                "page",
                "pages",
                "relations",
                "unrecognized",
            )
        },
    }
