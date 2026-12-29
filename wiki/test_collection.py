"""Exercise the command boundary against isolated local snapshots and HTTP doubles."""

import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from . import collection, external_catalog, external_github
from .test_adapters import ISSUE, REPO
from .test_github_comments import POST, comment
from .test_github_incremental import error, ok

FIRST = {"name": "Tool", "summary": "Original", "url": "https://example.org/tool"}
OTHER = {"name": "Other", "summary": "Keep me", "url": "https://example.org/other"}


def command(*args):
    return call_command(*args, stdout=StringIO())


class CollectionTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(LOCAL=self.root, DEMO=True))
        self.input = self.root / "private-catalog.json"
        self.snapshot = self.root / "external-catalog.json"

    def seed(self):
        self.input.write_text(json.dumps([FIRST, OTHER]), encoding="utf8")
        command("refresh_external", "catalog", str(self.input))
        command("source_plan", "catalog", "set", str(self.input))

    def test_saved_plan_previews_then_merges_without_losing_other_projects(self):
        self.seed()
        self.input.write_text(json.dumps([{**FIRST, "summary": "Changed"}]), encoding="utf8")
        before = self.snapshot.read_bytes()
        state = collection.status("catalog")
        command("refresh_external", "catalog", "--dry-run")
        self.assertEqual(self.snapshot.read_bytes(), before)
        self.assertEqual(collection.status("catalog"), state)
        command("refresh_external", "catalog")
        self.assertEqual(
            [r["summary"] for r in external_catalog.snapshot()], ["Changed", "Keep me"]
        )
        event = collection.status("catalog")["history"][0]
        self.assertEqual((event["changed"], event["removed"], event["unchanged"]), (1, 0, 0))
        with patch.object(Path, "replace", autospec=True, side_effect=Path.replace) as replace:
            command("refresh_external", "catalog", str(self.input), "--incremental")
        self.assertNotIn(self.snapshot, [call.args[1] for call in replace.call_args_list])
        self.assertEqual(collection.status("catalog")["history"][0]["unchanged"], 1)
        command("refresh_external", "catalog", str(self.input))
        self.assertEqual(collection.status("catalog")["history"][0]["removed"], 1)
        self.assertEqual(len(external_catalog.snapshot()), 1)

    def test_explicit_repair_with_missing_required_fields_and_broken_cache(self):
        self.seed()
        self.snapshot.write_text("[{}]", encoding="utf8")
        (self.root / "demo-collection-catalog.json").write_text("{", encoding="utf8")
        with self.assertLogs("wiki.collection", "WARNING"), self.assertRaises(CommandError):
            command("refresh_external", "catalog")
        self.assertEqual(self.snapshot.read_text(encoding="utf8"), "[{}]")
        command("refresh_external", "catalog", str(self.input))
        self.assertEqual(len(external_catalog.snapshot()), 2)

    def test_only_complete_threads_retire_missing_comments(self):
        with patch("wiki.external_github.build_opener") as opener:
            get = opener.return_value.open
            get.side_effect = [ok(REPO), ok(POST), ok([comment(1)])]
            command("refresh_external", "github", "owner/tool#28:comments")
            get.side_effect = [ok(REPO), ok(POST)]
            command("refresh_external", "github", "owner/tool#28", "--incremental")
            self.assertEqual(len(external_github.snapshot()[0]["records"]), 2)
            get.side_effect = [ok(REPO), ok(POST), ok([])]
            command("refresh_external", "github", "owner/tool#28:comments", "--incremental")
            self.assertEqual(len(external_github.snapshot()[0]["records"]), 1)
            self.assertEqual(collection.status("github")["history"][0]["removed"], 1)

    def test_pause_resume_clear_and_concurrent_change(self):
        self.seed()
        self.assertNotIn(str(self.input), command("source_plan", "catalog", "show"))
        with collection.exclusive("catalog"), self.assertRaises(CommandError):
            command("source_plan", "catalog", "pause")
        self.assertFalse(collection.plan("catalog")["paused"])
        command("source_plan", "catalog", "pause")
        self.assertTrue(collection.plan("catalog")["paused"])
        with self.assertRaises(CommandError):
            command("refresh_external", "catalog")
        command("source_plan", "catalog", "resume")
        command("refresh_external", "catalog")
        before = self.snapshot.read_bytes()
        command("source_plan", "catalog", "clear")
        self.assertEqual(collection.plan("catalog")["targets"], [])
        with self.assertRaises(CommandError):
            command("refresh_external", "catalog")
        self.assertEqual(self.snapshot.read_bytes(), before)

    def test_failed_batches_preserve_snapshot_and_limit_history_without_paths(self):
        self.seed()
        before = self.snapshot.read_bytes()
        self.input.unlink()
        for _ in range(11):
            with self.assertRaises(CommandError):
                command("refresh_external", "catalog")
        self.assertEqual(self.snapshot.read_bytes(), before)
        history = collection.status("catalog")["history"]
        self.assertEqual(len(history), 10)
        self.assertFalse(any(event["ok"] for event in history))
        self.assertNotIn(self.input.name, str(history))

    def test_only_full_replacement_can_recover_corrupt_snapshot(self):
        self.seed()
        self.snapshot.write_bytes(b"[")
        with self.assertRaises(CommandError):
            command("refresh_external", "catalog")
        self.assertEqual(self.snapshot.read_bytes(), b"[")
        command("refresh_external", "catalog", str(self.input))
        self.assertEqual(len(external_catalog.snapshot()), 2)

    @patch("wiki.external_github.build_opener")
    def test_github_plan_reuses_both_endpoints_only_for_matching_snapshot(self, factory):
        fetch = factory.return_value.open
        fetch.side_effect = [
            ok(REPO, ETag='"repo"'),
            ok(ISSUE, ETag='"issue"'),
            error(),
            error(),
            ok(REPO),
            ok(ISSUE),
        ]
        command("source_plan", "github", "set", "Owner/Tool#28@v1:feedback")
        factory.assert_not_called()
        command("refresh_external", "github")
        rows = external_github.snapshot()
        command("refresh_external", "github")
        self.assertEqual(external_github.snapshot(), rows)
        event = collection.status("github")["history"][0]
        self.assertEqual((event["reused"], event["unchanged"]), (2, 2))
        rows[0]["summary"] = "Local change"
        (self.root / "external-github.json").write_text(json.dumps(rows), encoding="utf8")
        command("refresh_external", "github")
        headers = [call.args[0].get_header("If-none-match") for call in fetch.call_args_list]
        self.assertEqual(headers, [None, None, '"repo"', '"issue"', None, None])
