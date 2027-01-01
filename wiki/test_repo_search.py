import json
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from .external_github import search_projects
from .import_contract import MAX_BYTES, checked


class RepoSearchTests(SimpleTestCase):
    row = dict(
        full_name="Demo/Notes",
        html_url="https://github.com/Demo/Notes",
        private=False,
        description="Notebook\nApp",
        topics=["notes"],
        language="Go",
        updated_at="2026-03-04T01:00:00Z",
    )

    def setUp(self):
        self.opener = self.enterContext(patch("wiki.repo_search.build_opener")).return_value
        self.read = self.opener.open.return_value.__enter__.return_value.read

    def response(self, rows, incomplete=False):
        self.read.return_value = json.dumps(
            dict(items=rows, incomplete_results=incomplete)
        ).encode()

    def test_only_verified_metadata(self):
        self.response(
            [
                dict(self.row, private=True),
                dict(self.row, html_url="https://example.com"),
                dict(self.row, updated_at="bad"),
                self.row,
                dict(self.row, full_name="demo/notes", html_url="https://github.com/demo/notes"),
            ]
        )
        results = search_projects("C++ 笔记", 10)
        self.assertEqual(checked(results), results)
        (lead,) = results
        self.assertEqual(lead["summary"], "Notebook App")
        self.assertEqual(lead["records"], [])
        self.assertEqual(lead["tags"], ["notes", "Go"])
        self.assertEqual(lead["updated_at"], "2026-03-04")
        req = self.opener.open.call_args.args[0]
        self.assertNotIn("Authorization", req.headers)
        self.assertEqual(
            parse_qs(urlsplit(req.full_url).query), {"q": ["C++ 笔记"], "per_page": ["10"]}
        )
        self.read.assert_called_once_with(MAX_BYTES + 1)

    def test_invalid_keywords_and_limits(self):
        for q, n in [("repo:test", 5), ("foo OR bar", 2), ("x\ny", 3), ("foo", True), ("foo", 51)]:
            with self.assertRaises(ValueError):
                search_projects(q, n)
        self.opener.open.assert_not_called()

    def test_bad_responses_not_treated_as_empty(self):
        self.response([])
        self.assertEqual(search_projects("notes", 1), [])
        for rows, incomplete in [([], True), ([self.row] * 2, False), ([{}], False)]:
            self.response(rows, incomplete)
            with self.assertRaises(ValueError):
                search_projects("notes", 1)
        self.read.return_value = b" " * (MAX_BYTES + 1)
        with self.assertRaises(ValueError):
            search_projects("notes", 1)

    def test_rate_limit_no_retry(self):
        self.opener.open.side_effect = HTTPError("private", 429, "hidden", {}, None)
        with self.assertRaisesRegex(ValueError, "受限"):
            search_projects("notes", 1)
        self.opener.open.assert_called_once()
