"""Exercise plugin combinations through the same browser endpoints as visitors."""

from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client, SimpleTestCase, TestCase

from . import preferences, profiles
from .samples import populate


class ProfileTests(TestCase):
    url = "/plugins/profiles/"
    detail = "/software/joplin-backup/"

    @classmethod
    def setUpTestData(cls):
        populate(User.objects.create_user("editor"), User.objects.create_user("reviewer"))

    def apply(self, profile):
        response = self.client.post(self.url, {"action": "apply", "profile": profile})
        self.assertRedirects(response, "/plugins/", fetch_redirect_response=False)

    def search(self, **params):
        return self.client.get("/", {"q": "Backup", **params})

    def test_profiles_switch_real_methods_layout_and_groups_without_rewriting_evidence(self):
        before = self.client.get("/entries/export/").json()
        self.client.post("/preferences/", {"theme": "night"})
        self.apply("developer")
        page = self.search()
        self.assertTemplateUsed(page, "wiki/layouts/grid.html")
        self.assertEqual(page.context["methods"]["classification"]["id"], "usage")
        self.assertEqual(page.context["methods"]["retrieval"]["id"], "references")
        detail = self.client.get(self.detail)
        self.assertContains(detail, "核对关系依据")
        self.assertIn("discourse.joplinapp.org", dict(detail.context["groups"]))
        self.assertEqual(Client().get("/").context["preset"], "user")

        self.apply("user")
        page = self.search()
        self.assertTemplateUsed(page, "wiki/layouts/list.html")
        self.assertEqual(page.context["prefs"]["theme"], "night")
        self.assertEqual(page.context["methods"]["classification"]["id"], "default")
        self.assertEqual(page.context["methods"]["retrieval"]["id"], "default")
        detail = self.client.get(self.detail)
        self.assertNotContains(detail, "核对关系依据")
        self.assertIn("恢复", dict(detail.context["groups"]))
        self.assertEqual(self.client.get("/entries/export/").json(), before)

    def test_query_preset_changes_only_the_view_for_this_request(self):
        self.apply("developer")
        page = self.search(preset="user")
        self.assertEqual(page.context["preset"], "user")
        self.assertEqual(page.context["methods"]["retrieval"]["id"], "references")
        self.assertTemplateUsed(page, "wiki/layouts/grid.html")
        self.assertNotContains(self.client.get(self.detail, {"preset": "user"}), "核对关系依据")
        self.assertEqual(self.search().context["preset"], "developer")
        self.assertContains(self.client.get(self.detail), "核对关系依据")

    def test_individual_overrides_are_cleared_by_site_and_defaults_remain_live(self):
        self.apply("developer")
        self.client.post("/plugins/discovery/", {"action": "save", "statistics": "off"})
        page = self.search()
        self.assertEqual(page.context["methods"]["retrieval"]["id"], "references")
        self.assertIsNone(page.context["results"][0]["counts"]["feedback"])
        self.assertContains(page, "未统计")
        self.apply("site")
        page = self.search()
        self.assertEqual(page.context["methods"]["statistics"]["id"], "default")
        self.assertEqual(page.context["methods"]["retrieval"]["id"], "default")
        self.assertEqual(page.context["prefs"]["grouping"], "default")
        defaults = {**settings.PROJECTWIKI_METHOD_DEFAULTS, "retrieval": "names"}
        with self.settings(PROJECTWIKI_METHOD_DEFAULTS=defaults):
            for profile in ("site", "user"):
                with self.subTest(profile=profile):
                    if profile == "user":
                        self.apply(profile)
                    self.assertEqual(self.search().context["methods"]["retrieval"]["id"], "names")

    def test_disable_all_and_reset_work_even_after_selecting_developer(self):
        self.apply("developer")
        self.client.post("/plugins/", {"action": "disable-all"})
        self.assertTemplateUsed(self.search(), "wiki/core/index.html")
        self.client.post("/plugins/", {"action": "reset"})
        page = self.search()
        self.assertEqual(page.context["preset"], "user")
        self.assertEqual(page.context["methods"]["retrieval"]["id"], "default")
        self.assertTemplateUsed(page, "wiki/layouts/list.html")

    def test_retired_method_and_missing_grouping_leave_sources_readable(self):
        self.apply("developer")
        plugins = dict(settings.PROJECTWIKI_PLUGINS)
        plugins.pop("grouping")
        methods = dict(settings.PROJECTWIKI_METHODS)
        methods["retrieval"] = dict(methods["retrieval"])
        methods["retrieval"].pop("references")
        with self.settings(PROJECTWIKI_PLUGINS=plugins, PROJECTWIKI_METHODS=methods):
            page = self.search()
            self.assertEqual(page.context["methods"]["retrieval"]["id"], "default")
            self.assertContains(page, "检索算法已下线")
            api = self.client.post(
                "/api/v1/search", {"q": "Backup"}, content_type="application/json"
            ).json()
            self.assertIn("检索算法已下线", " ".join(api["warnings"]))
            self.assertEqual(api["preset"], "developer")
            self.assertEqual(page.context["methods"]["classification"]["id"], "usage")
            detail = self.client.get(self.detail)
            self.assertNotIn("grouping", detail.context["plugins"])
            self.assertContains(detail, "以下逐条展示原文")
            self.assertEqual(len(detail.context["feedback"]), 2)
            for row in detail.context["feedback"]:
                self.assertContains(detail, row.title)
            settings_page = self.client.get("/plugins/")
            self.assertContains(settings_page, "profile-warning")
            warnings = " ".join(settings_page.context["profile_warnings"])
            for label in ("分组", "检索"):
                self.assertIn(label, warnings)

    def test_profile_post_is_csrf_protected_and_rejects_arbitrary_or_ambiguous_choices(self):
        client = Client(enforce_csrf_checks=True)
        data = {"action": "apply", "profile": "developer"}
        self.assertEqual(client.get(self.url).status_code, 405)
        self.assertEqual(client.post(self.url, data).status_code, 403)
        client.get("/plugins/")
        token = client.cookies["csrftoken"].value
        self.assertRedirects(client.post(self.url, data, HTTP_X_CSRFTOKEN=token), "/plugins/")
        for forged in (
            {"profile": "wiki.catalog"},
            {"profile": ["site", "user"]},
            {"action": ["apply", "apply"]},
            {"provider": "wiki.catalog"},
        ):
            with self.subTest(forged=forged):
                response = client.post(self.url, data | forged, HTTP_X_CSRFTOKEN=token)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(client.get("/").context["preset"], "developer")


