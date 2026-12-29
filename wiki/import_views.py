"""Preview installed snapshots. Only server-side rows can become contributions."""

import logging
from collections import Counter

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import children, collection, intake, runtime
from .import_contract import checked

logger = logging.getLogger(__name__)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def index(request):
    providers = runtime.active(request)
    parent = providers.get("external")
    if not callable(getattr(parent, "load", None)):
        raise Http404
    adapters = children.active("external", request)
    posting = request.method == "POST"
    data = request.POST if posting else request.GET
    if posting and (
        request.FILES
        or data.keys() - {"csrfmiddlewaretoken", "source", "selected"}
        or len(data.getlist("source")) != 1
        or not 1 <= len(data.getlist("selected")) <= 10
    ):
        return HttpResponseBadRequest("请从当前来源选择 1 至 10 条资料。")
    key = data.get("source", next(iter(adapters), ""))
    if key and key not in adapters:
        raise Http404
    context = {
        "nav": "imports",
        "source": key,
        "sources": [(k, getattr(child, "CHILD_LABEL", k)) for k, child in adapters.items()],
    }
    if not key:
        if posting:
            raise Http404
        return render(request, "wiki/imports.html", context)
    if posting:
        try:
            with collection.exclusive(key):
                return _preview(request, context, parent, adapters[key], "discovery" in providers)
        except collection.SourceBusy as exc:
            return HttpResponse(str(exc), status=409)
    return _preview(request, context, parent, adapters[key], "discovery" in providers)


def _preview(request, context, parent, adapter, discovery):
    posting = request.method == "POST"
    key = context["source"]
    try:
        rows = checked(parent.load(adapter))
    except runtime.PROPAGATE:
        raise
    except Exception:
        logger.warning("Unreadable import snapshot: %s", key, exc_info=True)
        context["failed"] = True
        return render(request, "wiki/imports.html", context, status=503)
    if posting:
        try:
            count = intake.submit(
                request.user,
                rows,
                request.POST.getlist("selected"),
                discovery=discovery,
                detect_updates=True,
            )
        except intake.IntakeError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"已提交 {count} 条原始资料，等待审核。")
            return redirect("mine")
    items = intake.preview(rows, discovery=discovery, detect_updates=True)
    counts = Counter(i["status"] for i in items)
    filters = {
        "all": "全部",
        "new": "新增",
        "changed": "有差异",
        "unchanged": "内容一致",
        "blocked": "跳过",
    }
    mode = request.GET.get("filter", "all")
    if mode not in filters:
        return HttpResponseBadRequest("无效的筛选条件。")
    counts["all"] = len(items)
    counts["blocked"] += counts["duplicate"]
    context.update(
        filters=[(k, v, counts[k]) for k, v in filters.items()], mode=mode, total=len(items)
    )
    if mode != "all":
        items = [
            i
            for i in items
            if i["status"] == mode or (mode == "blocked" and i["status"] == "duplicate")
        ]
    context["page"] = Paginator(items, 20).get_page(request.GET.get("page"))
    context["can_submit"] = any(item["status"] in {"new", "changed"} for item in context["page"])
    context["available"] = counts["new"] + counts["changed"]
    return render(request, "wiki/imports.html", context, status=409 if posting else 200)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def sources(request):
    if not callable(getattr(runtime.active(request).get("external"), "load", None)):
        raise Http404
    adapters = children.active("external", request)
    admin = request.user.is_superuser or (
        settings.DEMO and request.user.has_perm("wiki.edit_analysis")
    )
    if request.method == "POST":
        if not admin:
            raise PermissionDenied
        data = request.POST
        key = data.get("source")
        adapter = adapters.get(key)
        action = data.get("action")
        if (
            request.FILES
            or data.keys() - {"csrfmiddlewaretoken", "source", "action", "targets"}
            or any(len(values) != 1 for _, values in data.lists())
            or action not in {"pause", "resume", "set", "clear"}
            or not callable(getattr(adapter, "refresh", None))
        ):
            return HttpResponseBadRequest("请选择可用的采集来源。")
        targets = [s.strip() for s in data.get("targets", "").splitlines() if s.strip()]
        try:
            collection.configure(key, adapter, action, targets, browser=True)
        except ValueError as exc:
            messages.error(request, str(exc))
        except OSError:
            messages.error(request, "清单保存失败，请检查本地目录。")
        else:
            messages.success(request, "清单已更新。已有快照和公开词条未改变。")
        return redirect("sources")

    cards = []
    for key, adapter in adapters.items():
        card = {
            "key": key,
            "label": getattr(adapter, "CHILD_LABEL", key),
            "can_refresh": callable(getattr(adapter, "refresh", None)),
        }
        try:
            saved = collection.plan(key)
            targets = saved["targets"]
            card.update(
                count=len(targets),
                paused=saved["paused"],
                history=collection.status(key)["history"],
                incompatible=bool(targets and saved.get("provider") != adapter.__name__),
            )
            if admin and callable(getattr(adapter, "validate_targets", None)):
                card.update(
                    editable=True, targets="\n".join(targets) if not card["incompatible"] else ""
                )
        except (OSError, ValueError, KeyError, TypeError):
            card["failed"] = True
        cards.append(card)
    return render(request, "wiki/sources.html", {"nav": "sources", "cards": cards, "manage": admin})
