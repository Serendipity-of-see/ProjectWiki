"""Run the bundled Skill against Django on loopback with disposable test accounts."""

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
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
