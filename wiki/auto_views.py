"""Anonymous read-only entry points. External search is a separate operator action."""

from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import auto_research, research_rounds, research_tasks
from .core_views import error_text


def _form_data(data):
    """Only the three checkbox groups accept multiple distinct form values."""
    fields = {}
    for key, values in data.lists():
        if key in {"remove", "exclude", "restore"}:
            if len(set(values)) != len(values):
                raise ValidationError("请勿重复选择相同的条件或候选。")
            fields[key] = values
        elif len(values) != 1:
            raise ValidationError("请勿重复填写同一字段。")
        elif key != "csrfmiddlewaretoken":
            fields[key] = values[0]
    return fields


def _run(request, data):
    if hasattr(data, "lists") and any(len(values) != 1 for _, values in data.lists()):
        raise ValidationError("请勿重复填写同一字段。")
    question = auto_research.Question(data=data)
    question.is_valid(raise_exception=True)
    return auto_research.run(request, **question.validated_data)


@never_cache
@api_view(["POST"])
@permission_classes([AllowAny])
def auto_api(request):
    return Response(_run(request, request.data))


@never_cache
@require_http_methods(["GET", "POST"])
def auto_form(request):
    auto_research.require_plugins(request)
    context = {"nav": "research", "round_minutes": research_rounds.TTL // 60}
    if request.method == "POST":
        data = request.POST
        context.update(
            continuing=bool(data.get("previous", "").strip()),
            text=data.get("text", "")[:600],
            candidate=data.get("candidate", "")[:100],
            target_version=data.get("target_version", "")[:100],
        )
        try:
            if request.FILES:
                raise ValidationError("自动调研不接受文件。")
            fields = _form_data(data)
            if "edit_id" in fields or "edit_version" in fields:
                task_id = fields.pop("edit_id", "")
                version = fields.pop("edit_version", "")
                if not request.user.is_authenticated or not fields.get("previous"):
                    raise ValidationError("请登录后重新打开任务。")
                task = next(
                    (t for t in research_tasks.list_tasks(request) if t["id"] == task_id), None
                )
                if task and str(task["version"]) == version:
                    context["editing"] = task
                else:
                    context["detached"] = True
            result = _run(request, fields)
        except ValidationError as exc:
            context["error"] = error_text(exc.detail)
        else:
            context["auto"] = result
            if state := result.get("round"):
                context.update(candidate=state["candidate"], target_version=state["target_version"])
                if state["token"]:
                    # A single removal applies to every phrase aligned with that condition.
                    labels = {i["key"]: i["label"] for i in result["analysis"]["items"]}
                    context["removable"] = labels.items()
    return render(
        request, "wiki/auto_research.html", context, status=400 if "error" in context else 200
    )
