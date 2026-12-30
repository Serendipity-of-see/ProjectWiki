"""Public reads and explicit contribution operations. No public model CRUD or token-based review endpoints."""

from django.http import Http404
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.vary import vary_on_cookie
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import basic, contracts, profiles, runtime, workflow
from .discovery import selection
from .inputs import StrictSerializer, Text
from .presentation import is_catalog_entry, public_revision, serialize_revision


def terms():
    return serializers.ListField(child=Text(max_length=180), max_length=40, default=list)


class Query(StrictSerializer):
    q = Text(default="", max_length=240, allow_blank=True)
    mode = serializers.ChoiceField(choices=("basic", "default"), default="default")
    preset = serializers.ChoiceField(choices=("user", "developer"), default="user")
    must = terms()
    prefer = terms()
    candidates = terms()
    page = serializers.IntegerField(default=1, min_value=1, max_value=100000)


@api_view(["POST"])
@permission_classes([AllowAny])
def search(request):
    data = Query(data=request.data)
    data.is_valid(raise_exception=True)
    query = data.validated_data
    result = None
    if query.pop("mode") != "basic":
        if "preset" not in request.data:
            query["preset"] = profiles.library(request)["view"]
        result = runtime.call(request, "discovery", "search", validate=contracts.results, **query)
    if result is None:
        result = basic.search(query["q"], query["page"])
        result["unapplied"] = [key for key in ("must", "prefer", "candidates") if query[key]]
        if query["preset"] != "user":
            result["unapplied"].append("preset")
    elif notes := selection.warnings(request):
        result = {**result, "warnings": result.get("warnings", []) + notes}
    return Response(result)


@never_cache
@vary_on_cookie
@api_view(["GET"])
@permission_classes([AllowAny])
def item(request, object_id):
    if (
        request.query_params.get("mode") == "basic"
        or "discovery" not in runtime.active(request)
        or not is_catalog_entry(object_id)
    ):
        return Response(
            basic.object_data(
                object_id,
                request.query_params.get("revision"),
                include_fields=request.query_params.get("mode") != "basic",
            )
        )
    row = public_revision(object_id, request.query_params.get("revision"))
    return Response(serialize_revision(row))


@api_view(["POST"])
def contribute(request):
    if request.user.has_perm("wiki.review_source") or request.user.has_perm("wiki.edit_analysis"):
        raise PermissionDenied("客户端请使用普通贡献者账号。")
    result = workflow.submit(
        request.user, request.data, discovery="discovery" in runtime.active(request)
    )
    return Response(result, status=status.HTTP_200_OK)


@api_view(["GET"])
def receipt(request, request_id):
    return Response(workflow.receipt(request.user, str(request_id)))


def _require_discovery(request):
    if request.query_params.get("mode") == "basic" or "discovery" not in runtime.active(request):
        raise Http404


@never_cache
@vary_on_cookie
@api_view(["GET"])
@permission_classes([AllowAny])
def comparisons(request, slug):
    from .analysis_artifacts import comparison_page
    from .models import Software

    _require_discovery(request)
    if "analysis" not in runtime.active(request):
        raise Http404
    before = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    cursor = (
        before.run_validation(request.query_params["before"])
        if "before" in request.query_params
        else None
    )
    return Response(comparison_page(get_object_or_404(Software, pk=slug), cursor))


@never_cache
@vary_on_cookie
@api_view(["GET"])
@permission_classes([AllowAny])
def results(request, slug):
    from .artifacts import public_results
    from .models import Software

    _require_discovery(request)
    return Response(
        {"software": slug, "results": public_results(get_object_or_404(Software, pk=slug))}
    )


@never_cache
@vary_on_cookie
@api_view(["GET"])
@permission_classes([AllowAny])
def relation(request, relation_id):
    from .relation_versions import public_history

    _require_discovery(request)
    rows = public_history(relation_id)
    if not rows:
        raise Http404
    return Response({"versions": rows})
