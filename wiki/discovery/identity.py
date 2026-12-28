from collections import defaultdict
from urllib.parse import urlsplit

from .types import Dataset, normalize


def exact_ids(data: Dataset, candidates: tuple[str, ...]) -> dict[str, str]:
    ids = {item.slug for item in data.products}
    return {value: value for value in candidates if value in ids}


def _homepage(value: str) -> tuple[str, str, int | None, str, str, str] | None:
    """Normalize host and default port only. Different paths can identify distinct projects."""
    if not value or any(char.isspace() for char in value):
        return None
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return None
    if url.scheme not in {"https", "http"} or not url.hostname or url.username is not None:
        return None
    if (url.scheme, port) in {("https", 443), ("http", 80)}:
        port = None
    return url.scheme, url.hostname, port, url.path or "/", url.query, url.fragment


def align(data: Dataset, candidates: tuple[str, ...]) -> dict[str, str]:
    """Only unique matches may narrow the candidate set. Never merge identities."""
    matches = exact_ids(data, candidates)
    if len(matches) == len(candidates):
        return matches
    names, sites = defaultdict(set), defaultdict(set)
    for item in data.products:
        for name in item.normalized_names:
            if name:
                names[name].add(item.slug)
        if site := _homepage(item.homepage):
            sites[site].add(item.slug)
    for value in candidates:
        if value in matches:
            continue
        if "://" in value:
            site = _homepage(value.strip())
            options = sites.get(site) if site else None
        else:
            options = names.get(normalize(value))
        if options and len(options) == 1:
            matches[value] = next(iter(options))
    return matches


align.api_version = exact_ids.api_version = 1
