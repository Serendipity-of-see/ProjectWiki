"""Manage one parent's browser-local child choices at a time."""

from django.contrib import messages
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from . import browser_options, children


@require_POST
def save(request):
    data = request.POST
    parent = data.get("parent")
    action = data.get("action")
    selected = data.getlist("enabled")
    available = {
        item["key"]
        for group in children.options(request)
        if group["parent"] == parent
        for item in group["items"]
    }
    if (
        not available
        or action not in {"save", "reset"}
        or request.FILES
        or data.keys() - {"csrfmiddlewaretoken", "parent", "action", "enabled"}
        or any(len(data.getlist(k)) != 1 for k in ("parent", "action"))
        or len(selected) != len(set(selected))
        or not set(selected) <= available
    ):
        return HttpResponseBadRequest("请选择当前父插件提供的子插件。")
    overrides = children.disabled(request)
    if action == "save" and available.difference(selected):
        overrides[parent] = sorted(available.difference(selected))
    else:
        overrides.pop(parent, None)
    response = redirect("plugins")
    browser_options.write(response, children.COOKIE, overrides or None, compress=True)
    if len(response.cookies[children.COOKIE].OutputString()) > 4000:
        return HttpResponseBadRequest("选择过多，无法在此浏览器保存。")
    messages.success(request, "已更新该组子插件设置。")
    return response
