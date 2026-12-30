"""Anonymous lookup of public material. Index plugins may only suggest identifiers."""

from itertools import islice, zip_longest

from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import children, history_documents, runtime
from .inputs import StrictSerializer, Text

LABELS = {
    "all": "全部",
    "software": "软件",
    "condition": "条件",
    "feedback": "反馈",
    "artifact": "加工结果",
}
PUBLIC = ("kind", "id", "title", "excerpt", "href", "software", "revision_ids", "producer")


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


def _ids(value, q):
    if not isinstance(value, dict) or value.keys() - {q}:
        raise ValueError
    ids = value.get(q, [])
    if (
        not isinstance(ids, list)
        or len(ids) > 64
        or any(not isinstance(i, str) or not 1 <= len(i) <= 100 for i in ids)
    ):
        raise ValueError
    return list(dict.fromkeys(ids))


def _lookup(request, q, kind):
    plugins = children.active("indexes", request)
    warnings = []
    groups = []
    cache = {}
    if not plugins:
        warnings.append("未启用检索子插件，请在插件管理中选择索引。")
    else:
        for category in history_documents.KINDS if kind == "all" else (kind,):
            ids = runtime.call(
                request,
                "indexes",
                "retrieve",
                plugins=plugins,
                phrases=(q,),
                warnings=warnings,
                kind=category,
                cache=cache,
                validate=lambda value: _ids(value, q),
            )
            if ids is None:
                warnings.append("索引暂不可用，结果可能不完整。")
                break
            if ids:
                rows = history_documents.resolve(category, ids)
                groups.append([{k: rows[i][k] for k in PUBLIC} for i in ids if i in rows])
    merged = (row for batch in zip_longest(*groups) for row in batch if row is not None)
    results = list(islice(merged, 30))
    warnings = [m for m in warnings if isinstance(m, str) and m.strip()]
    if not results and not warnings:
        warnings.append("没有找到可显示的记录。索引可能尚未同步，不能据此排除已有方案。")
    return dict(mode="history", results=results, warnings=list(dict.fromkeys(warnings)))


@never_cache
@api_view(["POST"])
@permission_classes([AllowAny])
def history_api(request):
    _require(request)
    query = Query(data=request.data)
    query.is_valid(raise_exception=True)
    return Response(_lookup(request, **query.validated_data))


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
        context.update(_lookup(request, **query.validated_data))
        for row in context["results"]:
            row["category"] = LABELS[row["kind"]]
    return render(request, "wiki/history.html", context)
