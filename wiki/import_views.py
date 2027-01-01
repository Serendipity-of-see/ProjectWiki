"""Preview installed snapshots. Only server-side rows can become contributions."""

import logging
import re
from collections import Counter

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils.module_loading import import_string
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import children, collection, feedback_import, intake, runtime, scouting
from .analysis import Session
from .import_contract import checked
from .inputs import source_identity

logger = logging.getLogger(__name__)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def index(request):
    providers = runtime.active(request)
    parent = providers.get("external")
    if not callable(getattr(parent, "load", None)):
        raise Http404
    adapters = children.active("external", request)
    posting = request.method == "POST"
    data = request.POST if posting else request.GET
    if posting and (
        request.FILES
        or any(
            not re.fullmatch(r"label_[a-f0-9]{64}", name) or len(data.getlist(name)) != 1
            for name in data.keys() - {"csrfmiddlewaretoken", "source", "selected"}
        )
        or len(data.getlist("source")) != 1
        or not 1 <= len(data.getlist("selected")) <= 10
    ):
        return HttpResponseBadRequest("请从当前来源选择 1 至 10 条资料。")
    key = data.get("source", next(iter(adapters), ""))
    if key and key not in adapters:
        raise Http404
    context = {
        "nav": "imports",
        "source": key,
        "sources": [(k, getattr(child, "CHILD_LABEL", k)) for k, child in adapters.items()],
    }
    if not key:
        if posting:
            raise Http404
        return render(request, "wiki/imports.html", context)
    if posting:
        try:
            with collection.exclusive(key):
                return _preview(request, context, parent, adapters[key], "discovery" in providers)
        except collection.SourceBusy as exc:
            return HttpResponse(str(exc), status=409)
    return _preview(request, context, parent, adapters[key], "discovery" in providers)


def _signals(rows):
    if not settings.PROJECTWIKI_THREAD_SIGNALS:
        return {}
    result = {}
    try:
        summarize = import_string(settings.PROJECTWIKI_THREAD_SIGNALS)
        for row in rows:
            records = [r for r in row["records"] if "thread" in r]
            if not records:
                continue
            urls = {r["url"] for r in records}
            for url, hint in summarize(records).items():
                if url in urls:
                    result[url] = {
                        "label": str(hint["label"]),
                        "reason": str(hint["reason"]),
                        "related": [
                            link for link in hint["related"] if link in urls and link != url
                        ][:4],
                    }
    except runtime.PROPAGATE:
        raise
    except Exception:
        logger.warning("Discussion hints unavailable", exc_info=True)
        return None
    return result


def _preview(request, context, parent, adapter, discovery):
    posting = request.method == "POST"
    key = context["source"]
    try:
        raw = parent.load(adapter)
        if getattr(adapter, "RECORDS_ONLY", False):
            context["records_only"] = True
            if not discovery:
                raise Http404
            rows = checked(raw) if raw != [] else []
            homes = intake.owners(True)
            for row in rows:
                if homes.get(source_identity(row["url"])) != {row["name"]}:
                    raise ValueError("项目归属已改变，请重新采集。")
                row["_records_only"] = True
        else:
            rows = checked(raw)
    except runtime.PROPAGATE:
        raise
    except Exception:
        logger.warning("Unreadable import snapshot: %s", key, exc_info=True)
        context["failed"] = True
        return render(request, "wiki/imports.html", context, status=503)
    if posting:
        try:
            count = intake.submit(
                request.user,
                rows,
                request.POST.getlist("selected"),
                discovery=discovery,
                detect_updates=True,
                labels={
                    k: request.POST[f"label_{k}"]
                    for k in request.POST.getlist("selected")
                    if request.POST.get(f"label_{k}")
                },
            )
        except (intake.IntakeError, ValueError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"已提交 {count} 条原始资料，等待审核。")
            return redirect("mine")
    try:
        items = intake.preview(rows, discovery=discovery, detect_updates=True)
    except ValueError:
        return HttpResponse("项目归属已改变，请重新采集。", status=409)
    signals = _signals(rows)
    context["signals_failed"] = signals is None
    for item in items:
        if context.get("records_only") and (label := feedback_import.cue(item["text"])):
            item["signal"] = {
                "label": label,
                "reason": "仅据片段排序，请核对发言者、软件和上下文。",
            }
        if item.get("thread"):
            item["signal"] = (signals or {}).get(item["url"])
    thread_url = request.GET.get("thread", "")
    if thread_url:
        items = [i for i in items if i.get("thread", {}).get("url") == thread_url]
        if not items:
            raise Http404
        items.sort(
            key=lambda i: (i["published_at"] or "9999", i["thread"]["kind"] in ("comment", "reply"))
        )
        context["thread_url"] = thread_url
    counts = Counter(i["status"] for i in items)
    filters = {
        "all": "全部",
        "new": "新增",
        "changed": "有差异",
        "unchanged": "内容一致",
        "blocked": "跳过",
    }
    mode = request.GET.get("filter", "all")
    if any(i.get("thread") for i in items) or context.get("records_only"):
        if not context.get("records_only"):
            filters.update(threads="讨论原文")
            counts["threads"] = sum(bool(i.get("thread")) for i in items)
        filters.update(signals="使用线索")
        counts["signals"] = sum(bool(i.get("signal")) for i in items)
    if mode not in filters:
        return HttpResponseBadRequest("无效的筛选条件。")
    counts["all"] = len(items)
    counts["blocked"] += counts["duplicate"]
    context.update(
        filters=[(k, v, counts[k]) for k, v in filters.items()], mode=mode, total=len(items)
    )
    if mode != "all":
        items = [
            i
            for i in items
            if i["status"] == mode
            or (mode == "blocked" and i["status"] == "duplicate")
            or (mode == "threads" and i.get("thread"))
            or (mode == "signals" and i.get("signal"))
        ]
    context["page"] = Paginator(items, 20).get_page(request.GET.get("page"))
    if rules := runtime.active(request).get("analysis"):
        session = Session(rules, read_cache=True)
        for item in context["page"]:
            if item.get("thread", {}).get("role") == "participant" and item["status"] in {
                "new",
                "changed",
            }:
                try:
                    item["classification"] = session.classify(item["text"])
                except runtime.PROPAGATE:
                    raise
                except Exception:
                    context["classification_failed"] = True
                    break
    context["can_submit"] = any(item["status"] in {"new", "changed"} for item in context["page"])
    context["available"] = counts["new"] + counts["changed"]
    return render(request, "wiki/imports.html", context, status=409 if posting else 200)


