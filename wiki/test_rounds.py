"""Round reuse must skip real work while preserving the decisions of a fresh request."""

from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from . import coverage_policy, research_rounds, workflow
from .discovery import decisions
from .samples import populate
from .test_workflow import account, post, source


class RoundTests(TestCase):
    endpoint = "/api/v1/auto-research"
    bundled = "无需另装备份插件"
    extra = "最好长期恢复附件"

    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        populate(cls.editor, cls.reviewer)

    def setUp(self):
        self.enterContext(self.settings(LOCAL=Path(self.enterContext(TemporaryDirectory()))))
        call_command("sync_indexes", stdout=StringIO())

    def query(self, text, previous=None, status=200, **options):
        data = dict(text=text, **options)
        if previous:
            data["previous"] = previous["round"]["token"]
        response = self.client.post(self.endpoint, data, content_type="application/json")
        self.assertEqual(response.status_code, status, response.content[:200])
        return response.json()

    def first(self):
        return self.query(self.bundled, candidate="joplin", target_version="2.14")

    def test_coverage_version_change_blocks_reuse(self):
        first = self.first()
        with patch.object(coverage_policy, "ALGORITHM_VERSION", "next", create=True):
            second = self.query(self.extra, first)
        self.assertEqual(second["round"]["reused"], 0)
        self.assertEqual(second["round"]["evaluated"], 2)

    def test_addition_skips_old_judgment_and_coverage_even_on_branch(self):
        first = self.first()
        with (
            patch.object(decisions, "_check", wraps=decisions._check) as judge,
            patch.object(
                coverage_policy, "_direction", wraps=coverage_policy._direction
            ) as evaluate,
        ):
            second = self.query(self.extra, first)
            self.assertEqual({c.args[2] for c in judge.call_args_list}, {"attachments"})
            self.assertEqual([c.args[1]["key"] for c in evaluate.call_args_list], ["attachments"])
        self.assertEqual((second["round"]["reused"], second["round"]["evaluated"]), (1, 1))
        self.assertTrue(any(e["state"] == "unchanged" for e in second["report"]["evidence"]))
        single = self.query(
            self.bundled + "，" + self.extra, candidate="joplin", target_version="2.14"
        )
        self.assertEqual(second["report"]["results"], single["report"]["results"])
        branch = self.query("按月保留", first)
        self.assertEqual([i["key"] for i in branch["analysis"]["items"]], ["bundled", "monthly"])
        repeated = self.query(self.extra, second)
        self.assertEqual(repeated["round"]["reused"], 2)
        self.assertEqual(repeated["round"]["evaluated"], 0)

    def test_tightening_preference_and_changing_scope(self):
        first = self.query("最好长期恢复附件", candidate="joplin")
        upgraded = self.query("必须长期恢复附件", first)
        self.assertEqual(upgraded["round"]["reused"], 0)
        self.assertTrue(upgraded["report"]["results"][0]["checks"][0]["required"])
        scoped = self.query(self.bundled, upgraded, target_version="2.14")
        self.assertEqual(scoped["round"]["reused"], 0)
        self.query("按月保留", scoped, target_version="2.15", status=400)
        self.query("按月保留", scoped, candidate="joplin-backup", status=400)
        refused = self.query("禁止使用云服务", scoped)
        self.assertIsNone(refused["report"])
        self.assertFalse(refused["round"]["token"])

    def test_candidate_recall_and_retention(self):
        first = self.query("我想找一款支持按月保留的软件")
        self.assertEqual([r["slug"] for r in first["report"]["results"]], ["joplin-backup"])
        with patch("wiki.candidate_selection.select", return_value=["joplin"]):
            second = self.query(self.bundled, first)
        self.assertEqual(
            {r["slug"] for r in second["report"]["results"]}, {"joplin", "joplin-backup"}
        )
        self.assertGreaterEqual(second["round"]["reused"], 1)

    def test_reviewed_change_invalidates_only_related_direction(self):
        second = self.query(self.extra, self.first())
        proposal = post(
            self.editor,
            source(
                software="joplin",
                source_type="feedback",
                version="2.14",
                tags=["遇到问题"],
                text="随附备份插件无法启动",
            ),
        )
        row = workflow.review(self.reviewer, proposal["revision_id"], "accept")
        changed = self.query(self.extra, second)
        self.assertEqual(changed["round"]["reused"], 1)
        step = changed["report"]["results"][0]["follow_up"][0]
        self.assertEqual(step["action"], "review")
        workflow.review(self.reviewer, row.pk, "withdraw", reason="撤回")
        restored = self.query(self.extra, changed)
        self.assertEqual(restored["report"]["results"][0]["follow_up"][0]["action"], "stop")
        self.assertNotIn("随附备份插件无法启动", str(restored))

    def test_withdrawn_citation_never_reused(self):
        first = self.first()
        from .models import Entry

        key = first["report"]["results"][0]["follow_up"][0]["evidence"][0]
        row = Entry.objects.get(pk=key).current
        workflow.review(self.reviewer, row.pk, "withdraw", reason="不再公开")
        second = self.query(self.extra, first)
        self.assertEqual(second["round"]["reused"], 0)
        self.assertNotIn(key, str(second))
        self.assertNotEqual(second["report"]["results"][0]["follow_up"][0]["action"], "stop")

    def test_unknown_expired_and_malformed_tokens_do_not_start_new_search(self):
        first = self.first()
        with patch.object(research_rounds.cache, "get", return_value=None):
            self.query(self.extra, first, status=400)
        self.query(self.extra, {"round": {"token": "x" * 43}}, status=400)
        self.query(self.extra, {"round": {"token": "bad"}}, status=400)
