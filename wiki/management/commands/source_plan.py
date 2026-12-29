"""Save local targets without fetching data or changing the public registry."""

from django.core.management import BaseCommand, CommandError

from wiki.children import active
from wiki.collection import configure, plan


class Command(BaseCommand):
    help = "配置来源采集清单。暂停或移除清单不会删除快照或撤回词条。"

    def add_arguments(self, parser):
        parser.add_argument("source")
        parser.add_argument("operation", choices=["set", "show", "pause", "resume", "clear"])
        parser.add_argument("inputs", nargs="*")

    def handle(self, *args, **options):
        key = options["source"]
        op = options["operation"]
        inputs = options["inputs"]
        adapter = active("external").get(key)
        if not callable(getattr(adapter, "refresh", None)):
            raise CommandError("该适配器不可刷新。")
        if op != "set" and inputs:
            raise CommandError("仅 set 接受采集目标。")
        try:
            if op != "show":
                configure(key, adapter, op, inputs)
            data = plan(key)
        except (ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        state = "已暂停" if data["paused"] else "已启用" if data["targets"] else "未配置"
        return f"{key} {state}，{len(data['targets'])} 个目标。"
