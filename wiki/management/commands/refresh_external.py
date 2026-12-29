"""Replace a single local leads snapshot atomically. No database writes."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

from django.conf import settings
from django.core.management import BaseCommand, CommandError

from wiki.external import MAX_BYTES, checked, provider


class Command(BaseCommand):
    help = "完整替换指定来源的本地候选快照。github 接收仓库标识列表，catalog 接收 JSON 文件。"

    def add_arguments(self, parser):
        parser.add_argument("source")
        parser.add_argument("inputs", nargs="+")

    def handle(self, *args, **options):
        key = options["source"]
        temp = None
        try:
            rows = checked(provider(key).refresh(options["inputs"]))
            content = json.dumps(rows, ensure_ascii=False).encode()
            if len(content) > MAX_BYTES:
                raise ValueError("快照超过 1 MiB")
            settings.LOCAL.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=settings.LOCAL, delete=False) as stream:
                temp = Path(stream.name)
                stream.write(content)
            temp.replace(settings.LOCAL / f"external-{key}.json")
        except Exception as exc:
            raise CommandError(f"无法刷新候选快照，原快照保留。{exc}") from exc
        finally:
            if temp:
                temp.unlink(missing_ok=True)
        return f"{key} 已更新 {len(rows)} 个候选，未写入词条库。"
