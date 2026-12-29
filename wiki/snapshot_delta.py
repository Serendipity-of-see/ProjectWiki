"""Reconcile checked source snapshots without editing submitted or published records."""

from copy import deepcopy

from .inputs import source_identity


def _content(item):
    # URL identity is established by the index. A fresh poll is not a new publication.
    fields = {k: v for k, v in item.items() if k not in {"url", "updated_at", "tags"}}
    return fields, frozenset(item.get("tags", ()))


def _index(rows):
    """Give project overviews and records one URL namespace, as in intake."""
    entries = {}

    def add(key, parent, item):
        if key in entries:
            owner, prior = entries[key]
            if owner != parent or _content(prior) != _content(item):
                raise ValueError("同一批快照中，相同出处的内容或归属有冲突。")
        else:
            entries[key] = (parent, item)

    for row in rows:
        home = source_identity(row["url"])
        add(home, None, {k: v for k, v in row.items() if k != "records"})
        for record in row.get("records", ()):
            add(source_identity(record["url"]), home, record)
    return entries


def reconcile(previous, incoming, *, replace=False):
    """Merge by canonical URL. Count fetched materials only, plus explicit removals."""
    old, fetched = _index(previous), _index(incoming)
    merged = {} if replace else old.copy()
    counts = {"added": 0, "changed": 0, "unchanged": 0, "removed": 0}
    if replace:
        counts["removed"] = len(old.keys() - fetched.keys())

    for key, (parent, item) in fetched.items():
        if key not in old:
            counts["added"] += 1
        else:
            owner, prior = old[key]
            if owner != parent:
                raise ValueError("已有出处的项目归属发生变化，请先核对。")
            if _content(prior) == _content(item):
                counts["unchanged"] += 1
                merged[key] = old[key]
                continue
            counts["changed"] += 1
        merged[key] = (parent, item)

    projects = {}
    for key, (parent, item) in merged.items():
        if parent is None:
            projects[key] = {**item, "records": []}
        else:
            projects[parent]["records"].append(item)
    return deepcopy(list(projects.values())), counts
