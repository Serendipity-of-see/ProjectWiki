"""SQLite dense candidate index. The host owns transactions and rechecks all hits.

Trusted offline modules declare EMBEDDING_API = 1 and provide
encode(texts, *, model, version) -> list[list[float]] in input order. Each batch
must preserve one fixed dimension. Optional resolve_model(model) -> str validates
and canonicalizes a local model name. Change version whenever encoding changes.
"""

import math
import sqlite3
import struct
from heapq import nlargest
from importlib import import_module
from itertools import batched

from django.conf import settings

INDEX_API = 1
INDEX_VERSION = "1"
CHILD_LABEL = "本地语义向量检索"
_BATCH = 16
_MAX_DIM = 8192
_MAX_HITS = 256


def index_identity():
    path = getattr(settings, "PROJECTWIKI_EMBEDDING_ADAPTER", "wiki.local_embedding")
    model = getattr(settings, "PROJECTWIKI_EMBEDDING_MODEL", "")
    version = getattr(settings, "PROJECTWIKI_EMBEDDING_VERSION", "")
    if not all(isinstance(v, str) and v.strip() for v in (path, model, version)):
        raise ValueError("请配置本地向量模型、版本和适配器。")
    adapter = import_module(path)
    if getattr(adapter, "EMBEDDING_API", None) != 1 or not callable(
        getattr(adapter, "encode", None)
    ):
        raise ValueError("不兼容的向量适配器。")
    if hasattr(adapter, "resolve_model"):
        model = adapter.resolve_model(model)
        if not isinstance(model, str) or not model.strip():
            raise ValueError("无效的本地向量模型。")
    return {"adapter": path, "model": model, "version": version}


def _encode(identity, texts):
    adapter = import_module(identity["adapter"])
    vectors = adapter.encode(texts, model=identity["model"], version=identity["version"])
    if not isinstance(vectors, list) or len(vectors) != len(texts):
        raise ValueError("向量数量与输入不符。")
    for row in vectors:
        if (
            not isinstance(row, list)
            or not 0 < len(row) <= _MAX_DIM
            or any(type(x) not in (int, float) for x in row)
        ):
            raise ValueError("模型返回了无效向量。")
        norm = math.hypot(*row)
        if not math.isfinite(norm) or norm == 0:
            raise ValueError("向量必须有有限的非零长度。")
        yield [x / norm for x in row]


def setup(db: sqlite3.Connection):
    index_identity()
    db.execute("CREATE TABLE IF NOT EXISTS pw_dense(doc INTEGER PRIMARY KEY, vector BLOB NOT NULL)")


def remove(db: sqlite3.Connection, ids: list[int]):
    db.executemany("DELETE FROM pw_dense WHERE doc = ?", ((key,) for key in ids))


def insert(db: sqlite3.Connection, documents: dict[int, str]):
    identity = index_identity()
    first = db.execute("SELECT length(vector) FROM pw_dense LIMIT 1").fetchone()
    size = first[0] if first else None
    for batch in batched(documents.items(), _BATCH):
        texts = {key: value for key, value in batch if value.strip()}
        remove(db, [key for key, _ in batch if key not in texts])
        if not texts:
            continue
        encoded = _encode(identity, list(texts.values()))
        records = []
        for key, vector in zip(texts, encoded, strict=True):
            blob = struct.pack(f"<{len(vector)}f", *vector)
            if size is not None and size != len(blob):
                raise ValueError("向量维度发生变化，请更新模型版本。")
            size = len(blob)
            records.append((key, blob))
        db.executemany("INSERT OR REPLACE INTO pw_dense(doc, vector) VALUES (?, ?)", records)


def search(db: sqlite3.Connection, phrase: str, limit: int) -> list[int]:
    return search_cached(db, phrase, limit, {})


def search_cached(db, phrase, limit, cache):
    """Stream exact cosine scores, retaining only the best positive candidates."""
    if type(limit) is not int or limit <= 0 or not phrase.strip():
        return []
    identity = index_identity()
    key = (*identity.values(), phrase)
    if key not in cache:
        (cache[key],) = _encode(identity, [phrase])
    query = cache[key]
    codec = struct.Struct(f"<{len(query)}f")

    def scores():
        for key, blob in db.execute("SELECT doc, vector FROM pw_dense"):
            if not isinstance(blob, bytes) or len(blob) != codec.size:
                raise ValueError("向量维度不匹配。")
            score = math.sumprod(query, codec.unpack(blob))
            if not math.isfinite(score):
                raise ValueError("索引包含无效向量。")
            if score > 0:
                yield score, -key

    return [-neg for _, neg in nlargest(min(limit, _MAX_HITS), scores())]
