"""Dry run by default. Only the fixed bundled case can populate the demo."""

from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from rest_framework.exceptions import APIException

from wiki import children, project_batch
from wiki.management.commands.load_research import _require_demo


class Command(BaseCommand):
    help = "批量预览项目清单。--submit 用户名 送审新资料，--register 显式登记新软件。"

    def add_arguments(self, parser):
        parser.add_argument("files", nargs="*", type=Path)
        parser.add_argument("--submit")
        parser.add_argument("--register", action="store_true")
        parser.add_argument("--demo", action="store_true", help="仅本机演示库，载入内置公开数据")

    def handle(self, *args, **options):
        paths = options["files"]
        demo = options["demo"]
        username = options["submit"]
        register = options["register"]
        if "discovery" not in settings.PROJECTWIKI_PLUGINS or not children.active("external"):
            raise CommandError("请启用软件发现、外部导入和至少一个来源。")
        if demo:
            _require_demo()
            if paths or username or register:
                raise CommandError("演示预载不接受外部文件或其他写入选项。")
            paths = [
                settings.BASE_DIR / "data" / name
                for name in ("starter.json", "community.json", "experience.json")
            ]
            username = "editor"
        if register and not username:
            raise CommandError("登记新项目需要 --submit 指定账号。")
        try:
            rows = project_batch.read_batches(paths)
            with transaction.atomic():
                projects, items, counts = project_batch.prepare(rows)
                mode = "预览，未写入"
                if username:
                    author = User.objects.get(username=username, is_active=True)
                    if (
                        projects
                        and not demo
                        and not (register and author.has_perm("wiki.add_entity"))
                    ):
                        raise CommandError(
                            "有未登记项目。核对目录后由具备 wiki.add_entity 权限的账号使用 --register，目录将立即公开。"
                        )
                    reviewer = (
                        User.objects.get(username="reviewer", is_active=True) if demo else None
                    )
                    project_batch.apply(projects, items, author, demo_reviewer=reviewer)
                    mode = "演示预载" if demo else "已登记，新增资料待审核"
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            IntegrityError,
            ValidationError,
            APIException,
            User.DoesNotExist,
        ) as exc:
            raise CommandError(f"未导入，请检查清单和账号：{exc}") from exc
        return (
            f"{mode}。新增软件 {len(projects)}，匹配 {counts['matched']}，归属冲突跳过 {counts['conflict']}，"
            f"新增资料 {len(items)}，差异待核对 {counts['changed']}，一致 {counts['unchanged']}，"
            f"重复或保留 {counts['duplicate'] + counts['blocked']}。"
        )
