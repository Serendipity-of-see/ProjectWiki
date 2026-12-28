import re

from .types import Dataset, Product, Term, normalize


def _body(item: Product, terms: dict[str, Term]) -> str:
    # Keep recall independent of the category selected for display.
    texts = [item.summary, item.category, *(label for _, label in item.paths)]
    for source in item.sources:
        texts.extend((source.title, source.text, source.version, *source.tags))
    for claim in item.claims:
        texts.extend((claim.title, claim.text, claim.version))
        if term := terms.get(claim.condition):
            texts.extend((term.label, *term.aliases))
    return normalize(" ".join(texts))


def _search(data: Dataset, q: str, *, include_body: bool) -> dict[str, int]:
    query = normalize(q)
    if not query:
        return {item.slug: 1 for item in data.products}
    tokens = set(re.findall(r"[a-z0-9_.-]+|[^\W_a-z0-9]+", query))
    terms = {term.key: term for term in data.conditions} if include_body else {}
    results = {}
    for item in data.products:
        names = item.normalized_names
        if query in names:
            results[item.slug] = 100
            continue
        body = _body(item, terms) if include_body else ""
        hits = sum(4 if any(t in name for name in names) else int(t in body) for t in tokens)
        # A Chinese question may contain no word separators at all.
        hits += 2 * any(len(name) > 1 and name in query for name in names)
        if hits:
            results[item.slug] = hits
    return results


def retrieve(data: Dataset, q: str) -> dict[str, int]:
    return _search(data, q, include_body=True)


def names_only(data: Dataset, q: str) -> dict[str, int]:
    return _search(data, q, include_body=False)


retrieve.api_version = names_only.api_version = 1
