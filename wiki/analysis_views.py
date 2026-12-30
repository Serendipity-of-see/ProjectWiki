"""Read-only suggestions. Anonymous requests cannot select a provider or spend tokens."""

from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import runtime
from .analysis import Session
from .inputs import StrictSerializer, Text


class Question(StrictSerializer):
    text = Text(max_length=600)


def _session(request):
    active = runtime.active(request)
    if not {"discovery", "analysis", "research"} <= active.keys():
        raise Http404
    return Session(active["analysis"])


@never_cache
@api_view(["POST"])
@permission_classes([AllowAny])
def analyze_api(request):
    session = _session(request)
    question = Question(data=request.data)
    question.is_valid(raise_exception=True)
    try:
        return Response(session.requirements(question.validated_data["text"]))
    except ValueError:
        return Response({"detail": "无法拆分，请提供明确的需求。"}, status=400)


@never_cache
@require_http_methods(["GET", "POST"])
def analyze_form(request):
    session = _session(request)
    context = {"nav": "research"}
    if request.method == "POST":
        if (
            request.FILES
            or len(request.POST.getlist("text")) != 1
            or request.POST.keys() - {"text", "csrfmiddlewaretoken"}
        ):
            return HttpResponseBadRequest("请仅填写需求。")
        question = Question(data={"text": request.POST["text"]})
        context["text"] = request.POST["text"][:600]
        try:
            if not question.is_valid():
                raise ValueError
            context["suggestions"] = session.requirements(question.validated_data["text"])
        except ValueError:
            context["error"] = "请填写 1 至 600 字的明确需求。"
    return render(request, "wiki/analyze.html", context)
