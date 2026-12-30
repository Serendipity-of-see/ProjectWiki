"""Build read-only research actions from validated assessments and site-owned routes."""

import logging
from collections import defaultdict

from django.conf import settings

from . import children, runtime, scouting
from .inputs import source_identity

logger = logging.getLogger(__name__)


def home_keys(home):
    if not home:
        return ()
    key = source_identity(home)
    return (
        key,
        *(source_identity(url) for url in settings.PROJECTWIKI_SOURCE_ALIASES.get(key, ())),
    )


def routes(request, products):
    """A route must be unique both ways. No free-text user input enters the search."""
    adapters = children.active("external", request) if "external" in runtime.active(request) else {}
    owners = defaultdict(set)
    for product in products:
        for home in home_keys(product.homepage):
            owners[home].add(product.slug)
    targets = defaultdict(set)
    for key, adapter in adapters.items():
        resolve = getattr(adapter, "research_project", None)
        if not callable(resolve) or not scouting.supported(adapter):
            continue
        try:
            for home, slugs in owners.items():
                if len(slugs) == 1 and (project := resolve(home)):
                    targets[next(iter(slugs))].add((key, project, adapter))
        except runtime.PROPAGATE:
            raise
        except Exception:
            logger.warning("Research mapping unavailable for %s", key)
            return {}
    return {slug: next(iter(options)) for slug, options in targets.items() if len(options) == 1}


def plan(row, route):
    result = []
    if not row["coverage"]:
        return []
    for advice, check in zip(row["coverage"], row["checks"], strict=True):
        item = {k: advice[k] for k in ("key", "label", "action", "need", "reason", "evidence")}
        item.update(required=check["required"], source="", project="", query="")
        if advice.get("review_sources"):
            item["review_sources"] = advice["review_sources"]
        if advice["action"] == "search":
            query = settings.PROJECTWIKI_THREAD_QUERIES.get(check["key"], check["label"])
            if route:
                source, project, adapter = route
                try:
                    adapter.validate_discovery(project, query)
                except ValueError:
                    pass
                else:
                    item.update(source=source, project=project, query=query)
            if not item["project"]:
                item["reason"] += " 未匹配到唯一可用的自动采集目标，请人工核对来源。"
                item["query"] = query
        result.append(item)
    return result
