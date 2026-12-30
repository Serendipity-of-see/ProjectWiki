"""Resolve the exact dependencies of public results. Never replace an old input by its head."""

from graphlib import TopologicalSorter

from django.conf import settings
from django.db.models import F, Prefetch
from django.utils.module_loading import import_string

from .models import Artifact, Revision
from .runtime import PROPAGATE
from .visibility import _current, readable


def current_sources(entity_id):
    return Revision.objects.filter(
        entry__entity_id=entity_id,
        entry__kind="source",
        entry__visible=True,
        entry__simulated=False,
        status="published",
        checked_at__isnull=False,
        entry__current_id=F("pk"),
    )


def collection_sources(entity_id, name):
    filters = settings.PROJECTWIKI_INPUT_COLLECTIONS.get(name)
    if filters is None:
        return None
    limits = settings.PROJECTWIKI_COLLECTION_LIMITS.get(name, {})
    return current_sources(entity_id).filter(**limits).filter(**filters)


def collection_members(entity_id, name):
    rows = collection_sources(entity_id, name)
    return None if rows is None else set(rows.values_list("pk", flat=True))


def _load(entity_id, ids):
    """Read one entity's history or only the ancestors of a few requested versions."""
    query = (
        Artifact.objects.filter(entity_id=entity_id)
        .select_related("author", "withdrawn_by")
        .prefetch_related(
            Prefetch(
                "inputs",
                queryset=Revision.objects.select_related("entry")
                .only(
                    "pk",
                    "entry_id",
                    "number",
                    "status",
                    "checked_at",
                    "title",
                    "version",
                    "entry__kind",
                    "entry__entity_id",
                    "entry__visible",
                    "entry__simulated",
                    "entry__current_id",
                )
                .order_by("pk"),
            ),
            Prefetch("parents", queryset=Artifact.objects.only("pk").order_by("pk")),
        )
        .order_by("-created_at", "-number")
    )
    if ids is None:
        return {item.pk: item for item in query}
    items = {}
    pending = set(ids)
    while pending:
        parents = set()
        for item in query.filter(pk__in=pending):
            items[item.pk] = item
            parents.update(p.pk for p in item.parents.all())
        pending = parents - items.keys()
    return items


def context_matches(scope, cache):
    """Resolve opt-in context dependencies once per graph, never import a path from a row."""
    dependencies = scope.get("context_dependencies", {})
    if not isinstance(dependencies, dict):
        return False
    for name, expected in dependencies.items():
        if name not in cache:
            try:
                cache[name] = import_string(settings.PROJECTWIKI_CONTEXT_PROVIDERS[name])()
            except PROPAGATE:
                raise
            except Exception:
                cache[name] = None
        if not isinstance(expected, str) or not expected or cache[name] != expected:
            return False
    return True


def active_direct(query, *, limit=None):
    """Batch across entities only for leaf results with a single original and no parents."""
    contexts = {}
    direct = query.filter(
        collection="", parents__isnull=True, withdrawn_at=None, superseded_at=None, stale_at=None
    ).prefetch_related(Prefetch("inputs", queryset=Revision.objects.select_related("entry")))
    for item in direct[:limit].iterator(chunk_size=128):
        sources = list(item.inputs.all())
        if len(sources) != 1:
            continue
        source = sources[0]
        if (
            source.entry.entity_id == item.entity_id
            and source.entry.kind == "source"
            and _current(source)
            and context_matches(item.scope, contexts)
        ):
            yield item, source


class Graph:
    """History, visibility and active status are different questions."""

    def __init__(self, entity_id, ids=None):
        self.items = _load(entity_id, ids)
        self.visible = set()
        self.active = set()
        self.suppressed = set()
        collections = {}
        contexts = {}
        graph = {
            item.pk: {parent.pk for parent in item.parents.all()} for item in self.items.values()
        }
        self.edges = graph
        for key in TopologicalSorter(graph).static_order():
            item = self.items.get(key)
            if not item:
                continue
            parents = graph[key]
            sources = list(item.inputs.all())
            if not (parents or sources) or not parents <= self.visible:
                continue
            if any(
                row.entry.entity_id != entity_id
                or row.entry.kind != "source"
                or row.entry.simulated
                or not readable(row)
                for row in sources
            ):
                continue
            self.visible.add(key)
            if item.withdrawn_at or not self.suppressed.isdisjoint(parents):
                self.suppressed.add(key)
            if item.withdrawn_at or item.superseded_at or item.stale_at:
                continue
            if not parents <= self.active or not all(map(_current, sources)):
                continue
            if not context_matches(item.scope, contexts):
                continue
            if name := item.collection:
                if name not in collections:
                    collections[name] = collection_members(entity_id, name)
                if collections[name] != {row.pk for row in sources}:
                    continue
            self.active.add(key)

    def depends_on(self, roots, target):
        """Test a proposed supersession without materializing the transitive closure."""
        pending = set(roots)
        seen = set()
        while pending:
            key = pending.pop()
            if key == target:
                return True
            seen.add(key)
            pending.update(self.edges[key] - seen)
        return False

    def state(self, item):
        if item.withdrawn_at:
            return "withdrawn"
        if item.superseded_at:
            return "superseded"
        return "active" if item.pk in self.active else "stale"


def usable(artifact):
    """Recheck even if the caller has an old ORM instance or missed an invalidation."""
    return bool(artifact and artifact.pk in Graph(artifact.entity_id, [artifact.pk]).active)


def _iso(value):
    return value.isoformat() if value else None


def public_results(entity, *, ids=None):
    graph = Graph(entity.pk, ids)
    results = []
    for item in graph.items.values():
        if item.pk not in graph.visible:
            continue
        # A withdrawal still leaves an auditable event, never a usable payload.
        suppressed = item.pk in graph.suppressed
        results.append(
            {
                "id": str(item.pk),
                "series": str(item.series),
                "number": item.number,
                "kind": item.kind,
                "branch": item.branch,
                "entity": item.entity_id,
                "producer": item.producer,
                "algorithm_version": item.algorithm_version,
                "scope": item.scope if not suppressed else {},
                "collection": item.collection,
                "payload": item.payload if not suppressed else {},
                "state": graph.state(item),
                "author": item.author.get_username(),
                "created_at": _iso(item.created_at),
                "stale_at": _iso(item.stale_at),
                "superseded_at": _iso(item.superseded_at),
                "withdrawn_at": _iso(item.withdrawn_at),
                "withdrawn_by": item.withdrawn_by.get_username() if item.withdrawn_by_id else None,
                "previous_id": str(item.previous_id) if item.previous_id in graph.visible else None,
                "origin_id": str(item.origin_id) if item.origin_id in graph.visible else None,
                "parents": [str(parent.pk) for parent in item.parents.all()],
                "inputs": [
                    {
                        "entry_id": str(source.entry_id),
                        "revision_id": source.pk,
                        "number": source.number,
                        "title": source.title,
                        "current": _current(source),
                        "version": source.version,
                    }
                    for source in item.inputs.all()
                ],
            }
        )
    return results
