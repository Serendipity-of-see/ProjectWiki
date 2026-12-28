"""Exercise both schema directions on Django's disposable test database."""

from uuid import uuid4

from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from .models import Entity, Software

LEGACY = ("wiki", "0001_initial")
TYPED = ("wiki", "0002_typed_entries")


class TypedEntryMigrationTests(TransactionTestCase):
    def setUp(self):
        # Restore the full migration graph before TransactionTestCase flushes the database.
        self.addCleanup(self.restore_schema)

    @staticmethod
    def restore_schema():
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())

    @staticmethod
    def migrate(target):
        return MigrationExecutor(connection).migrate([target]).apps

    def test_upgrade_and_lossless_legacy_round_trip(self):
        old = self.migrate(LEGACY)
        author = old.get_model("auth", "User").objects.create(username="writer")
        reviewer = old.get_model("auth", "User").objects.create(username="reviewer")
        products = old.get_model("wiki", "Software").objects
        attributes = {
            "aliases": ["笔记"],
            "category": "写作",
            "summary": "一款笔记软件",
            "paths": {"default": "内置", "plugin": "插件"},
        }
        product = products.create(
            slug="notes", name="Notes", homepage="https://example.org/notes", **attributes
        )
        fork = products.create(slug="fork", name="Fork")
        entries = old.get_model("wiki", "Entry").objects
        revisions = old.get_model("wiki", "Revision").objects
        url = "https://example.org/notes#feedback"
        original = entries.create(software=product, owner=author, kind="source", identity=url)
        source = revisions.create(
            entry=original,
            number=1,
            author=author,
            title="用户反馈",
            text="可以恢复附件",
            source_type="feedback",
            tags=["附件", "恢复"],
            url=url,
            version="2.0",
            checked_at=timezone.now(),
            status="published",
        )
        original.current = source
        original.save()
        event = old.get_model("wiki", "Review").objects.create(
            revision=source, user=reviewer, action="accept", reason="原帖内容一致"
        )
        pending = revisions.create(
            entry=original,
            number=2,
            base=1,
            author=author,
            source_type="feedback",
            text="修订提案",
            url=url,
            fingerprint="a" * 64,
        )
        receipt = old.get_model("wiki", "Submission").objects.create(
            request_id=uuid4(),
            user=author,
            digest="b" * 64,
            items=[{"revision_id": pending.pk, "reused": False, "already_published": False}],
        )
        condition = old.get_model("wiki", "Condition").objects.create(key="restore", label="恢复")
        derived = entries.create(software=product, owner=author, kind="claim")
        claim = revisions.create(
            entry=derived,
            number=1,
            author=author,
            condition=condition,
            verdict="yes",
            path="plugin",
            trusted=True,
            status="published",
        )
        claim.evidence.add(source)
        derived.current = claim
        derived.save()
        link = old.get_model("wiki", "Relation").objects.create(
            source=product, target=fork, evidence=source, kind="fork", title="分叉"
        )

        new = self.migrate(TYPED)
        entity = new.get_model("wiki", "Entity").objects.get(pk=product.pk)
        self.assertEqual((entity.type_key, entity.type_version), ("software", 1))
        self.assertEqual(entity.attributes, attributes)
        new_entries = new.get_model("wiki", "Entry").objects
        record = new_entries.get(pk=original.pk)
        self.assertEqual((record.entity, record.identity), (entity, url))
        self.assertEqual((record.type_key, record.current_id), ("software.source", source.pk))
        self.assertEqual(record.current.checked_at, source.checked_at)
        self.assertEqual(record.current.version, "2.0")
        self.assertEqual(record.current.type_version, 1)
        self.assertEqual(
            record.current.attributes, {"source_type": "feedback", "tags": source.tags}
        )
        review = record.current.reviews.get(pk=event.pk)
        self.assertEqual((review.user_id, review.reason), (reviewer.pk, event.reason))
        proposal = record.revisions.get(pk=pending.pk)
        self.assertEqual(
            (proposal.base, proposal.status, proposal.fingerprint),
            (1, "pending", pending.fingerprint),
        )
        batch = new.get_model("wiki", "Submission").objects.get(request_id=receipt.request_id)
        self.assertEqual((batch.items, batch.digest), (receipt.items, receipt.digest))
        analysis = new_entries.get(pk=derived.pk)
        self.assertEqual((analysis.type_key, analysis.current_id), ("software.claim", claim.pk))
        self.assertEqual(
            analysis.current.attributes,
            {"condition": condition.pk, "path": "plugin", "verdict": "yes"},
        )
        self.assertTrue(analysis.current.trusted)
        self.assertEqual(analysis.current.evidence.get(), record.current)
        relation = new.get_model("wiki", "Relation").objects.get(pk=link.pk)
        self.assertEqual(
            (relation.source, relation.target_id, relation.evidence),
            (entity, fork.pk, record.current),
        )
        connection.check_constraints()

        restored = self.migrate(LEGACY)
        previous = restored.get_model("wiki", "Entry").objects
        self.assertEqual(previous.get(pk=original.pk).current.tags, source.tags)
        judgment = previous.get(pk=derived.pk)
        self.assertEqual(judgment.software.paths, product.paths)
        self.assertEqual(judgment.current.condition_id, condition.pk)
        self.assertEqual(judgment.current.evidence.get().pk, source.pk)
        self.assertEqual(judgment.current.path, claim.path)
        connection.check_constraints()

    def test_downgrade_stops_before_erasing_unrepresentable_records(self):
        apps = self.migrate(TYPED)
        entities = apps.get_model("wiki", "Entity").objects
        obj = entities.create(slug="library", name="图书馆", type_key="archive.library")
        with self.assertRaises(IrreversibleError):
            self.migrate(LEGACY)
        self.assertEqual(entities.get().type_key, "archive.library")
        obj.type_key = "software"
        obj.attributes = {"extra": "须保留"}
        obj.save()
        with self.assertRaises(IrreversibleError):
            self.migrate(LEGACY)
        self.assertEqual(entities.get().attributes, obj.attributes)
        obj.attributes = {}
        obj.save()
        owner = apps.get_model("auth", "User").objects.create(username="contributor")
        entry = apps.get_model("wiki", "Entry").objects.create(kind="source", owner=owner)
        with self.assertRaises(IrreversibleError):
            self.migrate(LEGACY)
        entry.refresh_from_db()
        self.assertIsNone(entry.entity_id)
        self.assertEqual(entry.type_key, "core.source")


class SoftwareProxyTests(TestCase):
    def test_proxy_excludes_other_entity_types_and_schema_versions(self):
        Entity.objects.create(slug="library", name="图书馆", type_key="archive.library")
        Entity.objects.create(slug="future", name="新版", type_key="software", type_version=2)
        product = Software.objects.create(slug="notes", name="笔记", category="写作")
        self.assertEqual(Software.objects.get(), product)
        self.assertEqual(Entity.objects.get(pk="notes").attributes["category"], "写作")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Software(slug="library", name="重复标识").save()
        self.assertEqual(Entity.objects.get(pk="library").name, "图书馆")
