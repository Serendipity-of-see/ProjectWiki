"""Request-local retrieval of public records for both history and Agent queries."""

from itertools import islice, zip_longest

from . import children, history_documents, runtime

PUBLIC = ("kind", "id", "title", "excerpt", "href", "software", "revision_ids", "producer")


def _ids(value, phrases, saved=None):
    if not isinstance(value, dict) or value.keys() - set(phrases):
        raise ValueError
    groups = [_checked(value.get(q, [])) for q in phrases]
    if saved is not None:
        saved.update(zip(phrases, groups, strict=True))
    merged = (i for batch in zip_longest(*groups) for i in batch if i is not None)
    return list(dict.fromkeys(merged))[:64]


def _checked(ids):
    if (
        not isinstance(ids, list)
        or len(ids) > 64
        or any(not isinstance(i, str) or not 1 <= len(i) <= 100 for i in ids)
    ):
        raise ValueError
    return list(dict.fromkeys(ids))


def lookup(request, q, kind, *, parts=(), candidate="", prior=None, excluded=(), saved=None):
    phrases = tuple(dict.fromkeys(p for p in [q, *parts] if p))
    plugins = children.active("indexes", request)
    warnings = []
    groups = []
    cache = {}
    if getattr(runtime.active(request).get("indexes"), "HISTORY_API", None) != 1:
        warnings.append("历史检索未启用，仅使用当前目录和公开证据。")
    elif not plugins:
        warnings.append("未启用检索子插件，请在插件管理中选择索引。")
    else:
        for category in history_documents.KINDS if kind == "all" else (kind,):
            ids = (
                runtime.call(
                    request,
                    "indexes",
                    "retrieve",
                    plugins=plugins,
                    phrases=phrases,
                    warnings=warnings,
                    kind=category,
                    cache=cache,
                    validate=lambda value, category=category: _ids(
                        value,
                        phrases,
                        saved.setdefault(category, {}) if saved is not None else None,
                    ),
                )
                if phrases
                else []
            )
            if ids is None:
                warnings.append("索引暂不可用，结果可能不完整。")
                break
            if prior:
                ids = list(dict.fromkeys([*ids, *prior.get(category, ())]))
            if ids:
                rows = history_documents.resolve(category, ids)
                groups.append(
                    [
                        {k: rows[i][k] for k in PUBLIC}
                        for i in ids
                        if i in rows
                        and rows[i]["software"] not in excluded
                        and (not candidate or rows[i]["software"] in ("", candidate))
                    ]
                )
    merged = (row for batch in zip_longest(*groups) for row in batch if row is not None)
    results = list(islice(merged, 30))
    warnings = [m for m in warnings if isinstance(m, str) and m.strip()]
    if not results and not warnings:
        warnings.append("没有找到可显示的记录。索引可能尚未同步，不能据此排除已有方案。")
    return dict(mode="history", results=results, warnings=list(dict.fromkeys(warnings)))
