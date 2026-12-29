"""Conditional reads never reuse another resource or skip a requested issue."""

import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.test import SimpleTestCase

from .external_github import collect, validate_targets
from .import_contract import checked
from .test_adapters import ISSUE, REPO

TARGET = ["Owner/Tool#28"]
DATE = "Tue, 01 Apr 2025 12:00:00 GMT"


def ok(data, **headers):
    stream = BytesIO(json.dumps(data).encode())
    stream.headers = headers
    return stream


def error(code=304):
    return HTTPError("https://api.github.com", code, "test", {}, BytesIO())


class GithubIncrementalTests(SimpleTestCase):
    def setUp(self):
        self.factory = self.enterContext(patch("wiki.external_github.build_opener"))
        self.fetch = self.factory.return_value.open

    def prime(self):
        self.fetch.side_effect = [ok(REPO, ETag='W/"repo"'), ok(ISSUE, **{"Last-Modified": DATE})]
        rows, validators, reused = collect(TARGET, [], {})
        self.assertEqual(reused, 0)
        self.fetch.reset_mock()
        return checked(rows), validators

    def test_configuration_validation_never_opens_network(self):
        self.assertEqual(validate_targets(TARGET), TARGET)
        for bad in ([], TARGET * 21, "owner/tool", [None], ["../secret"], ["a/b#1@1", "a/b#1@2"]):
            with self.assertRaises(ValueError):
                validate_targets(bad)
        self.factory.assert_not_called()

    def test_conditional_reads_reapply_annotations_without_mutating_input(self):
        rows, validators = self.prime()
        self.fetch.side_effect = [error(), error()]
        fresh, current, reused = collect(["Owner/Tool#28@v2:feedback"], rows, validators)
        self.assertEqual(reused, 2)
        self.assertEqual(current, validators)
        repo, issue = [c.args[0] for c in self.fetch.call_args_list]
        self.assertEqual(repo.get_header("If-none-match"), 'W/"repo"')
        self.assertEqual(issue.get_header("If-modified-since"), DATE)
        item = fresh[0]["records"][0]
        self.assertEqual(
            (item["text"], item["version"], item["source_type"]), (ISSUE["body"], "v2", "feedback")
        )
        self.assertEqual(rows[0]["records"][0]["source_type"], "docs")

    def test_repo_304_still_checks_issue_and_removes_stale_validator(self):
        rows, validators = self.prime()
        self.fetch.side_effect = [error(), ok({**ISSUE, "body": "New text"})]
        fresh, current, reused = collect(TARGET, rows, validators)
        self.assertEqual(reused, 1)
        self.assertEqual(fresh[0]["records"][0]["text"], "New text")
        self.assertEqual(set(current), {"owner/tool"})
        self.assertEqual(len(validators), 2)

    def test_only_requested_records_returned(self):
        rows, validators = self.prime()
        self.fetch.side_effect = [error()]
        fresh, current, reused = collect(["Owner/Tool"], rows, validators)
        self.assertEqual(reused, 1)
        self.assertFalse(fresh[0]["records"])
        self.assertEqual(current, validators)

    def test_missing_or_mismatched_cache_cannot_be_reused(self):
        rows, validators = self.prime()
        rows[0]["summary"] = "changed locally"
        for stale in ([], rows):
            self.fetch.side_effect = [error()]
            with self.assertRaises(ValueError):
                collect(TARGET, stale, validators)
            self.assertFalse(self.fetch.call_args.args[0].has_header("If-none-match"))

    def test_network_failure_is_not_a_cache_hit(self):
        rows, validators = self.prime()
        self.fetch.side_effect = [error(), error(503)]
        with self.assertRaises(HTTPError):
            collect(TARGET, rows, validators)
