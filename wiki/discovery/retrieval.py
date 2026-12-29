import re
from urllib.parse import unquote, urlsplit

from .types import Dataset, Product, Term, normalize

# Common routing segments are useful in a path, not as independent link hints.
_ROUTES = {
    "issues",
    "pull",
    "pulls",
    "discussions",
    "releases",
    "tree",
    "blob",
    "commit",
    "commits",
}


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


def _link_key(value: str) -> str:
    """Search hints only. Never use this lossy key to merge sources or projects."""
    try:
        parts = urlsplit(value)
        if parts.scheme and (parts.scheme not in {"http", "https"} or not parts.hostname):
            return ""
        if parts.username is not None:
            return ""
        host = parts.hostname or ""
        port = parts.port
        if port is not None and (parts.scheme, port) not in {("http", 80), ("https", 443)}:
            host += f":{port}"
    except ValueError:
        return ""
    return normalize(host + unquote(parts.path)).strip("/").removesuffix(".git")


def _link_score(item: Product, key: str) -> int:
    if not key or key in _ROUTES or key.isdecimal():
        return 0
    best = 0
    for url in (item.homepage, *(source.url for source in item.sources)):
        link = _link_key(url)
        if link == key:
            return 20
        # Match whole path segments. A host alone must not match every project on it.
        path = link.partition("/")[2]
        if ("/" in key and link.startswith(key + "/")) or f"/{key}/" in f"/{path}/":
            best = 8
    return best


def _search(data: Dataset, q: str, *, include_body: bool, links: bool = False) -> dict[str, int]:
    query = normalize(q)
    if not query:
        return {item.slug: 1 for item in data.products}
    key = _link_key(query) if links else ""
    link_scores = {item.slug: _link_score(item, key) for item in data.products} if key else {}
    # Treat a matched path as one hint, but keep tokenizing comparisons like Joplin/Obsidian.
    path_query = links and ("://" in query or ("/" in query and any(link_scores.values())))
    tokens = {query} if path_query else set(re.findall(r"[a-z0-9_.-]+|[^\W_a-z0-9]+", query))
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
        if not path_query:
            hits += 2 * any(len(name) > 1 and name in query for name in names)
        if links:
            hits = min(99, max(hits, link_scores.get(item.slug, 0)))
        if hits:
            results[item.slug] = hits
    return results


def retrieve(data: Dataset, q: str) -> dict[str, int]:
    return _search(data, q, include_body=True)


def names_only(data: Dataset, q: str) -> dict[str, int]:
    return _search(data, q, include_body=False)


def references(data: Dataset, q: str) -> dict[str, int]:
    return _search(data, q, include_body=True, links=True)


# Query expansions describe subjects, not support for a feature or a specific setup.
_TOPICS = (
    ("安卓", "android"),
    ("错时同步", "错时上线", "不同时在线", "不用同时在线", "不同时上线"),
    ("同步笔记", "笔记同步"),
    ("备份笔记", "笔记备份"),
    ("同步",),
    ("备份",),
    ("附件",),
)


def _contains(text: str, phrase: str) -> bool:
    """Allow adjacent Han characters, not partial matches inside Latin words."""
    if len(phrase) < 2 or phrase not in text:
        return False
    if phrase.isascii():
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text))
    return True


def _phrases(item: Product, query: str, terms: dict[str, Term]) -> tuple[str, ...]:
    names = item.normalized_names
    if query in names:
        return (query,)
    body = " ".join((*names, _body(item, terms)))
    labels = set(names)
    for source in item.sources:
        labels.update(normalize(tag) for tag in source.tags)
    for claim in item.claims:
        if term := terms.get(claim.condition):
            labels.update(normalize(label) for label in (term.label, *term.aliases))
    hits = {word for word in labels if _contains(query, word)}
    for topic in _TOPICS:
        if any(_contains(body, word) for word in topic):
            hits.update(word for word in topic if _contains(query, word))

    # Keep ordinary full text alongside structured matches for unregistered vocabulary.
    for token in re.findall(r"[a-z0-9_.-]+|[^\W_a-z0-9]+", query):
        if len(token) >= 2 and _contains(body, token):
            hits.add(token)
    # A long label and its substring describe the same hint. Count each hint only once,
    # regardless of how many records mention it.
    selected = []
    for word in sorted(hits, key=lambda w: (-len(w), query.index(w))):
        if not any(word in prior for prior in selected):
            selected.append(word)
            if len(selected) == 6:
                break
    return tuple(sorted(selected, key=query.index))


def matches(product: Product, q: str, terms: tuple[Term, ...]) -> tuple[str, ...]:
    """Return matched phrases from the question, never positive/negative judgments."""
    query = normalize(q)
    if not query or "/" in query:
        return ()
    return _phrases(product, query, {term.key: term for term in terms})


def needs(data: Dataset, q: str) -> dict[str, int]:
    """Recall candidates from request-local public vocabulary without an external index."""
    query = normalize(q)
    if not query or "/" in query:
        return references(data, q)
    terms = {term.key: term for term in data.conditions}
    scores = {}
    for item in data.products:
        hints = _phrases(item, query, terms)
        if hints:
            names = item.normalized_names
            # Exact identity wins. A single broad alias should not outrank multiple topics.
            scores[item.slug] = (
                100 if query in names else 2 * len(hints) + any(h in names for h in hints)
            )
    return scores


retrieve.api_version = names_only.api_version = references.api_version = needs.api_version = 1
needs.matches = matches
