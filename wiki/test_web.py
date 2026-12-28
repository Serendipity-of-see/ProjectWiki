"""End-to-end handoff, including both public adapters, on a disposable database."""

import json
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from .models import Entry, Review, Revision, Submission
from .samples import populate
from .test_workflow import account


class WebFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        cls.writer = account("writer")
        cls.agent = account("agent")
        cls.token = Token.objects.create(user=cls.agent)
        populate(cls.editor, cls.reviewer)
        cls.release, cls.policy = json.loads(
            (settings.BASE_DIR / "skills/projectwiki/references/backup.json").read_text(
                encoding="utf-8"
            )
        )["items"]

    def setUp(self):
        self.app = APIClient()
        self.app.credentials(HTTP_AUTHORIZATION=f"Token {self.token.key}")
        self.mod = Client()
        self.mod.force_login(self.reviewer)

    def query(self, *conditions):
        result = self.app.post(
            "/api/v1/search", {"candidates": ["joplin-backup"], "must": conditions}, format="json"
        )
        self.assertEqual(result.status_code, 200)
        return result.json()["results"][0]

    def post(self, item):
        data = {"items": [item], "request_id": str(uuid4())}
        response = self.app.post("/api/v1/contributions", data, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["items"][0]

    def approve(self, revision_id):
        self.assertContains(self.mod.get("/review/"), "核对无误")
        response = self.mod.post(f"/review/{revision_id}/", {"action": "accept"})
        self.assertRedirects(response, "/review/")

    def test_only_selected_item_then_derive_and_change_conditions(self):
        release = self.post(self.release)
        self.assertTrue(self.post(self.release)["reused"])
        self.assertEqual(Revision.objects.filter(status="pending").count(), 1)
        self.assertFalse(Revision.objects.filter(url=self.policy["url"]).exists())
        obj = "/api/v1/objects/" + release["object_id"]
        self.assertEqual(self.app.get(obj).status_code, 404)
        self.approve(release["revision_id"])
        self.assertEqual(self.app.get(obj).json()["url"], self.release["url"])
        self.assertEqual(self.query("monthly")["status"], "unknown")
        policy = self.post(self.policy)
        self.approve(policy["revision_id"])
        self.assertEqual(self.query("monthly")["status"], "unknown")

        self.client.force_login(self.editor)
        url = "/software/joplin-backup/new/claim/"
        self.assertContains(self.client.get(url), self.release["title"])
        response = self.client.post(
            url,
            {
                "request_id": str(uuid4()),
                "confirmed": "yes",
                "title": "每月保留一份",
                "text": "有备份的月份留一份",
                "path": "default",
                "version": "1.6.0",
                "condition": "monthly",
                "verdict": "yes",
                "evidence": [policy["revision_id"], release["revision_id"]],
            },
        )
        self.assertRedirects(response, "/me/")
        result = self.query("monthly", "attachments")
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["counts"]["feedback"], 2)
        self.assertEqual(self.query("monthly")["status"], "match")
        response = Client().get("/", {"must": ["monthly"], "q": "Backup"})
        self.assertContains(response, "完全符合")
        self.assertContains(response, "有备份的月份留一份")

    def test_new_revision_only_invalidates_its_own_analysis_after_acceptance(self):
        sample = {
            **self.release,
            "title": "模拟说明",
            "text": "示例初稿",
            "url": "https://example.org/projectwiki/revision-test",
        }
        accepted = self.post(sample)
        self.approve(accepted["revision_id"])
        self.client.force_login(self.editor)
        response = self.client.post(
            "/software/joplin-backup/new/claim/",
            {
                "request_id": str(uuid4()),
                "confirmed": "yes",
                "title": "模拟分析",
                "text": "仅供测试",
                "path": "default",
                "condition": "retention",
                "verdict": "yes",
                "evidence": [accepted["revision_id"]],
            },
        )
        self.assertRedirects(response, "/me/")
        proposed = self.post(
            {**sample, "object_id": accepted["object_id"], "base": 1, "text": "修订后的说明"}
        )
        endpoint = "/api/v1/objects/" + accepted["object_id"]
        self.assertEqual(self.app.get(endpoint).json()["text"], "示例初稿")
        self.assertEqual(self.query("retention")["status"], "match")
        self.assertContains(self.mod.get("/review/"), "修订后的说明")
        self.mod.post(
            f"/review/{proposed['revision_id']}/", {"action": "accept", "keep_old": "yes"}
        )
        self.assertEqual(self.app.get(endpoint).json()["number"], 2)
        self.assertFalse(self.app.get(endpoint + "?revision=1").json()["current"])
        updated = self.query("retention")
        self.assertEqual(updated["status"], "unknown")
        self.assertIn("复查", updated["reason"])
        self.assertEqual(self.query("history")["status"], "fail")
        self.assertContains(Client().get("/software/joplin-backup/"), "依据有变")

    def test_switch_grouping_preserves_feedback_and_its_sources(self):
        url = "/software/joplin-backup/"
        before = self.query("attachments")
        with self.settings(FEEDBACK_GROUPER="wiki.grouping.by_source"):
            self.assertContains(self.client.get(url), "<h3>discourse.joplinapp.org</h3>")
        with self.settings(FEEDBACK_GROUPER="wiki.grouping.by_feature"):
            self.assertContains(self.client.get(url), "<h3>恢复</h3>")
            self.assertEqual(self.query("attachments"), before)
        with self.settings(FEEDBACK_GROUPER=""):
            self.assertContains(self.client.get(url), "<h3>全部反馈</h3>")
            self.assertEqual(self.query("attachments"), before)

    def test_authentication_and_receipt_boundaries(self):
        payload = {"items": [self.release], "request_id": str(uuid4())}
        url = "/api/v1/contributions"
        self.assertEqual(
            self.client.post(url, payload, content_type="application/json").status_code, 401
        )
        self.app.post(url, payload, format="json")
        receipt = url + "/" + payload["request_id"]
        self.assertEqual(self.app.get(receipt).json()["items"][0]["status"], "pending")
        other = Token.objects.create(user=self.writer)
        self.app.credentials(HTTP_AUTHORIZATION=f"Token {other.key}")
        self.assertEqual(self.app.get(receipt).status_code, 404)
        self.client.force_login(self.writer)
        self.assertEqual(self.client.get("/review/").status_code, 403)
        self.assertEqual(self.client.post("/review/1/", {"action": "accept"}).status_code, 403)
        self.assertEqual(
            self.client.post(url, payload, content_type="application/json").status_code, 401
        )
        self.assertEqual(Submission.objects.count(), 1)

    def test_contribution_requires_explicit_confirmation_and_csrf(self):
        self.client.force_login(self.writer)
        data = {**self.release, "request_id": str(uuid4())}
        url = "/software/joplin-backup/new/source/"
        self.assertContains(self.client.post(url, data), "请核对并确认公开内容")
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.writer)
        self.assertEqual(csrf.post(url, {**data, "confirmed": "yes"}).status_code, 403)
        self.assertFalse(Submission.objects.exists())
        self.assertRedirects(self.client.post(url, {**data, "confirmed": "yes"}), "/me/")
        self.assertContains(self.client.get("/me/"), self.release["title"])

    def test_withdraw_hides_dependent_analysis_everywhere(self):
        ref = self.post(self.release)
        self.approve(ref["revision_id"])
        claim = self.post(
            {
                "kind": "claim",
                "software": "joplin-backup",
                "title": "只出现一次的标题",
                "text": "仅适用该版",
                "condition": "retention",
                "verdict": "yes",
                "evidence": [ref["revision_id"]],
            }
        )
        self.client.force_login(self.agent)
        self.assertContains(self.client.get("/me/"), "只出现一次的标题")
        self.assertEqual(self.query("retention")["status"], "unknown")
        url = f"/review/{ref['revision_id']}/"
        data = {"action": "withdraw", "reason": "撤回示例"}
        self.mod.post(url, data)
        self.assertEqual(self.app.get("/api/v1/objects/" + claim["object_id"]).status_code, 200)
        self.mod.post(url, {**data, "withdraw_confirm": "yes"})
        for record in (claim, ref):
            identity = record["object_id"]
            self.assertEqual(
                self.app.get("/api/v1/objects/" + identity + "?revision=1").status_code, 404
            )
            self.assertEqual(self.client.get(f"/entries/{identity}/").status_code, 404)
        for path in ("/me/", "/software/joplin-backup/"):
            self.assertNotContains(self.client.get(path), "只出现一次的标题")

    def test_personal_analysis_cannot_change_official_recommendation(self):
        simulated = Entry.objects.get(simulated=True)
        self.client.force_login(self.writer)
        url = f"/software/joplin-backup/edit/claim/{simulated.pk}/"
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.editor)
        start = Review.objects.count()
        response = self.client.post(
            url,
            {
                "title": "编辑历史",
                "text": "单包没有编辑历史",
                "condition": "history",
                "path": "default",
                "verdict": "no",
                "request_id": str(uuid4()),
                "base": 1,
                "evidence": [simulated.current.evidence.first().pk],
                "confirmed": "yes",
            },
        )
        self.assertRedirects(response, "/me/")
        self.assertEqual(Review.objects.count(), start)
        self.assertContains(self.client.get(f"/entries/{simulated.pk}/"), "单包没有编辑历史")
        self.assertEqual(self.query("history")["status"], "fail")

    def test_catalog_admin_restricts_content_and_accepts_empty_aliases(self):
        root = User.objects.create_superuser(username="admin")
        self.client.force_login(root)
        self.assertEqual(self.client.get("/admin/wiki/revision/").status_code, 404)
        response = self.client.post(
            "/admin/wiki/condition/add/", {"key": "mobile", "label": "支持手机"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.client.get("/admin/wiki/software/joplin-backup/change/").status_code, 200
        )

    def test_anonymous_pages_and_api(self):
        self.assertEqual(self.client.get("/login/").status_code, 200)
        for slug in ("joplin", "joplin-backup", "syncthing", "qownnotes"):
            self.assertEqual(
                self.client.get(f"/software/{slug}/?preset=developer").status_code, 200
            )
        self.assertContains(
            self.client.get("/software/joplin-backup/?preset=developer"), "QOwnNotes"
        )
        self.assertContains(
            self.client.get("/?compare=joplin-backup&compare=syncthing&must=monthly"),
            "同一用法下的对比",
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/search", {"mystery": True}, content_type="application/json"
            ).status_code,
            400,
        )
        result = self.client.post(
            "/api/v1/search", {"must": ["未收录条件"]}, content_type="application/json"
        )
        self.assertEqual(result.json()["unrecognized"], ["未收录条件"])
        self.assertTrue(all(row["status"] == "unknown" for row in result.json()["results"]))
