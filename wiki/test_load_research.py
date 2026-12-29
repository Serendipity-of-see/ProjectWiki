"""Bundled research must leave existing records and moderation decisions intact."""

import json
from io import StringIO
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from . import workflow
from .feedback_artifacts import publish_groups
from .management.commands import load_research
from .models import Entity, Entry, Review, Revision, Software, Submission
from .test_workflow import account, post, source


def case(slug="sync", suffix="1"):
    return {
        slug: {
            "name": "同步",
            "homepage": f"https://example.org/{slug}",
            "summary": "同步笔记",
            "aliases": ["同步工具"],
            "path": "在两端开启同步",
            "sources": [
                {
                    "title": "实用记录",
                    "text": "使用两年后遇到冲突。",
                    "url": f"https://forum.example.org/{slug}/{suffix}",
                    "date": "2024-04-05",
                    "version": "",
                    "tags": ["冲突", "持续使用"],
                    "kind": "feedback",
                }
            ],
        }
    }


class ResearchImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.author = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")

    def load(self, pack, *, apply=True):
        out = StringIO()
        with (
            patch.object(load_research, "_require_demo"),
            patch.object(load_research, "CASE") as file,
        ):
            file.read_text.return_value = json.dumps(pack)
            call_command("load_research", apply=apply, stdout=out)
        return out.getvalue()

    def test_command_refuses_production_or_non_demo_database(self):
        for demo in (False, True):
            with self.settings(DEMO=demo), self.assertRaises(CommandError):
                call_command("load_research", apply=True)

    def test_preview_is_read_only_and_apply_only_adds_new_sources(self):
        with CaptureQueriesContext(connection) as queries:
            self.assertIn("仅预览", self.load(case(), apply=False))
        self.assertFalse(any(q["sql"].startswith(("INSERT", "DELETE", "UPDATE")) for q in queries))
        self.assertFalse(Entity.objects.exists())
        self.assertIn("新增原始资料 1", self.load(case()))
        item = Revision.objects.get()
        self.assertEqual(item.status, "published")
        self.assertEqual(item.entry.current_id, item.pk)
        self.assertIn("非人工审核", Review.objects.get().reason)
        sw = Software.objects.get(pk="sync")
        group, counts = publish_groups(self.author, sw, "source", base=None)
        duplicate = case()
        duplicate["sync"]["sources"][0]["url"] += "?utm_medium=demo"
        self.assertIn("已有出处跳过 1", self.load(duplicate))
        self.assertEqual(Submission.objects.count(), 1)
        group.refresh_from_db()
        self.assertIsNone(group.stale_at)
        self.load(case(suffix="2"))
        for result in (group, counts):
            result.refresh_from_db()
            self.assertIsNotNone(result.stale_at)

    def test_skip_withdrawn_corrected_pending_and_rejected(self):
        self.load(case())
        row = Revision.objects.get()
        updated = post(
            self.author,
            source(
                software="sync",
                url=row.url,
                source_type="feedback",
                text="独立更正",
                object_id=str(row.entry_id),
                base=1,
            ),
        )
        self.assertIn("已有出处跳过 1", self.load(case()))
        corrected = workflow.review(self.reviewer, updated["revision_id"], "accept")
        self.load(case())
        self.assertEqual(Entry.objects.get().current.text, "独立更正")
        workflow.review(self.reviewer, corrected.pk, "withdraw", reason="撤回")
        self.load(case())
        self.assertFalse(Entry.objects.get().visible)
        other = case(suffix="other")
        pending = post(self.author, source(software="sync", url=other["sync"]["sources"][0]["url"]))
        self.assertIn("已有出处跳过 1", self.load(other))
        workflow.review(self.reviewer, pending["revision_id"], "reject", reason="拒绝")
        self.assertIn("已有出处跳过 1", self.load(other))
        self.assertEqual(Revision.objects.count(), 3)
        self.assertEqual(Review.objects.count(), 4)

    def test_identity_conflicts_do_not_publish_partial_results(self):
        self.load(case())
        other = case("other")
        other["other"]["sources"][0]["url"] = case()["sync"]["sources"][0]["url"]
        for pack in (other, {"other": case()["sync"]}, {"sync": case("other")["other"]}):
            with self.assertRaises(CommandError):
                self.load(case("new") | pack)
            self.assertEqual(Software.objects.count(), 1)
            self.assertEqual(Revision.objects.count(), 1)

    def test_preview_validates_metadata_and_urls_before_any_write(self):
        for changes in ({"homepage": "not-a-url"}, {"aliases": [None]}, {"summary": {}}):
            malformed = case()
            malformed["sync"].update(changes)
            with self.assertRaises(CommandError):
                self.load(malformed, apply=False)
        duplicate = case()
        duplicate["sync"]["sources"] *= 2
        with self.assertRaises(CommandError):
            self.load(duplicate)
        self.assertFalse(Entity.objects.exists())

    def test_failed_review_rolls_back_submission_and_new_entity(self):
        with (
            patch.object(workflow, "review", side_effect=workflow.Conflict()),
            self.assertRaises(CommandError),
        ):
            self.load(case())
        for model in (Entity, Revision, Entry, Review, Submission):
            self.assertFalse(model.objects.exists())
