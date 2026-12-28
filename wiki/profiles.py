"""Browser presets describe choices, never providers, permissions or research data."""

import logging
import re
from dataclasses import asdict, dataclass, field

from django.conf import settings

from . import browser_options, preferences, runtime
from .discovery import methods, selection

COOKIE = "pw_profiles"
LIMIT = 5
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Combination:
    enabled: tuple[str, ...]
    view: str = "user"
    layout: str = "list"
    grouping: str = "default"
    methods: dict[str, str] = field(default_factory=dict)

    @classmethod
    def parse(cls, enabled, **fields):
        # An ID can outlive its provider. Resolve it only against today's registries.
        if not isinstance(enabled, (tuple, list)) or not all(isinstance(x, str) for x in enabled):
            raise ValueError
        combo = cls(enabled=tuple(sorted(set(enabled))), **fields)
        if combo.view not in ("user", "developer") or not isinstance(combo.methods, dict):
            raise ValueError
        for key, options in (
            (combo.layout, preferences.LAYOUTS),
            (combo.grouping, preferences.GROUPERS),
        ):
            if not isinstance(key, str) or (
                key not in options and not re.fullmatch(r"[\w.-]{1,64}", key)
            ):
                raise ValueError
        ids = (*combo.enabled, *combo.methods, *combo.methods.values())
        if not all(isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", x) for x in ids):
            raise ValueError
        return combo

    def warnings(self):
        notices = []
        for key in self.enabled:
            slot = runtime.SLOTS.get(key)
            if not slot or key not in settings.PROJECTWIKI_PLUGINS:
                notices.append(f"{slot.title if slot else '部分插件'}不可用。")
            elif not all(
                dep in self.enabled and dep in settings.PROJECTWIKI_PLUGINS for dep in slot.requires
            ):
                notices.append(f"{slot.title}依赖的插件未启用。")
        if "discovery" in self.enabled:
            notices.extend(selection.retired(self.methods))
        if self.layout not in preferences.LAYOUTS:
            notices.append("原布局不可用，改用列表。")
        if self.grouping not in preferences.GROUPERS:
            notices.append("原分组方式不可用，跟随站点设置。")
        return notices

    def summary(self):
        parts = []
        if "discovery" in self.enabled:
            for key in methods.SLOTS:
                if key not in ("classification", "retrieval") and key not in self.methods:
                    continue
                default = settings.PROJECTWIKI_METHOD_DEFAULTS.get(key, "default")
                choices = methods.choices_for(key)
                value = choices.get(self.methods.get(key), choices.get(default, "不可用"))
                parts.append((methods.SLOTS[key], value))
            group = preferences.GROUPERS.get(self.grouping, preferences.GROUPERS["default"])
            parts.append(("分组", group["label"] if "grouping" in self.enabled else "逐条反馈"))
        else:
            parts.append(("内容", "基础词条"))
        if "workspace" in self.enabled and "discovery" in self.enabled:
            parts.append(
                ("布局", preferences.LAYOUTS.get(self.layout, preferences.LAYOUTS["list"])["label"])
            )
        elif "workspace" not in self.enabled:
            parts.append(("布局", "基础外观"))
        else:
            parts.append(("布局", "工作区"))
        return parts


@dataclass(frozen=True)
class Profile:
    label: str
    combo: Combination
    description: str = ""
    personal: bool = False

    def summary(self):
        if self.personal and "discovery" in self.combo.enabled:
            view = "开发参考" if self.combo.view == "developer" else "找软件"
            return [("视角", view), *self.combo.summary()]
        return self.combo.summary()


def site():
    return Profile(
        "跟随站点",
        Combination(tuple(sorted(runtime.SLOTS.keys() & set(settings.PROJECTWIKI_PLUGINS)))),
        "使用站点提供的插件和默认算法，随站点更新。",
    )


def registry(saved):
    choices = {"site": site()}
    for personal, entries in ((False, settings.PROJECTWIKI_PROFILES), (True, saved)):
        for key, spec in entries.items():
            try:
                if (
                    not isinstance(key, str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key)
                    or key == "site"
                    or key.startswith("local-") != personal
                ):
                    raise ValueError
                fields = dict(spec)
                label = fields.pop("label")
                description = fields.pop("description", "")
                if (
                    not isinstance(label, str)
                    or not label.strip()
                    or not isinstance(description, str)
                ):
                    raise ValueError
                choices[key] = Profile(label, Combination.parse(**fields), description, personal)
            except (KeyError, TypeError, ValueError):
                logger.warning("Ignoring malformed profile %r", key)
    return choices


def library(request):
    data = browser_options.read(request, COOKIE, {})
    saved = data.get("saved", {})
    active = data.get("active")
    return {
        "active": active if isinstance(active, str) else "site",
        "view": "developer" if data.get("view") == "developer" else "user",
        "saved": saved if isinstance(saved, dict) else {},
    }


def snapshot(request, book):
    prefs = preferences.DEFAULTS | preferences.requested(request)
    return Combination(
        tuple(sorted(runtime.requested(request))),
        book["view"],
        prefs["layout"],
        prefs["grouping"],
        selection.requested(request),
    )


def apply(request, response, book, key, profile):
    """Copy short IDs, leaving inherited slots unpinned and the theme untouched."""
    combo = profile.combo
    book.update(active=key, view=combo.view)
    browser_options.write(response, runtime.COOKIE, None if key == "site" else list(combo.enabled))
    browser_options.write(response, selection.COOKIE, combo.methods or None)
    prefs = dict(
        theme=preferences.current(request)["theme"], layout=combo.layout, grouping=combo.grouping
    )
    browser_options.write(response, preferences.COOKIE, prefs)


def remember(response, book):
    browser_options.write(response, COOKIE, book, compress=True)


def save(book, key, name, combo):
    book["saved"][key] = {"label": name, **asdict(combo)}
    book["active"] = key
