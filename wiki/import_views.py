"""Preview installed snapshots. Only server-side rows can become contributions."""

import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import children, intake, runtime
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
    discovery = "discovery" in providers
    try:
        rows = checked(parent.load(adapters[key]))
    except runtime.PROPAGATE:
        raise
    except Exception:
        logger.warning("Unreadable import snapshot: %s", key, exc_info=True)
        context["failed"] = True
        return render(request, "wiki/imports.html", context, status=503)
    if posting:
        try:
            count = intake.submit(request.user, rows, data.getlist("selected"), discovery=discovery)
        except intake.IntakeError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"已提交 {count} 条原始资料，等待审核。")
            return redirect("mine")
    items = intake.preview(rows, discovery=discovery)
    context["page"] = Paginator(items, 20).get_page(request.GET.get("page"))
    context["can_submit"] = any(item["status"] == "new" for item in context["page"])
    context["available"] = sum(item["status"] == "new" for item in items)
    return render(request, "wiki/imports.html", context, status=409 if posting else 200)
