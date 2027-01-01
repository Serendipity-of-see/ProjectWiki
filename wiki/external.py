"""Data import parent. Adapters supply snapshots, never approval or write privileges."""

import logging

from django.conf import settings

from .discovery.retrieval import needs
from .discovery.types import Dataset, Product
from .follow_up import home_keys
from .import_contract import checked
from .inputs import source_identity
from .runtime import PROPAGATE

PLUGIN_API = 1
CHILD_API = ("SOURCE_API", 1, ("snapshot",))
logger = logging.getLogger(__name__)


def child_sources():
    return settings.PROJECTWIKI_EXTERNAL_SOURCES


def load(adapter):
    return adapter.snapshot()


def discover(q, products, *, adapters=None):
    """A lead can point to an existing product only by a unique matching homepage."""
    leads = {}
    if adapters is None:
        from . import children

        adapters = children.active("external")
    for key, adapter in adapters.items():
        if getattr(adapter, "RECORDS_ONLY", False):
            continue
        try:
            rows = checked(load(adapter))
        except PROPAGATE:
            raise
        except Exception:
            logger.warning("Skipping external source %s", key, exc_info=True)
            continue
        for row in rows:
            row.pop("records", None)
            identity = source_identity(row["url"])
            if identity in leads:
                leads[identity]["tags"].extend([row["name"], *row["tags"]])
            else:
                leads[identity] = {**row, "origin": key}
    inventory = tuple(
        Product(
            url,
            name=row["name"],
            homepage=url,
            summary=row["summary"],
            aliases=tuple(row["tags"]),
            paths=(),
        )
        for url, row in leads.items()
    )
    scores = needs(Dataset(inventory), q)
    urls = sorted(scores, key=scores.get, reverse=True)[:12]
    owners = {}
    for product in products:
        if product.homepage:
            for identity in home_keys(product.homepage):
                owners.setdefault(identity, set()).add(product.slug)
    results = []
    for url in urls:
        row = leads[url]
        row.pop("tags")
        matches = owners.get(url, set())
        results.append({**row, "slug": next(iter(matches)) if len(matches) == 1 else ""})
    return results
