"""Operator-controlled source plans and incremental refresh, separate from the wiki DB."""

import hashlib
import json
import logging
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.core.files import locks
from django.utils import timezone

from .children import KEY
from .import_contract import MAX_BYTES, checked, read_json
from .snapshot_delta import reconcile

logger = logging.getLogger(__name__)


def _path(key, kind):
    if not KEY.fullmatch(key):
        raise ValueError("无效来源")
    scope = "demo-" if settings.DEMO and kind in {"plan", "collection", "scout"} else ""
    return settings.LOCAL / f"{scope}{kind}-{key}.json"


class SourceBusy(ValueError):
    pass


@contextmanager
def exclusive(key):
    settings.LOCAL.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _path(key, "external").with_suffix(".lock").open("a+b") as file:
        if not locks.lock(file, locks.LOCK_NB | locks.LOCK_EX):
            raise SourceBusy("该来源正在更新，请稍后重试。")
        yield  # Closing the descriptor releases the lock, including on process exit.


def _encode(value):
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    if len(data) > MAX_BYTES:
        raise ValueError("超过 1 MiB 上限")
    return data


def _write(path, content):
    temp = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            stream.write(content)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def plan(key):
    path = _path(key, "plan")
    if not path.exists():
        return {"targets": [], "paused": False}
    data = read_json(path)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("paused"), bool)
        or not isinstance(data.get("provider"), str)
        or not isinstance(data.get("targets"), list)
        or not all(isinstance(v, str) for v in data["targets"])
    ):
        raise ValueError("采集清单格式错误。")
    return data


def configure(key, adapter, action, inputs=(), *, browser=False):
    validate = getattr(adapter, "validate_targets", None)
    if browser and not callable(validate):
        raise ValueError("该来源只能由站点命令配置。")
    with exclusive(key):
        if action == "clear":
            _path(key, "plan").unlink(missing_ok=True)
            return
        data = plan(key)
        if action == "set":
            targets = list(inputs)
            if (
                not targets
                or len(targets) > 100
                or any(not v.strip() or len(v) > 2048 for v in targets)
            ):
                raise ValueError("请填写有效采集目标。")
            if callable(validate):
                validate(targets)
            normalize = getattr(adapter, "plan_targets", None)
            data = {
                "targets": normalize(targets) if callable(normalize) else targets,
                "paused": data["paused"],
                "provider": adapter.__name__,
            }
        elif action in ("pause", "resume") and data["targets"]:
            data["paused"] = action == "pause"
        else:
            raise ValueError("请选择已配置的采集清单。")
        _write(_path(key, "plan"), _encode(data))


def status(key):
    path = _path(key, "collection")
    if path.exists():
        try:
            data = read_json(path)
            if (
                isinstance(data, dict)
                and isinstance(data.get("history"), list)
                and all(isinstance(event, dict) for event in data["history"])
                and isinstance(data.get("validators", {}), dict)
            ):
                return data
        except ValueError:
            pass
        logger.warning("采集缓存损坏，忽略缓存并重新读取来源 %s", key)
    return {"history": []}


def _digest(rows):
    return hashlib.sha256(_encode(rows)).hexdigest()


def _event(mode, **fields):
    return {"time": timezone.localtime().isoformat(timespec="seconds"), "mode": mode, **fields}


def refresh(key, adapter, inputs, *, incremental=False, dry_run=False):
    """Commit the snapshot before its optional cache. A mismatched cache is never reused."""
    with exclusive(key):
        return refresh_locked(key, adapter, inputs, incremental=incremental, dry_run=dry_run)


def thread_checks(adapter, cache, rows):
    """Trust prior complete reads only while the adapter and actual snapshot match."""
    if cache.get("provider") == adapter.__name__ and cache.get("digest") == _digest(rows):
        checks = cache.get("thread_checks")
        if isinstance(checks, dict):
            return dict(checks)
    return {}


def current_snapshot(key, adapter):
    path = _path(key, "external")
    try:
        original = adapter.snapshot()
    except FileNotFoundError:
        if path.exists():
            raise
        original = []
    return [] if original == [] and not path.exists() else checked(original)


def refresh_locked(key, adapter, inputs, *, incremental, dry_run=False):
    """Caller holds exclusive(key), including during automatic discovery."""
    if not inputs:
        saved = plan(key)
        if saved["paused"] or not saved["targets"] or saved.get("provider") != adapter.__name__:
            raise ValueError("采集清单未配置、已暂停或适配器已更换。")
        inputs = saved["targets"]
        incremental = True
    mode = "增量" if incremental else "替换"
    path = _path(key, "external")
    cache = status(key)
    history = cache["history"][:9]
    try:
        if incremental:
            previous = current_snapshot(key, adapter)
        else:
            try:
                previous = checked(read_json(path)) if path.exists() else []
            except (KeyError, TypeError, ValueError):
                # Explicit replacement can repair a corrupt snapshot.
                previous = []
        validators = {}
        reused = 0
        collect = getattr(adapter, "collect", None)
        if incremental and callable(collect):
            if cache.get("provider") == adapter.__name__ and cache.get("digest") == _digest(
                previous
            ):
                validators = cache.get("validators", {})
            batch, validators, reused = collect(inputs, previous, validators)
        else:
            batch = adapter.refresh(inputs)
        complete = getattr(adapter, "complete_threads", None)
        scopes = list(complete(inputs)) if callable(complete) else []
        rows, counts = reconcile(
            previous, checked(batch), replace=not incremental, complete_threads=scopes
        )
        rows = checked(rows)
        content = _encode(rows)
        event = _event(mode, ok=True, reused=reused, **counts)
        checks = thread_checks(adapter, cache, previous) if incremental else {}
        for scope in scopes:
            checks[scope] = event["time"]
        state = _encode(
            {
                "history": [event, *history],
                "validators": validators,
                "digest": _digest(rows),
                "provider": adapter.__name__,
                "thread_checks": checks,
            }
        )
        if not dry_run and (not path.exists() or rows != previous):
            _write(path, content)
    except Exception:
        if not dry_run:
            # Never persist exception details, credentials or local input paths.
            cache["history"] = [_event(mode, ok=False), *history]
            _write(_path(key, "collection"), _encode(cache))
        raise
    if not dry_run:
        try:
            _write(_path(key, "collection"), state)
        except OSError:
            logger.warning("快照已保存，采集统计和缓存写入失败。", exc_info=True)
    return event
