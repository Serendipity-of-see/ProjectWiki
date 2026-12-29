"""Child registrations belong to the installed parent, never to form values."""

from types import SimpleNamespace
from unittest.mock import patch

from django.test import Client, RequestFactory, SimpleTestCase, override_settings

from . import children, runtime


@override_settings(PROJECTWIKI_PLUGINS={"discovery": "catalog", "workspace": "layout"})
class ChildTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.providers = {
            "catalog": SimpleNamespace(
                PLUGIN_API=1,
                search=str,
                explore=str,
                compare=str,
                CHILD_API=("INDEX_API", 2, ("build",)),
                child_sources=lambda: {"one": "index", "two": "backup"},
            ),
            "layout": SimpleNamespace(
                PLUGIN_API=1,
                presentation=str,
                CHILD_API=("STYLE_API", 1, ("style",)),
                child_sources=lambda: {"one": "theme"},
            ),
        }
        modules = {
            "index": SimpleNamespace(INDEX_API=2, build=str),
            "backup": SimpleNamespace(INDEX_API=2, build=str),
            "theme": SimpleNamespace(STYLE_API=1, style=str),
            "old": SimpleNamespace(INDEX_API=1, build=str),
            "invalid": SimpleNamespace(INDEX_API=2, build=None),
        }
        self.enterContext(
            patch("wiki.runtime.import_module", side_effect=self.providers.__getitem__)
        )
        self.load = self.enterContext(
            patch("wiki.children.import_module", side_effect=modules.__getitem__)
        )

    def test_one_load_per_request_and_parent_failure_invalidates_children(self):
        request = self.factory.get("/")
        self.assertEqual(set(children.active("discovery", request)), {"one", "two"})
        self.assertEqual(len(children.options(request)), 2)
        self.assertEqual(self.load.call_count, 3)
        del runtime.active(request)["discovery"]
        self.assertFalse(children.active("discovery", request))
        self.assertEqual(set(children.active("workspace", request)), {"one"})

    def test_bad_children_do_not_disable_valid_siblings(self):
        self.providers["catalog"].child_sources = lambda: {
            "missing": "absent",
            "old": "old",
            "broken": "invalid",
            "one": "index",
            "../path": "backup",
        }
        request = self.factory.get("/")
        with self.assertLogs("wiki.children", "WARNING"):
            self.assertEqual(set(children.active("discovery", request)), {"one"})
        self.assertEqual(
            [item["state"] for item in children.options(request)[0]["items"]],
            ["加载失败"] * 3 + ["已启用"],
        )
        self.assertNotIn("backup", [call.args[0] for call in self.load.call_args_list])

    def test_broken_registry_is_local_to_parent(self):
        self.providers["catalog"].child_sources = lambda: None
        with self.assertLogs("wiki.children", "WARNING"):
            first, second = children.options(self.factory.get("/"))
        self.assertTrue(first["failed"])
        self.assertFalse(second["failed"])

    def test_site_disables_parent_for_commands_and_browser(self):
        with self.settings(PROJECTWIKI_PLUGINS={}):
            self.assertFalse(children.active("discovery"))
            self.assertFalse(children.options(self.factory.get("/")))
            self.load.assert_not_called()

    def test_browser_choices_are_separate_by_parent_and_ignored_by_commands(self):
        data = {"parent": "discovery", "action": "save", "enabled": "two"}
        route = "/plugins/children/"
        self.assertEqual(Client(enforce_csrf_checks=True).post(route, data).status_code, 403)
        saved = self.client.post(route, data)
        self.assertEqual(saved.status_code, 302)
        self.assertTrue(saved.cookies[children.COOKIE]["httponly"])
        request = self.factory.get("/")
        request.COOKIES[children.COOKIE] = saved.cookies[children.COOKIE].value
        self.load.reset_mock()
        self.assertEqual(set(children.active("discovery", request)), {"two"})
        self.load.assert_called_once_with("backup")
        self.assertEqual(set(children.active("workspace", request)), {"one"})
        self.assertEqual(set(children.active("discovery")), {"one", "two"})
        reset = self.client.post(route, {"parent": "discovery", "action": "reset"})
        self.assertEqual(reset.cookies[children.COOKIE].value, "")

    def test_form_rejects_unknown_keys_and_disabled_parents(self):
        route = "/plugins/children/"
        self.assertEqual(self.client.get(route).status_code, 405)
        data = {"parent": "discovery", "action": "save"}
        for change in (
            {"parent": "absent"},
            {"enabled": "wiki.index"},
            {"enabled": ["one", "one"]},
            {"module": "bad"},
        ):
            self.assertEqual(self.client.post(route, data | change).status_code, 400)
        self.client.post("/plugins/", {"action": "disable-all"})
        self.assertEqual(self.client.post(route, data).status_code, 400)
