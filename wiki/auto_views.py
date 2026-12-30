"""Anonymous read-only entry points. External search is a separate operator action."""

from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import auto_research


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
    context = {"nav": "research"}
    if request.method == "POST":
        data = request.POST.copy()
        data.pop("csrfmiddlewaretoken", None)
        context.update(
            text=data.get("text", "")[:600],
            candidate=data.get("candidate", "")[:100],
            target_version=data.get("target_version", "")[:100],
        )
        try:
            if request.FILES:
                raise ValidationError()
            context["auto"] = _run(request, data)
        except ValidationError:
            context["error"] = "请检查需求、软件标识及版本。指定版本时必须填写已收录的软件标识。"
    return render(
        request, "wiki/auto_research.html", context, status=400 if "error" in context else 200
    )
