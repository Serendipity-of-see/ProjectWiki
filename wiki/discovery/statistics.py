from .types import Counts, Dataset, Product


def _members(item: Product, *, external: bool) -> Counts:
    sources, feedback = {}, {}
    for row in item.sources:
        if external and not row.url:
            continue
        sources[row.entry_id] = None
        if row.source_type in {"feedback", "experience"}:
            feedback[row.entry_id] = None
    return Counts(tuple(sources), tuple(feedback))


def statistics(data: Dataset) -> dict[str, Counts]:
    return {item.slug: _members(item, external=False) for item in data.products}


def external_only(data: Dataset) -> dict[str, Counts]:
    return {item.slug: _members(item, external=True) for item in data.products}


statistics.api_version = external_only.api_version = 1
