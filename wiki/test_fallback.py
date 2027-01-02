"""Exercise provider failures through real HTML and API requests."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import OperationalError
from django.test import TestCase
from django.utils.cache import has_vary_header
from rest_framework.exceptions import PermissionDenied as ApiDenied

from .forms import ContributionForm
from .models import Entry, Revision, Software
from .samples import populate


class FallbackTests(TestCase):
    detail = "/software/joplin-backup/"

    @classmethod
    def setUpTestData(cls):
        populate(User.objects.create_user("editor"), User.objects.create_user("reviewer"))

    def test_workspace_failure_preserves_management_and_next_request(self):
        with (
            patch("wiki.workspace.presentation", side_effect=RuntimeError("offline")),
            self.assertLogs("wiki.runtime", "WARNING"),
        ):
            page = self.client.get("/plugins/")
        self.assertTemplateUsed(page, "wiki/core/base.html")
        self.assertContains(page, "加载失败")
        self.assertContains(page, 'name="csrfmiddlewaretoken"')
        self.assertEqual(
            set(page.context["plugins"]),
            {
                "discovery",
                "grouping",
                "opinions",
                "research",
                "community",
                "coverage",
                "external",
                "analysis",
                "indexes",
            },
        )
        options = {item["key"]: item for item in page.context["options"]}
        self.assertTrue(options["workspace"]["selected"])
        self.assertTemplateUsed(self.client.get("/plugins/"), "wiki/workspace.html")

    def test_invalid_workspace_does_not_partially_replace_templates(self):
        templates = {
            "shell_template": "wiki/workspace.html",
            "layout_template": "wiki/layouts/list.html",
        }
        for result in (
            None,
            [],
            {},
            {**templates, "theme_css": []},
            {**templates, "themes": 1},
            {**templates, "shell_template": "missing.html"},
            {**templates, "layout_template": "missing.html"},
        ):
            with (
                self.subTest(result=result),
                patch("wiki.workspace.presentation", return_value=result),
                self.assertLogs("wiki.runtime", "WARNING"),
            ):
                page = self.client.get("/", {"q": "Joplin"})
                self.assertTemplateUsed(page, "wiki/core/base.html")
                self.assertTemplateUsed(page, "wiki/core/results.html")
                self.assertContains(page, "Joplin Backup")
                self.assertNotIn("workspace", page.context["plugins"])

    def test_discovery_failure_disables_dependents_and_keeps_public_results(self):
        for method, url in (("explore", "/"), ("compare", "/"), ("search", self.detail)):
            with (
                self.subTest(method=method),
                patch(f"wiki.catalog.{method}", side_effect=RuntimeError),
                patch("wiki.grouping.groups") as group,
                self.assertLogs("wiki.runtime", "WARNING"),
            ):
                page = self.client.get(url, {"q": "Joplin", "must": "history", "compare": "joplin"})
                self.assertTemplateUsed(page, "wiki/core/index.html")
                self.assertContains(page, "Joplin Backup")
                self.assertEqual(page.context["q"], "Joplin")
                # Feedback analysis remains usable independently of catalog discovery.
                self.assertEqual(
                    set(page.context["plugins"]), {"workspace", "external", "analysis", "indexes"}
                )
                self.assertContains(page, 'href="/imports/"')
                group.assert_not_called()
        self.assertIn("grouping", self.client.get(self.detail).context["plugins"])

    def test_api_fallback_reports_ignored_filters(self):
        params = {"q": "Joplin", "must": ["history"], "preset": "developer"}
        with (
            patch("wiki.catalog.search", side_effect=RuntimeError),
            self.assertLogs("wiki.runtime", "WARNING"),
        ):
            data = self.client.post(
                "/api/v1/search", params, content_type="application/json"
            ).json()
        self.assertEqual(data["mode"], "basic")
        self.assertEqual(data["unapplied"], ["must", "preset"])
        self.assertIn("Joplin Backup", {row["title"] for row in data["results"]})

    def test_incomplete_plugin_response_does_not_break_core_pages(self):
        for method, result, url in (
            ("explore", {}, "/"),
            ("compare", ["not a candidate"], "/"),
            ("search", {"results": [], "relations": []}, self.detail),
        ):
            with (
                self.subTest(method=method),
                patch(f"wiki.catalog.{method}", return_value=result),
                self.assertLogs("wiki.runtime", "WARNING"),
            ):
                self.assertTemplateUsed(self.client.get(url), "wiki/core/index.html")

    def test_grouping_failure_preserves_each_feedback_record(self):
        with (
            patch("wiki.grouping.groups", side_effect=RuntimeError),
            self.assertLogs("wiki.runtime", "WARNING"),
        ):
            page = self.client.get(self.detail)
        self.assertNotIn("grouping", page.context["plugins"])
        self.assertEqual(page.context["groups"], [])
        self.assertEqual(len(page.context["feedback"]), 2)
        for row in page.context["feedback"]:
            self.assertContains(page, row.title)

    def test_invalid_routes_degrade_to_core_entries(self):
        from .catalog import explore

        for broken in ({"slug": ""}, {"checks": [{"citations": [{}]}]}):
            result = explore()
            result["results"][0].update(broken)
            with (
                patch("wiki.catalog.explore", return_value=result),
                self.assertLogs("wiki.runtime", "WARNING"),
            ):
                self.assertTemplateUsed(self.client.get("/"), "wiki/core/index.html")

    def test_invalid_group_data_keeps_visible_feedback(self):
        for broken in ([], [("wrong",)]):
            with (
                patch("wiki.grouping.groups", return_value=broken),
                self.assertLogs("wiki.runtime", "WARNING"),
            ):
                response = self.client.get(self.detail)
                self.assertEqual(len(response.context["feedback"]), 2)
                for row in response.context["feedback"]:
                    self.assertContains(response, row.title)

    def test_authenticated_user_can_sign_out_without_any_plugins(self):
        self.client.force_login(User.objects.get(username="editor"))
        self.client.post("/plugins/", {"action": "disable-all"})
        self.assertContains(self.client.get("/"), 'action="/logout/"')
        self.assertRedirects(self.client.post("/logout/"), "/")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_database_and_permission_errors_do_not_trigger_fallback(self):
        with (
            patch("wiki.catalog.explore", side_effect=OperationalError),
            self.assertRaises(OperationalError),
        ):
            self.client.get("/")
        with patch("wiki.catalog.search", side_effect=PermissionDenied):
            self.assertEqual(self.client.get(self.detail).status_code, 403)
        with patch("wiki.catalog.search", side_effect=ApiDenied):
            response = self.client.post("/api/v1/search", {}, content_type="application/json")
            self.assertEqual(response.status_code, 403)

    def test_object_responses_are_private_in_both_modes(self):
        claim = Entry.objects.get(current__attributes__condition="history", simulated=False)
        url = f"/api/v1/objects/{claim.pk}"
        for expected in (200, 404):
            if expected == 404:
                self.client.post("/plugins/", {"action": "disable-all"})
            response = self.client.get(url)
            self.assertEqual(response.status_code, expected)
            self.assertTrue(has_vary_header(response, "Cookie"))
            self.assertIn("no-store", response["Cache-Control"])
            self.assertIn("private", response["Cache-Control"])

    def test_claim_choices_exclude_unchecked_public_sources(self):
        software = Software.objects.get(pk="joplin-backup")
        source = Revision.objects.get(entry__entity=software, attributes__source_type="docs")
        source.checked_at = None
        source.save(update_fields=["checked_at"])
        choices = dict(ContributionForm(software, "claim").fields["evidence"].choices)
        self.assertTrue(choices)
        self.assertNotIn(source.pk, choices)
