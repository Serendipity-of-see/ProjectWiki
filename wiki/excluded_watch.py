"""Observe current public revisions of excluded candidates without ranking them."""

import hashlib
import json
import re
from collections import defaultdict

from .coverage_policy import FEEDBACK, applicability
from .discovery.types import Dataset, normalize

MAX_ROWS = 1024
MAX_HINTS = 64


def _patterns(terms, keys):
    owners = defaultdict(set)
    for term in terms:
        for value in (term.label, *term.aliases):
            word = normalize(value)
            if len(word) >= 2:
                owners[word].add(term.key)
    patterns = defaultdict(list)
    for word, ids in owners.items():
        if len(ids) == 1 and ids <= keys:
            left = r"(?<![a-z0-9_])" if word[0].isascii() else ""
            right = r"(?![a-z0-9_])" if word[-1].isascii() else ""
            patterns[next(iter(ids))].append(re.compile(left + re.escape(word) + right))
    return patterns


def _rows(product, labels, patterns, target):
    def allowed(version):
        return version is not None and applicability(version, target) in {"exact", "unspecified"}

    for claim in product.claims:
        if (
            claim.condition in labels
            and allowed(claim.scope)
            and claim.evidence
            and all(allowed(ref.version) for ref in claim.evidence)
        ):
            yield [claim.condition, claim.entry_id, claim.number, claim.verdict]
    for source in product.sources:
        if source.source_type not in FEEDBACK or not allowed(source.version):
            continue
        text = normalize(f"{source.title} {source.text}")
        for key, label in labels.items():
            if {key, label}.intersection(source.tags) or any(p.search(text) for p in patterns[key]):
                yield [key, source.entry_id, source.number, "feedback"]


def capture(dataset: Dataset, excluded, items, target_version: str | dict[str, str]):
    """Keep complete per-product baselines. Never treat a truncated tail as new."""
    blocked = set(excluded)
    labels = {item["key"]: item["label"] for item in items}
    patterns = _patterns(dataset.conditions, labels.keys()) if blocked else {}
    scope = [items, {k: sorted(p.pattern for p in v) for k, v in patterns.items()}]
    digest = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    products = {}
    remaining = MAX_ROWS
    for product in dataset.products if blocked else ():
        if product.slug not in blocked:
            continue
        target = (
            target_version
            if isinstance(target_version, str)
            else target_version.get(product.slug, "")
        )
        rows = []
        for row in _rows(product, labels, patterns, target):
            if len(rows) >= remaining:
                break
            rows.append(row)
        else:
            products[product.slug] = dict(target=target, rows=rows)
            remaining -= len(rows)
    return dict(scope=digest, products=products, incomplete=products.keys() != blocked)


def compare(previous, current):
    """Return one lead per condition, preferring new support to neutral feedback."""
    products = current["products"]
    if not previous or previous["scope"] != current["scope"]:
        return [], bool(products) or current["incomplete"]
    old = previous["products"]
    incomplete = previous["incomplete"] or current["incomplete"] or old.keys() != products.keys()
    hints = {}
    priority = {"support": 0, "changed": 1, "feedback": 2}
    for slug in sorted(products.keys() & old.keys()):
        if old[slug]["target"] != products[slug]["target"]:
            incomplete = True
            continue
        known = {(key, pk): (number, verdict) for key, pk, number, verdict in old[slug]["rows"]}
        for key, pk, number, verdict in products[slug]["rows"]:
            prior = known.get((key, pk))
            if prior and number <= prior[0]:
                continue
            if verdict == "feedback":
                reason = "feedback"
            elif prior and prior[1] != verdict:
                reason = "changed"
            elif not prior and verdict == "yes":
                reason = "support"
            else:
                continue
            existing = hints.get((slug, key))
            if not existing or priority[reason] < priority[existing["reason"]]:
                hints[slug, key] = dict(
                    slug=slug, key=key, reason=reason, entry_id=pk, number=number
                )
    ordered = sorted(hints.values(), key=lambda hint: priority[hint["reason"]])
    return ordered[:MAX_HINTS], incomplete or len(ordered) > MAX_HINTS
