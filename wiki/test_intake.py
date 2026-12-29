from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.db import connections
from django.test import TestCase, TransactionTestCase

from . import intake, workflow
from .models import Entry, Review, Revision, Software, Submission
from .test_workflow import account, post
from .visibility import readable

HOME = "https://github.com/Team/Tool"


def sample():
    return [
        {
            "name": "工具",
            "url": HOME,
            "summary": "同步笔记",
            "updated_at": "2026-03-01",
            "tags": ["x" * 64, *[str(i) for i in range(31)]],
            "records": [
                {
                    "title": "使用反馈",
                    "text": "安卓端不同步",
                    "url": HOME + "/issues/1",
                    "source_type": "feedback",
                    "version": "1.0",
                    "published_at": "2024-01-02",
                    "tags": ["安卓"],
                }
            ],
        }
    ]


class ImportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = account("writer")
        cls.reviewer = account("reviewer", "review_source")
        cls.software = Software.objects.create(
            slug="tool", name="Tool", homepage=HOME.lower() + ".git/"
        )

    def test_select_only_feedback_and_review(self):
        rows = sample()
        project, feedback = intake.preview(rows)
        self.assertEqual(project["software"], "tool")
        self.assertIsNone(project["published_at"])
        self.assertEqual(len(project["tags"]), 20)
        self.assertFalse(Entry.objects.exists())
        self.assertEqual(intake.submit(self.user, rows, [feedback["key"]]), 1)
        revision = Revision.objects.get()
        self.assertFalse(readable(revision))
        self.assertEqual(revision.entry.entity_id, "tool")
        self.assertEqual(revision.attributes, {"source_type": "feedback", "tags": ["安卓"]})
        self.assertEqual(revision.published_at.isoformat(), "2024-01-02")
        self.assertFalse(Review.objects.exists())
        workflow.review(self.reviewer, revision.pk, "accept")
        self.assertTrue(readable(Revision.objects.get()))
        self.assertEqual([r["status"] for r in intake.preview(rows)], ["new", "blocked"])

    def test_unknown_ambiguous_or_disabled_software_uses_core_only(self):
        rows = sample()
        disabled = intake.preview(rows, discovery=False)
        other = Software.objects.create(slug="another", name="Tool", homepage=HOME)
        self.assertEqual(intake.preview(rows), disabled)
        self.software.delete()
        other.delete()
        self.assertEqual(intake.preview(rows), disabled)
        self.assertEqual(intake.submit(self.user, rows, [r["key"] for r in disabled]), 2)
        self.assertFalse(Software.objects.exists())
        self.assertEqual(Entry.objects.filter(type_key="core.source", entity=None).count(), 2)

    def test_input_cannot_create_claim_or_revision(self):
        rows = sample()
        rows[0]["records"][0].update(kind="claim", object_id="other", base=2, software="different")
        key = intake.preview(rows)[1]["key"]
        intake.submit(self.user, rows, [key])
        revision = Revision.objects.get()
        self.assertEqual(
            (revision.entry.kind, revision.entry.entity_id, revision.status, revision.base),
            ("source", "tool", "pending", 0),
        )

    def test_canonical_duplicates_and_prior_moderation_are_not_resubmitted(self):
        rows = sample()
        record = rows[0]["records"][0]
        rows[0]["records"].append({**record, "url": HOME.lower() + "/issues/1?utm_source=copy"})
        project, feedback, copy = intake.preview(rows)
        self.assertEqual(copy["status"], "duplicate")
        keys = [project["key"], feedback["key"]]
        intake.submit(self.user, rows, keys)
        blocked = intake.preview(rows)
        self.assertEqual({r["status"] for r in blocked}, {"blocked"})
        first, second = Revision.objects.order_by("pk")
        workflow.review(self.reviewer, first.pk, "reject", reason="资料不足")
        workflow.review(self.reviewer, second.pk, "accept")
        workflow.review(self.reviewer, second.pk, "withdraw", reason="过期")
        self.assertEqual(intake.preview(rows), blocked)
        with self.assertRaises(intake.IntakeError):
            intake.submit(self.user, rows, keys)
        self.assertEqual(Revision.objects.count(), 2)

    def test_a_corrected_record_cannot_be_replaced_by_an_old_snapshot(self):
        rows = sample()
        key = intake.preview(rows)[1]["key"]
        intake.submit(self.user, rows, [key])
        revision = Revision.objects.get()
        workflow.review(self.reviewer, revision.pk, "accept")
        correction = post(
            self.user,
            {
                **rows[0]["records"][0],
                "kind": "source",
                "software": "tool",
                "object_id": str(revision.entry_id),
                "base": 1,
                "text": "经复核，这是配置问题。",
            },
        )
        workflow.review(self.reviewer, correction["revision_id"], "accept")
        with self.assertRaises(intake.IntakeError):
            intake.submit(self.user, rows, [key])
        self.assertEqual(Entry.objects.get().current_id, correction["revision_id"])
        self.assertEqual(Revision.objects.count(), 2)

    def test_changed_source_binding_or_invalid_selection_never_submits_partially(self):
        rows = sample()
        keys = [item["key"] for item in intake.preview(rows)]
        for selection in ([], keys * 2, keys + ["bogus"], list(map(str, range(11)))):
            with self.assertRaises(intake.IntakeError):
                intake.submit(self.user, rows, selection)
        with self.assertRaises(intake.IntakeError):
            intake.submit(AnonymousUser(), rows, keys)
        with self.assertRaises(intake.IntakeError):
            intake.submit(self.user, rows, keys, discovery=False)
        rows[0]["records"][0]["version"] = "2.0"
        with self.assertRaises(intake.IntakeError):
            intake.submit(self.user, rows, keys)
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(Submission.objects.exists())

    def test_late_conflict_rolls_back_entire_batch(self):
        rows = sample()
        keys = [item["key"] for item in intake.preview(rows)]
        original = workflow.submit

        def conflict(*args, **kwargs):
            receipt = original(*args, **kwargs)
            receipt["items"][-1]["reused"] = True
            return receipt

        with (
            patch("wiki.workflow.submit", side_effect=conflict),
            self.assertRaises(intake.IntakeError),
        ):
            intake.submit(self.user, rows, keys)
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(Submission.objects.exists())


class ConcurrentImportTests(TransactionTestCase):
    def test_only_one_submission_survives(self):
        user = account("writer")
        rows = sample()
        key = intake.preview(rows)[0]["key"]
        start = Barrier(2, timeout=10)

        def submit():
            try:
                start.wait()
                return intake.submit(user, rows, [key])
            except intake.IntakeError:
                return 0
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(submit) for _ in range(2)]
            self.assertEqual(sum(job.result() for job in jobs), 1)
        self.assertEqual(Submission.objects.count(), 1)
        self.assertEqual(Revision.objects.count(), 1)
