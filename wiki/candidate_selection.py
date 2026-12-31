"""Candidate recall is separate from evidence assessment and retrieval scores.

A trusted PROJECTWIKI_CANDIDATE_SELECTOR callable (api_version = 1) receives
(dataset, text, history, conditions) and returns distinct snapshot slugs.
"""

import logging
import re
from collections import defaultdict
from copy import deepcopy

from django.conf import settings
from django.utils.module_loading import import_string

from .discovery.types import normalize
from .runtime import PROPAGATE

logger = logging.getLogger(__name__)
_GENERIC = {
    "软件",
    "支持",
    "功能",
    "工具",
    "使用",
    "需要",
    "应用",
    "app",
    "software",
    "tool",
    "support",
}


def _pattern(phrase):
    # Latin identifiers must not match fragments such as sync in async.
    expression = re.escape(phrase)
    if phrase[0].isascii():
        expression = r"(?<![a-z0-9_])" + expression
    if phrase[-1].isascii():
        expression += r"(?![a-z0-9_])"
    return re.compile(expression)


def _features(data, keys):
    owners = defaultdict(set)
    for term in data.conditions:
        for value in (term.label, *term.aliases):
            word = normalize(value)
            if len(word) >= 2 and word not in _GENERIC:
                owners[word].add(term.key)
    return [_pattern(word) for word, ids in owners.items() if len(ids) == 1 and ids <= keys]


def _names(products, query):
    owners = defaultdict(set)
    for product in products:
        # Aliases often describe features instead of product identities.
        for word in (normalize(product.slug), normalize(product.name)):
            if len(word) >= (3 if word.isascii() else 2) and word not in _GENERIC:
                owners[word].add(product.slug)
    # A name may be nested in a fork's name and also mentioned on its own.
    matches = sorted(
        (match.start(), -match.end(), word)
        for word in owners
        if word in query
        for match in _pattern(word).finditer(query)
    )
    selected = set()
    end = 0
    for _, negative_end, word in matches:
        if -negative_end > end:
            end = -negative_end
            if len(owners[word]) == 1:
                selected.update(owners[word])
    return selected


def _default(data, text, history, conditions):
    keys = set(conditions["must"] + conditions["prefer"])
    features = _features(data, keys)
    named = _names(data.products, normalize(text))

    def mentions(values):
        for value in values:
            field = normalize(value)
            if any(pattern.search(field) for pattern in features):
                return True
        return False

    # An index hit is only a lead. Recheck the public projection, even for top hits.
    historical = {
        row["software"]
        for row in history["results"]
        if row["software"] and mentions((row["title"], row["excerpt"]))
    }
    ranked = []
    for product in data.products:
        claims = {c.condition for c in product.claims} & keys
        if claims:
            # Keep verified limitations as well as successful use cases.
            priority = 0
        elif product.slug in named:
            priority = 1
        elif any(
            keys.intersection(source.tags) or mentions((source.title, source.text, *source.tags))
            for source in product.sources
        ):
            priority = 2
        elif product.slug in historical or mentions(
            (product.name, product.summary, *product.aliases)
        ):
            priority = 3
        else:
            continue
        ranked.append((priority, -len(claims), product.slug))
    return [slug for _, _, slug in sorted(ranked)]


def select(pipeline, text, history, conditions) -> list[str]:
    data = pipeline.data
    path = getattr(settings, "PROJECTWIKI_CANDIDATE_SELECTOR", "")
    if path:
        try:
            method = import_string(path)
            if type(getattr(method, "api_version", None)) is not int or method.api_version != 1:
                raise ValueError
            result = method(data, text, deepcopy(history), deepcopy(conditions))
            known = {p.slug for p in data.products}
            if (
                type(result) is not list
                or len(result) > len(known)
                or any(type(slug) is not str or slug not in known for slug in result)
                or len(set(result)) != len(result)
            ):
                raise ValueError
            return result
        except PROPAGATE:
            raise
        except Exception:
            logger.warning("Candidate selection failed; using the built-in selector")
    return _default(data, text, history, conditions)
