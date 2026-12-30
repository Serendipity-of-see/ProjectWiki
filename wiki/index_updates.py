"""Schedule disposable index maintenance only after successful primary writes."""

import logging

from django.db import transaction
from django.http import HttpRequest

from . import children, runtime

LOG = logging.getLogger(__name__)


def installed():
    request = HttpRequest()
    host = runtime.active(request).get("indexes")
    return host, children.active("indexes", request) if host else {}


def schedule(changes):
    keys = tuple(pk for pk, kind in changes if kind == "analysis.align")
    if not keys:
        return

    def update():
        host, plugins = installed()
        for name, plugin in plugins.items():
            try:
                host.sync(name, plugin, changed=keys)
            except Exception:
                LOG.exception("Index %s failed after commit; reconcile with sync_indexes", name)

    transaction.on_commit(update, robust=True)
