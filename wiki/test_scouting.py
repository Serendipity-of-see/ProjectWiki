"""Exercise discovery through the real command, with offline HTTP responses."""

from datetime import timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from . import collection, scouting
from . import external_github as api
from .test_adapters import REPO
from .test_github_comments import POST, comment
from .test_github_incremental import error, ok

PROJECT = "Owner/Tool"


def candidate(number=28, text="I stopped using WebDAV because of crashes."):
    return dict(
        url=f"https://github.com/{PROJECT}/issues/{number}",
        title=f"WebDAV {number}",
        text=text,
        role="participant",
        snippets=[],
        comments=1,
        updated_at="2025-01-01T00:00:00Z",
        target=f"owner/tool#{number}:comments",
    )


def command(*args):
    out = StringIO()
    call_command("discover_external", "github", *args, stdout=out)
    return out.getvalue()


class DiscoveryTests(SimpleTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(LOCAL=self.root))
        self.search = self.enterContext(patch.object(api, "discover_threads"))
        self.search.return_value = (
            [candidate(29, "WebDAV release"), candidate(), candidate()],
            ["有限范围"],
        )
        self.fetch = self.enterContext(patch("wiki.external_github.build_opener")).return_value.open
        self.save()

    def save(self, limit=1):
        scouting.configure("github", api, "scout_save", PROJECT, "WebDAV", False, limit)

    def report(self):
        return scouting.dashboard("github", api)["report"]

    def test_rank_budget_reviewable_snapshot_and_skip(self):
        self.fetch.side_effect = [ok(REPO), ok(POST), ok([comment(1)])]
        self.assertIn("放弃使用及原因", command())
        a, b = self.report()["items"]
        self.assertTrue(a["collected"])
        self.assertFalse(b["collected"])
        self.assertEqual(a["url"], candidate()["url"])
        self.assertNotIn("crashes", str(self.report()))
        self.assertEqual(self.fetch.call_count, 3)
        old = self.report()
        output = command("--preview")
        self.assertIn("复用近期完整快照", output)
        self.assertIn("拟采集", output)
        self.assertEqual(self.fetch.call_count, 3)
        self.assertEqual(old, self.report())
        self.assertEqual(
            len([r for row in api.snapshot() for r in row["records"] if r.get("thread")]), 2
        )

    def test_manual_acquisition_is_reused_without_losing_annotations(self):
        self.fetch.side_effect = [ok(REPO), ok(POST), ok([])]
        collection.refresh("github", api, ["Owner/Tool#28@v2:feedback:comments"])
        self.search.return_value = ([candidate()], [])
        self.assertIn("复用近期完整快照", command())
        self.search.return_value = ([{**candidate(), "updated_at": "2099-01-01T00:00:00Z"}], [])
        self.fetch.side_effect = [ok(REPO), ok(POST), ok([])]
        command()
        self.assertEqual(self.fetch.call_count, 6)
        record = api.snapshot()[0]["records"][0]
        self.assertEqual((record["version"], record["source_type"]), ("v2", "feedback"))

    def test_failure_in_one_thread_does_not_discard_another(self):
        self.save(2)
        self.fetch.side_effect = [ok(REPO), ok(POST), ok([]), error(503)]
        with self.assertRaises(CommandError):
            command()
        self.assertEqual(self.report()["failed"], 1)
        self.assertTrue(self.report()["items"][0]["collected"])
        self.assertIn(candidate()["url"], str(api.snapshot()))

    def test_broken_ranking_and_cross_repo_fail_before_fetch(self):
        with (
            self.settings(PROJECTWIKI_THREAD_RANKING="wiki.test_scouting.candidate"),
            self.assertRaises(CommandError),
        ):
            command()
        self.search.return_value = ([{**candidate(), "target": "owner/other#28:comments"}], [])
        with self.assertRaises(CommandError):
            command()
        self.fetch.assert_not_called()

    def test_initially_empty_adapter_and_failure_cooldown(self):
        with patch.object(api, "snapshot", return_value=[]):
            self.fetch.side_effect = [error(503)]
            with self.assertRaises(CommandError):
                command()
            output = command("--preview")
            self.assertIn("近期失败", output)
            self.assertIn("拟采集 · WebDAV 29", output)
            self.assertEqual(self.fetch.call_count, 1)

    def test_pause_and_temporary_preview_are_independent(self):
        scouting.configure("github", api, "scout_pause")
        with self.assertRaises(CommandError):
            command()
        self.search.assert_not_called()
        self.assertIn("拟采集", command(PROJECT, "--query", "WebDAV", "--limit", "1", "--preview"))
        self.assertFalse(self.report())
        self.fetch.assert_not_called()

    @override_settings(PROJECTWIKI_PLUGINS={})
    def test_disabled_source(self):
        with self.assertRaises(CommandError):
            command()
        self.search.assert_not_called()

    def test_clock_skew_and_old_data_require_rechecking(self):
        now = timezone.now()
        for last in (now - timedelta(days=8), now + timedelta(days=1)):
            self.assertFalse(scouting._fresh(last.isoformat(), candidate()["updated_at"], now))