class SavedProfileTests(SimpleTestCase):
    """No database access, including on the administrative page."""

    def manage(self, action, **fields):
        return self.client.post("/plugins/profiles/", {"action": action, **fields}, follow=True)

    def personal(self, page):
        return [p for p in page.context["profiles"] if p["personal"]]

    def test_round_trip_from_core_mode_and_delete_keeps_active_choices(self):
        self.manage("apply", profile="developer")
        self.client.post("/plugins/discovery/", {"action": "save", "statistics": "off"})
        self.client.post("/plugins/", {"action": "save", "enabled": ["discovery"]})
        page = self.manage("save", name="  阅读原文  ")
        (item,) = self.personal(page)
        self.assertIn(("统计", "停用"), item["summary"])
        self.assertIn(("视角", "开发参考"), item["summary"])
        self.assertTrue(item["active"])
        self.assertEqual(self.personal(Client().get("/plugins/")), [])
        self.client.post("/plugins/", {"action": "reset"})
        page = self.manage("apply", profile=item["key"])
        self.assertEqual(set(page.context["plugins"]), {"discovery"})
        self.assertEqual(page.context["profile_label"], "阅读原文")
        self.assertNotContains(page, "wiki/themes/")
        page = self.manage("delete", profile=item["key"])
        self.assertEqual(page.context["profile_label"], "自定义")
        self.assertEqual(set(page.context["plugins"]), {"discovery"})
        self.assertEqual(self.personal(page), [])
        self.assertEqual(self.manage("apply", profile=item["key"]).status_code, 400)
        self.assertEqual(self.manage("delete", profile="site").status_code, 400)

    def test_tampered_library_or_invalid_name_cannot_add_a_profile(self):
        for name in ("开发者", " ", "a" * 25, "x\ny"):
            self.assertEqual(self.personal(self.manage("save", name=name)), [])
        page = self.manage("save", name="<b>Review</b>")
        self.assertContains(page, "&lt;b&gt;Review&lt;/b&gt;")
        page = self.manage("save", name="<b>review</b>")
        self.assertEqual(len(self.personal(page)), 1)
        self.client.cookies[profiles.COOKIE] = "modified"
        self.assertEqual(self.personal(self.client.get("/plugins/")), [])

    def test_limit_and_deletion_free_a_slot_even_with_long_names(self):
        for i in range(5):
            page = self.manage("save", name="演" * 23 + str(i))
        self.assertFalse(page.context["can_save_profile"])
        page = self.manage("save", name="第六组")
        self.assertEqual(len(self.personal(page)), 5)
        self.assertNotContains(page, "第六组")
        self.manage("delete", profile=self.personal(page)[0]["key"])
        self.assertContains(self.manage("save", name="第六组"), "第六组")

    def test_registered_layout_survives_retirement_and_can_be_deleted(self):
        with patch.dict(preferences.LAYOUTS, {"compact.v1": preferences.LAYOUTS["grid"]}):
            self.client.post("/preferences/", {"layout": "compact.v1"})
            page = self.manage("save", name="紧凑")
            (item,) = self.personal(page)
            self.assertEqual(page.context["prefs"]["layout"], "compact.v1")
        page = self.client.get("/plugins/")
        self.assertIn("原布局不可用", " ".join(page.context["profile_warnings"]))
        self.assertEqual(page.context["prefs"]["layout"], "list")
        self.assertEqual(self.personal(self.manage("delete", profile=item["key"])), [])

    def test_site_can_register_an_independent_combination_without_importing_code(self):
        registered = {
            "reader": {"label": "阅读", "enabled": ["discovery"], "methods": {"statistics": "off"}},
            "unsafe": {"label": "坏配置", "enabled": ["wiki.catalog"]},
        }
        with self.settings(PROJECTWIKI_PROFILES=registered), self.assertLogs("wiki.profiles"):
            page = self.manage("apply", profile="reader")
            self.assertNotContains(page, "坏配置")
            self.assertEqual(set(page.context["plugins"]), {"discovery"})
            self.assertContains(page, 'value="off" selected')
        self.assertContains(self.client.get("/plugins/"), "该预设已下线")

    def test_retired_slot_is_reported_without_changing_active_combination(self):
        config = {
            "older": {"label": "旧预设", "enabled": ["discovery"], "methods": {"search": "names"}}
        }
        with self.settings(PROJECTWIKI_PROFILES=config):
            page = self.manage("apply", profile="older")
            self.assertFalse(page.context["profile_customized"])
            self.assertIn("算法已下线", " ".join(page.context["profile_warnings"]))
            self.assertNotContains(page, 'value="search"')
