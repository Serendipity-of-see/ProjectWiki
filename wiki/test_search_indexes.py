"""Exercise real local indexes without touching the site's own database or index files."""

import json
import sqlite3
from contextlib import closing
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.db import transaction
from django.test import TestCase

from . import ai_rules, artifacts, children, fulltext_index, search_indexes, vector_index, workflow
from .analysis_artifacts import share
from .models import Artifact, Condition, Software
from .test_workflow import account, post, source


class SearchIndexTests(TestCase):
    phrase = "恢复离线笔记中的附件"
    question = "需要恢复离线笔记中的附件"

    @classmethod
    def setUpTestData(cls):
        cls.site = Software.objects.create(slug="backup", name="Backup")
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        cls.writer = account("writer")
        cls.term = Condition.objects.create(key="files", label="恢复附件")
        cls.row = cls.publish(cls.phrase, 1)
        cls.first = share(cls.editor, cls.row, "align", rules=ai_rules, phrase=cls.phrase)

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())) / "索引目录"
        self.enterContext(self.settings(LOCAL=self.root))

    @classmethod
    def publish(cls, text, i):
        item = post(cls.writer, source(text=text, url=f"https://example.org/backup/{i}"))
        return workflow.review(cls.reviewer, item["revision_id"], "accept")

    def sync(self, *args):
        out = StringIO()
        call_command("sync_indexes", "--kind", "align", *args, stdout=out)
        return json.loads(out.getvalue())

    def analyze(self, text=None):
        result = self.client.post(
            "/api/v1/analyze",
            {"text": text or self.question, "include_similar": True},
            content_type="application/json",
        )
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()

    def search(self, key, phrase=None):
        return search_indexes.retrieve(
            {key: children.active("indexes")[key]}, [phrase or self.question], []
        )

    def test_commit_incremental_reconcile_and_removal(self):
        first = self.sync()
        self.assertEqual(set(first), {"fulltext", "vector"})
        for key, data in first.items():
            self.assertEqual(data, {"written": 1, "total": 1, "removed": 0})
            self.assertEqual(self.search(key)[self.question], [str(self.first.pk)])
        self.assertEqual(self.sync()["vector"]["written"], 0)
        self.assertEqual(self.sync("--plugin", "vector", "--rebuild")["vector"]["written"], 1)
        second = self.publish("自动迁移相册图片", 2)
        with self.captureOnCommitCallbacks(execute=True):
            new = share(self.editor, second, "align", rules=ai_rules, phrase=second.text)
            self.assertFalse(self.search("vector", second.text))
        self.assertEqual(self.search("vector", second.text)[second.text], [str(new.pk)])
        self.assertEqual(self.sync()["fulltext"], {"written": 0, "total": 2, "removed": 0})
        with self.captureOnCommitCallbacks(execute=True):
            artifacts.withdraw(self.editor, new.pk)
            workflow.review(self.reviewer, self.row.pk, "withdraw", reason="撤回原文")
        for key in first:
            self.assertFalse(self.search(key))
        self.assertEqual(self.sync()["vector"]["total"], 0)

    def test_stale_index_never_restores_hidden_content_and_rollback_does_not_change_files(self):
        self.sync()
        with self.captureOnCommitCallbacks(execute=True) as callbacks, transaction.atomic():
            artifacts.withdraw(self.editor, self.first.pk)
            transaction.set_rollback(True)
        self.assertFalse(callbacks)
        self.assertTrue(self.analyze()["similar"])
        # TestCase delays commit callbacks. The old index still offers the UUID.
        workflow.review(self.reviewer, self.row.pk, "withdraw", reason="隐藏")
        self.assertTrue(self.search("fulltext"))
        self.assertNotIn(str(self.first.pk), str(self.analyze()))
        self.assertEqual(self.sync()["vector"]["removed"], 1)

    def test_dictionary_changes_and_missing_or_broken_plugin(self):
        self.assertFalse(self.root.exists())
        self.analyze()
        self.assertFalse(self.root.exists())
        self.sync()
        with (
            patch.object(vector_index, "search", return_value=[{}]),
            self.assertLogs("wiki.search_indexes", "WARNING"),
        ):
            data = self.analyze()
            self.assertTrue(data["similar"])
            self.assertTrue(data["warnings"])
        with (
            patch.object(search_indexes, "retrieve", return_value={self.question: [{}]}),
            self.assertLogs("wiki.runtime", "WARNING"),
        ):
            self.assertTrue(self.analyze()["similar"])
        self.term.aliases = ["文件还原"]
        self.term.save()
        self.assertFalse(self.analyze()["similar"])
        self.assertEqual(self.sync()["fulltext"]["removed"], 1)

    def test_plugin_write_failure_rolls_back_only_its_own_index(self):
        self.sync()
        row = self.publish("安卓手机浏览器收藏夹", 3)
        with (
            self.assertLogs("wiki.index_updates", "ERROR"),
            patch.object(vector_index, "insert", side_effect=RuntimeError),
            self.captureOnCommitCallbacks(execute=True),
        ):
            item = share(self.editor, row, "align", rules=ai_rules, phrase=row.text)
        self.assertTrue(artifacts.usable(item))
        self.assertFalse(self.search("vector", row.text))
        self.assertTrue(self.search("fulltext", row.text))
        result = self.sync()
        self.assertEqual(result["vector"]["written"], 1)
        self.assertEqual(result["fulltext"]["written"], 0)
        self.assertTrue(self.search("vector", row.text))

    def test_each_backend_recalls_records_outside_recent_window(self):
        # Materialize 132 newer, valid alignments on one reviewed list.
        phrases = [f"导出图片集编号{i}" for i in range(132)]
        row = self.publish("，".join(phrases), 4)
        for phrase in phrases:
            share(self.editor, row, "align", rules=ai_rules, phrase=phrase)
        self.assertFalse(self.analyze()["similar"])
        self.assertEqual(self.sync()["vector"]["total"], 133)
        for key in ("fulltext", "vector"):
            response = self.client.post(
                "/plugins/children/", {"action": "save", "parent": "indexes", "enabled": [key]}
            )
            self.assertEqual(response.status_code, 302)
            result = self.analyze()
            self.assertEqual(result["similar"][0]["id"], str(self.first.pk))
            self.assertFalse(result["similar"][0]["reused"])
        self.client.post("/plugins/children/", {"action": "save", "parent": "indexes"})
        self.assertFalse(self.analyze()["similar"])

    def test_read_only_queries_and_version_isolation(self):
        self.sync()
        path = search_indexes.path_for("fulltext", fulltext_index)
        before = path.read_bytes()
        with patch.object(fulltext_index, "INDEX_VERSION", "changed"):
            self.assertFalse(self.search("fulltext"))
        self.analyze("private 绝不保存的查询")
        self.assertEqual(path.read_bytes(), before)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM documents").fetchone()[0], 1)
        self.assertEqual(Artifact.objects.count(), 1)
