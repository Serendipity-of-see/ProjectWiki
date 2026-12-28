"""Exercise persisted feedback work with the same providers and sources as the website."""

from unittest.mock import Mock, patch

from django.test import TestCase
from rest_framework.exceptions import PermissionDenied, ValidationError

from . import artifacts, grouping
from .feedback_artifacts import current_feedback, descriptor, manual_groups, publish_groups
from .models import Artifact, Entry, Revision, Software
from .samples import populate
from .test_workflow import account, post, source
from .workflow import Conflict, review


def versioned_method(**kwargs):
    return Mock(api_version=1, producer_id="wiki.by_feature", algorithm_version="1.0.0", **kwargs)


class FeedbackArtifactTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        cls.writer = account("writer")
        populate(cls.editor, cls.reviewer)
        cls.software = Software.objects.get(pk="joplin-backup")

    def save(self, choice="feature", base=None):
        return publish_groups(self.editor, self.software, choice, base=base)

    def test_shared_input_and_counts_keep_exact_lineage_without_double_counting(self):
        revisions = list(current_feedback(self.software))
        original = grouping.groups(revisions, "feature")
        self.assertFalse(Artifact.objects.exists())
        group, counts = self.save()
        self.assertEqual((group.producer, group.algorithm_version), descriptor("feature"))
        self.assertEqual(group.author, self.editor)
        self.assertEqual(set(group.inputs.all()), set(revisions))
        self.assertFalse(group.parents.exists())
        self.assertEqual(counts.parents.get(), group)
        self.assertFalse(counts.inputs.exists())
        self.assertEqual(counts.payload["counts"], [len(rows) for _, rows in original])
        self.assertGreater(sum(counts.payload["counts"]), counts.payload["overall"])
        self.assertEqual(counts.payload["overall"], 2)

        # The website and a second publication must bypass computation for this exact input.
        with patch(
            "wiki.grouping.by_feature", versioned_method(side_effect=RuntimeError)
        ) as method:
            self.assertEqual(grouping.groups(revisions, "feature"), original)
            self.assertEqual(self.save(), (group, counts))
            method.assert_not_called()
        self.assertEqual(Artifact.objects.count(), 2)

    def test_disabled_grouping_bypasses_shared_results_without_deleting_them(self):
        saved, totals = self.save()
        rows = list(current_feedback(self.software))
        with patch("wiki.artifacts.head") as lookup:
            self.assertEqual(grouping.groups(rows, "off"), [("全部反馈", rows)])
            with self.assertRaises(ValidationError):
                self.save("off")
            self.client.post("/preferences/", {"grouping": "off"})
            detail = self.client.get("/software/joplin-backup/")
            self.assertEqual(detail.context["groups"], [("全部反馈", rows)])
            lookup.assert_not_called()
        self.assertTrue(artifacts.usable(saved))
        self.assertTrue(artifacts.usable(totals))
        with self.settings(PROJECTWIKI_INPUT_COLLECTIONS={}):
            self.assertIsNone(descriptor("feature"))
            self.assertFalse(current_feedback(self.software).exists())
            self.assertFalse(artifacts.usable(saved))
            with self.assertRaises(ValidationError):
                self.save(base=saved.pk)

    def test_withdrawal_and_mismatched_inputs_cannot_hit_the_saved_layout(self):
        saved, _ = self.save()
        rows = list(current_feedback(self.software))
        method = versioned_method(side_effect=grouping.by_feature)
        with patch("wiki.grouping.by_feature", method):
            grouping.groups(rows[:1], "feature")
            method.assert_called_once()
            artifacts.withdraw(self.editor, saved.pk)
            grouping.groups(rows, "feature")
            self.assertEqual(method.call_count, 2)
        self.assertEqual(Artifact.objects.count(), 2)

    def test_same_plugin_id_new_version_is_not_a_cache_hit(self):
        group, counts = self.save()
        rows = list(current_feedback(self.software))
        method = versioned_method(side_effect=grouping.by_feature)
        method.algorithm_version = "2.0.0"
        with patch("wiki.grouping.by_feature", method):
            grouping.groups(rows, "feature")
            method.assert_called_once()
            self.assertEqual(Artifact.objects.count(), 2)
            replacement, updated = self.save(base=group.pk)
        self.assertEqual(replacement.previous, group)
        self.assertEqual(replacement.algorithm_version, "2.0.0")
        self.assertEqual(updated.previous, counts)
        self.assertEqual(updated.parents.get(), replacement)
        self.assertFalse(artifacts.usable(counts))
        self.assertTrue(artifacts.usable(updated))

    def test_manual_branch_preserves_members_but_does_not_depend_on_machine_output(self):
        group, counts = self.save()
        other, other_counts = self.save("source")
        labels = ["主题一", "主题二", "主题三"]
        manual, totals = manual_groups(self.editor, group, labels, base=None)
        self.assertEqual([row["name"] for row in manual.payload["groups"]], labels)
        self.assertEqual(set(manual.inputs.all()), set(group.inputs.all()))
        self.assertEqual(manual.origin_id, group.pk)
        self.assertFalse(manual.parents.exists())
        self.assertEqual(totals.payload, counts.payload)
        artifacts.withdraw(self.editor, group.pk)
        self.assertFalse(artifacts.usable(counts))
        for unaffected in (manual, totals, other, other_counts):
            self.assertTrue(artifacts.usable(unaffected))
        with self.assertRaises(Conflict):
            manual_groups(self.editor, group, labels, base=manual.pk)

    def test_duplicate_names_removed_members_and_non_editors_cannot_publish(self):
        with self.assertRaises(PermissionDenied):
            publish_groups(self.writer, self.software, "feature", base=None)
        group, _ = self.save()
        for names in (["一", "二"], ["同", " 同 ", "三"], ["一", "二", "\n三"]):
            with self.subTest(names=names), self.assertRaises(ValidationError):
                manual_groups(self.editor, group, names, base=None)
        self.assertEqual(Artifact.objects.count(), 2)

    def test_excludes_pending_simulated_and_unchecked_sources(self):
        pending = post(self.writer, source(software=self.software.pk, source_type="feedback"))
        rows = list(current_feedback(self.software))
        Entry.objects.filter(pk=rows[0].entry_id).update(simulated=True)
        group, counts = self.save()
        self.assertEqual(group.inputs.get(), rows[1])
        self.assertNotEqual(group.inputs.get().pk, pending["revision_id"])
        self.assertEqual(counts.payload["overall"], 1)
        Revision.objects.filter(pk=rows[1].pk).update(checked_at=None)
        self.assertFalse(artifacts.usable(group))
        with self.assertRaises(ValidationError):
            self.save(base=group.pk)

    def test_invalid_legacy_tag_does_not_hide_other_feedback(self):
        rows = list(current_feedback(self.software))
        for row, tags in zip(rows, (["有效主题", "带\t制表符"], ["零宽\u200d字符"]), strict=True):
            Revision.objects.filter(pk=row.pk).update(
                attributes={"source_type": "feedback", "tags": tags}
            )
        group, total = self.save()
        self.assertEqual([g["name"] for g in group.payload["groups"]], ["有效主题", "未分组"])
        self.assertEqual(total.payload["overall"], 2)

    def test_late_result_cannot_publish_a_subset_after_new_feedback_is_accepted(self):
        pending = post(self.writer, source(software=self.software.pk, source_type="feedback"))
        original = grouping.arrange

        def concurrent_change(method, visible):
            layout = original(method, visible)
            review(self.reviewer, pending["revision_id"], "accept")
            return layout

        with patch("wiki.grouping.arrange", concurrent_change), self.assertRaises(Conflict):
            self.save()
        self.assertEqual(current_feedback(self.software).count(), 3)
        self.assertFalse(Artifact.objects.exists())

    def test_no_fallback_or_half_published_results(self):
        for path in ("", "wiki.test_catalog.partial_group", "wiki.missing.plugin"):
            with self.subTest(path=path), self.settings(FEEDBACK_GROUPER=path):
                self.assertIsNone(descriptor("default"))
                with self.assertRaises(ValidationError):
                    self.save("default")
        bad = versioned_method(return_value={"伪造成员": ["foreign"]})
        with patch("wiki.grouping.by_feature", bad), self.assertRaises(ValidationError):
            self.save()
        with (
            patch("wiki.feedback_artifacts._publish_counts", side_effect=Conflict),
            self.assertRaises(Conflict),
        ):
            self.save()
        self.assertFalse(Artifact.objects.exists())
