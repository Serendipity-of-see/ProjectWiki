"""A relation's public history depends on its own evidence, never the latest title alone."""

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .catalog import search
from .models import Relation, Revision
from .relation_versions import public_history, revise_relation
from .samples import populate
from .test_workflow import account, post, source
from .workflow import Conflict, review


class RelationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        populate(cls.editor, cls.reviewer)
        cls.link = Relation.objects.get(kind="bundles")
        cls.manual = Revision.objects.get(
            entry__entity_id="joplin-backup", attributes__source_type="docs"
        )

    def change(self, user=None, **overrides):
        fields = dict(base=1, kind="bundles", title="更新说明", evidence_id=self.manual.pk)
        return revise_relation(user or self.editor, self.link.pk, **(fields | overrides))

    def current(self):
        rows = search(candidates=["joplin"], preset="developer")["relations"]
        return [row for row in rows if row["id"] == str(self.link.pk)]

    def test_append_only_history_and_optimistic_base(self):
        (original,) = self.current()
        self.assertEqual(original["number"], 1)
        row = self.change()
        self.assertEqual(self.change(base=2).pk, row.pk)
        with self.assertRaises(Conflict):
            self.change(title="旧版迟到的写入")
        head, old = public_history(self.link.pk)
        self.assertEqual(self.current(), [head])
        self.assertEqual((head["number"], head["author"], head["title"]), (2, "editor", "更新说明"))
        self.assertEqual(head["evidence"]["revision_id"], self.manual.pk)
        self.assertEqual(old, {**original, "current": False, "effective": False})
        self.assertTrue(head["effective"])

    def test_stale_retained_and_withdrawn_sources(self):
        previous = self.link.evidence
        pending = post(
            self.editor,
            source(
                software="joplin",
                object_id=str(previous.entry_id),
                base=previous.number,
                url=previous.url,
                source_type="release",
                title="修订后的公告",
            ),
        )
        self.assertEqual(len(self.current()), 1)
        accepted = review(self.reviewer, pending["revision_id"], "accept")
        self.assertEqual(self.current(), [])
        (old,) = public_history(self.link.pk)
        self.assertTrue(old["current"])
        self.assertFalse(old["effective"])
        self.assertEqual(old["evidence"]["revision_id"], previous.pk)
        with self.assertRaises(ValidationError):
            self.change(evidence_id=previous.pk)
        self.change(evidence_id=accepted.pk)
        self.assertEqual(self.current()[0]["number"], 2)
        review(self.reviewer, accepted.pk, "withdraw", reason="撤回来源")
        self.assertFalse(self.current())
        self.assertFalse(public_history(self.link.pk))

    def test_hidden_head_never_promotes_retained_old_title(self):
        self.change()
        review(self.reviewer, self.manual.pk, "withdraw", reason="撤回引用")
        self.assertFalse(self.current())
        (old,) = public_history(self.link.pk)
        self.assertEqual(old["number"], 1)
        self.assertFalse(old["current"])
        self.assertFalse(old["effective"])

    def test_edit_checks_permissions_input_scope_and_visibility(self):
        with self.assertRaises(PermissionDenied):
            self.change(user=self.reviewer)
        unrelated = Revision.objects.filter(
            entry__entity_id="obsidian", entry__kind="source"
        ).first()
        claim = Revision.objects.filter(entry__entity_id="joplin", entry__kind="claim").first()
        for fields in (
            {"evidence_id": unrelated.pk},
            {"evidence_id": claim.pk},
            {"base": True},
            {"evidence_id": True},
            {"title": ""},
            {"kind": "x" * 41},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                self.change(**fields)
        self.manual.entry.simulated = True
        self.manual.entry.save(update_fields=["simulated"])
        with self.assertRaises(ValidationError):
            self.change()
        self.assertEqual(self.link.versions.count(), 1)


class RelationMigrationTests(TransactionTestCase):
    def test_backfill_without_attribution_and_guarded_downgrade(self):
        before, after = ("wiki", "0003_artifacts"), ("wiki", "0004_relation_versions")

        def restore():
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())

        self.addCleanup(restore)
        apps = MigrationExecutor(connection).migrate([before]).apps
        owner = apps.get_model("auth", "User").objects.create(username="owner")
        entities = apps.get_model("wiki", "Entity").objects
        a, b = (entities.create(slug=key, name=key, type_key="software") for key in ("a", "b"))
        entry = apps.get_model("wiki", "Entry").objects.create(entity=a, kind="source", owner=owner)
        evidence = apps.get_model("wiki", "Revision").objects.create(
            entry=entry, number=1, author=owner, status="published", checked_at=timezone.now()
        )
        entry.current = evidence
        entry.save()
        relation = apps.get_model("wiki", "Relation").objects.create(
            source=a, target=b, title="关联", kind="reference", evidence=evidence
        )
        apps = MigrationExecutor(connection).migrate([after]).apps
        versions = apps.get_model("wiki", "RelationVersion").objects
        initial = versions.get()
        self.assertEqual((initial.relation_id, initial.evidence_id), (relation.pk, evidence.pk))
        self.assertIsNone(initial.author_id)
        self.assertIsNone(initial.created_at)
        MigrationExecutor(connection).migrate([before])
        apps = MigrationExecutor(connection).migrate([after]).apps
        versions = apps.get_model("wiki", "RelationVersion").objects
        versions.create(
            relation_id=relation.pk,
            number=2,
            evidence_id=evidence.pk,
            kind="reference",
            title="新版",
        )
        with self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate([before])
        self.assertEqual(versions.count(), 2)
