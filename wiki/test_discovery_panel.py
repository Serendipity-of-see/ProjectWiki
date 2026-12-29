"""Only authorized operators can manage a local discovery plan or see its report."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import Client, TestCase, override_settings

from . import collection, external_github, scouting
from .test_workflow import account

URL = "/imports/sources/"
SAVE = {
    "source": "github",
    "action": "scout_save",
    "project": "owner/project",
    "query": "WebDAV",
    "discussions": "on",
    "limit": "2",
}


@override_settings(DEMO=True)
class DiscoveryPanelTests(TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(LOCAL=Path(folder)))
        self.editor = account("editor", "edit_analysis")
        self.client.force_login(self.editor)

    def test_access_and_request_boundaries(self):
        self.assertEqual(Client().get(URL).status_code, 302)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.editor)
        self.assertEqual(csrf.post(URL, SAVE).status_code, 403)
        with self.settings(DEMO=False):
            self.assertEqual(self.client.post(URL, SAVE).status_code, 403)
        self.client.force_login(account("writer"))
        with patch("wiki.scouting.dashboard") as dashboard:
            self.assertNotContains(self.client.get(URL), "保存发现条件")
            dashboard.assert_not_called()
        self.assertEqual(self.client.post(URL, SAVE).status_code, 403)

    def test_lifecycle_is_local_and_independent_of_manual_targets(self):
        with (
            patch("wiki.external_github.discover_threads") as search,
            patch("wiki.external_github.collect") as collect,
        ):
            self.assertRedirects(self.client.post(URL, SAVE), URL)
            page = self.client.get(URL)
            self.assertContains(page, "discover_external github")
            self.assertContains(page, SAVE["project"])
            self.assertContains(page, SAVE["query"])
            plan = scouting.dashboard("github", external_github)
            self.assertEqual(plan["limit"], 2)
            self.assertTrue(plan["discussions"])
            for action, paused in (
                ("scout_pause", True),
                ("scout_resume", False),
                ("scout_clear", None),
            ):
                self.assertRedirects(
                    self.client.post(URL, {"source": "github", "action": action}), URL
                )
                self.assertIs(scouting.dashboard("github", external_github).get("paused"), paused)
            self.assertEqual(collection.plan("github")["targets"], [])
            search.assert_not_called()
            collect.assert_not_called()

    def test_invalid_forms_do_not_change_the_plan(self):
        for invalid in (
            {"source": "catalog"},
            {"action": "set"},
            {"limit": ["1", "2"]},
            {"token": "x"},
        ):
            self.assertEqual(self.client.post(URL, {**SAVE, **invalid}).status_code, 400)
        for invalid in ({"limit": "0"}, {"limit": "6"}, {"discussions": "maybe"}):
            self.assertRedirects(self.client.post(URL, {**SAVE, **invalid}), URL)
        self.assertFalse(scouting.dashboard("github", external_github))

    def test_report_escapes_external_text_and_links_only_to_collected_threads(self):
        entry = {
            "url": "https://github.com/owner/project/issues/11",
            "title": "<b>external</b>",
            "reasons": ["使用自述"],
            "status": "采集成功",
            "collected": True,
        }
        report = {
            "time": "2026-01-01",
            "warnings": ["结果有限"],
            "items": [
                entry,
                {
                    **entry,
                    "collected": False,
                    "url": "https://github.com/owner/project/issues/12",
                    "status": "待采集",
                },
            ],
        }
        with patch("wiki.scouting.dashboard", return_value={**SAVE, "report": report}):
            page = self.client.get(URL)
        self.assertContains(page, "使用自述")
        self.assertContains(page, "结果有限")
        self.assertContains(page, "待采集")
        self.assertContains(page, "&lt;b&gt;external&lt;/b&gt;")
        self.assertContains(page, "核对同一讨论", count=1)
        self.assertContains(page, "查看原文", count=2)
