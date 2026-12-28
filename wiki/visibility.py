"""Visibility of stored revisions is not controlled by search or presentation plugins."""


def _published(row):
    return (
        row.entry.visible
        and row.entry.current_id is not None
        and row.status in {"published", "superseded"}
        # Superseded also covers losing a race between two unreviewed proposals.
        and (row.entry.kind != "source" or row.checked_at is not None)
    )


def readable(revision):
    """Old public revisions remain readable only while every cited text is public."""
    if not _published(revision):
        return False
    if revision.entry.kind == "source":
        return True
    evidence = list(revision.evidence.all())
    return bool(evidence) and all(
        row.entry.kind == "source" and _published(row) for row in evidence
    )


def _current(row):
    return (
        row.entry.visible
        and not row.entry.simulated
        and row.status == "published"
        and row.entry.current_id == row.pk
        and (row.entry.kind != "source" or row.checked_at is not None)
    )


def effective(revision):
    """A trusted analysis is usable only with all its original supporting revisions."""
    if revision.entry.kind != "claim" or not revision.trusted or not _current(revision):
        return False
    evidence = list(revision.evidence.all())
    return bool(evidence) and all(
        row.entry.kind == "source"
        and row.entry.entity_id == revision.entry.entity_id
        and _current(row)
        for row in evidence
    )
