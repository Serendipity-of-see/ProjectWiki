"""Reconcile one or all installed local indexes without invoking remote models."""

import json

from django.core.management import BaseCommand, CommandError

from wiki.index_updates import installed


class Command(BaseCommand):
    help = "核对公开功能对齐索引，只更新变更项。--rebuild 强制重新编码。"

    def add_arguments(self, parser):
        parser.add_argument("--plugin", help="指定已启用的索引子插件")
        parser.add_argument("--rebuild", action="store_true")

    def handle(self, *args, **options):
        host, plugins = installed()
        selected = options["plugin"]
        if not plugins or (selected and selected not in plugins):
            raise CommandError("请检查共享需求索引及其子插件是否已启用。")
        results = {}
        failed = []
        for key, plugin in plugins.items():
            if selected and selected != key:
                continue
            try:
                results[key] = host.sync(key, plugin, rebuild=options["rebuild"])
            except Exception as exc:
                failed.append(f"{key} ({type(exc).__name__})")
        self.stdout.write(json.dumps(results, ensure_ascii=False))
        if failed:
            raise CommandError("同步失败：" + ", ".join(failed))
