"""Reconcile one or all installed local indexes without invoking remote models."""

import json

from django.core.management import BaseCommand, CommandError

from wiki.history_documents import KINDS
from wiki.index_updates import installed

COLLECTIONS = ("align", *KINDS)


class Command(BaseCommand):
    help = "核对公开资料和功能对齐索引，只更新变更项。--rebuild 强制重新编码。"

    def add_arguments(self, parser):
        parser.add_argument("--plugin", help="指定已启用的索引子插件")
        parser.add_argument("--rebuild", action="store_true")
        parser.add_argument("--kind", choices=("all", *COLLECTIONS), default="all")

    def handle(self, *args, **options):
        host, plugins = installed()
        selected = options["plugin"]
        if not plugins or (selected and selected not in plugins):
            raise CommandError("请检查共享需求索引及其子插件是否已启用。")
        results = {}
        supported = COLLECTIONS if getattr(host, "HISTORY_API", None) == 1 else ("align",)
        if options["kind"] != "all" and options["kind"] not in supported:
            raise CommandError("当前索引插件不支持历史检索。")
        failed = []
        for key, plugin in plugins.items():
            if selected and selected != key:
                continue
            kinds = supported if options["kind"] == "all" else (options["kind"],)
            summary = {}
            for kind in kinds:
                try:
                    kwargs = {} if kind == "align" else {"kind": kind}
                    summary[kind] = host.sync(key, plugin, rebuild=options["rebuild"], **kwargs)
                except Exception as exc:
                    failed.append(f"{key}/{kind} ({type(exc).__name__})")
            results[key] = summary if len(kinds) > 1 else summary.get(kinds[0])
        self.stdout.write(json.dumps(results, ensure_ascii=False))
        if failed:
            raise CommandError("同步失败：" + ", ".join(failed))
