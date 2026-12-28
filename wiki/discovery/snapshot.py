"""Assemble one request-local, public input for every discovery method."""

from collections import defaultdict

from django.db.models import F, Prefetch, Q

from ..models import Condition, Revision, Software, default_paths
from ..visibility import effective, readable
from .types import Claim, Dataset, Product, Source, Term


def _source(row):
    return Source(
        entry_id=str(row.entry_id),
        revision_id=row.pk,
        number=row.number,
        title=row.title,
        text=row.text,
        version=row.version,
        url=row.url,
        checked_at=row.checked_at.isoformat(),
        published_at=row.published_at.isoformat() if row.published_at else "",
        source_type=row.attributes.get("source_type", ""),
        tags=tuple(row.attributes.get("tags", ())),
    )


def _product(software, rows):
    sources = {row.pk: _source(row) for row in rows if row.entry.kind == "source"}
    claims, stale = [], set()
    for row in rows:
        if row.entry.kind != "claim":
            continue
        path = row.attributes.get("path", "default")
        key = row.attributes.get("condition", "")
        refs = tuple(ref.pk for ref in row.evidence.all())
        # Match the exact revision observed by both queries. A superseded citation is
        # never silently rebound to the same entry's newest text.
        if effective(row) and all(pk in sources for pk in refs):
            claims.append(
                Claim(
                    entry_id=str(row.entry_id),
                    revision_id=row.pk,
                    number=row.number,
                    title=row.title,
                    text=row.text,
                    author=row.author.get_username(),
                    version=row.version,
                    path=path,
                    condition=key,
                    verdict=row.attributes.get("verdict", "unknown"),
                    evidence=tuple(sources[pk] for pk in refs),
                )
            )
        elif readable(row):
            stale.add((path, key))
    return Product(
        slug=software.slug,
        name=software.name,
        homepage=software.homepage,
        category=software.category,
        summary=software.summary,
        aliases=tuple(software.aliases),
        paths=tuple((software.paths or default_paths()).items()),
        sources=tuple(sources.values()),
        claims=tuple(claims),
        stale=frozenset(stale),
    )


def load_dataset() -> Dataset:
    """No ORM objects or mutable JSON containers are handed to a method."""
    terms = tuple(
        Term(item.pk, item.label, tuple(item.aliases)) for item in Condition.objects.all()
    )
    products = Software.objects.all()
    rows = (
        Revision.objects.filter(
            Q(
                entry__kind="source",
                entry__type_key__in=("software.source", "core.source"),
                checked_at__isnull=False,
            )
            | Q(entry__kind="claim", entry__type_key="software.claim", trusted=True),
            entry__entity__in=products,
            type_version=1,
            entry__visible=True,
            entry__simulated=False,
            status="published",
            pk=F("entry__current_id"),
        )
        .select_related("entry", "author")
        .prefetch_related(
            Prefetch("evidence", queryset=Revision.objects.select_related("entry").order_by("pk"))
        )
        .order_by("-pk")
    )
    by_product = defaultdict(list)
    for row in rows:
        by_product[row.entry.entity_id].append(row)
    return Dataset(tuple(_product(obj, by_product[obj.pk]) for obj in products), terms)
