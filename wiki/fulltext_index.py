"""FTS5 lexical candidate lookup. The caller owns transactions and evidence checks."""

import re
import sqlite3
import unicodedata
from itertools import islice

INDEX_API = 1
INDEX_VERSION = "1"
CHILD_LABEL = "全文检索"

_HAN = re.compile(r"([\u3400-\u9fff\U00020000-\U0002fa1f]+)")
_WORD = re.compile(r"[^\W_]+")
_MAX_RESULTS = 256


def _terms(text, *, query=False):
    # Store Han characters at consecutive token positions. Query adjacent pairs as
    # quoted phrases, retaining support for single-character and mixed-script queries.
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for i, part in enumerate(_HAN.split(normalized)):
        if i % 2:
            if query and len(part) > 1:
                for j in range(len(part) - 1):
                    yield part[j] + " " + part[j + 1]
            else:
                yield from part
        else:
            for word in _WORD.findall(part):
                yield word[:64]


def setup(db: sqlite3.Connection):
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS pw_fulltext USING fts5(terms)")


def remove(db: sqlite3.Connection, ids: list[int]):
    if ids:
        db.executemany("DELETE FROM pw_fulltext WHERE rowid = ?", ((i,) for i in ids))


def insert(db: sqlite3.Connection, documents: dict[int, str]):
    if documents:
        db.executemany(
            "INSERT OR REPLACE INTO pw_fulltext(rowid, terms) VALUES (?, ?)",
            ((i, " ".join(_terms(text))) for i, text in documents.items()),
        )


def search(db: sqlite3.Connection, phrase: str, limit: int) -> list[int]:
    if type(limit) is not int or limit <= 0:
        return []
    # Bind the whole MATCH expression, quoting each generated term separately so
    # literal words such as OR, NOT and NEAR cannot become FTS operators.
    terms = dict.fromkeys(_terms(phrase[:600], query=True))
    if not terms:
        return []
    match = " OR ".join(f'"{term}"' for term in islice(terms, 32))
    rows = db.execute(
        "SELECT rowid FROM pw_fulltext WHERE pw_fulltext MATCH ? "
        "ORDER BY bm25(pw_fulltext), rowid LIMIT ?",
        (match, min(limit, _MAX_RESULTS)),
    )
    return [row[0] for row in rows]
