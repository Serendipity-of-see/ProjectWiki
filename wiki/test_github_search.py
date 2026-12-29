"""Keep public discovery bounded and separate from the trusted import path."""

import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from .github_search import search, validate
from .import_contract import MAX_BYTES

REPO = "Owner/Tool"
STAMP = "2025-09-09T00:00:00Z"
ISSUE = {
    "number": 3,
    "title": "WebDAV sync",
    "body": "I used WebDAV.",
    "updated_at": STAMP,
    "html_url": "https://github.com/Owner/Tool/issues/3",
    "repository_url": "https://api.github.com/repos/Owner/Tool",
    "comments": 1,
    "author_association": "NONE",
    "user": {"type": "User", "id": 3, "login": "hidden-login"},
    "text_matches": [
        {"object_type": "Issue", "property": "body", "fragment": "already present"},
        {"object_type": "IssueComment", "property": "body", "fragment": "I stopped using WebDAV."},
    ],
}


def result(*items, incomplete=False):
    return BytesIO(
        json.dumps(
            {"total_count": len(items), "incomplete_results": incomplete, "items": items}
        ).encode()
    )


class SearchTests(SimpleTestCase):
    def setUp(self):
        self.open = self.enterContext(patch("wiki.github_search.build_opener")).return_value.open

    def test_scoped_keywords_comments_and_deduplication(self):
        self.open.return_value = result(ISSUE, ISSUE, incomplete=True)
        (item,), warnings = search(REPO, "WebDAV 同步")
        self.assertEqual(item["target"], "owner/tool#3:comments")
        self.assertEqual(item["role"], "participant")
        self.assertEqual(item["snippets"], ["I stopped using WebDAV."])
        self.assertNotIn("hidden-login", str(item))
        self.assertTrue(warnings)
        request = self.open.call_args.args[0]
        query = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(
            query["q"], ["is:issue repo:owner/tool in:title,body,comments WebDAV 同步"]
        )
        self.assertNotIn("Authorization", request.headers)
        self.open.assert_called_once()

    def test_invalid_scope_or_operator_never_sent(self):
        self.assertIsNone(validate(REPO, "C++ Windows 11"))
        for query in ("", "x repo:org/other", "x OR admin", "x -term", "x\nq", "not x", "a" * 101):
            with self.subTest(query=query), self.assertRaises(ValueError):
                search(REPO, query)
        for project in ("http://example.org/x", "o/..", "owner/repo!9", None):
            with self.assertRaises(ValueError):
                search(project, "WebDAV")
        self.open.assert_not_called()

    def test_mismatched_or_uncollectible_items_do_not_enter_candidates(self):
        self.open.return_value = result(
            *[
                {**ISSUE, **extra}
                for extra in (
                    {"number": 1},
                    {"repository_url": "https://api.github.com/repos/team/wrong"},
                    {"pull_request": {}},
                    {"body": "a" * 10001},
                    {"comments": 181},
                    {"updated_at": "invalid"},
                )
            ]
        )
        rows, warnings = search(REPO, "WebDAV")
        self.assertFalse(rows)
        self.assertTrue(warnings)

    def test_optional_discussions_only_public_and_non_minimized(self):
        self.open.return_value = result(ISSUE)
        discussion = {
            "repository": {"visibility": "PUBLIC", "nameWithOwner": REPO},
            "url": "https://github.com/Owner/Tool/discussions/3",
            "number": 3,
            "title": "Setup",
            "body": "Help",
            "author": None,
            "authorAssociation": "NONE",
            "updatedAt": STAMP,
            "comments": {
                "totalCount": 3,
                "nodes": [
                    {"body": "WebDAV setup", "isMinimized": False},
                    {"body": "WebDAV hidden", "isMinimized": True},
                    {"body": "unrelated", "isMinimized": False},
                ],
            },
        }
        private = {
            **discussion,
            "repository": {"visibility": "PRIVATE", "nameWithOwner": REPO},
            "body": "secret",
        }
        page = {"search": {"discussionCount": 2, "nodes": [private, discussion]}}
        with patch("wiki.github_discussions._request", return_value=page):
            rows, warnings = search(REPO, "WebDAV", discussions=True)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["target"], "owner/tool!3")
        self.assertEqual(rows[-1]["snippets"], ["WebDAV setup"])
        self.assertTrue(warnings)
        self.assertNotIn("secret", str(rows))

    def test_no_token_keeps_issue_results(self):
        self.open.return_value = result(ISSUE)
        with patch.dict("os.environ", {"PROJECTWIKI_GITHUB_TOKEN": ""}):
            rows, warnings = search(REPO, "WebDAV", discussions=True)
        self.assertEqual(len(rows), 1)
        self.assertIn("PROJECTWIKI_GITHUB_TOKEN", warnings[0])

    def test_limit_and_invalid_response_do_not_expose_remote_body(self):
        self.open.side_effect = [
            HTTPError("https://api.github.com", 403, "secret", {}, BytesIO()),
            BytesIO(b"secret"),
            BytesIO(b"a" * (MAX_BYTES + 1)),
        ]
        for _ in range(3):
            with self.assertRaises(ValueError) as failure:
                search(REPO, "WebDAV")
            self.assertNotIn("secret", str(failure.exception))
