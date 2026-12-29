import json
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from .discovery.types import Product
from .external import discover


class ExternalTests(SimpleTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.local = Path(folder.name)
        self.enterContext(self.settings(LOCAL=self.local))

    def command(self, key, *args):
        return call_command("refresh_external", key, *args, stdout=StringIO())

    def test_examples_are_offline_and_never_match_by_name(self):
        products = (
            Product("folder", homepage="https://foldersync.io/"),
            Product("different", name="Obsidian Sync"),
        )
        with patch("wiki.external_github.build_opener") as network:
            rows = discover("安卓手机和电脑怎么同步笔记", products)
            network.assert_not_called()
        self.assertEqual(len(rows), 4)
        self.assertEqual({row["origin"] for row in rows}, {"github", "catalog"})
        self.assertEqual([r["slug"] for r in rows if r["slug"]], ["folder"])
        self.assertFalse(discover("unlikely-no-match", products))
        self.assertEqual(len(discover("vrtmrz/obsidian-livesync", products)), 1)

    def test_repository_aliases_merge_before_retrieval(self):
        row = {
            "name": "other",
            "summary": "additional",
            "url": "https://github.com/VRTMRZ/obsidian-livesync.git/",
            "tags": ["资料交接"],
        }
        with patch("wiki.external_catalog.snapshot", return_value=[row]):
            (lead,) = discover("资料交接", (Product("known", homepage=row["url"]),))
            self.assertEqual(lead["origin"], "github")
            self.assertEqual(lead["slug"], "known")

    def test_source_isolation_and_empty_registry(self):
        with self.settings(PROJECTWIKI_EXTERNAL_SOURCES={}):
            self.assertFalse(discover("同步", ()))
        with (
            self.settings(
                PROJECTWIKI_EXTERNAL_SOURCES={
                    "broken": "wiki.external",
                    "catalog": "wiki.external_catalog",
                }
            ),
            self.assertLogs("wiki.external", "WARNING"),
        ):
            self.assertEqual(len(discover("同步", ())), 2)

    def test_catalog_validation_and_atomic_replacement(self):
        path = self.local / "catalog.json"
        row = {"name": "Subtitle Tool", "url": "https://example.org/tool", "summary": "字幕校对"}
        path.write_text(json.dumps([row, row]), encoding="utf8")
        self.command("catalog", str(path))
        for bad in (
            {"url": "javascript:invalid"},
            {"url": "https://user:password@example.org"},
            {"slug": "pretend"},
            {"tags": "invalid"},
            {"updated_at": "unknown"},
        ):
            path.write_text(json.dumps([row, {**row, **bad}]), encoding="utf8")
            with self.assertRaises(CommandError):
                self.command("catalog", str(path))
        (result,) = discover("字幕校对", ())
        self.assertEqual(result["url"], row["url"])
        self.assertFalse(result["slug"])

    def test_github_refresh_only_known_endpoint_and_public_identity(self):
        data = {
            "full_name": "Person/Tool",
            "description": "Sync via cloud",
            "private": False,
            "archived": True,
        }
        with patch("wiki.external_github.build_opener") as opener:
            for bad in ("../wiki", "foo/..", "https://example.org", "name/repo?param=1"):
                with self.assertRaises(CommandError):
                    self.command("github", bad)
            opener.assert_not_called()
            fetch = opener.return_value.open
            fetch.return_value = BytesIO(json.dumps(data).encode())
            self.command("github", "person/tool")
            req = fetch.call_args.args[0]
            self.assertEqual(req.full_url, "https://api.github.com/repos/person/tool")
            self.assertNotIn("Authorization", req.headers)
            for bad in ({"private": True}, {"full_name": "Person/Another"}):
                fetch.return_value = BytesIO(json.dumps({**data, **bad}).encode())
                with self.assertRaises(CommandError):
                    self.command("github", "person/tool")
        (result,) = discover("person/tool", ())
        self.assertEqual(result["url"], "https://github.com/Person/Tool")
        self.assertIn("已归档", result["summary"])
