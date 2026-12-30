"""Exercise the optional research reader on public, versioned demo data."""

from dataclasses import replace
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import Client, TestCase

from . import catalog, workflow
from .discovery.snapshot import load_dataset
from .discovery.types import Source
from .field_notes import summarize
from .models import Entry, Revision
from .research import MAX_SOURCES, _select
from .research_views import COOKIE
from .samples import populate
from .test_workflow import account, post, source

API = "/api/v1/research"
WEB = "/research/"
NEED = "安卓手机和电脑不同时在线怎么同步笔记"


class ResearchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        populate(cls.editor, cls.reviewer)
        with patch("wiki.management.commands.load_research._require_demo"):
            call_command("load_research", apply=True, stdout=StringIO())

    def api(self, **fields):
        response = self.client.post(API, fields, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def test_short_topic_urls_group_by_topic_and_host(self):
        rows = [
            Source(str(i), url="https://" + path)
            for i, path in enumerate(
                ("a.org/t/123/7", "a.org/t/slug/123/8", "a.org/t/456/7", "b.org/t/123/7")
            )
        ]
        self.assertEqual(summarize(rows)[1], [["0", "1"], ["2"], ["3"]])

    def test_decision_citation_survives_selection_limit(self):
        early = Source("important", source_type="feedback", published_at="2022")
        rows = [Source(str(i), source_type="feedback", published_at="2025") for i in range(15)]
        checks = [{"required": True, "citations": [{"entry_id": "important", "number": 1}]}]
        selected, _ = _select([early, *rows], checks)
        self.assertEqual(len(selected), MAX_SOURCES)
        self.assertIn(early, selected)

    def test_incomplete_discovery_result_falls_back(self):
        invalid = catalog.search()
        del invalid["results"][0]["reason"]
        with (
            patch("wiki.catalog.search", return_value=invalid),
            self.assertLogs("wiki.runtime", "WARNING"),
        ):
            self.assertEqual(
                self.client.post(API, {}, content_type="application/json").status_code, 404
            )
            self.assertRedirects(self.client.get(WEB), "/entries/")

    def test_repeated_filtering_preserves_noncanonical_required_terms(self):
        response = self.client.get(
            WEB, {"must": ["错时同步", "额外要求"], "candidates": ["foldersync"]}
        )
        for term in ("错时同步", "额外要求"):
            self.assertContains(response, f'name="must" value="{term}" checked')

    def test_recall_is_not_a_verdict_and_threads_are_not_votes(self):
        page = self.api(q=NEED, must=["offline"])
        rows = {r["slug"]: r for r in page["results"]}
        for slug in ("syncthing", "foldersync", "remotely-save"):
            self.assertTrue(rows[slug]["matched"])
        self.assertEqual(rows["foldersync"]["status"], "unknown")
        self.assertEqual(rows["remotely-save"]["status"], "unknown")
        self.assertIn("补查后续处理", " ".join(rows["foldersync"]["gaps"]))
        self.assertNotIn("补查后续处理", " ".join(rows["remotely-save"]["gaps"]))
        self.assertEqual(rows["syncthing"]["path"], "nas")
        refs = {r["entry_id"]: r for r in page["evidence"]}
        self.assertEqual(len(refs), len(page["evidence"]))
        sync = rows["syncthing"]
        (abandoned,) = sync["signals"]["放弃使用"]
        self.assertIn(abandoned, sync["signals"]["后续回访"])
        (discussion,) = [t for t in sync["threads"] if abandoned in t]
        self.assertEqual([refs[key]["url"].split("/")[-1] for key in discussion], ["3", "7", "13"])
        self.assertTrue(all("/44853/" in refs[k]["url"] for k in discussion))
        for row in rows.values():
            members = [key for thread in row["threads"] for key in thread]
            self.assertEqual(len(set(members)), len(members))
            self.assertTrue(set(members).isdisjoint(row["documents"]))
            self.assertTrue(set(members).issubset(refs))
            for ids in row["signals"].values():
                self.assertTrue(set(ids).issubset(members))

    def test_checkpoint_reuses_only_public_current_revisions(self):
        query = {"candidates": ["foldersync"]}
        before = self.api(**query)
        old = next(r for r in before["evidence"] if r["kind"] == "feedback")
        key = old["entry_id"]
        first = self.api(**query, since=before["checkpoint"])
        self.assertEqual(len(first["evidence"]), len(before["evidence"]))
        for ref in first["evidence"]:
            self.assertEqual(ref["state"], "unchanged")
            self.assertNotIn("text", ref)
        updated = post(
            self.editor,
            source(
                software="foldersync",
                source_type="feedback",
                object_id=key,
                base=old["number"],
                url=old["url"],
                text="测试中的单一更正",
            ),
        )
        pending = self.api(**query, since=first["checkpoint"])
        self.assertEqual(first["evidence"], pending["evidence"])
        workflow.review(self.reviewer, updated["revision_id"], "accept")
        changed = self.api(**query, since=first["checkpoint"])
        (correction,) = [r for r in changed["evidence"] if "text" in r]
        self.assertEqual(correction["entry_id"], key)
        self.assertEqual(correction["state"], "changed")
        self.assertEqual(correction["text"], "测试中的单一更正")
        workflow.review(self.reviewer, updated["revision_id"], "withdraw", reason="暂时撤回")
        redacted = self.api(**query, since=changed["checkpoint"])
        for private in (key, old["url"], old["text"], correction["text"]):
            self.assertNotIn(private, str(redacted))

    def test_disabled_grouping_retains_each_source_and_disabled_research_is_unavailable(self):
        self.client.post("/preferences/", {"grouping": "off"})
        with patch("wiki.field_notes.summarize") as summarize:
            page = self.api(candidates=["remotely-save"])
            summarize.assert_not_called()
        (row,) = page["results"]
        self.assertFalse(row["signals"])
        self.assertTrue(row["threads"])
        self.assertTrue(all(len(ids) == 1 for ids in row["threads"]))
        for enabled in (["discovery"], ["research", "grouping"]):
            self.client.post("/plugins/", {"action": "save", "enabled": enabled})
            self.assertEqual(
                self.client.post(API, {}, content_type="application/json").status_code, 404
            )
            self.assertEqual(self.client.get(WEB).status_code, 404)
            self.assertContains(self.client.get("/entries/"), "基础词条")

    def test_bad_plugin_output_does_not_add_or_hide_sources(self):
        query = {"candidates": ["foldersync"]}
        valid = self.api(**query)
        for invalid in (({"未知": ["foreign"]}, []), ({}, [])):
            with (
                patch("wiki.field_notes.summarize", return_value=invalid),
                self.assertLogs("wiki.runtime", "WARNING"),
            ):
                safe = self.api(**query)
            self.assertTrue(safe["warnings"])
            self.assertEqual(safe["evidence"], valid["evidence"])
            (row,) = safe["results"]
            self.assertFalse(row["signals"])
            self.assertCountEqual(
                [key for ids in row["threads"] for key in ids],
                [ref["entry_id"] for ref in safe["evidence"] if ref["kind"] == "feedback"],
            )

    def test_target_version_limits_reuse_to_the_selected_release(self):
        query = dict(candidates=["joplin"], must=["bundled"])
        before = self.api(**query, target_version="2.14")
        row = before["results"][0]
        self.assertEqual(row["coverage"][0]["state"], "enough")
        self.assertEqual(row["status"], "match")
        changed = self.api(**query, target_version="3", since=before["checkpoint"])
        self.assertEqual(changed["results"][0]["status"], "unknown")
        self.assertEqual(changed["results"][0]["coverage"][0]["state"], "recheck")
        self.assertTrue(
            any(
                r["state"] == "unchanged" and r["applicability"] == "different"
                for r in changed["evidence"]
            )
        )
        self.assertEqual(
            self.client.post(
                API, {"target_version": "3"}, content_type="application/json"
            ).status_code,
            400,
        )

    def test_target_release_takes_priority_before_ranking(self):
        data = load_dataset()
        product = next(p for p in data.products if p.slug == "joplin")
        original = next(c for c in product.claims if c.condition == "bundled")
        old = replace(original, entry_id="prior", version="1.0", text="旧判断")
        product = replace(product, claims=(old, original))
        with patch(
            "wiki.discovery.snapshot.load_dataset", return_value=replace(data, products=(product,))
        ):
            row = self.api(candidates=["joplin"], must=["bundled"], target_version="2.14")[
                "results"
            ][0]
        self.assertEqual(row["checks"][0]["claims"], [original.entry_id])
        self.assertEqual(row["coverage"][0]["state"], "enough")

    def test_policy_cannot_pause_for_mismatched_evidence(self):
        with (
            patch("wiki.coverage_policy.applicability", return_value="different"),
            patch(
                "wiki.coverage_policy.evaluate",
                return_value=[
                    {"key": "bundled", "state": "enough", "reason": "bad", "evidence": ["foreign"]}
                ],
            ),
            self.assertLogs("wiki.runtime", "WARNING"),
        ):
            row = self.api(candidates=["joplin"], must=["bundled"], target_version="3")["results"][
                0
            ]
        self.assertFalse(row["coverage"])
        self.assertEqual(row["status"], "unknown")

    def test_external_is_separate_and_switchable(self):
        page = self.api(q=NEED)
        self.assertTrue(any("livesync" in x["url"] for x in page["external"]))
        self.client.post(
            "/plugins/", {"action": "save", "enabled": ["discovery", "research", "analysis"]}
        )
        with patch("wiki.external.discover") as discover:
            basic = self.api(q=NEED)
            discover.assert_not_called()
        self.assertFalse(basic["external"])
        self.assertEqual(page["evidence"], basic["evidence"])
        self.assertEqual(
            self.api(candidates=["joplin"], must=["bundled"], target_version="3")["results"][0][
                "status"
            ],
            "unknown",
        )

    def test_cross_community_and_old_versions_keep_exact_references(self):
        with patch("wiki.management.commands.load_research._require_demo"):
            call_command("load_research", apply=True, community=True, stdout=StringIO())
        query = dict(candidates=["remotely-save"], target_version="0.5.25")
        data = self.api(**query)
        refs = {r["entry_id"]: r for r in data["evidence"]}
        topic = next(t for t in data["results"][0]["topics"] if t["topic"] == "WebDAV 同步")
        self.assertEqual(topic["communities"], ["forum.obsidian.md", "github.com"])
        states = {refs[key]["applicability"] for group in topic["groups"] for key in group}
        self.assertEqual(states, {"exact", "different", "unknown"})
        self.assertContains(self.client.get(WEB, query), "其他版本")

    def test_empty_results_bad_tokens_and_basic_mode(self):
        empty = self.api(candidates=["absent"])
        self.assertEqual(empty["results"], [])
        self.assertEqual(empty["evidence"], [])
        for data, status in (
            ({"mode": "basic"}, 404),
            ({"since": "forged"}, 400),
            ({"page": 0}, 400),
        ):
            self.assertEqual(
                self.client.post(API, data, content_type="application/json").status_code, status
            )

    def test_browser_remembers_and_forgets_without_writing_entries(self):
        counts = (Entry.objects.count(), Revision.objects.count())
        page = self.client.get(WEB, {"q": NEED})
        self.assertContains(page, "FolderSync")
        self.assertContains(page, "Remotely Save")
        self.assertContains(page, "Syncthing")
        self.assertNotIn(COOKIE, page.cookies)
        data = {"action": "remember", "checkpoint": page.context["checkpoint"]}
        self.assertEqual(Client(enforce_csrf_checks=True).post(WEB, data).status_code, 403)
        response = self.client.post(WEB, data)
        self.assertTrue(response.cookies[COOKIE]["httponly"])
        reuse = self.client.get(WEB, {"q": NEED, "download": "1"})
        self.assertIn("attachment", reuse["Content-Disposition"])
        self.assertTrue(
            all(r["state"] == "unchanged" and "text" in r for r in reuse.json()["evidence"])
        )
        self.client.post(WEB, {"action": "forget"})
        self.assertFalse(self.client.get(WEB).context["has_previous"])
        self.assertEqual((Entry.objects.count(), Revision.objects.count()), counts)
