"""Only approved substitutions may reuse a suggestion. Rank is never permission."""

from unittest.mock import patch

from django.test import TestCase

from . import ai_rules, artifacts, workflow
from .analysis_artifacts import share
from .models import Artifact, Condition, Software
from .test_workflow import account, post, source


class SemanticReuseTests(TestCase):
    original = "必须按月保留"
    alternate = "需要每月留一份"

    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        cls.writer = account("writer")
        Software.objects.create(slug="backup", name="Backup")
        cls.term = Condition.objects.create(key="monthly", label="按月保留", aliases=["每月留一份"])
        cls.first = cls.publish(cls.original, "first")

    @classmethod
    def publish(cls, phrase, key, *, text=None):
        data = source(text=text or phrase, source_type="feedback", url="https://example.org/" + key)
        draft = post(cls.writer, data)
        row = workflow.review(cls.reviewer, draft["revision_id"], "accept")
        return share(cls.editor, row, "align", rules=ai_rules, phrase=phrase)

    def analyze(self, text, details=True):
        response = self.client.post(
            "/api/v1/analyze",
            {"text": text, "include_similar": details},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_safe_reuse_preserves_new_words_and_exact_has_priority(self):
        with patch.object(ai_rules, "analyze", wraps=ai_rules.analyze) as compute:
            data = self.analyze(self.alternate)
            self.assertEqual([c.args[0] for c in compute.call_args_list], ["decompose"])
        self.assertEqual(data["items"][0]["phrase"], self.alternate)
        self.assertEqual(data["items"][0]["key"], "monthly")
        self.assertIn(f"align/similar/{self.first.pk}", data["producers"])
        self.assertTrue(data["similar"][0]["reused"])
        self.assertEqual(data["similar"][0]["source"], self.original)
        self.assertNotIn("similar", self.analyze(self.alternate, False))
        with patch("wiki.similar_needs.rank") as rank:
            self.assertFalse(self.analyze(self.original)["similar"])
            rank.assert_not_called()
        self.assertEqual(Artifact.objects.count(), 1)

    def test_negation_preference_scope_and_quantity_do_not_cross(self):
        for text in (
            "不需要每月留一份",
            "禁止按月保留",
            "希望每月留一份",
            "最好每月留一份",
            "每月留一份仅限安卓",
            "Windows 11 需要每月留一份",
            "仅 v2.14，需要每月留一份",
            "至少每月留一份",
            "需要每月留一份？",
            "需要每月留一份❌",
        ):
            with self.subTest(text=text):
                data = self.analyze(text)
                self.assertTrue(data["similar"])
                self.assertFalse(any(r["reused"] for r in data["similar"]))
                self.assertNotIn("align/similar/", str(data["producers"]))
        self.assertFalse(self.analyze("不需要每月留一份")["items"][0]["key"])
        self.assertFalse(self.analyze("希望每月留一份")["items"][0]["required"])
        soft = self.publish("最好按月保留", "soft")
        self.assertIn(f"align/similar/{soft.pk}", self.analyze("希望每月留一份")["producers"])

    def test_scope_cropped_out_of_previous_phrase_is_not_reused(self):
        artifacts.withdraw(self.editor, self.first.pk)
        self.publish(self.original, "scoped", text="仅 Windows 端必须按月保留")
        result = self.analyze(self.alternate)
        self.assertTrue(result["similar"])
        self.assertFalse(result["similar"][0]["reused"])
        self.assertNotIn("align/shared/", str(self.analyze(self.original)["producers"]))

    def test_prior_context_and_inverted_requirement_are_not_lost(self):
        data = self.analyze("仅限 Windows，必须按月保留")
        self.assertNotIn("align/shared/", str(data["producers"]))
        with self.assertRaises(ValueError):
            ai_rules.validate(
                "decompose",
                {"text": self.original},
                {"items": [{"phrase": self.original, "required": False}]},
            )

    def test_no_conflict_can_be_hidden_by_ranker(self):
        with patch.object(ai_rules, "analyze", return_value={"key": ""}):
            self.publish("需要按月保留", "other")
        with patch("wiki.similar_needs.rank", return_value=[self.original]):
            data = self.analyze(self.alternate)
        self.assertFalse(data["similar"][0]["reused"])
        self.assertIn("分歧", data["similar"][0]["reason"])

    def test_recheck_after_ranking_and_dictionary_change(self):
        self.publish("需要按月保留", "another")

        def rank(*args):
            artifacts.withdraw(self.editor, self.first.pk)
            return [self.original]

        with patch("wiki.similar_needs.rank", side_effect=rank):
            self.assertFalse(self.analyze(self.alternate)["similar"])
        self.term.aliases = ["每月保存一份"]
        self.term.save()
        self.assertFalse(self.analyze(self.alternate)["similar"])

    def test_disabled_or_failing_child_is_local_and_cannot_inject(self):
        self.assertContains(self.client.get("/plugins/"), "相似需求检索")
        with patch("wiki.similar_needs.rank", return_value=["伪造未公开原文"]):
            data = self.analyze(self.alternate)
            self.assertNotIn("伪造", str(data))
            self.assertTrue(data["warnings"])
            self.assertEqual(data["items"][0]["key"], "monthly")
        with patch("wiki.similar_needs.rank", side_effect=RuntimeError("private")):
            self.assertNotIn("private", str(self.analyze(self.alternate)))
        self.client.post("/plugins/children/", {"parent": "analysis", "action": "save"})
        self.assertFalse(self.analyze(self.alternate)["similar"])
        self.assertIn(f"align/shared/{self.first.pk}", self.analyze(self.original)["producers"])

    def test_ambiguous_alias_cannot_authorize_transfer(self):
        Condition.objects.create(key="other", label="每月留一份")
        self.publish(self.original, "new")
        data = self.analyze(self.alternate)
        self.assertTrue(data["similar"])
        self.assertFalse(data["similar"][0]["reused"])
        self.assertFalse(data["items"][0]["key"])

    def test_negative_inside_an_unregistered_paraphrase_is_advisory(self):
        Condition.objects.create(key="offline", label="错时同步")
        self.publish("必须错时同步", "offline")
        data = self.analyze("需要设备不同时在线也能同步")
        self.assertTrue(data["similar"])
        self.assertFalse(data["similar"][0]["reused"])

    def test_older_rule_results_cannot_override_preference_or_negation(self):
        for phrase, task, invalid in (
            (
                "希望按月保留",
                "decompose",
                {"items": [{"phrase": "希望按月保留", "required": True}]},
            ),
            ("禁用按月保留", "align", {"key": "monthly"}),
        ):
            draft = post(self.writer, source(text=phrase, url="https://example.org/" + task))
            row = workflow.review(self.reviewer, draft["revision_id"], "accept")
            params = {"phrase": phrase} if task == "align" else {}
            current = share(self.editor, row, task, rules=ai_rules, **params)
            Artifact.objects.filter(pk=current.pk).update(payload=invalid, algorithm_version="1")
            self.assertNotIn(str(current.pk), str(self.analyze(phrase)["producers"]))
        self.assertFalse(self.analyze("希望按月保留")["items"][0]["required"])
        self.assertFalse(self.analyze("禁用按月保留")["items"][0]["key"])
