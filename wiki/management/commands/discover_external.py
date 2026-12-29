"""Explicit operator action. Never run searches from a web request."""

from django.core.management import BaseCommand, CommandError

from wiki import children, scouting


class Command(BaseCommand):
    help = "执行已保存的发现条件。临时发现可指定项目和 --query 关键词，--preview 仅搜索排序。"

    def add_arguments(self, parser):
        parser.add_argument("source")
        parser.add_argument("project", nargs="?")
        parser.add_argument("--query")
        parser.add_argument("--limit", type=int)
        parser.add_argument("--discussions", action="store_true")
        parser.add_argument("--preview", action="store_true")

    def handle(self, *args, **options):
        key = options["source"]
        adapter = children.active("external").get(key)
        if not scouting.supported(adapter):
            raise CommandError("来源未启用或不支持自动发现。")
        project = options["project"]
        if project is None and (
            options["query"] is not None or options["limit"] is not None or options["discussions"]
        ):
            raise CommandError("临时指定条件时请提供项目。")
        try:
            report = scouting.run(
                key,
                adapter,
                project=project,
                query=options["query"] or "",
                limit=options["limit"] if options["limit"] is not None else 3,
                discussions=options["discussions"],
                preview=options["preview"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        except Exception as exc:
            raise CommandError("无法完成自动发现，请检查来源、排序插件或本地文件。") from exc
        for warning in report["warnings"]:
            self.stdout.write(warning)
        for item in report["items"]:
            self.stdout.write(
                f"{item['status']} · {item['title']} {item['url']} · {' / '.join(item['reasons'])}"
            )
        self.stdout.write(f"共 {len(report['items'])} 条候选讨论。未投稿或发布词条。")
        if report["failed"]:
            raise CommandError(f"{report['failed']} 条采集失败，请核对原文、权限、限额或资料长度。")
