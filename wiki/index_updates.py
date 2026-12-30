"""Schedule disposable index maintenance only after successful primary writes."""

import logging

from django.db import DEFAULT_DB_ALIAS, transaction
from django.http import HttpRequest

from . import children, runtime

LOG = logging.getLogger(__name__)


def installed():
    request = HttpRequest()
    host = runtime.active(request).get("indexes")
    return host, children.active("indexes", request) if host else {}


def _schedule(*, previous_source=None, **groups):
    def update():
        host, plugins = installed()
        history = getattr(host, "HISTORY_API", None) == 1
        if history and plugins and "software" in groups:
            from .models import Artifact

            groups["artifact"] = tuple(
                Artifact.objects.filter(
                    entity_id__in=groups["software"],
                    withdrawn_at=None,
                    stale_at=None,
                    superseded_at=None,
                ).values_list("pk", flat=True)
            )
        if plugins and previous_source is not None:
            from .models import Revision

            dependents = Revision.objects.filter(
                evidence=previous_source, entry__kind="claim", status="published"
            ).values_list("pk", flat=True)
            groups["artifact"] = tuple(f"claim-{pk}" for pk in dependents)
        for kind, keys in groups.items():
            if not keys or (kind != "align" and not history):
                continue
            for name, plugin in plugins.items():
                try:
                    kwargs = {} if kind == "align" else {"kind": kind}
                    host.sync(name, plugin, changed=keys, **kwargs)
                except Exception:
                    LOG.exception(
                        "Index %s/%s failed after commit; reconcile with sync_indexes", name, kind
                    )

    transaction.on_commit(update, robust=True)


def schedule(changes):
    """Every artifact belongs to the general index, alignments also to the phrase index."""
    rows = tuple(changes)
    if rows:
        _schedule(
            align=tuple(pk for pk, kind in rows if kind == "analysis.align"),
            artifact=tuple(pk for pk, _ in rows),
        )


def catalog_changed(sender, instance, using, raw=False, **kwargs):
    from .models import Condition

    if raw or using != DEFAULT_DB_ALIAS:
        return
    # Capture the key now. Django clears instance.pk after post_delete.
    kind = "condition" if sender is Condition else "software"
    _schedule(**{kind: (instance.pk,)})


def revision_changed(entry, current_id):
    """Schedule both ends of a head change, including claims relying on the old source."""
    ids = tuple(pk for pk in (entry.current_id, current_id) if pk is not None)
    if entry.kind == "claim":
        _schedule(artifact=tuple(f"claim-{pk}" for pk in ids))
    else:
        _schedule(feedback=ids, previous_source=entry.current_id)
