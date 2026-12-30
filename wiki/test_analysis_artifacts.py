"""Shared suggestions retain exact provenance without turning votes into evidence."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase
from rest_framework.exceptions import PermissionDenied, ValidationError

from . import ai_rules, artifacts, workflow
from .analysis import Session
from .analysis_artifacts import compare, comparison_page, reusable, share
from .models import Artifact, Condition, Revision, Software
from .test_workflow import account, post, source


class SharedAnalysisTests(TestCase):
    endpoint = "/api/v1/software/backup/analysis"

    @classmethod
    def setUpTestData(cls):
        cls.site = Software.objects.create(slug="backup", name="Backup")
        cls.editor = account("editor", "edit_analysis")
        cls.writer = account("writer")
        cls.reviewer = account("reviewer", "review_source")
        cls.term = Condition.objects.create(key="monthly", label="按月保留")
        cls.row = cls.publish("我用了半年，必须按月保留。")

    @classmethod
    def publish(cls, text, **options):
        proposal = post(cls.writer, source(text=text, source_type="feedback", **options))
        return workflow.review(cls.reviewer, proposal["revision_id"], "accept")

    def save(self, task="classify", **kw):
        return share(self.editor, self.row, task, rules=ai_rules, **kw)

    def test_mock_cache_promoted_once_and_reused_after_local_cache_removed(self):
        with (
            TemporaryDirectory() as folder,
            self.settings(
                LOCAL=Path(folder),
                PROJECTWIKI_AI_TASKS={"classify": ("deepseek", "test/mock", "3")},
            ),
            patch(
                "wiki.ai_providers.deepseek",
                return_value={"labels": ["实际使用"], "quote": "我用了半年"},
            ) as model,
        ):
            Session(ai_rules, use_models=True).classify(self.row.text)
            saved = self.save(cached_model=True)
            self.assertEqual(saved.scope["display"], "deepseek/test/mock")
            self.assertEqual(saved.algorithm_version, "3")
            next((Path(folder) / "analysis").iterdir()).unlink()
            self.assertEqual(self.save(cached_model=True), saved)
            self.assertEqual(model.call_count, 1)
        offline = self.save()
        with patch.object(ai_rules, "analyze", side_effect=AssertionError):
            self.assertEqual(self.save(), offline)
            rows = reusable(self.site, "classify", producer=saved.producer, algorithm_version="3")
            self.assertEqual([r["id"] for r in rows[self.row.pk]], [str(saved.pk)])
            self.assertContains(self.client.get("/software/backup/"), "共享分类建议")
        data = self.client.get(self.endpoint).json()
        self.assertTrue(data["comparisons"][0]["different"])
        self.assertEqual(Revision.objects.count(), 1)
        artifacts.withdraw(self.editor, saved.pk)
        artifacts.withdraw(self.editor, offline.pk)
        with self.assertRaises(workflow.Conflict):
            self.save()
        self.assertFalse(reusable(self.site, "classify"))
        self.assertNotContains(self.client.get(self.endpoint), "我用了半年")

    def test_term_change_suspends_alignment_and_downstream_only(self):
        first = self.save("align", phrase="必须按月保留")
        self.assertEqual(first.payload, {"key": "monthly"})
        split = self.save("decompose")
        child = artifacts.publish(
            self.editor,
            entity=self.site,
            kind="other.plugin",
            producer="example",
            algorithm_version="1",
            scope={},
            payload={},
            parent_ids=[first.pk],
            base=None,
        )
        self.assertTrue(artifacts.usable(child))
        with self.settings(PROJECTWIKI_CONTEXT_PROVIDERS={}):
            self.assertFalse(artifacts.usable(child))
        self.term.aliases = ["每月一份"]
        self.term.save()
        self.assertFalse(artifacts.usable(child))
        self.assertFalse(reusable(self.site, "align"))
        self.assertTrue(artifacts.usable(split))
        newer = self.save("align", phrase="必须按月保留")
        self.assertNotEqual(first.pk, newer.pk)
        self.assertEqual(len(compare(self.site)), 3)
        self.assertEqual(len(reusable(self.site, "align")[self.row.pk]), 1)

    def test_revision_change_and_source_withdrawal(self):
        first = self.save()
        new = self.publish("不需要按月保留", object_id=str(self.row.entry_id), base=1)
        self.assertFalse(artifacts.usable(first))
        with self.assertRaises(workflow.Conflict):
            self.save()
        with self.assertRaises(ValidationError):
            share(self.editor, new, "align", rules=ai_rules, phrase="按月保留")
        share(self.editor, new, "align", rules=ai_rules, phrase=new.text)
        workflow.review(self.reviewer, new.pk, "withdraw", reason="隐藏")
        self.assertFalse(self.client.get(self.endpoint).json()["comparisons"])

    def test_unpublished_and_forged_are_not_reusable(self):
        pending = Revision.objects.get(
            pk=post(self.writer, source(url="https://example.org/w"))["revision_id"]
        )
        with self.assertRaises(workflow.Conflict):
            share(self.editor, pending, "decompose", rules=ai_rules)
        with self.assertRaises(PermissionDenied):
            share(self.writer, self.row, "classify", rules=ai_rules)
        self.row.text = "伪造"
        with self.assertRaises(ValidationError):
            self.save("align", phrase="伪造")
        self.save()
        Artifact.objects.update(payload={})
        self.assertFalse(compare(self.site))
        self.assertFalse(reusable(self.site, "classify"))
        with self.assertRaises(ValidationError):
            self.save()

    def test_page_keeps_versions_together_and_partial_output_is_flagged(self):
        self.save()
        second = self.publish("要导出，必须保留", url="https://example.org/w")
        for version in ("a", "b"):
            with (
                patch.object(ai_rules, "ALGORITHM_VERSION", version, create=True),
                patch.object(
                    ai_rules,
                    "analyze",
                    return_value={"items": [{"phrase": "要导出", "required": True}]},
                ),
            ):
                result = share(self.editor, second, "decompose", rules=ai_rules)
                self.assertIn("未覆盖", result.scope["warning"])
        first = comparison_page(self.site, size=1)
        self.assertEqual(first["comparisons"][0]["reusable"], 2)
        self.assertEqual(first["next_before"], second.pk)
        page = self.client.get(self.endpoint, {"before": second.pk}).json()
        self.assertIsNone(page["next_before"])
        self.assertEqual(page["comparisons"][0]["input"]["revision_id"], self.row.pk)
        self.assertEqual(self.client.get(self.endpoint, {"before": "bad"}).status_code, 400)
