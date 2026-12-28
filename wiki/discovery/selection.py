"""Browser-local choices from the site's registry. Never load a method to list it."""

from django.conf import settings
from django.contrib import messages
from django.core import signing
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from .. import runtime
from .methods import SLOTS, choices_for

COOKIE = "pw_discovery_methods"


def _enabled(request):
    return getattr(runtime.active(request).get("discovery"), "METHOD_API", None) == 1


def selected(request) -> dict[str, str]:
    """Keep explicit overrides only. Retire missing choices independently."""
    if not _enabled(request):
        return {}
    try:
        saved = signing.loads(request.COOKIES[COOKIE], salt=COOKIE, max_age=runtime.AGE)
    except (KeyError, signing.BadSignature):
        return {}
    if not isinstance(saved, dict):
        return {}
    return {
        key: value
        for key, value in saved.items()
        if key in SLOTS and isinstance(value, str) and value in choices_for(key)
    }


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
    if overrides:
        response.set_cookie(
            COOKIE,
            signing.dumps(overrides, salt=COOKIE),
            max_age=runtime.AGE,
            httponly=True,
            secure=settings.SESSION_COOKIE_SECURE,
            samesite="Lax",
        )
        messages.success(request, "已保存发现算法设置。")
    else:
        response.delete_cookie(COOKIE, samesite="Lax")
        messages.success(request, "发现算法已跟随站点设置。")
    return response
