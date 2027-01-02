"""Resolve trusted, site-installed providers once per request. No data mutations."""

import logging
from dataclasses import dataclass
from importlib import import_module

from django import db
from django.conf import settings
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.http import Http404
from rest_framework.exceptions import APIException

from . import browser_options

logger = logging.getLogger(__name__)
COOKIE = "pw_capabilities"
# A plugin must not turn a database failure or a rejected request into a successful fallback.
PROPAGATE = (db.Error, BadRequest, SuspiciousOperation, PermissionDenied, Http404, APIException)


@dataclass(frozen=True)
class Capability:
    title: str
    description: str
    methods: tuple[str, ...]
    requires: tuple[str, ...] = ()


# In dependency order. Template or module names never come from the browser.
SLOTS = {
    "discovery": Capability(
        "软件发现", "按软件整理词条，提供分类、条件匹配与对比。", ("explore", "search", "compare")
    ),
    "grouping": Capability(
        "反馈分组", "在软件详情中按来源或功能整理反馈。依赖软件发现。", ("groups",), ("discovery",)
    ),
    "opinions": Capability(
        "功能评价",
        "从公开反馈摘录具体评价，按倾向和功能汇总原因、指数与原帖依据。依赖软件发现。",
        ("summarize",),
        ("discovery",),
    ),
    "research": Capability(
        "需求调研",
        "从使用反馈、原始出处与条件判断中整理可复用的证据。依赖软件发现。",
        ("summarize",),
        ("discovery",),
    ),
    "community": Capability(
        "跨社区反馈",
        "按主题串联不同社区的讨论，保留每条出处。",
        ("aggregate",),
        ("research", "grouping"),
    ),
    "coverage": Capability(
        "版本与补查建议",
        "逐项判断当前用法的证据能否复用。",
        ("evaluate", "applicability"),
        ("research",),
    ),
    "analysis": Capability(
        "AI 分析助手",
        "拆分需求、匹配功能、提示反馈类别。网页默认使用离线规则，模型由站点命令调用。",
        ("analyze",),
    ),
    "indexes": Capability(
        "共享需求索引",
        "检索软件、功能、反馈和加工词条，查找历史需求。可分别选择全文与本地向量检索。",
        ("retrieve", "sync"),
        ("analysis",),
    ),
    "external": Capability(
        "数据导入",
        "通过网站适配器读取外部线索，预览、查重并选择原始资料送审。",
        ("discover",),
    ),
    "workspace": Capability(
        "工作区外观", "提供专业工作区、配色主题及列表和卡片布局。", ("presentation",)
    ),
}


def requested(request):
    installed = list(settings.PROJECTWIKI_PLUGINS)
    return {key for key in browser_options.read(request, COOKIE, installed) if isinstance(key, str)}


def resolve(request):
    if hasattr(request, "_wiki_runtime"):
        return request._wiki_runtime
    installed = dict(settings.PROJECTWIKI_PLUGINS)
    selected = requested(request)
    active, options = {}, []
    for key, slot in SLOTS.items():
        if key not in installed:
            continue
        state = "已停用"
        if key in selected:
            if not all(dep in active for dep in slot.requires):
                state = "依赖未启用"
            else:
                try:
                    module = import_module(installed[key])
                    if getattr(module, "PLUGIN_API", None) != 1 or not all(
                        callable(getattr(module, name, None)) for name in slot.methods
                    ):
                        raise ValueError("Incompatible plugin interface")
                except PROPAGATE:
                    raise
                except Exception:
                    logger.warning("Cannot load %s plugin", key, exc_info=True)
                    state = "加载失败"
                else:
                    active[key] = module
                    state = "已启用"
        options.append(dict(key=key, slot=slot, state=state, selected=key in selected))
    request._wiki_runtime = active, options
    return active, options


def active(request):
    return resolve(request)[0]


def discovery_pipeline(request, *, defaults=None):
    """One public snapshot per request, including comparisons and research."""
    if not hasattr(request, "_wiki_pipeline"):
        from .discovery import selection
        from .discovery.pipeline import Pipeline
        from .discovery.snapshot import load_dataset

        choices = {**(defaults or {}), **selection.selected(request)}
        request._wiki_pipeline = Pipeline(load_dataset(), choices)
    return request._wiki_pipeline


def call(request, key, method, *args, validate=None, **kwargs):
    """Return None for an unavailable provider. Failures affect this request only."""
    providers, options = resolve(request)
    if key not in providers:
        return None
    try:
        # Only providers opting into the method contract receive a shared pipeline.
        if key == "discovery" and getattr(providers[key], "METHOD_API", None) == 1:
            kwargs["pipeline"] = discovery_pipeline(request)
        result = getattr(providers[key], method)(*args, **kwargs)
        if result is None:
            raise ValueError("Plugin returned no result")
        return validate(result) if validate else result
    except PROPAGATE:
        raise
    except Exception:
        logger.warning("Cannot run %s.%s", key, method, exc_info=True)
        # Update the existing objects so context processors and the settings page agree.
        del providers[key]
        for option in options:
            name = option["key"]
            if name == key:
                option["state"] = "加载失败"
            elif name in providers and not all(dep in providers for dep in option["slot"].requires):
                del providers[name]
                option["state"] = "依赖未启用"
        return None
