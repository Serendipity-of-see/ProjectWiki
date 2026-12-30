"""Rank untrusted search results before spending the bounded collection budget."""

from copy import deepcopy
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone
from django.utils.module_loading import import_string

from . import collection
from .import_contract import read_json
from .inputs import Source, source_identity


def supported(adapter):
    return all(
        callable(getattr(adapter, name, None))
        for name in (
            "validate_discovery",
            "discover_threads",
            "discovery_target",
            "snapshot",
            "refresh",
        )
    )


def _validate(adapter, project, query, discussions, limit):
    if not supported(adapter):
        raise ValueError("该来源不支持自动发现。")
    if type(limit) is not int or not 1 <= limit <= 5 or type(discussions) is not bool:
        raise ValueError("每次采集上限应为 1 至 5 条讨论。")
    adapter.validate_discovery(project, query)


def dashboard(key, adapter):
    path = collection._path(key, "scout")
    if not path.exists():
        return {}
    plan = read_json(path)
    if not isinstance(plan, dict) or plan.get("provider") != adapter.__name__:
        return {}
    return plan


def configure(key, adapter, action, project="", query="", discussions=False, limit=3):
    if not supported(adapter):
        raise ValueError("该来源不支持自动发现。")
    path = collection._path(key, "scout")
    with collection.exclusive(key):
        if action == "scout_clear":
            path.unlink(missing_ok=True)
            return
        plan = dashboard(key, adapter)
        if action == "scout_save":
            project, query = project.strip(), query.strip()
            _validate(adapter, project, query, discussions, limit)
            plan = dict(
                project=project,
                query=query,
                discussions=discussions,
                limit=limit,
                provider=adapter.__name__,
                paused=plan.get("paused", False),
                report={},
            )
        elif plan and action in {"scout_resume", "scout_pause"}:
            plan["paused"] = action == "scout_pause"
        else:
            raise ValueError("请先保存发现条件。")
        collection._write(path, collection._encode(plan))


def _clean(value):
    # External text can be printed on a terminal as well as rendered in HTML.
    if not isinstance(value, str):
        raise ValueError("候选信息格式错误。")
    return "".join(c if c.isprintable() else " " for c in value)[:180]


def _rank(candidates, query):
    unique = {}
    for candidate in candidates:
        url = candidate["url"]
        validator = Source()
        validator.validate_url(validator.fields["url"].run_validation(url))
        if not url.startswith("https://"):
            raise ValueError("候选链接必须使用 HTTPS。")
        unique.setdefault(source_identity(url), candidate)
    by_url = {c["url"]: c for c in unique.values()}
    rank = import_string(settings.PROJECTWIKI_THREAD_RANKING)
    results = list(rank(deepcopy(list(by_url.values())), query))
    if len(results) != len(by_url) or {r["url"] for r in results} != by_url.keys():
        raise ValueError("排序插件必须完整返回候选链接且不可重复。")
    for result in results:
        reasons = result["reasons"]
        if not isinstance(reasons, list):
            raise ValueError("排序依据应为列表。")
        yield (
            by_url[result["url"]],
            [_clean(reason) for reason in reasons[:6]],
            _clean(result.get("skip", "")),
        )


def _fresh(last, updated, now, window=timedelta(days=7)):
    try:
        stamp = datetime.fromisoformat(last)
        return now - window <= stamp <= now and datetime.fromisoformat(updated) <= stamp
    except (ValueError, TypeError):
        return False


def run(
    key,
    adapter,
    *,
    project=None,
    query="",
    limit=3,
    discussions=False,
    preview=False,
    focus=None,
    attempted=None,
):
    with collection.exclusive(key):
        plan = None
        if project is None:
            plan = dashboard(key, adapter)
            if not plan or plan["paused"]:
                raise ValueError("请先保存并启用发现条件。")
            project, query, discussions, limit = (
                plan[k] for k in ("project", "query", "discussions", "limit")
            )
        _validate(adapter, project, query, discussions, limit)
        now = timezone.now()
        rows = collection.current_snapshot(key, adapter)
        failures = (
            {i["url"]: i.get("failed_at") for i in plan.get("report", {}).get("items", [])}
            if plan
            else {}
        )
        previous = {source_identity(r["url"]): r for p in rows for r in p["records"]}
        checks = collection.thread_checks(adapter, collection.status(key), rows)
        candidates, warnings = adapter.discover_threads(project, query, discussions=discussions)
        if focus:
            candidates = [{**c, "focus": focus} for c in candidates]
        report = dict(
            time=timezone.localtime(now).isoformat(timespec="seconds"),
            items=[],
            warnings=[_clean(w) for w in warnings],
            failed=0,
        )
        queue = []
        for candidate, reasons, skip in _rank(candidates, query):
            url = candidate["url"]
            identity = source_identity(url)
            existing = previous.get(identity)
            target = adapter.discovery_target(project, candidate, existing)
            item = dict(
                url=url,
                title=_clean(candidate["title"]),
                reasons=reasons,
                collected=False,
                status="超出本轮限额",
            )
            report["items"].append(item)
            if existing and _fresh(checks.get(identity), candidate.get("updated_at"), now):
                item.update(collected=True, status="复用近期完整快照")
            elif focus and skip:
                item.update(status="跳过详情 · " + skip)
            elif _fresh(failures.get(url), candidate.get("updated_at"), now, timedelta(hours=1)):
                item.update(status="近期失败，一小时后重试", failed_at=failures[url])
            elif attempted is not None and identity in attempted:
                item["status"] = "本轮其他条件已选取"
            elif len(queue) < limit:
                item["status"] = "拟采集"
                queue.append((item, target))
                if attempted is not None:
                    attempted.add(identity)
        report["attempts"] = len(queue)
        if preview:
            return report
        for item, target in queue:
            try:
                collection.refresh_locked(key, adapter, [target], incremental=True)
            except Exception:
                # Each thread is a separate atomic refresh. Never log remote bodies or tokens.
                item["status"] = "采集失败，保留原快照"
                item["failed_at"] = report["time"]
                report["failed"] += 1
            else:
                item.update(collected=True, status="已采集，待核对")
        if plan:
            plan["report"] = report
            collection._write(collection._path(key, "scout"), collection._encode(plan))
        return report
