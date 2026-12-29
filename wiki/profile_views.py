"""Apply and manage previously validated combinations in this browser only."""

from secrets import token_hex

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from . import browser_options, children, profiles, runtime
from .discovery import selection


def overview(request):
    book = profiles.library(request)
    choices = profiles.registry(book["saved"])
    current = profiles.snapshot(request, book)
    active = choices.get(book["active"])
    warnings = current.warnings()
    if not active and book["active"]:
        warnings.append("该预设已下线，保留现有选择。")
    providers, options = runtime.resolve(request)
    if "discovery" in providers and getattr(providers["discovery"], "METHOD_API", None) != 1:
        warnings.append("当前软件发现插件不支持独立切换算法。")
    for item in options:
        if item["state"] == "加载失败":
            warnings.append(f"{item['slot'].title}加载失败。")
    return {
        "profile_label": active.label if active else "自定义",
        "profile_customized": bool(active and active.combo != current),
        "profile_warnings": warnings,
        "can_save_profile": sum(p.personal for p in choices.values()) < profiles.LIMIT,
        "profiles": [
            dict(
                key=key,
                active=key == book["active"],
                label=p.label,
                description=p.description,
                personal=p.personal,
                summary=p.summary(),
                warnings=p.combo.warnings(),
            )
            for key, p in choices.items()
        ],
    }


def reset(request, response):
    browser_options.write(response, children.COOKIE, None)
    book = profiles.library(request)
    profiles.apply(request, response, book, "site", profiles.site())
    profiles.remember(response, book)


@require_POST
def manage(request):
    data = request.POST
    action = data.get("action")
    required = "name" if action == "save" else "profile"
    if (
        action not in {"save", "apply", "delete"}
        or request.FILES
        or any(len(values) != 1 for _, values in data.lists())
        or data.keys() - {"csrfmiddlewaretoken"} != {"action", required}
    ):
        return HttpResponseBadRequest("请选择有效操作。")

    response = redirect("plugins")
    book = profiles.library(request)
    choices = profiles.registry(book["saved"])
    book["saved"] = {k: v for k, v in book["saved"].items() if k in choices and choices[k].personal}
    if action == "save":
        name = data["name"].strip()
        if not name or not name.isprintable() or len(name) > 24:
            messages.error(request, "请输入 1 至 24 个可显示字符作为组合名称。")
            return response
        if any(p.label.casefold() == name.casefold() for p in choices.values()):
            messages.error(request, "此名称已使用，请换一个名称。")
            return response
        if len(book["saved"]) >= profiles.LIMIT:
            messages.error(request, "请先删除一个组合。")
            return response
        key = "local-" + token_hex(6)
        profiles.save(book, key, name, profiles.snapshot(request, book))
        if key not in profiles.registry(book["saved"]):
            messages.error(request, "当前组合含已失效的选项，请重新选择后保存。")
            return response
        message = f"已在本浏览器保存「{name}」。"
    else:
        key = data["profile"]
        profile = choices.get(key)
        if not profile or (action == "delete" and not profile.personal):
            return HttpResponseBadRequest("请选择可用的预设。")
        if action == "apply":
            profiles.apply(request, response, book, key, profile)
            message = f"已应用「{profile.label}」。"
        else:
            del book["saved"][key]
            if key == book["active"]:
                book["active"] = ""
            message = "组合已删除，当前设置未改变。"
    profiles.remember(response, book)
    if len(response.cookies[profiles.COOKIE].OutputString()) > 4000:
        messages.error(request, "浏览器存储空间不足，请先删除一个组合。")
        return redirect("plugins")
    messages.success(request, message)
    return response


@require_http_methods(["GET", "POST"])
def plugins(request):
    if request.method == "GET":
        return render(
            request,
            "wiki/core/plugins.html",
            {
                "options": runtime.resolve(request)[1],
                "child_options": children.options(request),
                "nav": "plugins",
                "method_options": selection.options(request),
                **overview(request),
            },
        )
    action = request.POST.get("action")
    chosen = set(request.POST.getlist("enabled"))
    if (
        action not in {"reset", "disable-all", "save"}
        or len(request.POST.getlist("action")) != 1
        or request.FILES
        or request.POST.keys() - {"csrfmiddlewaretoken", "action", "enabled"}
        or not chosen.issubset(runtime.SLOTS.keys() & set(settings.PROJECTWIKI_PLUGINS))
    ):
        return HttpResponseBadRequest("请选择站点提供的插件。")
    response = redirect("explore")
    if action == "reset":
        reset(request, response)
    else:
        value = [] if action == "disable-all" else sorted(chosen)
        browser_options.write(response, runtime.COOKIE, value)
    return response
