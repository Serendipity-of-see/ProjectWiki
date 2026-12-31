"""Short-lived, server-owned continuation state for anonymous public research."""

import logging
import re
import secrets
from copy import copy

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from rest_framework.exceptions import ValidationError

from .workflow import _digest

LOG = logging.getLogger(__name__)
TTL = 30 * 60
MAX_CELLS = 2048


def _key(request, token):
    site = request.build_absolute_uri("/")
    namespace = _digest(
        [settings.PROJECTWIKI_VERSION, settings.DEMO, str(connection.settings_dict["NAME"]), site]
    )
    return f"pw:research:{namespace}:{token}"


def resume(request, token):
    if not token:
        return {}
    state = None
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        try:
            state = cache.get(_key(request, token))
        except Exception:
            LOG.warning("Research continuation unavailable")
    if not state:
        raise ValidationError("上一轮已失效或不属于本站，请重新调研。")
    return state


def save(request, state):
    token = secrets.token_urlsafe(32)
    try:
        cache.set(_key(request, token), state, timeout=TTL)
    except Exception:
        LOG.warning("Research continuation could not be saved")
        return ""
    return token


class Memo:
    """Each provider opts in and supplies its dependencies. Never trust a stale hit."""

    def __init__(self, state, target, terms):
        self.terms = {term.key: term for term in terms}
        self.previous = state.get("cells", {}) if state.get("target_version") == target else {}
        self.cells = {}
        self.reused = set()
        self.provider = None

    def for_provider(self, provider):
        """Share the round's bounded storage but scope hits to one implementation."""
        scoped = copy(self)
        scoped.provider = (
            getattr(provider, "__module__", ""),
            getattr(provider, "__qualname__", getattr(provider, "__name__", "")),
            getattr(provider, "ALGORITHM_VERSION", getattr(provider, "algorithm_version", "")),
        )
        return scoped

    def compute(self, stage, identity, dependencies, compute):
        key = (stage, *identity)
        fingerprint = _digest((self.provider, dependencies))
        old = self.previous.get(key)
        if old and old[0] == fingerprint:
            self.reused.add(key)
            value = old[1]
        else:
            value = compute()
        if len(self.cells) < MAX_CELLS:
            self.cells[key] = (fingerprint, value, self.provider)
        return value

    def snapshot(self):
        # Keep a bounded tail for undo. Restoration still verifies each dependency.
        cells = self.cells.copy()
        for key, value in self.previous.items():
            if len(cells) >= MAX_CELLS:
                break
            cells.setdefault(key, value)
        return cells

    def counts(self, results):
        directions = [
            ("coverage", row["slug"], row["path"], check["key"])
            for row in results
            for check in row["coverage"]
        ]
        reused = sum(key in self.reused for key in directions)
        return reused, len(directions) - reused
