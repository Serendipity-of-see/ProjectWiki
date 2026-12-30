"""Read-only suggestions. Anonymous requests cannot select a provider or spend tokens."""

from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import analysis_artifacts, artifacts, children, runtime
from .agent_analysis import AgentSession
from .inputs import StrictSerializer, Text
from .models import Artifact


class Question(StrictSerializer):
    text = Text(max_length=600)
    include_similar = serializers.BooleanField(default=False)


def _session(request):
    active = runtime.active(request)
    if not {"discovery", "analysis", "research"} <= active.keys():
        raise Http404
    return AgentSession(
        active["analysis"], rankers=children.active("analysis", request), request=request
    )


@never_cache
@api_view(["GET"])
@permission_classes([AllowAny])
def analysis_reference(request, artifact_id):
    if not {"analysis", "discovery"} <= runtime.active(request).keys():
        raise Http404
    item = (
        Artifact.objects.filter(pk=artifact_id, kind__in=analysis_artifacts.KINDS.values())
        .select_related("entity")
        .first()
    )
    if not item:
        raise Http404
    rows = artifacts.public_results(item.entity, ids=[artifact_id])
    for group in analysis_artifacts.compare(item.entity, rows=rows):
        for row in group["rows"]:
            if row["id"] == str(artifact_id) and row["state"] == "active":
                return Response(row)
    raise Http404


@never_cache
@api_view(["POST"])
@permission_classes([AllowAny])
def analyze_api(request):
    session = _session(request)
    question = Question(data=request.data)
    question.is_valid(raise_exception=True)
    try:
        result = session.requirements(question.validated_data["text"])
        if question.validated_data["include_similar"]:
            result["similar"] = session.similar
        return Response(result)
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
            context["references"] = session.references
            context["similar"] = session.similar
        except ValueError:
            context["error"] = "请填写 1 至 600 字的明确需求。"
    return render(request, "wiki/analyze.html", context)
