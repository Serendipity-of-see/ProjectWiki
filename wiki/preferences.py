"""Browser-local presentation choices. Only maintainers register assets and providers."""

from django.conf import settings
from django.core import signing
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

THEMES = {
    "paper": dict(label="纸白", description="白底深字，适合日常阅读", css="wiki/themes/paper.css"),
    "slate": dict(label="雾蓝", description="浅蓝背景，柔和对比", css="wiki/themes/slate.css"),
    "night": dict(
        label="石墨夜", description="深色背景，适合暗光环境", css="wiki/themes/night.css"
    ),
}
LAYOUTS = {
    "list": dict(label="列表", description="逐行浏览软件和依据", template="wiki/layouts/list.html"),
    "grid": dict(label="卡片", description="并排浏览多个候选", template="wiki/layouts/grid.html"),
}
GROUPERS = {
    "default": dict(label="跟随站点", description="使用站点当前的分组方式", provider=None),
    "source": dict(
        label="按来源", description="按反馈所在的网站归类", provider="wiki.grouping.by_source"
    ),
    "feature": dict(
        label="按功能", description="同一条反馈可归入多个功能", provider="wiki.grouping.by_feature"
    ),
    "off": dict(label="关闭分组", description="将全部反馈列在一起", provider=""),
}
OPTIONS = {"theme": THEMES, "layout": LAYOUTS, "grouping": GROUPERS}
DEFAULTS = {"theme": "paper", "layout": "list", "grouping": "default"}
COOKIE = "projectwiki_prefs"
MAX_AGE = 365 * 24 * 60 * 60


def current(request):
    """Retired options fall back independently without losing other preferences."""
    prefs = DEFAULTS.copy()
    if not (raw := request.COOKIES.get(COOKIE)):
        return prefs
    try:
        saved = signing.loads(raw, salt=COOKIE, max_age=MAX_AGE)
    except signing.BadSignature:
        return prefs
    if isinstance(saved, dict):
        for field, choices in OPTIONS.items():
            value = saved.get(field)
            if isinstance(value, str) and value in choices:
                prefs[field] = value
    return prefs


@require_POST
def update(request):
    data = request.POST
    fields = data.keys() - {"csrfmiddlewaretoken", "next", "reset"}
    reset = data.get("reset") == "1"
    if (
        not (fields or reset)
        or request.FILES
        or ("reset" in data and not reset)
        or any(len(values) != 1 for _, values in data.lists())
        or any(key not in OPTIONS or data[key] not in OPTIONS[key] for key in fields)
    ):
        return JsonResponse({"error": "请选择有效的界面选项。"}, status=400)

    prefs = DEFAULTS if reset else current(request) | {key: data[key] for key in fields}
    if request.get_preferred_type(["text/html", "application/json"]) == "application/json":
        response = JsonResponse(prefs)
    else:
        target = data.get("next", "")
        if not url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            target = reverse("explore")
        response = HttpResponseRedirect(target)

    if reset:
        response.delete_cookie(COOKIE, samesite="Lax")
    else:
        response.set_cookie(
            COOKIE,
            signing.dumps(prefs, salt=COOKIE),
            max_age=MAX_AGE,
            secure=settings.SESSION_COOKIE_SECURE,
            httponly=True,
            samesite="Lax",
        )
    return response
