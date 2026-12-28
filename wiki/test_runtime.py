"""Browser plugin choices must respect site policy and keep public data intact."""

from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase

from . import catalog
from .models import Entry
from .samples import populate

# A replacement installed only through this test's Django settings.
PLUGIN_API = 1
compare = catalog.compare


def search(**params):
    return catalog.search(**(params | {"q": "Syncthing"}))


def explore(**params):
    return catalog.explore(**(params | {"q": "Syncthing"}))


class PluginRuntimeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        populate(User.objects.create_user("editor"), User.objects.create_user("reviewer"))
        claim = Entry.objects.get(current__attributes__condition="history", simulated=False)
        cls.claim_url = f"/api/v1/objects/{claim.pk}"

    def switch(self, *enabled, action="save"):
        response = self.client.post("/plugins/", {"action": action, "enabled": enabled})
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    def search(self, **params):
        response = self.client.post("/api/v1/search", params, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def test_disable_all_bypasses_plugins_and_reset_restores_same_data(self):
        before = self.client.get(self.claim_url)
        self.assertEqual(before.status_code, 200)
        records = self.client.get("/entries/export/").json()["results"]
        self.assertEqual({row["kind"] for row in records}, {"software", "source"})
        self.switch(action="disable-all")
        with (
            patch("wiki.catalog.search") as search,
            patch("wiki.catalog.explore") as explore,
            patch("wiki.grouping.groups") as groups,
        ):
            page = self.client.get("/", {"q": "Joplin", "must": "history"})
            self.assertContains(page, "Joplin Backup")
            self.assertNotContains(page, "wiki/themes/")
            self.assertNotContains(page, 'name="must"')
            result = self.search(q="Joplin")
            self.assertEqual(result["mode"], "basic")
            self.assertEqual({row["kind"] for row in result["results"]}, {"software", "source"})
            self.assertNotIn("relations", result)
            filtered = self.search(q="Joplin", must=["history"])
            self.assertEqual(filtered["mode"], "basic")
            self.assertEqual(filtered["unapplied"], ["must"])
            self.assertEqual(filtered["results"], result["results"])
            self.assertEqual(self.client.get(self.claim_url).status_code, 404)
            self.assertEqual(self.client.get("/entries/export/").json()["results"], records)
            self.client.get("/software/joplin-backup/")
            search.assert_not_called()
            explore.assert_not_called()
            groups.assert_not_called()
        self.assertEqual(Client().get(self.claim_url).json(), before.json())
        self.switch(action="reset")
        self.assertEqual(self.client.get(self.claim_url).json(), before.json())

    def test_basic_query_does_not_change_browser_plugins(self):
        with patch("wiki.catalog.search") as provider:
            result = self.search(mode="basic", q="Joplin")
            self.assertEqual(result["mode"], "basic")
            provider.assert_not_called()
        self.assertEqual(self.client.get(self.claim_url + "?mode=basic").status_code, 404)
        self.assertEqual(self.client.get(self.claim_url).status_code, 200)

    def test_site_policy_overrides_saved_choices(self):
        self.switch("discovery", "workspace")
        self.assertContains(self.client.get("/"), "wiki/themes/")
        self.assertEqual(self.client.get(self.claim_url).status_code, 200)
        for plugins in ({}, ()):
            with self.subTest(plugins=plugins), self.settings(PROJECTWIKI_PLUGINS=plugins):
                self.assertEqual(self.search(q="Joplin")["mode"], "basic")
                self.assertNotContains(self.client.get("/"), "wiki/themes/")
                self.assertEqual(self.client.get(self.claim_url).status_code, 404)

    def test_missing_discovery_disables_dependent_grouping(self):
        plugins = {"discovery": "wiki.missing_plugin", "grouping": "wiki.grouping"}
        with self.settings(PROJECTWIKI_PLUGINS=plugins), self.assertLogs("wiki.runtime", "WARNING"):
            self.assertEqual(self.client.get("/").context["plugins"], {})
            self.assertEqual(self.search(q="Joplin")["mode"], "basic")

    @patch("wiki.catalog.search")
    def test_empty_selection_or_grouping_without_discovery_stays_basic(self, search):
        for selection in ((), ("grouping",), ("workspace",)):
            with self.subTest(selection=selection), patch("wiki.catalog.explore") as explore:
                self.switch(*selection)
                page = self.client.get("/")
                self.assertContains(page, "基础词条")
                self.assertNotIn("grouping", page.context["plugins"])
                self.assertEqual(b"wiki/themes/" in page.content, "workspace" in selection)
                self.assertEqual(self.search(q="Joplin")["mode"], "basic")
                explore.assert_not_called()
                search.assert_not_called()

    def test_discovery_alone_applies_conditions_without_theme_or_grouping(self):
        self.switch("discovery")
        self.assertNotContains(self.client.get("/"), "wiki/themes/")
        result = self.search(candidates=["joplin-backup"], must=["history"])
        self.assertEqual(result["results"][0]["status"], "fail")
        with patch("wiki.grouping.groups") as groups:
            self.assertContains(self.client.get("/software/joplin-backup/"), "Joplin Backup")
            groups.assert_not_called()

    def test_site_can_replace_a_provider_without_rewriting_public_records(self):
        before = self.client.get("/entries/export/").json()
        with self.settings(PROJECTWIKI_PLUGINS={"discovery": __name__}):
            self.assertEqual(self.client.get("/").context["total"], 2)
            self.assertEqual(
                {row["slug"] for row in self.search()["results"]}, {"syncthing", "syncthing-fork"}
            )
            self.assertEqual(self.client.get("/entries/export/").json(), before)
        self.assertEqual(self.client.get("/").context["total"], 6)

    def test_post_requires_csrf_and_rejects_unknown_plugins(self):
        client = Client(enforce_csrf_checks=True)
        data = {"action": "disable-all"}
        self.assertEqual(client.post("/plugins/", data).status_code, 403)
        self.assertContains(client.get("/plugins/"), 'name="csrfmiddlewaretoken"')
        token = client.cookies["csrftoken"].value
        response = client.post("/plugins/", data, HTTP_X_CSRFTOKEN=token)
        self.assertRedirects(response, "/")
        invalid = {"action": "save", "enabled": ["discovery", "wiki.missing_plugin"]}
        rejected = client.post("/plugins/", invalid, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(client.get(self.claim_url).status_code, 404)
