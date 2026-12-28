"""Resolve trusted, site-installed providers once per request. No data mutations."""

import logging
from dataclasses import dataclass
from importlib import import_module

from django import db
from django.conf import settings
from django.core import signing
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import APIException

logger = logging.getLogger(__name__)
COOKIE = "pw_capabilities"
AGE = 365 * 86400
# A plugin must not turn a database failure or a rejected request into a successful fallback.
PROPAGATE = (db.Error, BadRequest, SuspiciousOperation, PermissionDenied, Http404, APIException)


@dataclass(frozen=True)
class Capability:
    title: str
    description: str
    methods: tuple[str, ...]
    requires: tuple[str, ...] = ()


# In dependency order. Template or module names never come from the browser.
SLOTS = {
    "discovery": Capability(
        "软件发现", "按软件整理词条，提供分类、条件匹配与对比。", ("explore", "search", "compare")
    ),
    "grouping": Capability(
        "反馈分组", "在软件详情中按来源或功能整理反馈。依赖软件发现。", ("groups",), ("discovery",)
    ),
    "workspace": Capability(
        "工作区外观", "提供专业工作区、配色主题及列表和卡片布局。", ("presentation",)
    ),
}


def _selection(request, installed):
    try:
        saved = signing.loads(request.COOKIES[COOKIE], salt=COOKIE, max_age=AGE)
    except (KeyError, signing.BadSignature):
        return set(installed)
    return set(installed).intersection(saved) if isinstance(saved, list) else set(installed)


def resolve(request):
    if hasattr(request, "_wiki_runtime"):
        return request._wiki_runtime
    installed = dict(settings.PROJECTWIKI_PLUGINS)
    selected = _selection(request, installed)
    active, options = {}, []
    for key, slot in SLOTS.items():
        if key not in installed:
            continue
        state = "已停用"
        if key in selected:
            if not all(dep in active for dep in slot.requires):
                state = "依赖未启用"
            else:
                try:
                    module = import_module(installed[key])
                    if getattr(module, "PLUGIN_API", None) != 1 or not all(
                        callable(getattr(module, name, None)) for name in slot.methods
                    ):
                        raise ValueError("Incompatible plugin interface")
                except PROPAGATE:
                    raise
                except Exception:
                    logger.warning("Cannot load %s plugin", key, exc_info=True)
                    state = "加载失败"
                else:
                    active[key] = module
                    state = "已启用"
        options.append(dict(key=key, slot=slot, state=state, selected=key in selected))
    request._wiki_runtime = active, options
    return active, options


def active(request):
    return resolve(request)[0]


def call(request, key, method, *args, validate=None, **kwargs):
    """Return None for an unavailable provider. Failures affect this request only."""
    providers, options = resolve(request)
    if key not in providers:
        return None
    try:
        # Only providers opting into the method contract receive a shared pipeline.
        if key == "discovery" and getattr(providers[key], "METHOD_API", None) == 1:
            from .discovery import selection
            from .discovery.pipeline import Pipeline
            from .discovery.snapshot import load_dataset

            if not hasattr(request, "_wiki_pipeline"):
                request._wiki_pipeline = Pipeline(load_dataset(), selection.selected(request))
            kwargs["pipeline"] = request._wiki_pipeline
        result = getattr(providers[key], method)(*args, **kwargs)
        if result is None:
            raise ValueError("Plugin returned no result")
        return validate(result) if validate else result
    except PROPAGATE:
        raise
    except Exception:
        logger.warning("Cannot run %s.%s", key, method, exc_info=True)
        # Update the existing objects so context processors and the settings page agree.
        del providers[key]
        for option in options:
            name = option["key"]
            if name == key:
                option["state"] = "加载失败"
            elif name in providers and not all(dep in providers for dep in option["slot"].requires):
                del providers[name]
                option["state"] = "依赖未启用"
        return None


@require_http_methods(["GET", "POST"])
def plugins(request):
    from .discovery import selection

    if request.method == "GET":
        return render(
            request,
            "wiki/core/plugins.html",
            {
                "options": resolve(request)[1],
                "nav": "plugins",
                "method_options": selection.options(request),
            },
        )
    action = request.POST.get("action")
    chosen = set(request.POST.getlist("enabled"))
    if action not in {"reset", "disable-all", "save"} or not chosen.issubset(
        SLOTS.keys() & set(settings.PROJECTWIKI_PLUGINS)
    ):
        return HttpResponseBadRequest("请选择站点提供的插件。")
    response = redirect("explore")
    if action == "reset":
        response.delete_cookie(selection.COOKIE, samesite="Lax")
        response.delete_cookie(COOKIE, samesite="Lax")
    else:
        value = [] if action == "disable-all" else sorted(chosen)
        response.set_cookie(
            COOKIE,
            signing.dumps(value, salt=COOKIE),
            max_age=AGE,
            httponly=True,
            secure=settings.SESSION_COOKIE_SECURE,
            samesite="Lax",
        )
    return response
