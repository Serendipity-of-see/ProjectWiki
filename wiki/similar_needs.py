"""Retrieve possible neighbors only. This module never decides equivalence or reuse."""

import re

from .discovery.types import normalize

SEMANTIC_API = 1
CHILD_LABEL = "相似需求检索"

_WORDS = re.compile(r"[\u3400-\u9fff]+|[a-z0-9_]+")
_FILLER = re.compile(r"希望|可以|需要|支持|必须|最好|能够|想要")
_STOP = frozenset(
    [
        "i",
        "want",
        "need",
        "must",
        "should",
        "prefer",
        "with",
        "and",
        "for",
        "the",
        "a",
        "an",
        "to",
        "can",
        "support",
        "please",
    ]
)


def _tokens(text):
    tokens = set()
    for word in _WORDS.findall(_FILLER.sub(" ", text)):
        if word.isascii():
            if word not in _STOP:
                tokens.add(word)
        else:
            tokens.update(word[i : i + 2] for i in range(len(word) - 1))
    return tokens


def _aliases(query, terms):
    for term in terms:
        patterns = []
        for value in (term["key"], term["label"], *term.get("aliases", ())):
            alias = normalize(value)
            if alias:
                pattern = re.escape(alias)
                if alias.isascii():
                    pattern = rf"(?<![a-z0-9_]){pattern}(?![a-z0-9_])"
                patterns.append(re.compile(pattern))
        if any(p.search(query) for p in patterns):
            yield from patterns


def rank(phrase, candidates, terms):
    """Prefer exact text, then shared vocabulary entries, then token Dice similarity."""
    query = normalize(phrase)
    if not query:
        return []
    aliases = list(_aliases(query, terms))
    tokens = _tokens(query)
    ranked = []
    for source in dict.fromkeys(candidates):
        text = normalize(source)
        shared = any(pattern.search(text) for pattern in aliases)
        other = _tokens(text)
        common = len(tokens & other)
        score = 2 * common / (len(tokens) + len(other)) if common else 0
        if text == query or shared or (score >= 0.4 and (common >= 2 or score >= 0.65)):
            ranked.append(((text == query, shared, score), source))
    ranked.sort(key=lambda row: row[0], reverse=True)
    return [source for _, source in ranked[:8]]
