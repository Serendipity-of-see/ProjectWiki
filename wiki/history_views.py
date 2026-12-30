"""Anonymous lookup of public material. Index plugins may only suggest identifiers."""

from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import runtime
from .history_lookup import lookup
from .inputs import StrictSerializer, Text

LABELS = {
    "all": "全部",
    "software": "软件",
    "condition": "条件",
    "feedback": "反馈",
    "artifact": "加工结果",
}


class Query(StrictSerializer):
    q = Text(max_length=240)
    kind = serializers.ChoiceField(choices=LABELS, default="all")

    def to_internal_value(self, data):
        if hasattr(data, "lists") and any(len(values) != 1 for _, values in data.lists()):
            raise serializers.ValidationError(
                {"non_field_errors": ["请只提供一个查询词和一个类型。"]}
            )
        return super().to_internal_value(data)


def _require(request):
    active = runtime.active(request)
    if "research" not in active or getattr(active.get("indexes"), "HISTORY_API", None) != 1:
        raise Http404


@never_cache
@api_view(["POST"])
@permission_classes([AllowAny])
def history_api(request):
    _require(request)
    query = Query(data=request.data)
    query.is_valid(raise_exception=True)
    return Response(lookup(request, **query.validated_data))


@never_cache
@require_GET
def history(request):
    _require(request)
    context = {"nav": "research", "kinds": LABELS, "kind": "all"}
    if request.GET:
        query = Query(data=request.GET)
        if not query.is_valid():
            return render(
                request,
                "wiki/history.html",
                {**context, "error": "请检查类型并输入 1 至 240 字的检索词。"},
                status=400,
            )
        context.update(query.validated_data)
        context.update(lookup(request, **query.validated_data))
        for row in context["results"]:
            row["category"] = LABELS[row["kind"]]
    return render(request, "wiki/history.html", context)
