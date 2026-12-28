"""Public inputs and derived results change together, within one database transaction."""

from unittest.mock import patch

from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.exceptions import PermissionDenied, ValidationError

from . import artifacts, workflow
from .feedback_artifacts import manual_groups, publish_groups
from .models import Artifact, Entry, Relation, Revision, Software
from .samples import populate
from .test_workflow import account, post, source


class DependencyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.item = Software.objects.create(slug="backup", name="Backup")
        cls.editor = account("editor", "edit_analysis")
        cls.writer = account("writer")
        cls.reviewer = account("reviewer", "review_source")
        cls.second = account("independent", "review_source")

    def add(self, path, **fields):
        draft = post(self.writer, source(url="https://example.org/" + path, **fields))
        return workflow.review(self.reviewer, draft["revision_id"], "accept")

    def correct(self, original):
        draft = post(
            self.writer,
            source(
                url=original.url,
                object_id=str(original.entry_id),
                base=original.number,
                text="已更正的资料",
                source_type=original.attributes["source_type"],
            ),
        )
        return draft["revision_id"]

    def save(self, name, *inputs, parents=(), **overrides):
        params = dict(
            entity=self.item,
            kind="example.topic",
            producer=name,
            algorithm_version="1.0",
            scope={"path": "daily"},
            payload={"summary": name},
            input_ids=[row.pk for row in inputs],
            parent_ids=[row.pk for row in parents],
            base=None,
        )
        return artifacts.publish(self.editor, **(params | overrides))

    def states(self):
        return {row["producer"]: row["state"] for row in artifacts.public_results(self.item)}

    @override_settings(PROJECTWIKI_PLUGINS={})
    def test_only_direct_and_transitive_users_of_the_old_revision_expire(self):
        # Generic sources can still be corrected without any software adapter.
        def propose(text, **extra):
            return post(
                self.writer,
                dict(
                    kind="source",
                    type_key="core.source",
                    entity=self.item.pk,
                    url="https://example.org/base",
                    title="原文",
                    text=text,
                    **extra,
                ),
            )["revision_id"]

        first = workflow.review(self.reviewer, propose("旧内容"), "accept")
        another = post(
            self.writer,
            dict(
                kind="source",
                type_key="core.source",
                entity=self.item.pk,
                title="独立资料",
                url="https://example.org/other",
                text="不变",
            ),
        )
        other = workflow.review(self.reviewer, another["revision_id"], "accept")
        left = self.save("left", first)
        right = self.save("right", other)
        middle = self.save("middle", parents=[left, right])
        last = self.save("last", parents=[middle])
        change = dict(object_id=str(first.entry_id), base=1)
        pending = propose("建议修订", **change)
        workflow.review(self.second, first.pk, "verify")
        workflow.review(self.reviewer, pending, "reject", reason="未核对")
        pending = propose("正式修订", **change)
        self.assertEqual(set(self.states().values()), {"active"})
        changed = workflow.review(self.reviewer, pending, "accept")
        self.assertEqual(
            self.states(), dict(left="stale", right="active", middle="stale", last="stale")
        )
        self.assertEqual(Artifact.objects.filter(stale_at__isnull=False).count(), 3)
        self.assertTrue(artifacts.usable(right))
        self.assertFalse(artifacts.usable(last))
        self.assertEqual(left.inputs.get().pk, first.pk)
        with self.assertRaises(workflow.Conflict):
            self.save("late", first)
        with self.assertRaises(workflow.Conflict):
            self.save("late", parents=[last])
        replacement = self.save("left", changed, base=left.pk)
        self.assertEqual(
            (replacement.previous_id, replacement.series, replacement.number),
            (left.pk, left.series, 2),
        )
        self.assertTrue(artifacts.usable(replacement))
        self.assertFalse(artifacts.usable(middle))
        self.assertEqual(self.client.get("/api/v1/software/backup/results").status_code, 404)

    def test_missing_collection_suspends_without_permanently_invalidating_on_unrelated_input(self):
        self.add("one", source_type="feedback")
        group, counts = publish_groups(self.editor, self.item, "feature", base=None)
        with self.settings(PROJECTWIKI_INPUT_COLLECTIONS={}):
            self.assertFalse(artifacts.usable(counts))
            self.add("unrelated", source_type="release")
            self.assertFalse(Artifact.objects.filter(stale_at__isnull=False).exists())
        self.assertTrue(artifacts.usable(group))
        self.assertTrue(artifacts.usable(counts))

    def test_history_queries_do_not_grow_per_source_or_revision(self):
        a, b = self.add("one"), self.add("two")
        base = None
        for version in range(5):
            result = self.save("product", a, b, algorithm_version=str(version), base=base)
            base = result.pk
            self.save(f"child.{version}", parents=[result])
        with self.assertNumQueries(3):
            history = artifacts.public_results(self.item)
        self.assertEqual(len(history), 10)

    def test_collection_growth_is_scoped_and_manual_inputs_are_pinned(self):
        self.add("one", source_type="feedback")
        group, counts = publish_groups(self.editor, self.item, "source", base=None)
        manual, manual_count = manual_groups(self.editor, group, ["手工主题"], base=None)
        self.add("unrelated", source_type="release")
        self.assertTrue(artifacts.usable(counts))
        self.add("two", source_type="feedback")
        for artifact in (group, counts):
            artifact.refresh_from_db()
            self.assertIsNotNone(artifact.stale_at)
        self.assertTrue(artifacts.usable(manual))
        self.assertTrue(artifacts.usable(manual_count))
        new, total = publish_groups(self.editor, self.item, "source", base=group.pk)
        self.assertEqual(new.number, 2)
        self.assertEqual(total.payload["overall"], 2)
        self.assertEqual(manual_count.payload["overall"], 1)

    def test_rollback_does_not_leave_current_result_stale(self):
        first = self.add("one")
        row = self.save("one", first)
        pending = self.correct(first)
        with (
            patch("wiki.workflow.Review.objects.create", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            workflow.review(self.reviewer, pending, "accept")
        row.refresh_from_db()
        self.assertIsNone(row.stale_at)
        self.assertTrue(artifacts.usable(row))
        self.assertEqual(Revision.objects.get(pk=pending).status, "pending")

    def test_retained_correction_has_history_but_redaction_hides_the_entire_chain(self):
        first = self.add("one")
        a = self.save("one", first)
        b = self.save("two", parents=[a])
        self.save("three", parents=[b])
        row = workflow.review(self.reviewer, self.correct(first), "accept")
        self.assertEqual(len(artifacts.public_results(self.item)), 3)
        workflow.review(self.reviewer, row.pk, "withdraw", reason="不再公开")
        self.assertFalse(artifacts.public_results(self.item))
        self.assertEqual(Artifact.objects.count(), 3)
        self.assertEqual(self.client.get("/api/v1/software/backup/results").json()["results"], [])

    def test_redaction_on_correction_never_rebinds_old_input(self):
        first = self.add("one")
        self.save("derived", first)
        workflow.review(self.reviewer, self.correct(first), "accept", keep_old=False)
        self.assertEqual(artifacts.public_results(self.item), [])

    def test_withdrawal_and_republication_leave_unrelated_branches_untouched(self):
        original = self.add("one")
        group = self.save("auto", original)
        other = self.save("other", original)
        manual = self.save("manual", original, origin_id=group.pk)
        child = self.save("stats", parents=[group])
        self.save("report", parents=[child])
        artifacts.withdraw(self.editor, group.pk)
        rows = {r["producer"]: r for r in artifacts.public_results(self.item)}
        self.assertEqual(rows["auto"]["state"], "withdrawn")
        self.assertEqual(rows["report"]["state"], "stale")
        self.assertFalse(rows["report"]["payload"])
        self.assertTrue(artifacts.usable(manual))
        self.assertTrue(artifacts.usable(other))
        new = self.save("auto", original, base=group.pk)
        self.assertEqual(new.previous_id, group.pk)
        self.assertFalse(artifacts.usable(child))
        self.assertEqual(self.save("auto", original), new)
        with self.assertRaises(workflow.Conflict):
            self.save("auto", original, base=group.pk, algorithm_version="3")

    def test_invalid_inputs_cross_object_dependencies_and_self_supersession(self):
        first = self.add("one")
        original = self.save("auto", first)
        child = self.save("child", parents=[original])
        other = Software.objects.create(slug="other", name="Other")
        with self.assertRaises(PermissionDenied):
            artifacts.withdraw(self.writer, original.pk)
        for args in (
            {"entity": other},
            {"entity": other, "input_ids": [], "parent_ids": [child.pk]},
            {"parent_ids": [child.pk], "base": original.pk},
            {"collection": "unknown"},
        ):
            with self.subTest(args=args), self.assertRaises(workflow.Conflict):
                self.save("auto", first, **args)
        for args in (
            {"input_ids": []},
            {"input_ids": [True]},
            {"algorithm_version": ""},
            {"payload": {"bad": float("nan")}},
        ):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                self.save("bad", first, **args)
        self.assertEqual(Artifact.objects.count(), 2)
        self.assertTrue(artifacts.usable(child))

    def test_read_checks_visibility_even_without_invalidation_event(self):
        first = self.add("one")
        item = self.save("one", first)
        Entry.objects.filter(pk=first.entry_id).update(visible=False)
        self.assertFalse(artifacts.usable(item))
        self.assertFalse(artifacts.public_results(self.item))


class PublishedHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        populate(cls.editor, cls.reviewer)
        cls.item = Software.objects.get(pk="joplin-backup")

    def test_api_graph_and_no_basic_exposure(self):
        group, counts = publish_groups(self.editor, self.item, "feature", base=None)
        path = "/api/v1/software/joplin-backup/results"
        rows = {row["id"]: row for row in self.client.get(path).json()["results"]}
        self.assertEqual(rows[str(counts.pk)]["parents"], [str(group.pk)])
        self.assertEqual(len(rows[str(group.pk)]["inputs"]), 2)
        self.assertEqual(self.client.get(path + "?mode=basic").status_code, 404)
        self.assertEqual(self.client.post(path).status_code, 405)
        self.client.post("/plugins/", {"action": "disable-all"})
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_relation_form_cannot_tokenize_a_newer_version_than_displayed(self):
        from .relation_versions import public_history, revise_relation

        link = Relation.objects.get(kind="bundles")
        page = f"/relations/{link.pk}/"
        self.client.force_login(self.editor)

        def concurrent_update(pk):
            initial = public_history(pk)
            revise_relation(
                self.editor,
                pk,
                base=1,
                kind="reference",
                title="关系已修改",
                evidence_id=link.evidence_id,
            )
            return initial

        with patch("wiki.relation_views.public_history", side_effect=concurrent_update):
            response = self.client.get(page)
        self.assertEqual(response.context["form"].initial["base"], 1)
        self.assertEqual(
            self.client.post(
                page,
                {
                    "base": 1,
                    "kind": "bundles",
                    "title": "未见到的修订",
                    "evidence_id": link.evidence_id,
                },
            ).status_code,
            409,
        )

    def test_relation_page_rebinds_only_after_explicit_edit(self):
        link = Relation.objects.get(kind="bundles")
        path = f"/relations/{link.pk}/"
        api = f"/api/v1/relations/{link.pk}"
        self.assertContains(self.client.get(path), "第 1 版")
        self.assertEqual(self.client.post(path).status_code, 403)
        self.client.force_login(self.editor)
        replacement = Revision.objects.get(entry__entity=self.item, attributes__source_type="docs")
        data = {"base": 1, "kind": "bundles", "title": "随附插件", "evidence_id": replacement.pk}
        self.assertRedirects(self.client.post(path, data), path)
        self.assertEqual(self.client.post(path, data).status_code, 409)
        self.assertEqual([row["number"] for row in self.client.get(api).json()["versions"]], [2, 1])
        workflow.review(self.reviewer, replacement.pk, "withdraw", reason="移除")
        self.assertNotContains(self.client.get(path), "随附插件")
        self.assertContains(self.client.get("/software/joplin-backup/?preset=developer"), path)
        self.client.post("/plugins/", {"action": "disable-all"})
        for endpoint in (api, path):
            self.assertEqual(self.client.get(endpoint).status_code, 404)


class ArtifactMigrationTests(TransactionTestCase):
    def test_rollback_refuses_to_erase_active_or_withdrawn_versions(self):
        def restore():
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())

        self.addCleanup(restore)
        editor = account("editor", "edit_analysis")
        populate(editor, account("reviewer", "review_source"))
        row, _ = publish_groups(
            editor, Software.objects.get(pk="joplin-backup"), "source", base=None
        )
        artifacts.withdraw(editor, row.pk)
        executor = MigrationExecutor(connection)
        with self.assertRaises(IrreversibleError):
            executor.migrate([("wiki", "0002_typed_entries")])
        self.assertEqual(Artifact.objects.count(), 2)
