"""Offline synthetic smoke benchmark. Run with uv run python -m checks.index_benchmark."""

import sqlite3
from contextlib import closing
from itertools import batched
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from wiki import fulltext_index, vector_index

SIZE = 10_000
QUERIES = ("笔记离线恢复附件", "项目编号 8316", "Markdown export 2901", "按月备份")


def document(key):
    if key == 1:
        return "必须支持笔记离线恢复附件"
    return ("项目编号", "Markdown export", "按月备份", "同步日志")[key % 4] + f" {key}"


def measure(plugin, path):
    with closing(sqlite3.connect(path)) as db:
        start = perf_counter()
        with db:
            plugin.setup(db)
            for batch in batched(range(1, SIZE + 1), 128):
                plugin.insert(db, {i: document(i) for i in batch})
        build = perf_counter() - start
        latencies = []
        for phrase in QUERIES * 10:
            start = perf_counter()
            hits = plugin.search(db, phrase, 16)
            latencies.append((perf_counter() - start) * 1000)
            if not hits or (phrase == QUERIES[0] and 1 not in hits):
                raise AssertionError(f"Failed synthetic probe: {phrase}")
        with db:
            plugin.remove(db, [1])
            plugin.insert(db, {SIZE + 1: document(1)})
        updated = plugin.search(db, QUERIES[0], 16)
        if 1 in updated or SIZE + 1 not in updated:
            raise AssertionError("Failed incremental probe")
        print(
            f"{plugin.__name__}: n={SIZE} build={build:.3f}s median={median(latencies):.3f}ms "
            f"max={max(latencies):.3f}ms size={path.stat().st_size / 1024**2:.2f}MiB"
        )


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        for plugin in (fulltext_index, vector_index):
            measure(plugin, Path(folder) / f"{plugin.__name__}.sqlite3")
