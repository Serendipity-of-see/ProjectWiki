"""The browser and independent client read the same evidence. No review or write privileges."""

from django.conf import settings
from django.contrib import messages
from django.core import signing
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import profiles, runtime
from .api import Query
from .inputs import Text
from .research import MAX_AGE, previous, report

COOKIE = "pw_research"
INVALID = "修订记录已过期或无法验证，请重新读取当前资料。"


class ResearchQuery(Query):
    since = Text(max_length=3800, allow_blank=True, default="")
    target_version = Text(max_length=100, allow_blank=True, default="")

    def validate(self, attrs):
        if attrs["target_version"] and len(attrs["candidates"]) != 1:
            raise ValidationError("核对版本时请限定一个软件标识。")
        return attrs


def _query(request, fields):
    data = ResearchQuery(data=fields)
    data.is_valid(raise_exception=True)
    query = data.validated_data
    if query.pop("mode") == "basic":
        raise Http404
    if "preset" not in fields:
        query["preset"] = profiles.library(request)["view"]
    return query


@never_cache
@api_view(["POST"])
@permission_classes([AllowAny])
def research_api(request):
    query = _query(request, request.data)
    try:
        known = previous(query.pop("since"))
    except signing.BadSignature:
        return Response({"detail": INVALID}, status=400)
    page = report(request, query, known, compact=True)
    if page is None:
        raise Http404
    return Response(page)


def _remember(request):
    response = redirect(request.get_full_path())
    if request.POST.get("action") == "forget":
        response.delete_cookie(COOKIE, samesite="Lax")
        return response
    token = request.POST.get("checkpoint", "")
    try:
        if request.POST.get("action") != "remember" or not previous(token):
            return HttpResponseBadRequest("当前页没有可记录的修订。")
    except signing.BadSignature:
        return HttpResponseBadRequest(INVALID)
    response.set_cookie(
        COOKIE,
        token,
        max_age=MAX_AGE,
        httponly=True,
        secure=settings.SESSION_COOKIE_SECURE,
        samesite="Lax",
    )
    messages.success(request, "已记住本页列出的原始修订。再次调研会标出新增和更正。")
    return response


def _display(page):
    refs = {row["entry_id"]: row for row in page["evidence"]}
    for row in page["results"]:
        row["discussions"] = [[refs[key] for key in ids] for ids in row["threads"]]
        row["docs"] = [refs[key] for key in row["documents"]]
        for topic in row["topics"]:
            topic["discussions"] = [[refs[key] for key in group] for group in topic["groups"]]
        row["related"] = [r for r in page["relations"] if row["slug"] in (r["source"], r["target"])]
        for discussion in row["discussions"]:
            for ref in discussion:
                ref["signals"] = [
                    label for label, ids in row["signals"].items() if ref["entry_id"] in ids
                ]


@never_cache
@require_http_methods(["GET", "POST"])
def research(request):
    if "research" not in runtime.active(request):
        raise Http404
    if request.method == "POST":
        return _remember(request)
    params = request.GET
    fields = {key: params.getlist(key) for key in ("must", "prefer", "candidates")}
    for key in ("preset", "q", "page", "target_version"):
        if key in params:
            fields[key] = params[key]
    try:
        query = _query(request, fields)
    except ValidationError:
        return HttpResponseBadRequest("请检查需求长度、条件、候选标识和页码。")
    query.pop("since")
    try:
        known = previous(request.COOKIES.get(COOKIE))
    except signing.BadSignature:
        known = {}
        messages.warning(request, INVALID)
    page = report(request, query, known)
    if page is None:
        messages.warning(request, "当前发现插件不支持调研快照，请直接核对原始词条。")
        return redirect("entries")
    if params.get("download") == "1":
        return JsonResponse(
            page,
            json_dumps_params={"ensure_ascii": False},
            headers={"Content-Disposition": 'attachment; filename="projectwiki-research.json"'},
        )
    _display(page)
    clean = params.copy()
    clean.pop("page", None)
    clean.pop("download", None)
    unrestricted = clean.copy()
    for key in ("prefer", "candidates", "target_version"):
        unrestricted.pop(key, None)
    conditions = runtime.discovery_pipeline(request).data.conditions
    keys = {term.key for term in conditions}
    return render(
        request,
        "wiki/research.html",
        {
            **query,
            **page,
            "nav": "research",
            "conditions": conditions,
            "extra_must": [value for value in query["must"] if value not in keys],
            "unrestricted": unrestricted.urlencode(),
            "has_previous": bool(known),
            "params": clean.urlencode(),
            "changed": [ref for ref in page["evidence"] if ref["state"] != "unchanged"],
        },
    )
