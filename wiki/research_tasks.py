"""Account-private operations shared by session forms and the token API."""

from django.conf import settings
from django.http import Http404
from rest_framework.exceptions import PermissionDenied, ValidationError

from . import auto_research, research_rounds, task_snapshot
from .inputs import Identifier, PositiveInteger, Text
from .models import ResearchTask
from .workflow import Conflict, _write


def _owned(request):
    if not request.user.is_authenticated or not request.user.is_active:
        raise PermissionDenied()
    return ResearchTask.objects.filter(owner=request.user)


def _meta(task):
    return dict(
        id=str(task.pk),
        title=task.title,
        version=task.version,
        updated_at=task.updated_at.isoformat(),
    )


def list_tasks(request):
    tasks = _owned(request).defer("snapshot").order_by("-updated_at", "id")
    return [_meta(task) for task in tasks]


def _current(request, task_id, version):
    version = PositiveInteger().run_validation(version)
    task = _owned(request).select_for_update().defer("snapshot").filter(pk=task_id).first()
    if not task:
        raise Http404
    if task.version != version:
        raise Conflict("任务已被更新，请重新打开后再操作。")
    return task


def save(request, *, previous, title, id=None, version=None):
    owned = _owned(request)
    title = Text(max_length=120).run_validation(title)
    if (id is None) != (version is None):
        raise ValidationError("覆盖任务需要同时指定标识和版本。")
    if id is not None:
        id = Identifier().run_validation(str(id))
    token = Text(max_length=43).run_validation(previous)
    snapshot = task_snapshot.freeze(research_rounds.resume(request, token))
    with _write():
        if id is None:
            if owned.count() >= 100:
                raise ValidationError("已保存 100 个任务，请先删除不需要的任务。")
            task = ResearchTask(owner=request.user)
        else:
            task = _current(request, id, version)
            task.version += 1
        task.title = title
        task.snapshot = snapshot
        task.save()
    return _meta(task)


def resume(request, task_id, *, with_meta=False):
    task = _owned(request).filter(pk=task_id).first()
    if not task:
        raise Http404
    state = task_snapshot.thaw(task.snapshot)
    result = auto_research.run(request, saved_state=state)
    if task.snapshot.get("build") != settings.PROJECTWIKI_VERSION:
        result["warnings"].append("站点版本已变更，已按当前规则重新评估。")
    return (result, _meta(task)) if with_meta else result


def delete(request, task_id, version):
    with _write():
        _current(request, task_id, version).delete()
