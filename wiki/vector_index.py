"""Offline sparse retrieval. The caller owns transactions and verifies every candidate."""

import math
import re
import sqlite3
from collections import Counter, defaultdict
from hashlib import blake2b

from .discovery.types import normalize

INDEX_API = 1
INDEX_VERSION = "1"
CHILD_LABEL = "本地向量检索"

_TOKENS = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+")
_MAX_FEATURES = 96
_POSTING_LIMIT = 256


def _features(text):
    for token in _TOKENS.findall(normalize(text)):
        if token.isascii():
            yield "word", token
            sizes = (3,)
        elif len(token) == 1:
            yield "single", token
            continue
        else:
            sizes = (2, 3)
        for n in sizes:
            for i in range(len(token) - n + 1):
                yield "gram", token[i : i + n]


def _vector(text):
    """Select features identically at insertion and query time, then L2 normalize."""
    weights = {}
    for (kind, token), count in Counter(_features(text)).items():
        digest = blake2b(f"{kind}:{token}".encode(), digest_size=16).digest()
        weight = 2.0 if kind == "word" else 1.0
        weights[digest] = weight * (1 + math.log(count))
    selected = sorted(weights, key=lambda key: (-weights[key], key))[:_MAX_FEATURES]
    norm = math.sqrt(sum(weights[key] ** 2 for key in selected))
    return {key: weights[key] / norm for key in selected}


def setup(db: sqlite3.Connection):
    db.execute(
        """CREATE TABLE IF NOT EXISTS pw_vector_postings (
            doc INTEGER NOT NULL, feature BLOB NOT NULL, weight REAL NOT NULL,
            PRIMARY KEY(doc, feature)
        ) WITHOUT ROWID"""
    )
    db.execute(
        """CREATE INDEX IF NOT EXISTS pw_vector_lookup
           ON pw_vector_postings(feature, weight DESC, doc)"""
    )


def remove(db: sqlite3.Connection, ids: list[int]):
    db.executemany("DELETE FROM pw_vector_postings WHERE doc = ?", ((key,) for key in ids))


def insert(db: sqlite3.Connection, documents: dict[int, str]):
    remove(db, list(documents))
    db.executemany(
        "INSERT INTO pw_vector_postings(doc, feature, weight) VALUES (?, ?, ?)",
        ((doc, key, w) for doc, text in documents.items() for key, w in _vector(text).items()),
    )


def search(db: sqlite3.Connection, phrase: str, limit: int) -> list[int]:
    """Probe the strongest postings per feature, then rerank shortlisted IDs by cosine."""
    if limit <= 0:
        return []
    vector = _vector(phrase)
    scores = defaultdict(float)
    seeds = defaultdict(float)
    truncated = False
    for key, weight in vector.items():
        rows = db.execute(
            """SELECT doc, weight FROM pw_vector_postings
               WHERE feature = ? ORDER BY weight DESC, doc LIMIT ?""",
            (key, _POSTING_LIMIT + 1),
        ).fetchall()
        truncated |= len(rows) > _POSTING_LIMIT
        for doc, value in rows[:_POSTING_LIMIT]:
            scores[doc] += weight * value
            # Favor rarer matches during shortlisting only, never in the final cosine.
            seeds[doc] += weight * value / len(rows)
    if truncated:
        # A common feature may have contributed to only part of the shortlist.
        shortlist = sorted(seeds, key=lambda doc: (-seeds[doc], doc))[:_POSTING_LIMIT]
        scores.clear()
        placeholders = ",".join("?" for _ in shortlist)
        for doc, key, value in db.execute(
            f"SELECT doc, feature, weight FROM pw_vector_postings WHERE doc IN ({placeholders})",
            shortlist,
        ):
            scores[doc] += vector.get(key, 0.0) * value
    return sorted(scores, key=lambda doc: (-scores[doc], doc))[:limit]
