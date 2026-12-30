"""Build API rows from validated decisions. Plugins never supply citation metadata."""

from datetime import datetime

from .types import Decision, Product, Requirement, rank, status_for


def citation(row):
    checked = row.checked_at
    return {
        "entry_id": str(row.entry_id),
        "number": row.number,
        "title": row.title,
        "url": row.url,
        "version": row.version,
        "checked_at": checked.isoformat() if isinstance(checked, datetime) else checked or None,
    }


def _check(term, finding, claims):
    evidence = {
        source.entry_id: source for key in finding.claims for source in claims[key].evidence
    }
    return {
        "key": term.key,
        "label": term.label,
        "required": term.required,
        "known": term.known,
        "verdict": finding.verdict,
        "reason": finding.reason,
        "claims": list(finding.claims),
        "evidence": list(evidence),
        "citations": [citation(row) for row in evidence.values()],
    }


def _path(decision, label, requirements, claims):
    status = status_for(decision, requirements)
    checks = [
        _check(term, finding, claims)
        for term, finding in zip(requirements, decision.checks, strict=True)
    ]
    required = [check for check in checks if check["required"]]
    if status == "unknown" and decision.disjoint:
        reason = "不同版本分别满足部分条件，尚未确认同一版本能同时满足。"
    elif status in {"fail", "unknown"}:
        verdict = "no" if status == "fail" else "unknown"
        first = next(item for item in required if item["verdict"] == verdict)
        reason = f"{first['label']}。{first['reason']}"
    elif status == "match":
        scope = f"（版本 {decision.version}）" if decision.version else ""
        reason = f"{label}{scope}满足全部 {len(required)} 项必须条件。"
    else:
        reason = label
    return {
        "path": decision.path,
        "path_label": label,
        "checks": checks,
        "status": status,
        "reason": reason,
    }


def candidate(
    product: Product,
    requirements: tuple[Requirement, ...],
    decisions: tuple[Decision, ...],
    score: int,
    category: str,
    counts: dict | None,
):
    claims = {row.entry_id: row for row in product.claims}
    labels = dict(product.paths)

    def priority(decision):
        return rank(status_for(decision, requirements), decision.checks, requirements)

    ordered = sorted(decisions, key=priority)
    paths = [_path(d, labels[d.path], requirements, claims) for d in ordered]
    result = {
        "slug": product.slug,
        "name": product.name,
        "category": category,
        "summary": product.summary,
        **paths[0],
        "alternatives": paths[1:],
        "claims": [
            {
                "entry_id": row.entry_id,
                "number": row.number,
                "author": row.author,
                "condition": row.condition,
                "path": row.path,
                "verdict": row.verdict,
                "text": row.text,
                "version": row.version,
                "citations": [citation(source) for source in row.evidence],
            }
            for row in product.claims
        ],
        "new_sources": list(product.new_sources),
        "counts": dict(counts) if counts is not None else {"sources": None, "feedback": None},
    }
    coverage = len({row.condition for row in product.claims})
    return (*priority(ordered[0]), -score, -coverage, product.slug), result
