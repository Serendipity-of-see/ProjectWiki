"""Browser-local choices from the site's registry. Never load a method to list it."""

from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from .. import browser_options, runtime
from .methods import SLOTS, choices_for

COOKIE = "pw_discovery_methods"


def _enabled(request):
    return getattr(runtime.active(request).get("discovery"), "METHOD_API", None) == 1


def requested(request) -> dict[str, str]:
    return {
        key: value
        for key, value in browser_options.read(request, COOKIE, {}).items()
        if isinstance(value, str)
    }


def selected(request) -> dict[str, str]:
    """Keep explicit overrides only. Retire missing choices independently."""
    if not _enabled(request):
        return {}
    return {k: v for k, v in requested(request).items() if k in SLOTS and v in choices_for(k)}


def retired(overrides):
    return [
        f"{SLOTS.get(k, '部分')}算法已下线，跟随站点设置。"
        for k, v in overrides.items()
        if k not in SLOTS or v not in choices_for(k)
    ]


def warnings(request):
    overrides = requested(request)
    if overrides and not _enabled(request):
        return ["当前软件发现插件不支持独立切换算法。"]
    return retired(overrides)


def search_hint(request, metadata):
    if not _enabled(request):
        return ""
    rule = metadata.get("retrieval", {})
    if rule.get("state") == "unused":
        default = settings.PROJECTWIKI_METHOD_DEFAULTS.get("retrieval")
        key = selected(request).get("retrieval", default)
    elif rule.get("state") == "active":
        key = rule.get("id")
    else:
        return ""
    return settings.PROJECTWIKI_SEARCH_HINTS.get(key, "") if isinstance(key, str) else ""


def options(request):
    if not _enabled(request):
        return []
    current = selected(request)
    fields = []
    for key, label in SLOTS.items():
        choices = choices_for(key)
        default = settings.PROJECTWIKI_METHOD_DEFAULTS.get(key, "default")
        fields.append(
            dict(
                key=key,
                label=label,
                choices=choices.items(),
                default_label=choices.get(default, "未配置"),
                selected=current.get(key, ""),
            )
        )
    return fields


@require_POST
def save(request):
    if not _enabled(request):
        raise Http404
    data = request.POST
    action = data.get("action")
    fields = data.keys() - {"csrfmiddlewaretoken", "action"}
    if (
        action not in {"save", "reset"}
        or (action == "save" and not fields)
        or request.FILES
        or any(len(values) != 1 for _, values in data.lists())
        or any(
            key not in SLOTS or (data[key] and data[key] not in choices_for(key)) for key in fields
        )
    ):
        return HttpResponseBadRequest("请选择站点提供的发现算法。")

    overrides = {}
    if action == "save":
        updates = selected(request) | {key: data[key] for key in fields}
        overrides = {key: value for key, value in updates.items() if value}

    response = redirect("plugins")
    browser_options.write(response, COOKIE, overrides or None)
    if overrides:
        messages.success(request, "已保存发现算法设置。")
    else:
        messages.success(request, "发现算法已跟随站点设置。")
    return response
