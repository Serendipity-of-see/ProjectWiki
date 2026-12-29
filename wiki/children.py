"""Parent-owned child contracts. Only installed Python modules may register children."""

import logging
import re
from importlib import import_module

from django.http import HttpRequest

from . import browser_options, runtime

logger = logging.getLogger(__name__)
COOKIE = "pw_children"
KEY = re.compile(r"[a-z][a-z0-9_-]{0,39}")


def disabled(request):
    return {
        parent: keys
        for parent, keys in browser_options.read(request, COOKIE, {}).items()
        if parent in runtime.SLOTS
        and isinstance(keys, list)
        and all(isinstance(k, str) for k in keys)
    }


def _load(parent, module, excluded):
    providers, items = {}, []
    try:
        flag, version, methods = module.CHILD_API
        registry = module.child_sources()
        if (
            not isinstance(flag, str)
            or type(version) is not int
            or not isinstance(methods, tuple)
            or not methods
            or not all(isinstance(name, str) and name.isidentifier() for name in methods)
            or not isinstance(registry, dict)
        ):
            raise ValueError("Invalid child contract")
    except runtime.PROPAGATE:
        raise
    except Exception:
        logger.warning("Invalid child registry for %s", parent, exc_info=True)
        return {}, [], True

    for key, path in registry.items():
        if not isinstance(key, str) or not KEY.fullmatch(key):
            logger.warning("Skipping invalid child ID under %s", parent)
            continue
        label, state = key, "已停用"
        if key not in excluded:
            try:
                child = import_module(path)
                actual = getattr(child, flag, None)
                if (
                    type(actual) is not int
                    or actual != version
                    or not all(callable(getattr(child, name, None)) for name in methods)
                ):
                    raise ValueError("Incompatible child interface")
                label = getattr(child, "CHILD_LABEL", key)
                if not isinstance(label, str) or not label.strip():
                    label = key
            except runtime.PROPAGATE:
                raise
            except Exception:
                logger.warning("Cannot load child %s/%s", parent, key, exc_info=True)
                state = "加载失败"
            else:
                providers[key] = child
                state = "已启用"
        items.append(dict(key=key, label=label, selected=key not in excluded, state=state))
    return providers, items, False


def _resolve(parent, request):
    module = runtime.active(request).get(parent)
    if module is None or not hasattr(module, "CHILD_API"):
        return {}, [], False
    if not hasattr(request, "_wiki_children"):
        request._wiki_children = {}
    cache = request._wiki_children
    if parent not in cache:
        cache[parent] = _load(parent, module, disabled(request).get(parent, []))
    return cache[parent]


def active(parent, request=None):
    """Management commands use the site defaults without any browser overrides."""
    return dict(_resolve(parent, request if request is not None else HttpRequest())[0])


def options(request):
    result = []
    for parent in runtime.active(request):
        _, items, failed = _resolve(parent, request)
        if items or failed:
            result.append(
                dict(parent=parent, title=runtime.SLOTS[parent].title, items=items, failed=failed)
            )
    return result
