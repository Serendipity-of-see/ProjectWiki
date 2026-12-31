"""Private task management via CSRF-protected session forms."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from rest_framework.exceptions import APIException, ValidationError

from . import research_rounds, research_tasks, task_changes
from .core_views import error_text


def _form(request, keys):
    data = request.POST.copy()
    data.pop("csrfmiddlewaretoken", None)
    if request.FILES or set(data) != keys or any(len(v) != 1 for _, v in data.lists()):
        raise ValidationError("表单不完整或存在重复字段。")
    return data


def _version(value):
    if not value.isascii() or not value.isdigit() or len(value) > 10:
        raise ValidationError("版本无效。")
    return int(value)


def _error(request, exc):
    return render(
        request,
        "wiki/tasks.html",
        dict(
            nav="research", error=error_text(exc.detail), tasks=research_tasks.list_tasks(request)
        ),
        status=exc.status_code,
    )


@never_cache
@login_required
@require_GET
def tasks(request):
    return render(
        request, "wiki/tasks.html", dict(nav="research", tasks=research_tasks.list_tasks(request))
    )


@never_cache
@login_required
@require_POST
def save_task(request):
    try:
        update = "id" in request.POST
        data = _form(request, {"previous", "title"} | ({"id", "version"} if update else set()))
        changes = dict(id=data["id"], version=_version(data["version"])) if update else {}
        research_tasks.save(request, previous=data["previous"], title=data["title"], **changes)
    except APIException as exc:
        return _error(request, exc)
    messages.success(request, "已保存调研任务。")
    return redirect("research_tasks")


@never_cache
@login_required
@require_POST
def resume_task(request, task_id):
    try:
        _form(request, set())
        result, task = research_tasks.resume(request, task_id, with_meta=True)
    except APIException as exc:
        return _error(request, exc)
    state = result["round"]
    context = dict(
        nav="research",
        round_minutes=research_rounds.TTL // 60,
        auto=result,
        editing=task,
        task_refs=task_changes.references(result["report"] or {}).values(),
        candidate=state["candidate"],
        target_version=state["target_version"],
        continuing=True,
        removable={i["key"]: i["label"] for i in result["analysis"]["items"]}.items(),
    )
    return render(request, "wiki/auto_research.html", context)


@never_cache
@login_required
@require_POST
def delete_task(request, task_id):
    try:
        data = _form(request, {"version"})
        research_tasks.delete(request, task_id, _version(data["version"]))
    except APIException as exc:
        return _error(request, exc)
    messages.success(request, "已删除保存的任务。")
    return redirect("research_tasks")
