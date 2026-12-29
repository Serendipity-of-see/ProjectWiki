"""Issue annotations, pagination and validator isolation."""

from unittest.mock import patch

from django.test import SimpleTestCase

from .external_github import collect, validate_targets
from .import_contract import checked
from .test_adapters import ISSUE, REPO
from .test_github_incremental import error, ok

TARGET = ["Owner/Tool#28:comments"]
USER = {"type": "User", "id": 17, "login": "never-store-this"}
POST = {**ISSUE, "user": USER, "author_association": "NONE"}


def comment(number):
    return {
        "id": number,
        "body": "Feedback",
        "user": USER,
        "author_association": "NONE",
        "created_at": "2026-01-01T00:00:00Z",
        "html_url": f"{ISSUE['html_url']}#issuecomment-{number}",
        "issue_url": "https://api.github.com/repos/Owner/Tool/issues/28",
    }


class CommentTests(SimpleTestCase):
    def setUp(self):
        self.get = self.enterContext(patch("wiki.external_github.build_opener")).return_value.open

    def test_opt_in_comments_have_independent_metadata(self):
        self.get.side_effect = [ok(REPO), ok(POST), ok([comment(1)])]
        rows, _, _ = collect([*TARGET, "owner/tool#28@v2:feedback"], [], {})
        issue, reply = checked(rows)[0]["records"]
        self.assertEqual(issue["source_type"], "feedback")
        self.assertEqual((reply["source_type"], reply["version"]), ("docs", ""))
        self.assertEqual(reply["thread"]["author"], issue["thread"]["author"])
        self.assertTrue(reply["thread"]["author"])
        self.assertNotIn(USER["login"], str(rows))
        self.assertEqual(reply["thread"]["url"], issue["url"])
        self.assertEqual(reply["published_at"], "2026-01-01")
        self.assertEqual(self.get.call_count, 3)

    def test_project_and_bot_posts_cannot_be_promoted_by_target(self):
        for actor in ({"author_association": "OWNER"}, {"user": {"type": "Bot"}}):
            self.get.side_effect = [ok(REPO), ok({**POST, **actor})]
            rows, _, _ = collect(["Owner/Tool#28:feedback"], [], {})
            self.assertEqual(rows[0]["records"][0]["source_type"], "docs")

    def test_issue_identity_precedes_comment_requests(self):
        self.get.side_effect = [ok(REPO), ok({**POST, "pull_request": {}})]
        with self.assertRaises(ValueError):
            collect(TARGET, [], {})
        self.assertEqual(self.get.call_count, 2)
        for bad in ["o/t!28:comments", "o/t#1:comments@v2", "o/t!0", "o/t:comments"]:
            with self.assertRaises(ValueError):
                validate_targets([bad])

    def test_mismatched_or_empty_comments_abort_the_batch(self):
        for change in (
            {"html_url": ISSUE["html_url"]},
            {"issue_url": "https://example.org"},
            {"body": " "},
            {"id": True},
        ):
            self.get.side_effect = [ok(REPO), ok(POST), ok([{**comment(1), **change}])]
            with self.assertRaises(ValueError):
                collect(TARGET, [], {})

    def test_page_cache_does_not_hide_new_pages_or_local_edits(self):
        with patch("wiki.github_comments.PAGE_SIZE", 1):
            self.get.side_effect = [
                ok(REPO),
                ok(POST),
                ok([comment(1)], ETag="first"),
                ok([], ETag="empty"),
            ]
            rows, cache, _ = collect(TARGET, [], {})
            self.get.side_effect = [ok(REPO), ok(POST), error(), ok([comment(2)]), ok([])]
            new, _, reused = collect(TARGET, checked(rows), cache)
            self.assertEqual(reused, 1)
            self.assertEqual(len(new[0]["records"]), 3)
            self.assertTrue(self.get.call_args.args[0].full_url.endswith("&page=3"))
            rows[0]["records"][1]["text"] = "edited"
            self.get.side_effect = [ok(REPO), ok(POST), error()]
            with self.assertRaises(ValueError):
                collect(TARGET, rows, cache)
            self.assertFalse(self.get.call_args.args[0].has_header("If-none-match"))

    def test_next_link_is_not_followed_and_overflow_is_not_truncated(self):
        with patch("wiki.github_comments.MAX_PAGES", 1):
            self.get.side_effect = [
                ok(REPO),
                ok(POST),
                ok([comment(1)], Link='<https://example.org>; rel="next"'),
                ok([comment(2)]),
            ]
            with self.assertRaises(ValueError):
                collect(TARGET, [], {})
            self.assertTrue(
                self.get.call_args.args[0].full_url.startswith(
                    "https://api.github.com/repos/Owner/Tool/issues/28/comments?"
                )
            )

    def test_discussions_do_not_collide_with_issue_numbers(self):
        self.get.side_effect = [ok(REPO), ok(POST)]
        with patch("wiki.github_discussions.fetch", return_value=[]) as fetch:
            collect(["Owner/Tool!28", "Owner/Tool#28", "owner/tool!28"], [], {})
            fetch.assert_called_once_with("Owner/Tool", 28)
