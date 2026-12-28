"""Source submissions, private receipts and moderation, with or without plugins."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from rest_framework.exceptions import APIException

from . import basic, entry_types, runtime, visibility, workflow
from .core_forms import SourceForm
from .models import Revision, Submission
from .presentation import STATES


def error_text(data):
    if isinstance(data, dict):
        return error_text(list(data.values()))
    if isinstance(data, list):
        return " ".join(error_text(item) for item in data)
    return str(data)


def _editable(user, object_id):
    public = basic.object_data(object_id)
    row = get_object_or_404(
        Revision.objects.select_related("entry__entity"),
        pk=public["revision_id"],
        status="published",
        entry__visible=True,
    )
    if not workflow.can_correct(user, row):
        raise PermissionDenied
    return row


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def compose(request, object_id=None):
    revision = _editable(request.user, object_id) if object_id else None
    if revision:
        types = {}
        schema = entry_types.editable_schema(
            revision.entry.type_key, revision.type_version, revision
        )
    else:
        types = entry_types.latest()
        schema = types.get(request.GET.get("type", "core.source"))
        if schema is None:
            raise Http404("此类型当前不接受新投稿。")

    form = SourceForm(
        request.POST if request.method == "POST" else None,
        schema=schema,
        revision=revision,
        entity=request.GET.get("entity"),
    )
    if request.method == "POST" and form.is_valid():
        try:
            result = workflow.submit(
                request.user, form.payload(), discovery="discovery" in runtime.active(request)
            )
        except APIException as exc:
            form.add_error(None, error_text(exc.detail))
        else:
            item = result["items"][0]
            label = STATES.get(item["status"], item["status"])
            messages.success(request, ("已沿用现有记录 · " if item["reused"] else "") + label)
            return redirect("mine")
    return render(
        request,
        "wiki/core/compose.html",
        {"form": form, "schema": schema, "types": types, "revision": revision, "mode": "basic"},
    )


def _receipt_row(user, row, reused, discovery):
    item = {
        "object_id": row.entry_id,
        "number": row.number,
        "reused": reused,
        "label": STATES.get(row.status, row.status),
    }
    if row.entry.kind != "source" and not discovery:
        item["title"] = "请启用相应插件后查看加工结果"
    elif visibility.readable(row):
        item.update(title=row.title, public=True)
    elif (
        row.entry.visible
        and row.entry.kind == "source"
        and row.status in {"pending", "rejected"}
        and row.author_id == user.pk
    ):
        item["title"] = row.title
    return item


@never_cache
@login_required
@require_safe
def mine(request):
    page = Paginator(Submission.objects.filter(user=request.user).order_by("-pk"), 15).get_page(
        request.GET.get("page")
    )
    discovery = "discovery" in runtime.active(request)
    revision_ids = {item["revision_id"] for batch in page for item in batch.items}
    revisions = Revision.objects.select_related("entry")
    if discovery:
        revisions = revisions.prefetch_related("evidence__entry")
    revision_map = revisions.in_bulk(revision_ids)
    for batch in page:
        batch.rows = [
            _receipt_row(request.user, row, ref["reused"], discovery)
            for ref in batch.items
            if (row := revision_map.get(ref["revision_id"]))
        ]
    return render(request, "wiki/mine.html", {"batches": page, "nav": "mine"})


def _changes(row):
    current = row.entry.current
    fields = {
        "title": "标题",
        "text": "内容",
        "url": "出处",
        "version": "适用版本",
        "published_at": "发布日期",
        "type_version": "类型版本",
        "attributes": "专属字段",
    }
    return [label for key, label in fields.items() if getattr(row, key) != getattr(current, key)]


@never_cache
@permission_required("wiki.review_source", raise_exception=True)
@require_safe
def queue(request):
    discovery = "discovery" in runtime.active(request)
    pending = Revision.objects.filter(
        status="pending", entry__visible=True, entry__kind="source"
    ).select_related("author", "entry__entity", "entry__current")
    page = Paginator(pending.order_by("pk"), 15).get_page(request.GET.get("page"))
    for row in page:
        row.review_fields = tuple(row.attributes.items())
        if row.entry.current_id:
            row.entry.current.review_fields = tuple(row.entry.current.attributes.items())
            row.changes = _changes(row)
        row.can_accept = workflow.can_accept(row, discovery=discovery)
    return render(request, "wiki/queue.html", {"pending": page, "nav": "queue"})


@require_POST
@permission_required("wiki.review_source", raise_exception=True)
def decide(request, revision_id):
    action = request.POST.get("action")
    if action == "withdraw" and request.POST.get("withdraw_confirm") != "yes":
        messages.error(request, "请先确认撤回该资料及所有历史版本。")
        return redirect("queue")
    try:
        workflow.review(
            request.user,
            revision_id,
            action,
            reason=request.POST.get("reason", "").strip(),
            keep_old=request.POST.get("keep_old") == "yes",
            discovery="discovery" in runtime.active(request),
        )
    except APIException as exc:
        messages.error(request, error_text(exc.detail))
    else:
        messages.success(request, "已记录本次处理。")
    return redirect("queue")
