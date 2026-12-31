"""Reassess public evidence locally before authorizing any optional network work."""

import json

from django.core.management import BaseCommand, CommandError
from django.http import Http404, HttpRequest
from rest_framework.exceptions import ValidationError

from wiki import auto_research, children, research, scouting
from wiki.research_views import ResearchQuery


def _current(options):
    # Recompute from the site defaults. Never execute an uploaded plan or a client URL.
    request = HttpRequest()
    request.META["HTTP_HOST"] = "localhost"
    if options.get("text") is not None:
        if options["must"] or options["prefer"]:
            raise CommandError("--text 与显式条件不能同时使用。")
        question = auto_research.Question(
            data=dict(
                text=options["text"],
                candidate=options["slug"],
                target_version=options["target_version"],
            )
        )
        try:
            question.is_valid(raise_exception=True)
            if (
                not question.validated_data["candidate"]
                or not question.validated_data["target_version"]
            ):
                raise CommandError("请指定软件标识和版本。")
            auto = auto_research.run(request, **question.validated_data, continuable=False)
        except (Http404, ValidationError) as exc:
            raise CommandError("请检查需求、软件标识、版本与已启用的调研插件。") from exc
        page = auto.pop("report")
        auto.pop("mode")
        if not page:
            return dict(
                **auto,
                slug=options["slug"],
                target_version=options["target_version"],
                follow_up=[],
                evidence=[],
                searches=[],
            )
        page["warnings"].extend(auto.pop("warnings"))
        return {**auto, **_plan(page, options)}
    data = ResearchQuery(
        data={
            "candidates": [options["slug"]],
            "must": options["must"],
            "prefer": options["prefer"],
            "target_version": options["target_version"],
        }
    )
    if not data.is_valid() or not (options["must"] or options["prefer"]):
        raise CommandError("请指定软件标识、目标版本和至少一项有效条件。")
    fields = data.validated_data
    fields.pop("mode")
    fields.pop("since")
    page = research.report(request, fields, {}, compact=True)
    return _plan(page, options)


def _plan(page, options):
    if not page or len(page["results"]) != 1 or page["results"][0]["slug"] != options["slug"]:
        raise CommandError("请检查站点调研插件和软件的准确标识。")
    row = page["results"][0]
    if not row["follow_up"]:
        raise CommandError("证据判断不可用，请人工核对。未发起外部搜索。")
    return {
        **{k: page[k] for k in ("target_version", "warnings", "unrecognized")},
        **{k: row[k] for k in ("slug", "path", "path_label", "follow_up")},
        "evidence": [
            {
                k: r[k]
                for k in ("entry_id", "number", "title", "url", "version", "analysis")
                if k in r
            }
            for r in page["evidence"]
        ],
        "searches": [],
    }


def _groups(plan):
    groups = {}
    for item in sorted(plan["follow_up"], key=lambda i: not i["required"]):
        if item["action"] != "search" or not item["project"]:
            continue
        key = item["source"], item["project"], item["query"]
        groups.setdefault(key, []).append(item)
    return groups


class Command(BaseCommand):
    help = "按当前审核证据规划补查。默认离线，--preview 仅搜索，--collect 采集到本地待核对快照。"

    def add_arguments(self, parser):
        parser.add_argument("slug")
        parser.add_argument("--target-version", required=True)
        parser.add_argument("--text", help="先检索站内历史，再按可确认的自然语言条件规划补查")
        parser.add_argument("--must", action="append", default=[])
        parser.add_argument("--prefer", action="append", default=[])
        parser.add_argument("--limit", type=int, default=3, choices=range(1, 6))
        parser.add_argument("--discussions", action="store_true")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--preview", action="store_true")
        mode.add_argument("--collect", action="store_true")

    def handle(self, *args, **options):
        plan = _current(options)
        failed = False
        if options["preview"] or options["collect"]:
            groups = _groups(plan)
            adapters = children.active("external")
            attempted = set()
            remaining = options["limit"]
            for (source, project, query), items in groups.items():
                if remaining <= 0 or len(plan["searches"]) >= options["limit"]:
                    plan["warnings"].append("本轮补查限额已用完，剩余方向仍待核对。")
                    break
                focus = {
                    "version": plan["target_version"],
                    "needs": [item["need"] for item in items],
                }
                batch = {"conditions": [item["key"] for item in items], "query": query}
                plan["searches"].append(batch)
                try:
                    # Reserve one attempt per remaining direction when possible.
                    limit = max(1, remaining - (len(groups) - len(plan["searches"])))
                    report = scouting.run(
                        source,
                        adapters[source],
                        project=project,
                        query=query,
                        discussions=options["discussions"],
                        limit=limit,
                        preview=options["preview"],
                        focus=focus,
                        attempted=attempted,
                    )
                except Exception:
                    batch["error"] = "发现失败，请检查来源、配置与网络。"
                    failed = True
                    break
                batch.update(report)
                remaining -= report["attempts"]
                failed = failed or bool(report["failed"])
        self.stdout.write(json.dumps(plan, ensure_ascii=False, indent=2))
        if failed:
            raise CommandError("部分补查失败，已完成的快照仍可核对。")
