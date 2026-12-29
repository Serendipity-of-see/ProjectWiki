"""Snapshot differences are opt-in corrections against a specific public revision."""

from copy import deepcopy

from django.test import TestCase

from . import intake, workflow
from .models import Entry, Revision, Software, Submission
from .test_intake import HOME, sample
from .test_workflow import account, post


class SourceUpdateTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.writer = account("writer")
        cls.reviewer = account("reviewer", "review_source")
        Software.objects.create(slug="tool", name="Tool", homepage=HOME)
        rows = sample()
        intake.submit(cls.writer, rows, [intake.preview(rows)[1]["key"]])
        cls.first = workflow.review(cls.reviewer, Revision.objects.get().pk, "accept")

    def setUp(self):
        self.rows = sample()
        self.record = self.rows[0]["records"][0]

    def preview(self):
        return intake.preview(self.rows, detect_updates=True)[1]

    def submit(self, key):
        return intake.submit(self.writer, self.rows, [key], detect_updates=True)

    def test_same_source_does_not_rewrite_if_only_metadata_is_missing(self):
        self.record.update(
            tags=[], version="", published_at=None, url=HOME.lower() + "/issues/1?utm_source=x"
        )
        item = self.preview()
        self.assertEqual(item["status"], "unchanged")
        self.assertEqual(item["changes"], [])
        self.assertEqual(item["current_id"], str(self.first.entry_id))
        self.assertEqual(item["current_number"], 1)
        with self.assertRaises(intake.IntakeError):
            self.submit(item["key"])

    def test_correction_is_explicit_and_preserves_missing_metadata(self):
        self.record.update(text="复测后同步正常", tags=["回访"], version="", published_at=None)
        item = self.preview()
        self.assertEqual(item["status"], "changed")
        self.assertEqual(
            item["changes"][0],
            {"field": "正文", "before": self.first.text, "after": self.record["text"]},
        )
        self.assertEqual(item["tags"], sorted(["安卓", "回访"]))
        self.assertEqual(intake.preview(self.rows)[1]["status"], "blocked")
        with self.assertRaises(intake.IntakeError):
            intake.submit(self.writer, self.rows, [item["key"]])
        self.assertEqual(self.submit(item["key"]), 1)
        proposal = Revision.objects.get(status="pending")
        self.assertEqual(proposal.entry.current_id, self.first.pk)
        self.assertEqual(proposal.base, 1)
        self.assertEqual(proposal.version, self.first.version)
        self.assertEqual(proposal.published_at, self.first.published_at)
        self.assertEqual(proposal.attributes["tags"], item["tags"])
        self.assertEqual(self.preview()["status"], "blocked")
        with self.assertRaises(intake.IntakeError):
            self.submit(item["key"])
        workflow.review(self.reviewer, proposal.pk, "accept")
        self.assertEqual(self.preview()["status"], "unchanged")
        self.assertEqual(Entry.objects.get().current_id, proposal.pk)
        self.assertEqual(intake.preview(sample(), detect_updates=True)[1]["status"], "blocked")

    def test_rejection_and_withdrawal_do_not_reveal_or_replay(self):
        self.record.update(text="应核对的新正文")
        self.submit(self.preview()["key"])
        rev = Revision.objects.get(status="pending")
        workflow.review(self.reviewer, rev.pk, "reject", reason="非公开审核意见")
        self.record["tags"].append("额外标签")
        blocked = self.preview()
        self.assertEqual(blocked["status"], "blocked")
        self.assertNotIn("current_id", blocked)
        self.assertNotIn("非公开审核意见", str(blocked))
        self.record["text"] = "另一条补充"
        self.assertEqual(self.preview()["status"], "changed")
        workflow.review(self.reviewer, self.first.pk, "withdraw", reason="不再公开")
        withdrawn = self.preview()
        self.assertEqual(withdrawn["status"], "blocked")
        self.assertNotIn(self.first.text, str(withdrawn))

    def test_rejected_first_submission_does_not_mask_later_approved_entry(self):
        self.record["url"] = HOME + "/issues/2"
        self.submit(self.preview()["key"])
        pending = Revision.objects.get(status="pending")
        workflow.review(self.reviewer, pending.pk, "reject", reason="原文有误")
        self.assertEqual(self.preview()["status"], "blocked")
        manual = post(
            self.writer,
            {**self.record, "kind": "source", "software": "tool", "text": "人工更正"},
        )
        workflow.review(self.reviewer, manual["revision_id"], "accept")
        self.assertEqual(self.preview()["status"], "blocked")
        self.record["text"] = "人工更正"
        self.assertEqual(self.preview()["status"], "unchanged")
        self.record["text"] = "用户后来新增的复测记录"
        item = self.preview()
        self.assertEqual(item["status"], "changed")
        self.assertEqual(item["current_id"], manual["object_id"])
        self.assertEqual(self.submit(item["key"]), 1)

    def test_original_title_with_new_body_is_not_replay(self):
        manual = post(
            self.writer,
            {
                **self.record,
                "kind": "source",
                "software": "tool",
                "object_id": str(self.first.entry_id),
                "base": 1,
                "title": "人工润色后的标题",
            },
        )
        workflow.review(self.reviewer, manual["revision_id"], "accept")
        self.assertEqual(self.preview()["status"], "blocked")
        self.record["text"] = "新版本已解决同步问题"
        item = self.preview()
        self.assertEqual(item["status"], "changed")
        self.assertEqual(self.submit(item["key"]), 1)

    def test_stale_selection_fails_as_a_batch(self):
        self.record["text"] = "快照正文"
        keys = [r["key"] for r in intake.preview(self.rows, detect_updates=True)]
        manual = post(
            self.writer,
            {
                **self.record,
                "kind": "source",
                "software": "tool",
                "text": "人工更正",
                "object_id": str(self.first.entry_id),
                "base": 1,
            },
        )
        workflow.review(self.reviewer, manual["revision_id"], "accept")
        self.assertNotEqual(keys[1], self.preview()["key"])
        with self.assertRaises(intake.IntakeError):
            intake.submit(self.writer, self.rows, keys, detect_updates=True)
        self.assertEqual(Entry.objects.count(), 1)
        self.assertEqual(Submission.objects.count(), 2)

    def test_type_owner_and_simulation_boundaries(self):
        self.record["text"] = "新正文"
        self.assertEqual(
            intake.preview(self.rows, discovery=False, detect_updates=True)[1]["status"], "blocked"
        )
        self.record["source_type"] = "docs"
        self.assertEqual(self.preview()["status"], "blocked")
        self.record["source_type"] = "feedback"
        Software.objects.create(slug="second", name="Second", homepage="https://example.org/")
        self.rows[0]["url"] = "https://example.org/"
        self.assertEqual(self.preview()["status"], "blocked")
        self.rows[0]["url"] = HOME
        Entry.objects.update(simulated=True)
        self.assertEqual(self.preview()["status"], "blocked")

    def test_generic_correction_and_duplicate(self):
        initial = [{"name": "标题", "url": "https://example.org/guide", "summary": "独立资料"}]
        intake.submit(self.writer, initial, [intake.preview(initial)[0]["key"]])
        workflow.review(self.reviewer, Revision.objects.get(status="pending").pk, "accept")
        updated = deepcopy(initial)
        updated[0]["summary"] = "独立资料更正"
        updated.append(deepcopy(updated[0]))
        first, second = intake.preview(updated, discovery=False, detect_updates=True)
        self.assertEqual(first["status"], "changed")
        self.assertNotEqual(second["status"], "changed")
        intake.submit(self.writer, updated, [first["key"]], discovery=False, detect_updates=True)
        revision = Revision.objects.get(status="pending")
        self.assertEqual(revision.entry.type_key, "core.source")
        self.assertEqual(revision.base, 1)
        self.assertEqual(revision.text, "独立资料更正")
