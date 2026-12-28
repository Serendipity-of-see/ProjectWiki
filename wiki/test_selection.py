"""Discovery preferences are scoped to this browser and the active site registry."""

from unittest.mock import patch

from django.conf import settings
from django.core import signing
from django.test import Client, SimpleTestCase, override_settings

from .discovery import selection

URL = "/plugins/discovery/"


@override_settings(PROJECTWIKI_PLUGINS={"discovery": "wiki.catalog"})
class MethodSelectionTests(SimpleTestCase):
    def save(self, **data):
        response = self.client.post(URL, {"action": "save", **data})
        self.assertRedirects(response, "/plugins/", fetch_redirect_response=False)
        return response.cookies[selection.COOKIE]

    def current(self):
        return selection.selected(self.client.get("/plugins/").wsgi_request)

    def test_partial_overrides_retain_other_choices_and_can_follow_site_again(self):
        page = self.client.get("/plugins/")
        self.assertContains(page, "发现算法")
        self.assertNotContains(page, "wiki.discovery.")
        for key in selection.SLOTS:
            self.assertContains(page, f'<select name="{key}">')
        self.assertEqual(self.current(), {})
        cookie = self.save(retrieval="names")
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(signing.loads(cookie.value, salt=selection.COOKIE), {"retrieval": "names"})
        self.save(judgment="corroborated", statistics="off")
        self.save(judgment="")
        self.assertEqual(self.current(), {"retrieval": "names", "statistics": "off"})
        self.assertContains(self.client.get("/plugins/"), 'value="names" selected')
        self.assertNotContains(Client().get("/plugins/"), 'value="names" selected')
        self.save(action="reset", retrieval="names", statistics="off")
        self.assertEqual(self.current(), {})

    def test_retirement_and_tampering(self):
        self.save(identity="exact", classification="usage")
        methods = {**settings.PROJECTWIKI_METHODS, "identity": {}}
        with self.settings(PROJECTWIKI_METHODS=methods):
            self.assertEqual(self.current(), {"classification": "usage"})
        self.client.cookies[selection.COOKIE] = "invalid"
        self.assertEqual(self.current(), {})

    def test_unavailable_custom_function_can_be_replaced_without_exposing_its_path(self):
        methods = settings.PROJECTWIKI_METHODS.copy()
        methods["retrieval"] = {**methods["retrieval"], "local": ("站内检索", "missing.lookup")}
        with self.settings(
            PROJECTWIKI_METHODS=methods, PROJECTWIKI_METHOD_DEFAULTS={"retrieval": "local"}
        ):
            page = self.client.get("/plugins/")
            self.assertContains(page, "跟随站点（站内检索）")
            self.assertNotContains(page, "missing.lookup")
            self.save(retrieval="local")
            self.assertEqual(self.current(), {"retrieval": "local"})
            self.save(retrieval="default")
            self.assertEqual(self.current(), {"retrieval": "default"})

    def test_reject_invalid_inputs_as_a_unit(self):
        self.save(identity="exact")
        for data in (
            {},
            {"action": "unknown"},
            {"action": ["reset", "save"], "statistics": "off"},
            {"classification": ["default", "usage"]},
            {"retrieval": "wiki.discovery.retrieval.retrieve"},
            {"retrieval": "names", "other": "unknown"},
            {"action": "reset", "unknown": ""},
            {"statistics": "usage"},
        ):
            with self.subTest(data=data):
                response = self.client.post(URL, {"action": "save", **data})
                self.assertEqual(response.status_code, 400)
                self.assertNotIn(selection.COOKIE, response.cookies)
        self.assertEqual(self.current(), {"identity": "exact"})

    def test_disabled_or_incompatible_discovery_hides_and_rejects_choices(self):
        def assert_unavailable():
            self.assertNotContains(self.client.get("/plugins/"), "<summary>发现算法</summary>")
            self.assertEqual(self.current(), {})
            self.assertEqual(self.client.post(URL, {"action": "reset"}).status_code, 404)

        self.save(retrieval="names")
        with self.settings(PROJECTWIKI_PLUGINS={}):
            assert_unavailable()
        with patch("wiki.catalog.METHOD_API", 2):
            assert_unavailable()
        self.client.post("/plugins/", {"action": "disable-all"})
        assert_unavailable()

    def test_post_only_with_csrf(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.get(URL).status_code, 405)
        self.assertEqual(client.post(URL, {"action": "reset"}).status_code, 403)
        client.get("/plugins/")
        data = {"action": "reset", "csrfmiddlewaretoken": client.cookies["csrftoken"].value}
        self.assertRedirects(client.post(URL, data), "/plugins/")
