from django.conf import settings
from django.template.loader import get_template

from . import preferences, runtime


def _presentation(data):
    """Check both templates before letting either replace the core defaults."""
    if not isinstance(data, dict):
        raise TypeError("Workspace must return a dictionary")
    for field in ("shell_template", "layout_template"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise ValueError(f"Invalid {field}")
        get_template(data[field])
    if "theme_css" in data and not isinstance(data["theme_css"], str):
        raise TypeError("Invalid theme stylesheet")
    for field in ("themes", "layouts"):
        choices = data.get(field, ())
        if not isinstance(choices, (list, tuple)) or not all(isinstance(x, dict) for x in choices):
            raise TypeError(f"Invalid {field}")
    fields = ("shell_template", "layout_template", "theme_css", "themes", "layouts")
    return {field: data[field] for field in fields if field in data}


def site(request):
    providers = runtime.active(request)
    workspace = runtime.call(request, "workspace", "presentation", request, validate=_presentation)
    data = {
        "demo": settings.DEMO,
        "site_version": settings.PROJECTWIKI_VERSION,
        "plugins": providers,
        "can_import": callable(getattr(providers.get("external"), "load", None)),
        "shell_template": "wiki/core/base.html",
        "layout_template": "wiki/core/results.html",
        **(workspace or {}),
    }
    if "workspace" in providers or "grouping" in providers:
        data["prefs"] = preferences.current(request)
    if "grouping" in providers:
        data["groupers"] = [{"key": key, **value} for key, value in preferences.GROUPERS.items()]
    return data
