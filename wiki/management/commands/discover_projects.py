"""An operator explicitly opts into sending the displayed search terms."""

import json
from pathlib import Path

from django.conf import settings
from django.core.management import BaseCommand, CommandError

from wiki import children
from wiki import project_discovery as discovery
from wiki.import_contract import MAX_BYTES
from wiki.inputs import source_identity
from wiki.intake import owners


class Command(BaseCommand):
    help = "优先查站内目录，--online 才向指定来源发送检索词。结果仅是项目线索。"

    def add_arguments(self, parser):
        parser.add_argument("need")
        parser.add_argument("--keyword", action="append", default=[])
        parser.add_argument("--source", default="github")
        parser.add_argument("--limit", type=int, default=10)
        parser.add_argument("--online", action="store_true")
        parser.add_argument("--output", type=Path)

    def handle(self, *args, **options):
        limit = options["limit"]
        output = options["output"]
        if not 1 <= limit <= 50 or "discovery" not in settings.PROJECTWIKI_PLUGINS:
            raise CommandError("请启用软件发现并将每组数量设为 1 至 50。")
        if output and (not options["online"] or output.exists()):
            raise CommandError("输出需指定 --online 和未占用的新文件。")
        try:
            words = discovery.queries(options["need"], options["keyword"])
            local = discovery.local_matches(options["need"], words, limit)
            self.stdout.write("站内候选：" + ("、".join(local) or "未命中"))
            self.stdout.write("检索词：" + " / ".join(words))
            if not options["online"]:
                return "仅本地预览。确认检索词可公开后用 --online 搜索。"
            adapter = children.active("external").get(options["source"])
            rows = discovery.collect(adapter, words, limit)
            if not rows:
                return "未找到外部候选，未生成文件。"
            homes = owners(True)
            for row in rows:
                matches = homes.get(source_identity(row["url"]), set())
                label = (
                    "已有 " + next(iter(matches))
                    if len(matches) == 1
                    else "归属冲突"
                    if matches
                    else "待核对"
                )
                self.stdout.write(f"{label} · {row['name']} · {row['url']}")
            if output:
                content = json.dumps(rows, ensure_ascii=False, indent=2).encode()
                if len(content) > MAX_BYTES:
                    raise ValueError("请减小搜索数量。")
                with output.open("xb") as stream:
                    stream.write(content)
            return f"外部候选 {len(rows)} 个，未写入词条库。"
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise CommandError(f"项目搜索未完成：{exc}") from exc