def _configure_source(data, key, adapter, action):
    if action in {"pause", "resume", "set", "clear"}:
        targets = [s.strip() for s in data.get("targets", "").splitlines() if s.strip()]
        collection.configure(key, adapter, action, targets, browser=True)
        return "清单已更新。已有快照和公开词条未改变。"
    if action == "scout_save":
        limit = data.get("limit", "3")
        if limit not in ("1", "2", "3", "4", "5") or data.get("discussions") not in (None, "on"):
            raise ValueError("请检查讨论范围，每轮最多采集 1 至 5 条讨论。")
        scouting.configure(
            key,
            adapter,
            action,
            project=data.get("project", "").strip(),
            query=data.get("query", "").strip(),
            discussions="discussions" in data,
            limit=int(limit),
        )
    else:
        scouting.configure(key, adapter, action)
    return "自动发现设置已更新。尚未联网或提交资料。"


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def sources(request):
    if not callable(getattr(runtime.active(request).get("external"), "load", None)):
        raise Http404
    adapters = children.active("external", request)
    admin = request.user.is_superuser or (
        settings.DEMO and request.user.has_perm("wiki.edit_analysis")
    )
    if request.method == "POST":
        if not admin:
            raise PermissionDenied
        data = request.POST
        key = data.get("source")
        adapter = adapters.get(key)
        action = data.get("action")
        scout = action in {"scout_save", "scout_pause", "scout_resume", "scout_clear"}
        allowed = {"csrfmiddlewaretoken", "source", "action"}
        if action == "scout_save":
            allowed.update({"project", "query", "discussions", "limit"})
        elif not scout:
            allowed.add("targets")
        if (
            request.FILES
            or data.keys() - allowed
            or any(len(values) != 1 for _, values in data.lists())
            or (not scout and action not in {"pause", "resume", "set", "clear"})
            or not callable(getattr(adapter, "refresh", None))
            or (scout and not scouting.supported(adapter))
        ):
            return HttpResponseBadRequest("请选择可用的采集来源。")
        try:
            message = _configure_source(data, key, adapter, action)
        except ValueError as exc:
            messages.error(request, str(exc))
        except OSError:
            messages.error(request, "设置保存失败，请检查本地目录。")
        else:
            messages.success(request, message)
        return redirect("sources")

    cards = []
    for key, adapter in adapters.items():
        card = {
            "key": key,
            "label": getattr(adapter, "CHILD_LABEL", key),
            "can_refresh": callable(getattr(adapter, "refresh", None)),
        }
        try:
            saved = collection.plan(key)
            targets = saved["targets"]
            card.update(
                count=len(targets),
                paused=saved["paused"],
                history=collection.status(key)["history"],
                incompatible=bool(targets and saved.get("provider") != adapter.__name__),
            )
            if admin and callable(getattr(adapter, "validate_targets", None)):
                card.update(
                    editable=True, targets="\n".join(targets) if not card["incompatible"] else ""
                )
        except (OSError, ValueError, KeyError, TypeError):
            card["failed"] = True
        if admin and card["can_refresh"] and scouting.supported(adapter):
            try:
                card.update(can_scout=True, scout=scouting.dashboard(key, adapter))
            except (OSError, ValueError, KeyError, TypeError):
                card["scout_failed"] = True
        cards.append(card)
    return render(request, "wiki/sources.html", {"nav": "sources", "cards": cards, "manage": admin})
