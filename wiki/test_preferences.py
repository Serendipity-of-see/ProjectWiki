"""Public presentation preferences must never change the underlying evidence."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import signing
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .preferences import COOKIE, GROUPERS, LAYOUTS, THEMES
from .samples import populate


class PreferenceTests(TestCase):
    defaults = {"theme": "paper", "layout": "list", "grouping": "default"}
    detail = "/software/joplin-backup/"

    @classmethod
    def setUpTestData(cls):
        cls.editor = User.objects.create_user("editor")
        cls.reviewer = User.objects.create_user("reviewer")
        populate(cls.editor, cls.reviewer)

    def update(self, **data):
        return self.client.post(reverse("preferences"), data, HTTP_ACCEPT="application/json")

    def test_anonymous_partial_updates_and_reset(self):
        self.assertEqual(self.client.get("/").context["prefs"], self.defaults)
        first = self.update(theme="slate", layout="grid")
        self.assertEqual(first.json(), {**self.defaults, "theme": "slate", "layout": "grid"})
        self.assertTrue(first.cookies[COOKIE]["httponly"])
        self.assertEqual(first.cookies[COOKIE]["samesite"], "Lax")
        changed = self.update(grouping="feature")
        expected = {"theme": "slate", "layout": "grid", "grouping": "feature"}
        self.assertEqual(changed.json(), expected)
        page = self.client.get("/").context
        self.assertEqual(page["prefs"], expected)
        self.assertEqual(page["theme_css"], "wiki/themes/slate.css")
        self.assertEqual(page["layout_template"], "wiki/layouts/grid.html")
        self.assertEqual([item["label"] for item in page["themes"]], ["纸白", "雾蓝", "石墨夜"])
        self.assertEqual([item["label"] for item in page["layouts"]], ["列表", "卡片"])
        self.assertEqual(
            [item["key"] for item in page["groupers"]], ["default", "source", "feature", "off"]
        )
        reset = self.update(reset="1", **expected)
        self.assertEqual(reset.json(), self.defaults)
        self.assertEqual(reset.cookies[COOKIE]["max-age"], 0)
        self.assertEqual(self.client.get("/").context["prefs"], self.defaults)

    def test_preferences_are_isolated_per_browser(self):
        self.client.force_login(self.editor)
        other = Client()
        other.force_login(self.reviewer)
        self.update(theme="night", grouping="off")
        other.post("/preferences/", {"layout": "grid"})
        self.assertEqual(other.get("/").context["prefs"], {**self.defaults, "layout": "grid"})
        self.assertEqual(
            self.client.get("/").context["prefs"],
            {**self.defaults, "theme": "night", "grouping": "off"},
        )
        self.assertEqual(Client().get("/").context["prefs"], self.defaults)

    def test_invalid_or_ambiguous_options_do_not_update_any_field(self):
        self.update(theme="night")
        for data in (
            {},
            {"theme": "wiki/themes/paper.css"},
            {"layout": "../base.html", "theme": "paper"},
            {"grouping": "wiki.grouping.by_feature"},
            {"layout": ["grid", "list"]},
            {"template": "wiki/layouts/grid.html"},
            {"theme": "paper", "css": SimpleUploadedFile("theme.css", b"body{}")},
            {"reset": "false"},
        ):
            with self.subTest(data=data):
                response = self.update(**data)
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(COOKIE, response.cookies)
        self.assertEqual(self.client.get("/").context["prefs"]["theme"], "night")

    def test_tampered_and_retired_choices_fall_back(self):
        self.client.cookies[COOKIE] = "invalid"
        self.assertEqual(self.client.get("/").context["prefs"], self.defaults)
        self.client.cookies[COOKIE] = signing.dumps(
            {"theme": "retired", "layout": "grid", "grouping": "wiki.missing.plugin"}, salt=COOKIE
        )
        page = self.client.get(self.detail).context
        self.assertEqual(page["prefs"], {**self.defaults, "layout": "grid"})
        self.assertEqual(page["theme_css"], "wiki/themes/paper.css")

    @override_settings(FEEDBACK_GROUPER="")
    def test_maintainers_can_register_options_without_changing_the_endpoint(self):
        custom = {"theme": "light", "layout": "compact", "grouping": "topics"}
        with (
            patch.dict(THEMES, light=THEMES["paper"]),
            patch.dict(LAYOUTS, compact=LAYOUTS["list"]),
            patch.dict(GROUPERS, topics=GROUPERS["feature"]),
        ):
            self.assertEqual(self.update(**custom).json(), custom)
            page = self.client.get(self.detail).context
            self.assertEqual(page["theme_css"], "wiki/themes/paper.css")
            self.assertEqual(page["layout_template"], "wiki/layouts/list.html")
            self.assertIn("恢复", dict(page["groups"]))
        fallback = self.client.get(self.detail).context
        self.assertEqual(fallback["prefs"], self.defaults)
        self.assertIn("全部反馈", dict(fallback["groups"]))

    def test_post_only_and_csrf(self):
        client = Client(enforce_csrf_checks=True)
        url = reverse("preferences")
        self.assertEqual(client.get(url).status_code, 405)
        self.assertEqual(client.post(url, {"theme": "night"}).status_code, 403)
        client.get("/login/")
        token = client.cookies["csrftoken"].value
        response = client.post(url, {"layout": "grid"}, HTTP_X_CSRFTOKEN=token)
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def test_redirect_preserves_local_filters_and_rejects_external_next(self):
        target = self.detail + "?must=history&must=monthly#feedback"
        for url, expected in (
            (target, target),
            ("https://example.org/", "/"),
            ("//example.org/", "/"),
            (r"/\example.org/", "/"),
            ("javascript:alert(1)", "/"),
        ):
            with self.subTest(url=url):
                response = self.client.post("/preferences/", {"layout": "list", "next": url})
                self.assertRedirects(response, expected, fetch_redirect_response=False)

    @override_settings(FEEDBACK_GROUPER="wiki.grouping.by_feature")
    def test_grouping_follows_site_until_overridden_and_preserves_evidence(self):
        initial = self.client.get(self.detail).context
        self.assertIn("恢复", dict(initial["groups"]))
        evidence = {
            (row.pk, row.entry_id, row.number, row.status, row.url) for row in initial["feedback"]
        }
        self.assertEqual(len(evidence), 2)
        for choice, label in (
            ("source", "discourse.joplinapp.org"),
            ("off", "全部反馈"),
            ("feature", "恢复"),
            ("default", "恢复"),
        ):
            with self.subTest(choice=choice):
                self.update(grouping=choice)
                page = self.client.get(self.detail).context
                self.assertIn(label, dict(page["groups"]))
                self.assertEqual(page["item"], initial["item"])
                self.assertEqual(len(page["feedback"]), len(evidence))
                self.assertEqual(
                    {
                        (row.pk, row.entry_id, row.number, row.status, row.url)
                        for _, rows in page["groups"]
                        for row in rows
                    },
                    evidence,
                )
        with self.settings(FEEDBACK_GROUPER=""):
            self.assertIn("全部反馈", dict(self.client.get(self.detail).context["groups"]))
