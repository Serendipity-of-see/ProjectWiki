"""Seed only the isolated demo site. No sample passwords in the repository."""

import secrets
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.core.management import BaseCommand, CommandError, call_command
from django.db import connection, transaction
from rest_framework.authtoken.models import Token

from wiki.models import Entity
from wiki.samples import populate


class Command(BaseCommand):
    help = "初始化本地演示资料。--reset-demo 会清空整个演示库并更换凭据。"

    def add_arguments(self, parser):
        parser.add_argument("--reset-demo", action="store_true")

    def handle(self, *args, **options):
        path = settings.BASE_DIR / "demo.sqlite3"
        if not settings.DEMO or path.is_symlink() or Path(connection.settings_dict["NAME"]) != path:
            raise CommandError("只允许在本机专用演示库运行。")
        if options["reset_demo"]:
            call_command("flush", interactive=False, verbosity=0)
        if Entity.objects.exists() or User.objects.exists():
            self.stdout.write("演示库已有数据，保持不变。")
            return
        folder = settings.LOCAL
        folder.mkdir(mode=0o700, exist_ok=True)
        credentials = folder / "demo-accounts.txt"
        lines = ["仅限本机演示。请勿上传、截图或分享此文件。"]
        with transaction.atomic():
            accounts = {}
            for name, role in [
                ("writer", ""),
                ("editor", "edit_analysis"),
                ("reviewer", "review_source"),
            ]:
                password = secrets.token_urlsafe(14)
                account = User.objects.create_user(name, password=password)
                if role:
                    account.user_permissions.add(
                        Permission.objects.get(content_type__app_label="wiki", codename=role)
                    )
                accounts[name] = account
                lines.append(f"{name}   {password}")
            agent = User.objects.create_user("agent")
            lines.append(f"agent token   {Token.objects.create(user=agent).key}")
            populate(accounts["editor"], accounts["reviewer"])
            credentials.write_text("\n".join(lines) + "\n", encoding="utf-8")
            credentials.chmod(0o600)
        self.stdout.write("本机演示库已建立。登录信息见 .local/demo-accounts.txt。")
