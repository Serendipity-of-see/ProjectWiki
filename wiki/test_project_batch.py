import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import TestCase

from . import project_batch
from .models import Entry, Revision, Software
from .test_workflow import account


class ProjectBatchTests(TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.dir / "repos.json"
        self.row = dict(
            name="team/app", url="https://github.com/team/app", summary="笔记工具", tags=["笔记"]
        )
        self.author = account("curator", "add_entity")
        account("writer")

    def command(self, name, *args):
        out = StringIO()
        call_command(name, *map(str, args), stdout=out)
        return out.getvalue()

    def test_search_local_default_and_merge_before_import(self):
        self.assertIn("skydive", self.command("discover_projects", "想找一个 SkyDive 的替代品"))
        with patch("wiki.external_github.search_projects", return_value=[self.row]) as search:
            self.assertIn("仅本地", self.command("discover_projects", "笔记"))
            search.assert_not_called()
            self.command("discover_projects", "笔记", "--online", "--output", self.path)
            self.assertEqual(search.call_count, 2)
            self.assertEqual(len(json.loads(self.path.read_text(encoding="utf8"))), 1)
            with self.assertRaises(CommandError):
                self.command("discover_projects", "笔记", "--online", "--output", self.path)
        self.assertFalse(Software.objects.exists())
        self.assertIn("新增软件 1", self.command("import_projects", self.path))
        self.assertFalse(Software.objects.exists())
        with self.assertRaises(CommandError):
            self.command("import_projects", self.path, "--submit", "writer", "--register")
        self.command("import_projects", self.path, "--submit", "curator", "--register")
        self.assertEqual(Revision.objects.get().status, "pending")
        self.assertIsNone(Entry.objects.get().current)
        self.assertIn(
            "新增资料 0", self.command("import_projects", self.path, "--submit", "writer")
        )
        self.assertEqual(Software.objects.count(), 1)
        self.assertEqual(Entry.objects.count(), 1)

    def test_merge_and_failed_second_chunk_rolls_back_everything(self):
        records = [
            dict(title="线索", text="待核对", url=self.row["url"] + f"/issues/{n}")
            for n in range(1, 22)
        ]
        self.path.write_text(
            json.dumps(
                [
                    self.row,
                    dict(
                        self.row,
                        records=records,
                        url=self.row["url"].upper().replace("HTTPS", "https") + ".git",
                    ),
                ]
            )
        )
        args = ("import_projects", self.path, "--submit", "curator", "--register")
        from .workflow import submit

        def fail_second(*a, **kw):
            if Entry.objects.exists():
                raise ValueError("batch error")
            return submit(*a, **kw)

        with (
            patch("wiki.workflow.submit", side_effect=fail_second),
            self.assertRaises(CommandError),
        ):
            self.command(*args)
        self.assertFalse(Software.objects.exists())
        self.assertFalse(Entry.objects.exists())
        self.command(*args)
        self.assertEqual(Software.objects.count(), 1)
        self.assertEqual(Revision.objects.filter(status="pending").count(), 22)

    def test_cross_project_records_cannot_capture_another_homepage(self):
        other = dict(self.row, name="team/other", url="https://github.com/team/other")
        record = dict(url=other["url"] + ".git", title="问题", text="测试")
        self.path.write_text(json.dumps([dict(self.row, records=[record]), other]))
        with self.assertRaisesMessage(CommandError, "归属多个项目"):
            self.command("import_projects", self.path, "--submit", "curator", "--register")
        self.assertFalse(Software.objects.exists())

    def test_named_repository_precedes_general_topic(self):
        Software.objects.create(slug="general", name="computer use agent tool")
        Software.objects.create(slug="specific", name="team/MiniSkydive")
        result = self.command("discover_projects", "需要 Skydive 替代品", "--limit", "1")
        self.assertIn("站内候选：specific", result)

    def test_starter_contains_unique_public_links_only(self):
        rows = project_batch.read_batches(
            [settings.BASE_DIR / "data" / name for name in ("starter.json", "community.json")]
        )
        self.assertGreaterEqual(len(rows), 50)
        links = [r["url"] for row in rows for r in row["records"]]
        self.assertEqual(len(links), len(set(links)))
        self.assertGreaterEqual(len(links), 500)
        for row in rows:
            for record in row["records"]:
                self.assertEqual(record["source_type"], "docs")
                self.assertTrue(record["url"].startswith(row["url"] + "/issues/"))
        with self.assertRaises(CommandError):
            self.command("import_projects", "--demo", self.path)
