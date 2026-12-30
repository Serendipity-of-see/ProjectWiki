"""Public search projections. Rebuild these from primary data even on a cache hit."""

import re
from collections import defaultdict
from uuid import UUID

from django.conf import settings
from django.db.models import F, Prefetch
from django.urls import reverse

from . import analysis_artifacts, artifact_graph, feedback_artifacts, visibility
from .models import Artifact, Condition, Revision, Software

KINDS = ("software", "condition", "feedback", "artifact")
VERSION = 1


def _revisions(claim=False):
    rows = Revision.objects.filter(
        entry__entity__type_key="software",
        entry__entity__type_version=1,
        entry__visible=True,
        entry__simulated=False,
        entry__current_id=F("pk"),
        status="published",
        type_version=1,
    )
    if claim:
        return rows.filter(entry__kind="claim", entry__type_key="software.claim", trusted=True)
    collection = feedback_artifacts.COLLECTION
    filters = settings.PROJECTWIKI_INPUT_COLLECTIONS.get(collection)
    if filters is None:
        return rows.none()
    return (
        rows.filter(entry__kind="source", checked_at__isnull=False)
        .filter(**settings.PROJECTWIKI_COLLECTION_LIMITS[collection])
        .filter(**filters)
    )


def _artifacts():
    return Artifact.objects.filter(
        kind__in=(
            *analysis_artifacts.KINDS.values(),
            feedback_artifacts.GROUPS,
            feedback_artifacts.COUNTS,
        ),
        entity__type_key="software",
        entity__type_version=1,
        withdrawn_at=None,
        stale_at=None,
        superseded_at=None,
    )


def pages(kind, size):
    sources = {
        "software": [(Software.objects.all(), "")],
        "condition": [(Condition.objects.all(), "")],
        "feedback": [(_revisions(), "")],
        "artifact": [(_revisions(True), "claim-"), (_artifacts(), "")],
    }
    for query, prefix in sources[kind]:
        keys = query.order_by("pk").values_list("pk", flat=True)
        batch = list(keys[:size])
        while batch:
            for key in batch:
                yield prefix + str(key)
            batch = list(keys.filter(pk__gt=batch[-1])[:size])


def _row(kind, pk, title, excerpt, href, software="", inputs=(), producer="", extra=""):
    text = " ".join(f"{title} {excerpt} {software} {extra}".split())
    return dict(
        kind=kind,
        id=str(pk),
        title=title[:240],
        excerpt=" ".join(excerpt.split())[:600],
        href=href,
        software=software,
        revision_ids=sorted(set(inputs)),
        producer=producer[:220],
        text=text[:4096],
    )


def _originals(ids, claim):
    prefix = "claim-" if claim else ""
    keys = [
        int(s)
        for key in ids
        if key.startswith(prefix)
        and re.fullmatch("[1-9][0-9]{0,18}", s := key[len(prefix) :])
        and int(s) < 2**63
    ]
    if not keys:
        return
    rows = _revisions(claim).filter(pk__in=keys).select_related("entry")
    if claim:
        rows = rows.prefetch_related(
            Prefetch("evidence", queryset=Revision.objects.select_related("entry"))
        )
    for r in rows:
        if claim and not visibility.effective(r):
            continue
        yield _row(
            "artifact" if claim else "feedback",
            prefix + str(r.pk),
            r.title,
            r.text,
            reverse("record", args=[r.entry_id]) + f"?revision={r.number}",
            r.entry.entity_id,
            [x.pk for x in r.evidence.all()] if claim else [r.pk],
            "人工判断" if claim else "",
            r.version,
        )


def _analysis_text(task, row):
    data = row["payload"]
    if task == "classify":
        return "反馈归类", " ".join([*data["labels"], data["quote"]])
    if task == "decompose":
        return "需求拆解", " ".join(
            ("必需 " if i["required"] else "偏好 ") + i["phrase"] for i in data["items"]
        )
    return "功能对齐", row["scope"]["phrase"] + " " + data["key"]


def _derived(ids):
    keys = []
    for key in ids:
        try:
            keys.append(UUID(key))
        except ValueError:
            continue
    query = _artifacts().filter(pk__in=keys)
    for task, row in analysis_artifacts.active_summaries(query):
        label, excerpt = _analysis_text(task, row)
        yield _row(
            "artifact",
            row["id"],
            f"{row['name']} · {label}",
            excerpt,
            reverse("artifact_results", args=[row["entity"]]) + "#result-" + row["id"],
            row["entity"],
            [row["inputs"][0]["revision_id"]],
            f"{row['scope']['display']} {row['algorithm_version']}",
        )
    grouped = defaultdict(list)
    for entity, pk in query.exclude(kind__in=analysis_artifacts.KINDS.values()).values_list(
        "entity_id", "pk"
    ):
        grouped[entity].append(pk)
    for site in Software.objects.filter(pk__in=grouped):
        rows = [
            r
            for r in artifact_graph.public_results(site, ids=grouped[site.pk])
            if r["state"] == "active"
        ]
        by_id = {r["id"]: r for r in rows}
        for r in rows:
            key = r["id"]
            if key not in ids:
                continue
            source = r
            if r["kind"] in (feedback_artifacts.COUNTS, feedback_artifacts.GROUPS):
                counts = r["kind"] == feedback_artifacts.COUNTS
                if counts:
                    if len(r["parents"]) != 1 or r["producer"] != feedback_artifacts.COUNTER:
                        continue
                    source = by_id[r["parents"][0]]
                if (
                    source["kind"] != feedback_artifacts.GROUPS
                    or source["scope"].get("schema") != 1
                ):
                    continue
                groups = source["payload"].get("groups")
                if not isinstance(groups, list) or not all(
                    isinstance(g, dict) and isinstance(g.get("name"), str) for g in groups
                ):
                    continue
                label = "反馈统计" if counts else "反馈分组"
                excerpt = "、".join(g["name"] for g in groups)
                if counts:
                    total = r["payload"].get("overall")
                    if type(total) is not int or total < 0:
                        continue
                    excerpt = f"共 {total} 条 · {excerpt}"
            else:
                continue
            inputs = [i["revision_id"] for i in source["inputs"]]
            if not inputs or source["parents"]:
                continue
            yield _row(
                "artifact",
                key,
                f"{site.name} · {label}",
                excerpt,
                reverse("artifact_results", args=[site.pk]) + "#result-" + key,
                site.pk,
                inputs,
                f"{r['scope'].get('display') or r['producer']} {r['algorithm_version']}",
            )


def _rows(kind, ids):
    if kind == "software":
        for site in Software.objects.filter(pk__in=ids):
            yield _row(
                kind,
                site.pk,
                site.name,
                " · ".join(filter(None, [site.category, *site.aliases, site.summary])),
                reverse("detail", args=[site.pk]),
                site.pk,
            )
    elif kind == "condition":
        for term in Condition.objects.filter(pk__in=ids):
            yield _row(
                kind,
                term.pk,
                term.label,
                "、".join(term.aliases),
                reverse("research") + "?must=" + term.pk,
                extra=term.pk,
            )
    elif kind == "feedback":
        yield from _originals(ids, False)
    elif kind == "artifact":
        yield from _originals(ids, True)
        yield from _derived(ids)
    else:
        raise ValueError("Unknown collection")


def resolve(kind, ids):
    keys = {s for s in ids if isinstance(s, str) and re.fullmatch("[A-Za-z0-9_-]{1,100}", s)}
    return {row["id"]: row for row in _rows(kind, keys) if row["id"] in keys}
