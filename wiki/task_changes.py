"""Compare two displayed research pages, independently of the reusable memo cache."""

from django.utils import timezone

from . import excluded_watch


def references(page):
    refs = {ref["entry_id"]: ref for ref in page.get("evidence", [])}
    for row in page.get("results", []):
        for step in row["follow_up"]:
            for ref in step.get("review_sources", []):
                refs.setdefault(ref["entry_id"], ref)
    return refs


def capture(report, dataset, excluded, items, versions):
    page = report or {}
    refs = references(page)
    shown = {row["slug"] for row in page.get("results", [])}
    partial = any(
        s.entry_id not in refs
        for product in dataset.products
        if product.slug in shown
        for s in product.sources
    )
    decisions = []
    for row in page.get("results", []):
        actions = {step["key"]: step["action"] for step in row["follow_up"]}
        for check in row["checks"]:
            decisions.append(
                [
                    row["slug"],
                    row["path"],
                    check["key"],
                    check["verdict"],
                    actions.get(check["key"], "unknown"),
                ]
            )
    return {
        "evidence": {pk: ref["number"] for pk, ref in refs.items()},
        "decisions": decisions,
        "watch": excluded_watch.capture(dataset, excluded, items, versions),
        "partial": partial or (page.get("pages") or 0) > 1,
    }


def _directions(baseline):
    return {
        (slug, path, key): dict(verdict=verdict, action=action)
        for slug, path, key, verdict, action in baseline["decisions"]
    }


def compare(previous, current, version):
    delta = dict(
        version=version,
        comparable=False,
        evidence=[],
        missing=0,
        decisions=[],
        reconsider=[],
        incomplete=True,
    )
    if previous is None or current is None:
        return delta
    old = previous["evidence"]
    new = current["evidence"]
    delta["comparable"] = True
    delta["evidence"] = [
        dict(entry_id=pk, number=n, previous=old.get(pk, 0))
        for pk, n in new.items()
        if old.get(pk) != n
    ]
    delta["missing"] = len(old.keys() - new.keys())
    before, after = _directions(previous), _directions(current)
    delta["decisions"] = _transitions(before, after)
    delta["reconsider"], limited = excluded_watch.compare(previous["watch"], current["watch"])
    delta["incomplete"] = (
        limited or previous["partial"] or current["partial"] or before.keys() != after.keys()
    )
    return delta


def _transitions(before, after):
    changes = []
    for identity, value in after.items():
        if identity in before and before[identity] != value:
            slug, path, key = identity
            changes.append(
                dict(slug=slug, path=path, key=key, before=before[identity], after=value)
            )
    return changes


def _conditions(snapshot):
    return {("必须" if i["required"] else "偏好") + " · " + i["label"] for i in snapshot["items"]}


def journal(old, new, version):
    """Keep only explicit saves on this task. Never inherit history via a round token."""
    prior = old or {"items": [], "excluded": []}
    event = dict(version=version, saved=timezone.now().isoformat(timespec="seconds"))
    if (
        prior.get("baseline")
        and new.get("baseline")
        and all(prior[key] == new[key] for key in ("items", "candidate", "target_version"))
    ):
        changes = _transitions(_directions(prior["baseline"]), _directions(new["baseline"]))
        event["decisions"] = changes[:16]
        event["partial"] = len(changes) > 16
    for name, before, after in (
        ("conditions", _conditions(prior), _conditions(new)),
        ("excluded", set(prior["excluded"]), set(new["excluded"])),
    ):
        event[name + "_added"] = sorted(after - before)[:16]
        event[name + "_removed"] = sorted(before - after)[:16]
        if len(after - before) > 16 or len(before - after) > 16:
            event["partial"] = True
    return [event, *prior.get("journal", [])[:11]]
