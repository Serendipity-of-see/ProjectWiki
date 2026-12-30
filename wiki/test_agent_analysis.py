"""Anonymous Agent flow reuses reviewed sources and never changes the research plan."""

from unittest.mock import patch

from django.test import TestCase

from . import ai_rules, artifacts, workflow
from .analysis_artifacts import lookup, share
from .models import Artifact, Condition, Software
from .test_workflow import account, post, source


class AgentReuseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        cls.writer = account("writer")
        cls.site = Software.objects.create(slug="backup", name="Backup")
        cls.term = Condition.objects.create(key="monthly", label="按月保留")
        cls.need = cls.publish("必须按月保留，最好离线", "need")
        cls.feedback = cls.publish("我用了半年，最近经常闪退。", "feedback")

    @classmethod
    def publish(cls, text, key, **fields):
        proposal = post(
            cls.writer,
            source(text=text, source_type="feedback", url=f"https://example.org/{key}", **fields),
        )
        return workflow.review(cls.reviewer, proposal["revision_id"], "accept")

    def analyze(self, text=None):
        result = self.client.post(
            "/api/v1/analyze", {"text": text or self.need.text}, content_type="application/json"
        )
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()

    def research(self, **extra):
        result = self.client.post(
            "/api/v1/research",
            {"candidates": ["backup"], "must": ["monthly"], **extra},
            content_type="application/json",
        )
        self.assertEqual(result.status_code, 200, result.content)
        return result.json()

    def save(self, task, phrase=""):
        return share(self.editor, self.need, task, rules=ai_rules, phrase=phrase)

    def test_exact_breakdown_and_per_phrase_reuse(self):
        split = self.save("decompose")
        aligned = self.save("align", "必须按月保留")
        with patch.object(ai_rules, "analyze", wraps=ai_rules.analyze) as compute:
            data = self.analyze()
            self.assertEqual(compute.call_count, 1)
            self.assertEqual(compute.call_args.args[1]["phrase"], "最好离线")
            self.assertIn(f"decompose/shared/{split.pk}", data["producers"])
            self.assertIn(f"align/shared/{aligned.pk}", data["producers"])
            self.assertEqual(data["items"][0]["key"], "monthly")
        self.save("align", "最好离线")
        with patch.object(ai_rules, "analyze", side_effect=AssertionError):
            self.analyze()
            self.assertContains(
                self.client.post("/research/analyze/", {"text": self.need.text}), str(split.pk)
            )
        self.term.aliases = ["每月"]
        self.term.save()
        with patch.object(ai_rules, "analyze", wraps=ai_rules.analyze) as compute:
            self.analyze()
            self.assertEqual([c.args[0] for c in compute.call_args_list], ["align", "align"])
        self.assertEqual(Artifact.objects.count(), 3)

    def test_cross_project_lookup_batches_all_variants_and_traces_only_active_results(self):
        first = self.save("decompose")
        for i in range(4):
            slug = f"other-{i}"
            Software.objects.create(slug=slug, name=slug)
            other = self.publish(self.need.text, slug, software=slug)
            reversed_items = first.payload["items"][::-1]
            with patch.object(ai_rules, "analyze", return_value={"items": reversed_items}):
                share(self.editor, other, "decompose", rules=ai_rules)
        with self.assertNumQueries(2):
            found = lookup("decompose", text=self.need.text)
        self.assertEqual(len(found[self.need.text]), 5)
        self.assertIn("decompose/shared/", str(self.analyze()["producers"]))
        path = f"/api/v1/analysis/{first.pk}"
        result = self.client.get(path)
        self.assertEqual(result.json()["inputs"][0]["revision_id"], self.need.pk)
        self.assertIn("no-store", result["Cache-Control"])
        artifacts.withdraw(self.editor, first.pk)
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_conflict_is_not_a_vote_and_withdrawal_rechecks_without_text(self):
        before = self.research()
        first = share(self.editor, self.feedback, "classify", rules=ai_rules)
        self.save("classify")
        with patch.object(ai_rules, "analyze", side_effect=AssertionError):
            after = self.research(since=before["checkpoint"])

        def ref(data):
            return next(r for r in data["evidence"] if r["entry_id"] == str(self.feedback.entry_id))

        self.assertNotIn("text", ref(after))
        self.assertEqual(ref(after)["analysis"]["ids"], [str(first.pk)])
        self.assertEqual(before["results"], after["results"])
        with (
            patch.object(ai_rules, "ALGORITHM_VERSION", "2", create=True),
            patch.object(ai_rules, "analyze", return_value={"labels": [], "quote": ""}),
        ):
            second = share(self.editor, self.feedback, "classify", rules=ai_rules)
        data = self.research(since=before["checkpoint"])
        self.assertEqual(ref(data)["analysis"]["state"], "conflict")
        self.assertFalse(ref(data)["analysis"]["labels"])
        self.assertEqual(data["results"], before["results"])
        self.assertContains(self.client.get("/research/?candidates=backup"), f"#result-{first.pk}")
        artifacts.withdraw(self.editor, second.pk)
        self.assertEqual(ref(self.research())["analysis"]["state"], "shared")
        artifacts.withdraw(self.editor, first.pk)
        self.assertEqual(ref(self.research())["analysis"]["state"], "offline")

    def test_only_current_exact_inputs_are_eligible(self):
        self.save("decompose")
        self.save("align", "必须按月保留")
        self.assertNotIn("decompose/shared", str(self.analyze("必须按月保留")))
        self.assertIn("align/shared", str(self.analyze("必须按月保留")))
        self.publish("我不需要按月保留", "need", object_id=str(self.need.entry_id), base=1)
        self.assertNotIn("/shared/", str(self.analyze()))
        self.client.post("/plugins/", {"action": "save", "enabled": ["research", "discovery"]})
        self.assertTrue(all("analysis" not in row for row in self.research()["evidence"]))

    def test_incomplete_split_and_conflicting_alignment(self):
        with patch.object(
            ai_rules, "analyze", return_value={"items": [{"phrase": "最好离线", "required": False}]}
        ):
            self.save("decompose")
        self.save("align", "必须按月保留")
        with (
            patch.object(ai_rules, "ALGORITHM_VERSION", "2", create=True),
            patch.object(ai_rules, "analyze", return_value={"key": ""}),
        ):
            self.save("align", "必须按月保留")
        result = self.analyze()
        self.assertIn(f"decompose/rules@{ai_rules.ALGORITHM_VERSION}", result["producers"])
        self.assertIn("align/conflict/", str(result["producers"]))
        self.assertEqual(result["items"][0]["key"], "")
        self.assertTrue(result["warnings"])
