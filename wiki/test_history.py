"""Exercise real sidecars with reviewed records and a deterministic local encoder."""

import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from . import ai_rules, analysis_artifacts, feedback_artifacts, workflow
from .models import Condition, Software
from .test_workflow import account, claim, post, source


class HistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.site = Software.objects.create(slug="backup", name="ArchivePro")
        cls.term = Condition.objects.create(key="retention", label="按月保留")
        cls.writer = account("writer")
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        cls.text = "我用了半年，必须按月保留。"
        proposal = post(cls.writer, source(text=cls.text, source_type="feedback"))
        cls.row = workflow.review(cls.reviewer, proposal["revision_id"], "accept")
        cls.claim_id = post(cls.editor, claim(cls.row.pk, text="按月保留"))["revision_id"]

    def setUp(self):
        self.enterContext(self.settings(LOCAL=Path(self.enterContext(TemporaryDirectory()))))

    def sync(self, *args):
        out = StringIO()
        call_command("sync_indexes", *args, stdout=out)
        return json.loads(out.getvalue())

    def find(self, q, kind="all"):
        response = self.client.post(
            "/api/v1/history", {"q": q, "kind": kind}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_graph_lineage_and_hidden_source_even_before_index_commit(self):
        group, counts = feedback_artifacts.publish_groups(
            self.editor, self.site, "source", base=None
        )
        analyses = [
            analysis_artifacts.share(
                self.editor,
                self.row,
                task,
                rules=ai_rules,
                phrase="按月保留" if task == "align" else "",
            )
            for task in ("align", "classify", "decompose")
        ]
        self.sync()
        hits = self.find("ArchivePro", "artifact")["results"]
        self.assertEqual({r["id"] for r in hits}, {str(a.pk) for a in [*analyses, group, counts]})
        self.assertTrue(all(r["revision_ids"] == [self.row.pk] and r["producer"] for r in hits))
        self.assertIn(
            f"claim-{self.claim_id}",
            [r["id"] for r in self.find("按月保留", "artifact")["results"]],
        )
        self.assertTrue(self.find("半年", "feedback")["results"])
        with self.captureOnCommitCallbacks(execute=True):
            workflow.review(self.reviewer, self.row.pk, "withdraw", reason="撤回原文")
            for kind in ("feedback", "artifact"):
                self.assertFalse(self.find("ArchivePro 按月保留 半年", kind)["results"])
        for summary in self.sync().values():
            for kind in ("feedback", "artifact"):
                self.assertEqual(summary[kind], dict(written=0, removed=0, total=0))

    def test_partial_sync_and_catalog_changes(self):
        self.sync("--kind", "software")
        data = self.find("ArchivePro")
        self.assertTrue(data["results"])
        self.assertIn("feedback", str(data["warnings"]))
        self.sync()
        with self.captureOnCommitCallbacks(execute=True):
            analysis_artifacts.share(self.editor, self.row, "classify", rules=ai_rules)
        with self.captureOnCommitCallbacks(execute=True):
            self.site.name = "RenamedApp"
            self.site.save()
            self.term.delete()
        for kind in ("artifact", "software"):
            self.assertTrue(self.find("RenamedApp", kind)["results"])
        for summary in self.sync().values():
            for values in summary.values():
                self.assertEqual(values["written"] + values["removed"], 0)

    def test_review_gates_feedback_and_preserves_unchanged_rows(self):
        self.sync()
        with self.captureOnCommitCallbacks(execute=True):
            proposal = post(
                self.writer,
                source(text="newkeyword", source_type="feedback", url="https://example.org/2"),
            )
        self.assertFalse(self.find("newkeyword", "feedback")["results"])
        with self.captureOnCommitCallbacks(execute=True):
            workflow.review(self.reviewer, proposal["revision_id"], "accept")
        self.assertIn(
            str(proposal["revision_id"]),
            [r["id"] for r in self.find("newkeyword", "feedback")["results"]],
        )
        self.assertEqual(self.sync()["fulltext"]["feedback"]["written"], 0)

    def test_encoder_reused_only_within_request_and_version_isolated(self):
        with (
            self.settings(
                PROJECTWIKI_EMBEDDING_MODEL="fake",
                PROJECTWIKI_EMBEDDING_VERSION="1",
                PROJECTWIKI_INDEX_PLUGINS={"embedding": "wiki.embedding_index"},
            ),
            patch("wiki.local_embedding.resolve_model", return_value="fake"),
            patch(
                "wiki.local_embedding.encode",
                side_effect=lambda texts, **kwargs: [[1, 0] for _ in texts],
            ) as encode,
        ):
            self.sync()
            encode.reset_mock()
            self.sync()
            encode.assert_not_called()
            for n in (1, 2):
                self.assertEqual(len(self.find("archive")["results"]), 4)
                self.assertEqual(encode.call_count, n)
            with self.settings(PROJECTWIKI_EMBEDDING_VERSION="2"):
                self.assertFalse(self.find("archive")["results"])
                self.assertEqual(encode.call_count, 2)
