"""Bundled presentation provider. It changes the shell, never the query results."""

from django.templatetags.static import static

from .preferences import LAYOUTS, THEMES, current

PLUGIN_API = 1


def presentation(request):
    prefs = current(request)
    return {
        "shell_template": "wiki/workspace.html",
        "theme_css": THEMES[prefs["theme"]]["css"],
        "layout_template": LAYOUTS[prefs["layout"]]["template"],
        "themes": [
            {"key": key, **option, "href": static(option["css"])} for key, option in THEMES.items()
        ],
        "layouts": [{"key": key, **option} for key, option in LAYOUTS.items()],
    }
