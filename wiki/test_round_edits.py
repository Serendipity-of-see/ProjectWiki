"""Exercise round edits through the public API with real candidate and coverage plugins."""

from pathlib import Path
from tempfile import TemporaryDirectory

from django.test import TestCase

from . import workflow
from .models import Entry
from .samples import populate
from .test_workflow import account, post, source


class RoundEditTests(TestCase):
    bundled = "无需另装备份插件"
    scope = {"candidate": "joplin", "target_version": "2.14"}

    @classmethod
    def setUpTestData(cls):
        cls.reviewer = account("reviewer", "review_source")
        populate(account("editor", "edit_analysis"), cls.reviewer)

    def setUp(self):
        self.enterContext(self.settings(LOCAL=Path(self.enterContext(TemporaryDirectory()))))

    def query(self, previous=None, *, text="", status=200, **options):
        if previous:
            options["previous"] = previous["round"]["token"]
            self.assertTrue(options["previous"])
        response = self.client.post(
            "/api/v1/auto-research", {"text": text, **options}, content_type="application/json"
        )
        self.assertEqual(response.status_code, status, response.content[:240])
        return response.json()

    def slugs(self, result):
        return {row["slug"] for row in result["report"]["results"]}

    def test_relax_all_phrases_for_key_then_delete_without_reanalyzing_others(self):
        first = self.query(text=f"{self.bundled}，必须长期恢复附件，需要长期恢复附件", **self.scope)
        self.assertEqual(len(first["analysis"]["items"]), 3)
        relaxed = self.query(first, remove=["attachments"], text="最好长期恢复附件")
        self.assertEqual(
            [i["phrase"] for i in relaxed["analysis"]["items"]],
            [self.bundled, "最好长期恢复附件"],
        )
        self.assertEqual((relaxed["round"]["reused"], relaxed["round"]["evaluated"]), (1, 1))
        fresh = self.query(text=f"{self.bundled}，最好长期恢复附件", **self.scope)
        self.assertEqual(relaxed["report"]["results"], fresh["report"]["results"])
        deleted = self.query(relaxed, remove=["attachments"])
        self.assertEqual([i["key"] for i in deleted["analysis"]["items"]], ["bundled"])
        self.assertEqual((deleted["round"]["reused"], deleted["round"]["evaluated"]), (1, 0))
        self.assertEqual(deleted["report"]["results"][0]["follow_up"][0]["action"], "stop")
        # Editing another branch of the initial token must still see the original requirements.
        branch = self.query(first, remove=["bundled"])
        self.assertTrue(branch["report"]["results"][0]["checks"][0]["required"])

    def test_replace_last_requirement_without_leaking_old_plan(self):
        first = self.query(text=self.bundled, **self.scope)
        self.query(first, remove=["bundled"], status=400)
        replaced = self.query(first, remove=["bundled"], text="必须长期恢复附件")
        self.assertEqual(replaced["round"]["target_version"], "2.14")
        self.assertEqual(replaced["round"]["reused"], 0)
        plan = replaced["report"]["results"][0]["follow_up"]
        self.assertEqual([(i["key"], i["action"]) for i in plan], [("attachments", "search")])

    def test_excluding_fixed_candidate_unlocks_version_and_recall(self):
        first = self.query(text=self.bundled, **self.scope)
        second = self.query(first, exclude=["joplin"])
        self.assertEqual(second["round"]["candidate"], "")
        self.assertEqual(second["round"]["target_version"], "")
        self.assertEqual(second["round"]["excluded"], ["joplin"])
        self.assertEqual(self.slugs(second), {"joplin-backup"})
        self.assertTrue(
            all(
                step["action"] == "review"
                for row in second["report"]["results"]
                for step in row["follow_up"]
            )
        )
        narrowed = self.query(
            second, candidate="joplin-backup", target_version="1.6", text="按月保留"
        )
        self.assertEqual(narrowed["round"]["target_version"], "1.6")
        self.assertEqual(self.slugs(narrowed), {"joplin-backup"})

    def test_all_excluded_can_resume_restore_or_branch(self):
        first = self.query(text=self.bundled)
        slugs = sorted(self.slugs(first))
        self.assertEqual(slugs, ["joplin", "joplin-backup"])
        empty = self.query(first, exclude=slugs)
        self.assertIsNone(empty["report"])
        self.assertEqual(sorted(empty["round"]["excluded"]), slugs)
        restored = self.query(empty, restore=["joplin"])
        self.assertEqual(self.slugs(restored), {"joplin"})
        self.assertEqual(restored["round"]["excluded"], ["joplin-backup"])
        changed = self.query(restored, text="最好长期恢复附件")
        self.assertNotIn("joplin-backup", self.slugs(changed))
        branch = self.query(empty, restore=slugs)
        self.assertEqual(self.slugs(branch), set(slugs))
        self.assertEqual(branch["round"]["excluded"], [])

    def test_reject_unknown_or_conflicting_edits(self):
        first = self.query(text=self.bundled)
        self.query(text=self.bundled, exclude=["joplin"], status=400)
        for fields in (
            {"remove": ["monthly"]},
            {"remove": "bundled"},
            {"exclude": ["syncthing"]},
            {"restore": ["joplin"]},
            {"exclude": ["joplin"], "restore": ["joplin"]},
            {"exclude": ["joplin"], "candidate": "joplin"},
            {"exclude": [True]},
        ):
            with self.subTest(fields=fields):
                self.query(first, text="按月保留", status=400, **fields)
        second = self.query(first, exclude=["joplin"])
        self.query(second, text="按月保留", candidate="joplin", status=400)

    def test_restore_rechecks_dependencies_even_when_the_candidate_was_absent(self):
        # Keep the software discoverable even after its sole claim loses its citation.
        lead = post(
            account("writer"),
            source(software="joplin", source_type="feedback", text=self.bundled),
        )
        workflow.review(self.reviewer, lead["revision_id"], "accept")
        first = self.query(text=self.bundled)
        joplin = next(r for r in first["report"]["results"] if r["slug"] == "joplin")
        entry_id = joplin["follow_up"][0]["evidence"][0]
        excluded = self.query(first, exclude=["joplin"])
        restored = self.query(excluded, restore=["joplin"])
        self.assertEqual(restored["round"]["evaluated"], 0)
        self.assertEqual(restored["round"]["reused"], 2)
        workflow.review(
            self.reviewer, Entry.objects.get(pk=entry_id).current_id, "withdraw", reason="撤回"
        )
        updated = self.query(excluded, restore=["joplin"])
        self.assertNotIn(entry_id, str(updated))
        self.assertEqual(self.slugs(updated), {"joplin", "joplin-backup"})
        self.assertEqual(updated["round"]["reused"], 1)
        self.assertEqual(updated["round"]["evaluated"], 1)
