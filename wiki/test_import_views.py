"""Website adapters must not bypass the existing submission and review gates."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import Client, TestCase

from .models import Revision, Software, Submission
from .test_workflow import account

WEB = "/imports/"
FORM = "/plugins/children/"


class ImportViewTests(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(LOCAL=Path(folder)))
        self.writer = account("writer")
        self.reviewer = account("reviewer", "review_source")
        self.client.force_login(self.writer)

    def test_parent_validation_precedes_preview_and_submission(self):
        data = {"source": "github", "selected": ["forged"]}
        with (
            patch("wiki.external.load", return_value=[{}]),
            self.assertLogs("wiki.import_views", "WARNING"),
        ):
            self.assertEqual(self.client.get(WEB).status_code, 503)
            self.assertEqual(self.client.post(WEB, data).status_code, 503)
        self.assertFalse(Submission.objects.exists())
        self.assertEqual(self.client.get(WEB, {"source": "catalog"}).status_code, 200)

    def test_disabled_adapters_are_absent_from_research_and_submission(self):
        self.client.post(FORM, {"parent": "external", "action": "save", "enabled": "catalog"})
        with patch("wiki.external_github.snapshot") as github:
            self.assertEqual(self.client.get(WEB, {"source": "github"}).status_code, 404)
            self.assertEqual(
                self.client.post(WEB, {"source": "github", "selected": "forged"}).status_code, 404
            )
            response = self.client.post(
                "/api/v1/research", {"q": "同步"}, content_type="application/json"
            )
            self.assertEqual({r["origin"] for r in response.json()["external"]}, {"catalog"})
            github.assert_not_called()
        self.client.post(FORM, {"parent": "external", "action": "save"})
        self.assertContains(self.client.get(WEB), "暂无可用的来源")
        self.client.post("/plugins/", {"action": "reset"})
        self.assertContains(self.client.get(WEB), "GitHub 公开仓库与问题")

    def test_login_csrf_and_server_side_payload(self):
        self.assertEqual(Client().get(WEB).status_code, 302)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.writer)
        self.assertEqual(csrf.post(WEB, {}).status_code, 403)
        response = self.client.get(WEB, {"source": "catalog"})
        self.assertIn("no-store", response["Cache-Control"])
        key = response.context["page"][0]["key"]
        data = {"source": "catalog", "selected": [key]}
        self.assertEqual(self.client.post(WEB, {**data, "status": "published"}).status_code, 400)
        self.assertEqual(
            self.client.post(WEB, {**data, "selected": [key, "forged"]}).status_code, 409
        )
        self.assertFalse(Submission.objects.exists())
        self.client.post("/plugins/", {"action": "save", "enabled": "external"})
        self.assertRedirects(self.client.post(WEB, data), "/me/")
        self.assertEqual(Revision.objects.get().entry.type_key, "core.source")
        self.assertEqual(self.client.post(WEB, data).status_code, 409)
        self.assertEqual(Submission.objects.count(), 1)
        self.client.post("/plugins/", {"action": "disable-all"})
        self.assertEqual(self.client.get(WEB).status_code, 404)

    def test_review_releases_only_selected_feedback_to_research(self):
        slug = "remotely-save"
        Software.objects.create(
            slug=slug,
            name="Remotely Save",
            homepage="https://github.com/remotely-save/remotely-save",
        )

        def public():
            result = Client().post(
                "/api/v1/research", {"candidates": [slug]}, content_type="application/json"
            )
            return result.json()["evidence"]

        response = self.client.get(WEB, {"source": "github"})
        item = next(r for r in response.context["page"] if r["url"].endswith("/issues/967"))
        self.assertEqual(item["software"], slug)
        data = {"source": "github", "selected": item["key"]}
        self.assertRedirects(self.client.post(WEB, data), "/me/")
        rev = Revision.objects.get()
        self.assertEqual(rev.status, "pending")
        self.assertEqual(public(), [])
        path = f"/review/{rev.pk}/"
        self.assertEqual(self.client.post(path, {"action": "accept"}).status_code, 403)
        self.client.force_login(self.reviewer)
        self.assertRedirects(self.client.post(path, {"action": "accept"}), "/review/")
        (record,) = public()
        self.assertEqual(
            (record["url"], record["version"], record["kind"]), (item["url"], "0.5.25", "feedback")
        )
        self.assertEqual(self.client.post(WEB, data).status_code, 409)
        self.assertEqual(Revision.objects.count(), 1)
