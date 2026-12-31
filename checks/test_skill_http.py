"""Run the bundled Skill against Django on loopback with disposable test accounts."""

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.core.management import call_command
from django.test import LiveServerTestCase, override_settings
from rest_framework.authtoken.models import Token

from skills.projectwiki.scripts import projectwiki as skill
from wiki import ai_rules, workflow
from wiki.analysis_artifacts import share
from wiki.feedback_artifacts import current_feedback, publish_groups
from wiki.models import Relation, Revision, Software, Submission
from wiki.samples import populate
from wiki.test_workflow import account, post, source

DRAFT = settings.BASE_DIR / "skills/projectwiki/references/backup.json"


class Terminal(io.StringIO):
    def isatty(self):
        return True


class SkillHttpTest(LiveServerTestCase):
    def test_saved_task_across_cache_reset(self):
        self.token = Token.objects.create(user=account("task-agent")).key
        with TemporaryDirectory() as folder, self.settings(LOCAL=Path(folder)):
            populate(account("editor", "edit_analysis"), account("reviewer", "review_source"))
            path = Path(folder) / "prior.json"
            path.write_text(self.invoke("auto", "必须按月保留"), encoding="utf8")
            saved = self.invoke("save-task", path, "--title", "备份", authenticated=True)
            task = json.loads(saved)["task"]
            self.assertEqual(json.loads(self.invoke("tasks", authenticated=True))["tasks"], [task])
            cache.clear()
            restored = self.invoke("resume-task", task["id"], authenticated=True)
            self.assertTrue(json.loads(restored)["changes"]["comparable"])
            self.assertGreater(json.loads(restored)["round"]["reused"], 0)
            path.write_text(restored, encoding="utf8")
            result = json.loads(self.invoke("auto", "最好长期恢复附件", "--previous", path))
            self.assertEqual(len(result["analysis"]["items"]), 2)

    def test_auto_edit_restore_across_empty_result(self):
        self.token = Token.objects.create(user=account("edit-agent")).key
        with TemporaryDirectory() as folder, self.settings(LOCAL=Path(folder)):
            populate(account("editor", "edit_analysis"), account("reviewer", "review_source"))
            call_command("sync_indexes", stdout=io.StringIO())
            path = Path(folder) / "prior.json"
            initial = self.invoke("auto", "必须按月保留")
            path.write_text(initial, encoding="utf8")
            scoped = json.loads(
                self.invoke(
                    "auto",
                    "--previous",
                    path,
                    "--candidate",
                    "joplin-backup",
                    "--target-version",
                    "1.6",
                )
            )
            self.assertEqual(scoped["round"]["target_version"], "1.6")
            relaxed = self.invoke("auto", "最好按月保留", "--previous", path, "--remove", "monthly")
            self.assertFalse(json.loads(relaxed)["analysis"]["items"][0]["required"])
            path.write_text(relaxed, encoding="utf8")
            empty = self.invoke("auto", "--previous", path, "--exclude", "joplin-backup")
            self.assertIsNone(json.loads(empty)["report"])
            path.write_text(empty, encoding="utf8")
            restored = json.loads(
                self.invoke("auto", "--previous", path, "--restore", "joplin-backup")
            )
            self.assertEqual(restored["round"]["reused"], 1)
            with patch(
                "wiki.search_indexes.retrieve", side_effect=AssertionError("unexpected lookup")
            ) as lookup:
                page = self.client.post(
                    "/research/auto/",
                    dict(previous=restored["round"]["token"], exclude=["joplin-backup"]),
                    HTTP_HOST=restored["round"]["site"].split("://", 1)[1],
                )
                lookup.assert_not_called()
            self.assertContains(page, 'name="restore"')
            self.assertNotContains(page, 'name="exclude"')
            self.assertFalse(
                any(
                    row["software"] == "joplin-backup"
                    for row in page.context["auto"]["history"]["results"]
                )
            )

    def test_auto_continue_on_same_site(self):
        self.token = Token.objects.create(user=account("agent")).key
        with TemporaryDirectory() as folder, self.settings(LOCAL=Path(folder)):
            populate(account("editor", "edit_analysis"), account("reviewer", "review_source"))
            prior = Path(folder) / "round.json"
            prior.write_text(
                self.invoke(
                    "auto", "无需另装备份插件", "--candidate", "joplin", "--target-version", "2.14"
                ),
                encoding="utf8",
            )
            result = json.loads(self.invoke("auto", "最好长期恢复附件", "--previous", prior))
            self.assertEqual(result["round"]["reused"], 1)
            self.assertEqual(len(result["analysis"]["items"]), 2)
            page = self.client.post("/research/auto/", dict(text="按月保留", candidate="joplin"))
            self.assertContains(page, "追加条件")
            token = page.context["auto"]["round"]["token"]
            next_page = self.client.post(
                "/research/auto/", dict(text="最好长期恢复附件", previous=token)
            )
            self.assertContains(next_page, "复用 1 项")

    def test_auto_single_request_real_site_and_web_form(self):
        self.token = Token.objects.create(user=account("agent")).key
        with TemporaryDirectory() as folder, self.settings(LOCAL=Path(folder)):
            populate(account("editor", "edit_analysis"), account("reviewer", "review_source"))
            call_command("sync_indexes", stdout=io.StringIO())
            text = "无需另装备份插件，最好长期恢复附件"
            data = json.loads(
                self.invoke("auto", text, "--candidate", "joplin", "--target-version", "2.14")
            )
            self.assertEqual(
                [s["action"] for s in data["report"]["results"][0]["follow_up"]], ["stop", "search"]
            )
            self.assertTrue(data["history"]["results"])
            self.assertTrue(
                all(r["software"] in ("", "joplin") for r in data["history"]["results"])
            )
            page = self.client.post(
                "/research/auto/", dict(text=text, candidate="joplin", target_version="2.14")
            )
            self.assertContains(page, "复用证据")
            self.assertContains(page, "待补查")
            self.assertIn("no-store", page["Cache-Control"])
            self.assertEqual(
                self.client.post("/research/auto/", {"text": ["a", "b"]}).status_code, 400
            )

    def test_history_merges_public_fields_only(self):
        from wiki import history_documents

        def resolve(kind, ids):
            return {
                key: dict(
                    kind=kind,
                    id=key,
                    title=key,
                    text="hidden",
                    excerpt="公开",
                    href="/",
                    software="",
                    revision_ids=[],
                    producer="",
                )
                for key in ids
            }

        with (
            patch("wiki.search_indexes.retrieve", return_value={"q": list(map(str, range(40)))}),
            patch.object(history_documents, "resolve", side_effect=resolve),
        ):
            rows = self.client.post(
                "/api/v1/history", {"q": "q"}, content_type="application/json"
            ).json()["results"]
        self.assertEqual(len(rows), 30)
        self.assertEqual([row["kind"] for row in rows[:4]], list(history_documents.KINDS))
        self.assertNotIn("hidden", str(rows))
        with (
            self.assertLogs("wiki.runtime", "WARNING"),
            patch("wiki.search_indexes.retrieve", return_value={"q": [{}]}),
        ):
            data = self.client.post(
                "/api/v1/history", {"q": "q"}, content_type="application/json"
            ).json()
        self.assertFalse(data["results"])
        self.assertTrue(data["warnings"])

    def test_history_search_checks_real_index_and_site(self):
        self.token = Token.objects.create(user=account("agent")).key
        with TemporaryDirectory() as folder, self.settings(LOCAL=Path(folder)):
            empty = json.loads(self.invoke("history", "Joplin"))
            self.assertFalse(empty["results"])
            self.assertTrue(empty["warnings"])
            populate(account("editor", "edit_analysis"), account("reviewer", "review_source"))
            call_command("sync_indexes", stdout=io.StringIO())
            data = json.loads(self.invoke("history", "Joplin", "--kind", "software"))
            self.assertIn("joplin", [row["software"] for row in data["results"]])
            self.assertFalse(any("text" in row for row in data["results"]))
            self.assertContains(self.client.get("/research/"), "/research/history/")
            page = self.client.get("/research/history/", {"q": "Joplin"})
            self.assertContains(page, "Joplin")
            self.assertTrue(page.context["results"])
            self.assertEqual(
                json.loads(self.invoke("history", "Joplin"))["results"],
                [
                    {k: v for k, v in item.items() if k != "category"}
                    for item in page.context["results"]
                ],
            )
            self.assertIn("no-store", page["Cache-Control"])
            self.client.post("/plugins/children/", {"action": "save", "parent": "indexes"})
            disabled = self.client.get("/research/history/", {"q": "Joplin"})
            self.assertFalse(disabled.context["results"])
            self.assertContains(disabled, "未启用检索子插件")

    def test_history_requires_enabled_plugins_and_strict_queries(self):
        for body in (
            {"q": ""},
            {"q": "x" * 241},
            {"q": "x", "kind": "unknown"},
            {"q": "x", "extra": 1},
        ):
            self.assertEqual(
                self.client.post(
                    "/api/v1/history", body, content_type="application/json"
                ).status_code,
                400,
            )
        self.assertEqual(self.client.get("/research/history/?q=a&q=b").status_code, 400)
        for disabled in ("indexes", "research"):
            plugins = {k: v for k, v in settings.PROJECTWIKI_PLUGINS.items() if k != disabled}
            with self.settings(PROJECTWIKI_PLUGINS=plugins):
                self.assertEqual(self.client.get("/research/history/").status_code, 404)
                self.assertEqual(self.client.post("/api/v1/history", {"q": "x"}).status_code, 404)

    def test_similar_only_reuses_equivalent_requirement(self):
        editor = account("editor", "edit_analysis")
        reviewer = account("reviewer", "review_source")
        populate(editor, reviewer)
        self.token = Token.objects.create(user=account("agent")).key
        phrase = "必须按月保留"
        draft = post(account("writer"), source(software="joplin-backup", text=phrase))
        row = workflow.review(reviewer, draft["revision_id"], "accept")
        shared = share(editor, row, "align", rules=ai_rules, phrase=phrase)
        for question, reused in (("需要每月留一份", True), ("最好每月留一份", False)):
            data = json.loads(self.invoke("analyze", question, "--similar"))
            self.assertEqual(data["similar"][0]["id"], str(shared.pk))
            self.assertIs(data["similar"][0]["reused"], reused)
            self.assertIs(data["items"][0]["required"], reused)

    def test_analyze_offline(self):
        populate(account("editor", "edit_analysis"), account("reviewer", "review_source"))
        self.token = Token.objects.create(user=account("agent")).key
        result = json.loads(self.invoke("analyze", "必须按月保留，最好长期恢复附件"))
        self.assertEqual(
            [(i["key"], i["required"]) for i in result["items"]],
            [("monthly", True), ("attachments", False)],
        )

    def invoke(self, *args, answers="", authenticated=False):
        with (
            patch("sys.stdin", Terminal(answers)),
            patch("sys.stdout", Terminal()) as out,
            patch("sys.stderr", Terminal()) as err,
            patch.object(skill.getpass, "getpass", return_value=self.token) as prompt,
        ):
            result = skill.main(["--site", self.live_server_url, *map(str, args)])
        self.assertNotIn(self.token, out.getvalue() + err.getvalue())
        self.assertEqual(result, 0, err.getvalue())
        self.assertEqual(prompt.call_count, int(authenticated))
        return out.getvalue()

    def test_research_reuses_only_a_signed_snapshot(self):
        editor = account("editor", "edit_analysis")
        populate(editor, account("reviewer", "review_source"))
        self.token = Token.objects.create(user=account("agent")).key
        args = ("research", "Backup", "--candidate", "joplin-backup")
        before = self.invoke(*args)
        feedback = current_feedback(Software.objects.get(pk="joplin-backup")).first()
        result = share(editor, feedback, "classify", rules=ai_rules)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "research.json"
            path.write_text(before, encoding="utf-8")
            after = json.loads(self.invoke(*args, "--since", path))
        self.assertTrue(after["evidence"])
        reused = next(r for r in after["evidence"] if r["entry_id"] == str(feedback.entry_id))
        self.assertEqual(reused["analysis"]["ids"], [str(result.pk)])
        self.assertNotIn("text", reused)
        self.assertEqual(len(after["evidence"]), len(json.loads(before)["evidence"]))
        for ref in after["evidence"]:
            self.assertEqual(ref["state"], "unchanged")
            self.assertNotIn("text", ref)
        target = json.loads(
            self.invoke(
                "research",
                "Joplin",
                "--candidate",
                "joplin",
                "--must",
                "bundled",
                "--target-version",
                "2.14",
            )
        )
        self.assertEqual(target["results"][0]["coverage"][0]["state"], "enough")
        plan = json.loads(
            self.invoke(
                "research",
                "Joplin",
                "--candidate",
                "joplin",
                "--must",
                "bundled",
                "--must",
                "attachments",
                "--target-version",
                "2.14",
                "--plan-only",
            )
        )
        self.assertEqual([s["action"] for s in plan["results"][0]["follow_up"]], ["stop", "search"])
        self.assertEqual(plan["results"][0]["follow_up"][1]["project"], "laurent22/joplin")

    def test_public_results_and_relations_use_exact_ids_and_no_login(self):
        editor = account("editor", "edit_analysis")
        populate(editor, account("reviewer", "review_source"))
        self.token = Token.objects.create(user=account("agent")).key
        backup = Software.objects.get(pk="joplin-backup")
        group, total = publish_groups(editor, backup, "feature", base=None)
        rows = json.loads(self.invoke("results", backup.pk))["results"]
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(by_id[str(total.pk)]["parents"], [str(group.pk)])
        self.assertEqual(by_id[str(total.pk)]["payload"]["overall"], 2)
        relation = Relation.objects.get(kind="bundles")
        history = json.loads(self.invoke("relation", relation.pk))["versions"]
        self.assertEqual(history[0]["evidence"]["revision_id"], relation.evidence_id)
        with patch("sys.stderr", Terminal()), self.assertRaises(SystemExit):
            skill.parse_args(["--site", self.live_server_url, "results", "../me"])

    def test_only_s31_becomes_public_after_review(self):
        reviewer = account("reviewer", "review_source")
        populate(account("editor", "edit_analysis"), reviewer)
        self.token = Token.objects.create(user=account("agent")).key
        release, proposal = skill.read_draft(DRAFT)
        search = ("search", "Backup", "--candidate", "joplin-backup", "--must", "monthly")
        (before,) = json.loads(self.invoke(*search))["results"]
        self.assertEqual(before["status"], "unknown")

        self.invoke("submit", DRAFT, answers="y\n\nsend\n")
        self.assertFalse(Submission.objects.exists())
        output = self.invoke("submit", DRAFT, answers="y\n\nSEND\n", authenticated=True)
        request_id = Submission.objects.get().request_id
        receipt = json.loads(self.invoke("receipt", request_id, authenticated=True))
        self.assertIn(skill.serialize(receipt), output)
        (pending,) = receipt["items"]
        self.assertEqual(pending["status"], "pending")
        self.assertFalse(Revision.objects.filter(url=proposal["url"]).exists())
        self.assertEqual(
            self.client.get(f"/api/v1/objects/{pending['object_id']}").status_code, 404
        )
        self.assertEqual(json.loads(self.invoke(*search))["results"], [before])

        self.client.force_login(reviewer)
        response = self.client.post(f"/review/{pending['revision_id']}/", {"action": "accept"})
        self.assertRedirects(response, "/review/")
        published = json.loads(self.invoke("receipt", request_id, authenticated=True))
        self.assertEqual(published["items"], [pending | {"status": "published"}])
        source = json.loads(self.invoke("object", pending["object_id"]))
        self.assertEqual(source["revision_id"], pending["revision_id"])
        self.assertEqual({key: source[key] for key in release}, release)
        (after,) = json.loads(self.invoke(*search))["results"]
        self.assertIn(pending["object_id"], after["new_sources"])
        self.assertEqual(after["status"], "unknown")

    @override_settings(PROJECTWIKI_PLUGINS={})
    def test_terminal_can_contribute_and_retrieve_without_discovery(self):
        reviewer = account("reviewer", "review_source")
        self.token = Token.objects.create(user=account("agent")).key
        item = {
            "kind": "source",
            "type_key": "core.source",
            "type_version": 1,
            "title": "公开馆藏目录",
            "text": "可在线查阅",
            "url": "https://example.org/list",
        }
        with TemporaryDirectory() as folder:
            draft = Path(folder) / "draft.json"
            draft.write_text(json.dumps({"items": [item]}), encoding="utf-8")
            self.invoke("submit", draft, answers="y\nSEND\n", authenticated=True)
        pending = Revision.objects.get()
        self.assertIsNone(pending.entry.entity_id)
        self.client.force_login(reviewer)
        self.assertRedirects(
            self.client.post(f"/review/{pending.pk}/", {"action": "accept"}), "/review/"
        )
        record = json.loads(self.invoke("object", pending.entry_id, "--basic"))
        self.assertEqual({k: record[k] for k in item}, item)
