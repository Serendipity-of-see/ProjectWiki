"""Local candidate indexes. Sidecars never authorize access or decide equivalence."""

import logging
import sqlite3
from collections import defaultdict
from contextlib import closing
from itertools import batched
from uuid import UUID

from django.conf import settings
from django.db import connection

from . import analysis_artifacts
from .analysis import terms_snapshot
from .models import Artifact
from .workflow import _digest

PLUGIN_API = 1
CHILD_API = ("INDEX_API", 1, ("setup", "insert", "remove", "search"))
LOG = logging.getLogger(__name__)
BATCH = 128
LIMIT = 16


def child_sources():
    return settings.PROJECTWIKI_INDEX_PLUGINS


def path_for(key, plugin):
    identity = [
        str(connection.settings_dict["NAME"]),
        settings.DEMO,
        plugin.__name__,
        plugin.INDEX_VERSION,
    ]
    return settings.LOCAL / "indexes" / f"{key}-{_digest(identity)[:24]}.sqlite3"


def _documents(ids, terms):
    checked = analysis_artifacts.lookup("align", terms=terms, artifact_ids=ids)
    return {r["id"]: phrase for phrase, rows in checked.items() for r in rows}


def _remove(db, plugin, ids):
    if ids:
        plugin.remove(db, ids)
        db.executemany("DELETE FROM documents WHERE id=?", ((i,) for i in ids))


def _apply(db, plugin, batch, terms, rebuild):
    existing = {
        uuid: (key, digest)
        for key, uuid, digest in db.execute(
            "SELECT id,artifact,digest FROM documents WHERE artifact IN ("
            + ",".join("?" for _ in batch)
            + ")",
            batch,
        )
    }
    current = _documents(batch, terms)
    dead = [key for uuid, (key, _) in existing.items() if uuid not in current]
    _remove(db, plugin, dead)
    changed = {}
    for uuid, phrase in current.items():
        fingerprint = _digest(phrase)
        if uuid in existing:
            key, old = existing[uuid]
            if old == fingerprint and not rebuild:
                continue
            db.execute("UPDATE documents SET digest=? WHERE id=?", (fingerprint, key))
        else:
            key = db.execute(
                "INSERT INTO documents(artifact,digest) VALUES (?,?)", (uuid, fingerprint)
            ).lastrowid
        changed[key] = phrase
    if changed:
        plugin.insert(db, changed)
    return len(changed), len(dead)


def _pages():
    # Release the primary database's read cursor before each batch is encoded.
    query = (
        Artifact.objects.filter(
            kind=analysis_artifacts.KINDS["align"],
            withdrawn_at=None,
            stale_at=None,
            superseded_at=None,
        )
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    page = list(query[:BATCH])
    while page:
        yield from page
        page = list(query.filter(pk__gt=page[-1])[:BATCH])


def sync(key, plugin, *, changed=None, rebuild=False):
    """Target specific artifacts after commit, or reconcile the full corpus in bounded batches."""
    path = path_for(key, plugin)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    written = removed = 0
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, artifact TEXT UNIQUE NOT NULL,digest TEXT NOT NULL)"
        )
        plugin.setup(db)
        terms = terms_snapshot()
        if changed is None:
            db.execute("CREATE TEMP TABLE present(artifact TEXT PRIMARY KEY)")
            ids = _pages()
        else:
            ids = changed
        for batch in batched((str(pk) for pk in ids), BATCH):
            if changed is None:
                db.executemany("INSERT INTO present VALUES(?)", ((i,) for i in batch))
            added, deleted = _apply(db, plugin, batch, terms, rebuild)
            written += added
            removed += deleted
        if changed is None:
            last = 0
            while missing := db.execute(
                "SELECT id FROM documents WHERE id>? AND artifact NOT IN (SELECT artifact FROM present) ORDER BY id LIMIT ?",
                (last, BATCH),
            ).fetchall():
                last = missing[-1][0]
                _remove(db, plugin, [i for (i,) in missing])
                removed += len(missing)
        total = db.execute("SELECT count(*) FROM documents").fetchone()[0]
    return dict(written=written, removed=removed, total=total)


def _read(key, plugin, phrases):
    path = path_for(key, plugin)
    if not path.is_file():
        return {}
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.3)
    ) as db:
        db.execute("BEGIN")
        results = {}
        for phrase in phrases:
            ids = plugin.search(db, phrase, LIMIT)
            if (
                type(ids) is not list
                or len(ids) > LIMIT
                or any(type(i) is not int or not 0 < i < 2**63 for i in ids)
                or len(set(ids)) != len(ids)
            ):
                raise ValueError("Invalid index response")
            if ids:
                mapped = dict(
                    db.execute(
                        "SELECT id,artifact FROM documents WHERE id IN ("
                        + ",".join("?" for _ in ids)
                        + ")",
                        ids,
                    )
                )
                results[phrase] = [str(UUID(mapped[i])) for i in ids if i in mapped]
        return results


def retrieve(plugins, phrases, warnings):
    """Fuse ranks. The caller verifies the identifiers against the primary database."""
    scores = defaultdict(lambda: defaultdict(float))
    for key, plugin in plugins.items():
        try:
            results = _read(key, plugin, phrases)
        except Exception:
            LOG.warning("Search index %s unavailable", key)
            warnings.append(f"检索索引 {key} 暂不可用，已跳过。")
            continue
        for phrase, ids in results.items():
            for rank, uuid in enumerate(ids, 1):
                scores[phrase][uuid] += 1 / (60 + rank)
    return {
        phrase: sorted(group, key=lambda i: (-group[i], i))[:64] for phrase, group in scores.items()
    }
