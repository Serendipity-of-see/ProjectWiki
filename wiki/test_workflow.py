"""Exercise writes through the same service used by both public entry points."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import AnonymousUser, Permission, User
from django.db import OperationalError, connections
from django.test import TestCase, TransactionTestCase
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from .catalog import readable
from .inputs import source_identity
from .models import Condition, Entry, Review, Revision, Software, Submission
from .workflow import Busy, Conflict, receipt, review, submit


def batch(*items):
    return {"request_id": str(uuid4()), "items": list(items)}


def source(**changes):
    return {
        "kind": "source",
        "software": "backup",
        "title": "发布说明",
        "text": "新增保留策略。",
        "source_type": "release",
        "url": "https://github.com/Example/Backup/releases/tag/v1",
        "version": "1.0",
        "tags": ["备份", "配置"],
        "published_at": "2026-01-01",
        **changes,
    }


def claim(*ids, **changes):
    return {
        "kind": "claim",
        "software": "backup",
        "title": "判断",
        "text": "支持保留设置。",
        "verdict": "yes",
        "condition": "retention",
        "evidence": list(ids),
        **changes,
    }


def post(user, item):
    return submit(user, batch(item))["items"][0]


def account(name, *permissions):
    user = User.objects.create_user(name)
    user.user_permissions.set(
        Permission.objects.filter(content_type__app_label="wiki", codename__in=permissions)
    )
    return user


class WorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Software.objects.create(slug="backup", name="Backup")
        Software.objects.create(slug="other", name="Other")
        Condition.objects.create(key="retention", label="保留设置")
        cls.alice = account("alice")
        cls.bob = account("bob")
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        cls.second = account("second", "review_source")

    def publish(self, item=None):
        result = post(self.alice, item or source())
        return review(self.reviewer, result["revision_id"], "accept")

    def test_validation_is_strict_and_atomic(self):
        invalid = [
            source(private_prompt="不允许上传"),
            source(trusted=True),
            source(title=123),
            source(url="file:///private/notes"),
            source(url="https://127.0.0.1/"),
            source(url="https://user:password@example.org"),
            source(url=""),
            source(url="https://example.org:0/"),
            source(url="https://example.org:99999/"),
            source(url="https://localhost/"),
            source(url=" https://example.org/"),
            source(url="https://example.org/\x01a"),
            source(published_at="20260101"),
            source(published_at="2026-02-30"),
            source(published_at={}),
            source(version=1),
            source(version=None),
            source(version="1" * 81),
            source(version="  "),
            source(version="1.2\n3"),
            source(source_type=[]),
            source(tags={}),
            source(object_id=str(uuid4())),
            source(base=1),
            source(tags=[""]),
            source(software="missing"),
            claim(True),
            claim(2**80),
            claim(1, 1),
            claim(),
        ]
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(ValidationError):
                submit(self.alice, batch(source(), item))
        for payload in (
            batch(),
            {**batch(source()), "request_id": "x"},
            {**batch(source()), "unselected": [source()]},
        ):
            with self.assertRaises(ValidationError):
                submit(self.alice, payload)
        self.assertFalse(Submission.objects.exists())
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(Revision.objects.exists())

    def test_source_urls_reject_credentials_but_keep_public_query_and_anchor(self):
        for suffix in (
            "?token=private",
            "?q=docs&ACCESS_TOKEN=private",
            "?key=private",
            "?ap%69_key=private",
            "?api-key=private",
            "?sig=private",
            "?password=private",
            "?x=1;X-Amz-Signature=private",
            "#access_token=private",
            "#/view?client_secret=private",
        ):
            with self.subTest(suffix=suffix):
                with self.assertRaises(ValidationError) as error:
                    post(self.alice, source(url="https://example.org/" + suffix))
                self.assertNotIn("private", str(error.exception))
        self.assertFalse(Submission.objects.exists())
        url = "https://example.org/?q=token&issue=43#issuecomment-82"
        row = self.publish(source(url=url, version=""))
        self.assertEqual(row.url, url)
        self.assertEqual(row.version, "")

    def test_retries_are_scoped_to_user_and_pending_candidates_are_shared(self):
        payload = batch(source())
        result = submit(self.alice, payload)
        self.assertEqual(result, submit(self.alice, payload))
        with self.assertRaises(Conflict):
            submit(self.alice, {**payload, "items": [source(text="已变化")]})
        with self.assertRaises(NotFound):
            receipt(self.bob, result["request_id"])
        other = submit(self.bob, payload)["items"][0]
        self.assertTrue(other["reused"])
        self.assertEqual(other["status"], "pending")
        self.assertEqual(Revision.objects.count(), 1)
        self.assertEqual(Submission.objects.count(), 2)
        self.assertNotIn("alice", str(other))
        self.assertNotIn("text", str(Submission.objects.first().items))
        event = review(self.reviewer, other["revision_id"], "accept")
        self.assertTrue(event.checked_at)
        self.assertEqual(submit(self.alice, payload)["items"][0]["status"], "published")
        self.assertEqual(receipt(self.bob, result["request_id"])["items"][0]["status"], "published")
        self.assertEqual(Review.objects.count(), 1)
        self.assertFalse(Entry.objects.filter(kind="claim").exists())

    def test_dedup_by_source_instead_of_text_or_user(self):
        row = self.publish()
        Revision.objects.filter(pk=row.pk).update(fingerprint="")  # Seeded independently.
        variant = "http://www.GitHub.com/example/BACKUP/releases/tag/v1/?utm_source=site"
        repeated = post(self.bob, source(url=variant, tags=["配置", "备份"]))
        self.assertEqual(repeated["status"], "reused")
        self.assertEqual(Revision.objects.get().checked_at, row.checked_at)
        self.assertEqual(Review.objects.count(), 1)
        for suffix in ("#issuecomment-1", "#issuecomment-2"):
            post(self.bob, source(url="https://github.com/example/backup/issues/1" + suffix))
        self.assertEqual(Entry.objects.count(), 3)
        self.assertNotEqual(source_identity(variant), source_identity(variant.replace("v1", "V1")))
        with self.assertRaises(Conflict):
            post(self.bob, source(software="other"))
        with self.assertRaises(Conflict):
            post(self.bob, source(text="冲突"))
        with self.assertRaises(ValidationError):
            post(self.bob, source(object_id=str(row.entry_id), base=1, url="https://example.org"))

    def test_rejected_new_item_can_be_resubmitted_without_becoming_current(self):
        payload = batch(source())
        first = submit(self.alice, payload)["items"][0]
        with self.assertRaises(ValidationError):
            review(self.reviewer, first["revision_id"], "reject")
        rejected = review(self.reviewer, first["revision_id"], "reject", reason="原文不符")
        self.assertIsNone(rejected.entry.current)
        self.assertIsNone(rejected.entry.identity)
        self.assertFalse(readable(rejected))
        with self.assertRaises(Conflict):
            review(self.reviewer, rejected.pk, "accept")
        replacement = self.publish()
        self.assertNotEqual(replacement.entry_id, rejected.entry_id)
        self.assertEqual(replacement.number, 1)
        self.assertEqual(submit(self.alice, payload)["items"], [{**first, "status": "rejected"}])
        self.assertEqual(rejected.reviews.get().reason, "原文不符")
        proposal = post(self.bob, source(object_id=str(replacement.entry_id), base=1, text="修改"))
        review(self.reviewer, proposal["revision_id"], "reject", reason="不符合原文")
        replacement.entry.refresh_from_db()
        self.assertEqual(replacement.entry.current_id, replacement.pk)
        self.assertEqual(replacement.entry.identity, source_identity(replacement.url))
        with self.assertRaises(Conflict):
            post(self.bob, source(software="other"))

    def test_only_last_rejection_frees_the_source_for_the_correct_software(self):
        first = post(self.alice, source(software="other"))
        second = post(self.bob, source(software="other", text="另一份提案"))
        self.assertEqual(first["object_id"], second["object_id"])
        review(self.reviewer, first["revision_id"], "reject", reason="归属错误")
        with self.assertRaises(Conflict):
            post(self.alice, source())
        rejected = review(self.reviewer, second["revision_id"], "reject", reason="归属错误")
        corrected = self.publish()
        self.assertEqual(corrected.entry.entity_id, "backup")
        self.assertEqual(rejected.entry.entity_id, "other")
        self.assertEqual(rejected.entry.revisions.filter(status="rejected").count(), 2)
        self.assertFalse(readable(rejected))

    def test_competing_proposals_cannot_override_a_newer_revision_or_leak(self):
        first = self.publish()
        edit = source(object_id=str(first.entry_id), base=1, text="更正一")
        a, b = post(self.alice, edit), post(self.bob, {**edit, "text": "更正二"})
        self.assertEqual(Entry.objects.get().current, first)
        changed = review(self.reviewer, b["revision_id"], "accept")
        with self.assertRaises(Conflict):
            review(self.reviewer, a["revision_id"], "accept")
        with self.assertRaises(Conflict):
            post(self.alice, edit)
        self.assertEqual(Entry.objects.get().current, changed)
        self.assertEqual(Review.objects.count(), 2)
        first.refresh_from_db()
        self.assertEqual(first.status, "superseded")
        self.assertTrue(readable(first))
        self.assertFalse(readable(Revision.objects.get(pk=a["revision_id"])))
        with self.assertRaises(ValidationError):
            post(self.editor, claim(first.pk))

    def test_only_independent_users_can_verify(self):
        proposal = post(self.reviewer, source())
        with self.assertRaises(PermissionDenied):
            review(self.alice, proposal["revision_id"], "accept")
        row = review(self.reviewer, proposal["revision_id"], "accept")
        with self.assertRaises(PermissionDenied):
            review(self.reviewer, row.pk, "verify")
        review(self.second, row.pk, "verify")
        with self.assertRaises(PermissionDenied):
            review(self.second, row.pk, "verify")
        self.assertEqual(Review.objects.count(), 2)
        with self.assertRaises(PermissionDenied):
            post(AnonymousUser(), source())

    def test_experiences_are_independent_and_only_the_author_can_edit(self):
        item = source(source_type="experience", url="")
        first = self.publish(item)
        another = post(self.bob, item)
        self.assertNotEqual(str(first.entry_id), another["object_id"])
        edit = {**item, "object_id": str(first.entry_id), "base": 1, "text": "更正"}
        with self.assertRaises(PermissionDenied):
            post(self.bob, edit)
        self.assertEqual(post(self.alice, edit)["status"], "pending")

    def test_claims_require_current_visible_evidence_and_valid_scope(self):
        first = self.publish()
        pending = post(self.alice, source(url="https://example.org/b"))["revision_id"]
        for item in (
            claim(first.pk, pending),
            claim(first.pk, path="other"),
            claim(first.pk, condition="other"),
            claim(first.pk, software="other"),
            claim(first.pk, version="1.2\t3"),
        ):
            with self.assertRaises(ValidationError):
                post(self.editor, item)
        second = review(self.reviewer, pending, "accept")
        result = post(self.editor, claim(first.pk, second.pk))
        row = Revision.objects.get(pk=result["revision_id"])
        self.assertEqual(row.evidence.count(), 2)
        self.assertTrue(row.trusted)
        with self.assertRaises(ValidationError):
            post(self.editor, claim(row.pk))
        with self.assertRaises(NotFound):
            review(self.reviewer, row.pk, "accept")
        Entry.objects.filter(pk=first.entry_id).update(visible=False)
        with self.assertRaises(ValidationError):
            post(self.editor, claim(first.pk, second.pk))

    def test_claim_revisions_preserve_ownership_and_trust(self):
        evidence = self.publish()
        own = post(self.alice, claim(evidence.pk))
        edit = claim(evidence.pk, object_id=own["object_id"], base=1, text="另有条件")
        with self.assertRaises(PermissionDenied):
            post(self.bob, edit)
        post(self.editor, edit)
        current = Entry.objects.get(pk=own["object_id"]).current
        self.assertFalse(current.trusted)
        self.assertEqual(current.entry.owner, self.alice)
        with self.assertRaises(Conflict):
            post(self.alice, edit)
        changed = post(self.alice, {**edit, "base": 2, "text": "修正我的分析"})
        self.assertEqual(changed["number"], 3)
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(Revision.objects.filter(entry__kind="source").count(), 1)
        Revision.objects.filter(pk=changed["revision_id"]).update(trusted=True)
        with self.assertRaises(PermissionDenied):
            post(self.alice, {**edit, "base": 3})

    def test_redaction_hides_dependent_analyses_and_withdrawal_hides_history(self):
        first = self.publish()
        analysis = post(self.editor, claim(first.pk))
        edit = source(object_id=str(first.entry_id), base=1, text="更新")
        proposed = post(self.bob, edit)
        current = review(self.reviewer, proposed["revision_id"], "accept", keep_old=False)
        first.refresh_from_db()
        self.assertEqual(first.text, "")
        self.assertFalse(readable(first))
        self.assertFalse(readable(Revision.objects.get(pk=analysis["revision_id"])))
        self.assertTrue(readable(current))
        withdrawn = review(self.reviewer, current.pk, "withdraw", reason="权限变化")
        self.assertFalse(withdrawn.entry.visible)
        self.assertFalse(readable(withdrawn))
        with self.assertRaises(Conflict):
            post(self.bob, source())

    def test_failure_rolls_back_publication_and_receipt(self):
        row = post(self.alice, source())
        for action in ("accept", "reject"):
            with (
                self.subTest(action=action),
                patch.object(
                    Review.objects, "create", side_effect=OperationalError("database is locked")
                ),
                self.assertRaises(Busy),
            ):
                review(self.reviewer, row["revision_id"], action, reason="审核说明")
            entry = Entry.objects.get()
            self.assertIsNone(entry.current)
            self.assertEqual(entry.identity, source_identity(source()["url"]))
            self.assertEqual(Revision.objects.get().status, "pending")
        with self.assertRaises(ValidationError):
            submit(self.bob, batch(source(url="https://example.org/b"), claim(row["revision_id"])))
        self.assertFalse(Submission.objects.filter(user=self.bob).exists())
        self.assertEqual(Entry.objects.count(), 1)


class ConcurrentWrites(TransactionTestCase):
    def test_concurrent_first_insert_is_idempotent(self):
        Software.objects.create(slug="backup", name="Backup")
        user = account("contributor")
        payload = batch(source())
        start = Barrier(2, timeout=10)

        def send():
            try:
                start.wait()
                return submit(user, payload)
            except Busy:
                return None  # Shared in-memory SQLite may return SQLITE_LOCKED immediately.
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = [job.result() for job in [workers.submit(send), workers.submit(send)]]
        self.assertTrue(any(results))
        resolved = [result or submit(user, payload) for result in results]
        self.assertEqual(resolved[0], resolved[1])
        self.assertEqual(
            (Submission.objects.count(), Entry.objects.count(), Revision.objects.count()), (1, 1, 1)
        )
