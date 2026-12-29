"""Source adapters return reviewable data without writing to the database."""

import json
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from . import external_catalog, external_github

REPO = {"full_name": "Owner/Tool", "private": False, "archived": False}
ISSUE = {
    "number": 28,
    "title": "Sync failed",
    "body": "First line\nSecond line",
    "created_at": "2025-02-01T14:30:00Z",
    "html_url": "https://github.com/Owner/Tool/issues/28",
}


def replies(*items):
    return [BytesIO(json.dumps(item).encode()) for item in items]


class AdapterTests(SimpleTestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.local = Path(root.name)
        self.enterContext(self.settings(LOCAL=self.local))

    def test_issue_lookup_merges_repo_and_repeated_issue(self):
        with patch("wiki.external_github.build_opener") as factory:
            fetch = factory.return_value.open
            fetch.side_effect = replies(REPO, ISSUE)
            call_command(
                "refresh_external",
                "github",
                "owner/tool",
                "owner/tool#28",
                "Owner/Tool#28@V1.2",
                "owner/tool#28:feedback",
                "owner/tool#28",
                stdout=StringIO(),
            )
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(
            fetch.call_args.args[0].full_url, "https://api.github.com/repos/Owner/Tool/issues/28"
        )
        (row,) = external_github.snapshot()
        (record,) = row["records"]
        self.assertEqual(record["source_type"], "feedback")
        self.assertEqual(record["text"], ISSUE["body"])
        self.assertEqual(record["url"], ISSUE["html_url"])
        self.assertEqual(record["published_at"], "2025-02-01")
        self.assertEqual(record["version"], "V1.2")

    def test_issue_unknown_version_is_not_guessed(self):
        with patch("wiki.external_github.build_opener") as factory:
            factory.return_value.open.side_effect = replies(
                REPO, {**ISSUE, "body": "v2.4 with v1.9"}
            )
            (row,) = external_github.refresh(["Owner/Tool#28"])
            self.assertEqual(row["records"][0]["version"], "")
            self.assertEqual(row["records"][0]["source_type"], "docs")

    def test_only_explicit_feedback_marker_classifies_an_issue(self):
        for suffix, expected in (
            ("@1", "docs"),
            (":feedback", "feedback"),
            ("@1:feedback", "feedback"),
        ):
            with self.subTest(suffix=suffix), patch("wiki.external_github.build_opener") as factory:
                factory.return_value.open.side_effect = replies(REPO, ISSUE)
                (row,) = external_github.refresh(["owner/tool#28" + suffix])
                (record,) = row["records"]
                self.assertEqual(record["source_type"], expected)
                self.assertEqual(record["version"], "1" if suffix.startswith("@") else "")

    def test_wrong_issue_or_pr_preserves_snapshot(self):
        path = self.local / "external-github.json"
        path.write_text("[]", encoding="utf8")
        with patch("wiki.external_github.build_opener") as factory:
            for changes in (
                {"pull_request": {}},
                {"html_url": "https://example.org/28"},
                {"number": 29},
                {"body": None},
            ):
                factory.return_value.open.side_effect = replies(REPO, {**ISSUE, **changes})
                factory.return_value.open.reset_mock()
                with self.assertRaises(CommandError):
                    call_command("refresh_external", "github", "Owner/Tool#28")
                self.assertEqual(factory.return_value.open.call_count, 2)
                self.assertEqual(external_github.snapshot(), [])

    def test_malformed_input_and_disabled_parent_do_not_fetch(self):
        with patch("wiki.external_github.build_opener") as factory:
            for bad in (
                "#0",
                "#../28",
                "#28@",
                "#28@a#x",
                "#28@2",
                "#28@2:feedback",
                ":feedback",
                "#28:feedback@1",
                "#28:unknown",
            ):
                with self.assertRaises(ValueError):
                    external_github.refresh(["o/t#28@1", "o/t" + bad])
            with self.settings(PROJECTWIKI_PLUGINS={}), self.assertRaises(CommandError):
                call_command("refresh_external", "github", "owner/tool#28")
            factory.assert_not_called()

    def test_catalog_supports_records_but_cannot_publish_or_set_review_state(self):
        record = {"title": "Report", "text": "Example", "url": "https://example.org/post"}
        row = {"name": "App", "summary": "Tool", "url": "https://example.org/"}
        path = self.local / "input.json"

        def load(item):
            path.write_text(json.dumps([{**row, "records": [item]}]), encoding="utf8")
            call_command("refresh_external", "catalog", str(path), stdout=StringIO())

        load(record)
        for extra in ({"status": "accepted"}, {"source_type": "claim"}, {"url": "file:///x"}):
            with self.assertRaises(CommandError):
                load({**record, **extra})
        self.assertEqual(external_catalog.snapshot()[0]["records"][0]["url"], record["url"])
