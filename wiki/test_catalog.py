import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from .catalog import effective, readable, search
from .grouping import groups
from .models import Entry, Revision, Software
from .samples import populate


def partial_group(records):
    return {"第一组": [records[0].id, records[0].id]}


def invalid_group(records):
    return {"未授权": ["foreign-id"]}


partial_group.api_version = invalid_group.api_version = 1


class CatalogTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = User.objects.create_user("editor")
        populate(cls.editor, User.objects.create_user("reviewer"))
        cls.backup = Software.objects.get(pk="joplin-backup")
        cls.comments = list(
            Revision.objects.filter(entry__entity=cls.backup, attributes__source_type="feedback")
        )

    def backup_result(self, *must, **kwargs):
        return search(candidates=[self.backup.pk], must=must, **kwargs)["results"][0]

    def publish(self, kind="source", **fields):
        entry = Entry.objects.create(
            kind=kind, entity=self.backup, type_key=f"software.{kind}", owner=self.editor
        )
        attributes = {
            key.removesuffix("_id"): fields.pop(key)
            for key in ("condition_id", "source_type", "verdict", "path", "tags")
            if key in fields
        }
        row = Revision.objects.create(
            entry=entry,
            attributes=attributes,
            number=1,
            author=self.editor,
            status="published",
            checked_at=timezone.now() if kind == "source" else None,
            **fields,
        )
        entry.current = row
        entry.save()
        return row

    def test_catalog_does_not_query_per_product_or_claim(self):
        with self.assertNumQueries(4):
            data = search()
        self.assertEqual(data["total"], 6)
        self.assertEqual(data["results"][0]["slug"], "joplin-backup")
        self.assertEqual({row["status"] for row in data["results"]}, {"candidate"})
        self.assertNotIn("模拟误读", json.dumps(data, ensure_ascii=False))

    def test_keywords_do_not_imply_accepted_conditions(self):
        for query in ("ＪＯＰＬＩＮ　 备份", "每月留一份", "我想按月保留一些备份"):
            with self.subTest(query=query):
                top = search(q=query)["results"][0]
                self.assertEqual(top["slug"], "joplin-backup")
                self.assertEqual(top["checks"], [])
        self.assertEqual(search(q="未曾收录的工具")["total"], 0)
        self.assertEqual(search(q="黑曜石")["results"][0]["slug"], "obsidian")

    def test_unknown_condition_is_reported_and_required_terms_take_precedence(self):
        data = search(
            must=["无需额外装插件", "每月自动备份"],
            prefer=["bundled"],
            candidates=["joplin-backup"],
        )
        self.assertEqual(data["unrecognized"], ["每月自动备份"])
        row = data["results"][0]
        self.assertEqual(row["status"], "unknown")
        self.assertEqual([item["verdict"] for item in row["checks"]], ["yes", "unknown"])
        self.assertTrue(all(item["required"] for item in row["checks"]))

    def test_paths_cannot_be_combined_and_presets_do_not_change_decisions(self):
        args = {"candidates": ["syncthing"]}
        direct = search(**args, must=["direct"])["results"][0]
        offline = search(**args, must=["offline"])["results"][0]
        self.assertEqual((direct["path"], direct["status"]), ("default", "match"))
        self.assertEqual((offline["path"], offline["status"]), ("nas", "match"))
        both = search(**args, must=["direct", "offline"])["results"]
        self.assertEqual(len(both), 1)
        self.assertEqual(both[0]["status"], "fail")
        self.assertEqual(both[0]["alternatives"][0]["status"], "fail")
        other = search(**args, must=["direct", "offline"], preset="developer")
        self.assertEqual(both, other["results"])

    def test_cannot_combine_two_people_or_count_repeated_citations(self):
        row = self.backup_result("attachments")
        self.assertEqual(row["counts"]["feedback"], 2)
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(len(row["checks"][0]["evidence"]), 2)
        self.assertEqual(self.backup_result("history")["status"], "fail")
        self.assertEqual(self.backup_result(prefer=["history"])["status"], "candidate")
        self.assertEqual(search(prefer=["markdown"])["results"][0]["slug"], "obsidian")

    def test_new_sources_need_analysis_and_preference_changes_no_public_data(self):
        release = self.publish(title="发行说明", source_type="release")
        rule = self.publish(title="规则说明", source_type="proposal")
        self.assertEqual(self.backup_result("monthly")["status"], "unknown")
        opinion = self.publish(
            "claim", condition_id="monthly", verdict="yes", text="从已有备份中按月选留一份。"
        )
        opinion.evidence.set([release, rule])
        self.assertEqual(self.backup_result("monthly")["status"], "unknown")
        self.assertEqual(len(self.backup_result()["new_sources"]), 2)
        opinion.trusted = True
        opinion.save()
        total = Revision.objects.count()
        strict = self.backup_result("monthly", "attachments")
        self.assertEqual(strict["status"], "unknown")
        relaxed = self.backup_result("按月保留", prefer=["attachments"])
        self.assertEqual(relaxed["status"], "match")
        self.assertEqual(len(relaxed["checks"][0]["citations"]), 2)
        self.assertFalse(relaxed["new_sources"])
        self.assertEqual(strict, self.backup_result("monthly", "attachments"))
        self.assertEqual(Revision.objects.count(), total)

    def test_only_claims_depending_on_replaced_source_become_stale(self):
        original, other = self.comments
        first = self.publish("claim", trusted=True, condition_id="monthly", verdict="yes")
        first.evidence.set([original, other])
        published = self.publish("claim", trusted=True, condition_id="retention", verdict="yes")
        published.evidence.add(other)
        replacement = Revision.objects.create(
            entry=original.entry,
            number=2,
            author=self.editor,
            status="pending",
            title="新反馈",
            attributes={"source_type": "feedback", "tags": []},
        )
        self.assertFalse(readable(replacement))
        self.assertTrue(effective(first))
        original.status = "superseded"
        original.save()
        replacement.status = "published"
        replacement.checked_at = timezone.now()
        replacement.save()
        original.entry.current = replacement
        original.entry.save()
        self.assertTrue(readable(first))
        self.assertFalse(effective(first))
        self.assertTrue(effective(published))
        row = self.backup_result("monthly", "retention")
        self.assertEqual([check["verdict"] for check in row["checks"]], ["unknown", "yes"])
        self.assertIn("复查", row["checks"][0]["reason"])
        self.assertEqual(row["counts"]["feedback"], 2)

    def test_conflicting_evidence_needs_review(self):
        for verdict, evidence in zip(("yes", "no"), self.comments, strict=True):
            claim = self.publish("claim", trusted=True, condition_id="monthly", verdict=verdict)
            claim.evidence.add(evidence)
        row = self.backup_result("monthly")
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(len(row["checks"][0]["evidence"]), 2)
        self.assertIn("矛盾", row["reason"])

    def publish_judgment(self, condition, version, verdict="yes", evidence=None):
        row = self.publish(
            "claim",
            trusted=True,
            condition_id=condition,
            verdict=verdict,
            version=version,
            text=f"{condition} {version} {verdict}",
        )
        row.evidence.add(evidence or self.comments[0])

    def test_required_conditions_must_share_a_version_on_one_path(self):
        self.publish_judgment("monthly", "1.0")
        self.publish_judgment("retention", "2.0")
        row = self.backup_result("monthly", "retention")
        self.assertEqual(row["status"], "unknown")
        self.assertIn("同一版本", row["reason"])
        self.assertEqual(self.backup_result("monthly", prefer=["retention"])["status"], "match")
        self.publish_judgment("monthly", "2.0")
        self.publish_judgment("monthly", "3.0")
        with self.assertNumQueries(4):
            row = self.backup_result("monthly", "retention")
        self.assertEqual(row["status"], "match")
        self.assertIn("2.0", row["reason"])
        self.assertIn("2.0", row["checks"][0]["reason"])
        preferred = self.backup_result("monthly", prefer=["retention"])
        self.assertEqual(preferred["checks"][1]["verdict"], "yes")
        self.assertIn("2.0", preferred["reason"])

    def test_counterexamples_are_evaluated_within_the_matching_version(self):
        self.publish_judgment("monthly", "1.0", "no")
        self.publish_judgment("monthly", "2.0")
        self.publish_judgment("retention", "2.0")
        self.assertEqual(self.backup_result("monthly", "retention")["status"], "match")
        self.publish_judgment("monthly", "2.0", "no", self.comments[1])
        row = self.backup_result("monthly", "retention")
        self.assertEqual(row["status"], "unknown")
        self.assertIn("矛盾", row["reason"])
        self.assertEqual(len(row["checks"][0]["evidence"]), 2)
        self.publish_judgment("monthly", "3.0")
        self.publish_judgment("retention", "3.0")
        self.assertEqual(self.backup_result("monthly", "retention")["status"], "match")
        self.publish_judgment("retention", "", "no")
        self.assertEqual(self.backup_result("monthly", "retention")["status"], "unknown")

    def test_unambiguous_source_version_is_used_only_when_claim_version_is_absent(self):
        first = self.publish(title="发行说明", version="1.0", source_type="release")
        second = self.publish(title="规则说明", version="2.0", source_type="docs")
        self.publish_judgment("monthly", "", evidence=first)
        self.publish_judgment("retention", "", evidence=second)
        self.assertEqual(self.backup_result("monthly", "retention")["status"], "unknown")
        self.publish_judgment("monthly", "2.0", evidence=first)
        self.assertEqual(self.backup_result("monthly", "retention")["status"], "match")

    def test_mixed_citations_do_not_establish_support_on_another_version(self):
        sources = [self.publish(title="说明", version=v, source_type="docs") for v in ("1", "2")]
        claim = self.publish("claim", trusted=True, condition_id="monthly", verdict="yes")
        claim.evidence.set(sources)
        self.publish_judgment("retention", "3")
        result = self.backup_result("monthly", "retention")
        self.assertEqual(result["status"], "unknown")
        self.assertIn("多个版本", result["reason"])
        self.assertEqual(len(result["checks"][0]["citations"]), 2)
        response = self.client.get("/?must=monthly&must=retention&compare=joplin-backup")
        self.assertContains(response, "整体判断")
        self.assertContains(response, result["reason"], count=2)

    def test_developer_relations_require_current_public_sources(self):
        def links():
            return search(candidates=[self.backup.pk], preset="developer")["relations"]

        self.assertFalse(search()["relations"])
        self.assertEqual(len(links()), 2)
        source_id = links()[0]["evidence"]["entry_id"]
        Entry.objects.filter(pk=source_id).update(visible=False)
        self.assertTrue(all(rel["evidence"]["entry_id"] != source_id for rel in links()))
        self.assertLess(len(links()), 2)

    def test_three_pairwise_overlaps_do_not_prove_a_shared_version(self):
        for condition, versions in (
            ("monthly", ("1", "2")),
            ("retention", ("2", "3")),
            ("offline", ("1", "3")),
        ):
            for version in versions:
                self.publish_judgment(condition, version)
        result = self.backup_result("monthly", "retention", "offline")
        self.assertEqual(result["status"], "unknown")
        self.assertIn("同一版本", result["reason"])

    def test_unreviewed_and_redacted_revisions_are_not_public(self):
        original = self.comments[0]
        losing = Revision.objects.create(
            entry=original.entry,
            number=2,
            author=self.editor,
            status="superseded",
        )
        self.assertFalse(readable(losing))
        claim = Revision.objects.get(entry__entity=self.backup, attributes__condition="attachments")
        self.assertTrue(readable(claim))
        original.status = "withdrawn"
        original.save()
        self.assertFalse(readable(claim))
        self.assertFalse(effective(claim))
        result = self.backup_result("attachments")
        self.assertEqual(result["counts"]["feedback"], 1)
        self.assertNotIn(claim.text, json.dumps(result, ensure_ascii=False))
        self.assertNotIn(original.title, json.dumps(result, ensure_ascii=False))

    def test_empty_results_and_pagination(self):
        with patch("wiki.catalog.PAGE_SIZE", 4):
            first = search(page=1)
            second = search(page=2)
        self.assertEqual(first["pages"], 2)
        self.assertEqual(len(second["results"]), 2)
        self.assertEqual(len({r["slug"] for r in first["results"] + second["results"]}), 6)
        self.assertFalse(search(candidates=["does-not-exist"])["results"])

    def test_grouping_plugins_only_rearrange_authorized_members(self):
        with self.settings(FEEDBACK_GROUPER="wiki.grouping.by_source"):
            self.assertEqual(groups(self.comments), [("discourse.joplinapp.org", self.comments)])
        with self.settings(FEEDBACK_GROUPER="wiki.grouping.by_feature"):
            grouped = dict(groups(self.comments))
            self.assertEqual(grouped["恢复"], self.comments)
            self.assertEqual(set(grouped["备份"] + grouped["附件"]), set(self.comments))
            self.assertEqual(self.backup_result()["counts"]["feedback"], 2)
        with self.settings(FEEDBACK_GROUPER="wiki.test_catalog.partial_group"):
            self.assertEqual(
                groups(self.comments),
                [("第一组", self.comments[:1]), ("未分组", self.comments[1:])],
            )

    def test_missing_incompatible_and_invalid_plugins_fall_back(self):
        basic = [("全部反馈", self.comments)]
        with self.settings(FEEDBACK_GROUPER=""):
            self.assertEqual(groups(self.comments), basic)
        for path in ("wiki.missing.plugin", "wiki.test_catalog.invalid_group", "builtins.list"):
            with (
                self.subTest(path=path),
                self.settings(FEEDBACK_GROUPER=path),
                self.assertLogs("wiki.grouping", level="WARNING"),
            ):
                self.assertEqual(groups(self.comments), basic)
