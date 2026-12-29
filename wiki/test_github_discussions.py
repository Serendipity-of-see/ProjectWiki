"""Exercise GraphQL cursors, scope and credential handling without live credentials."""

import json
import os
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.test import SimpleTestCase

from . import github_discussions as api

REPO = "Owner/Tool"
ROOT = f"https://github.com/{REPO}/discussions/7"
PUBLIC = {"nameWithOwner": REPO, "visibility": "PUBLIC"}
FIELDS = {
    "author": {"__typename": "User", "databaseId": 1234},
    "authorAssociation": "NONE",
    "publishedAt": "2026-01-03T12:00:00Z",
    "body": "原文",
}


def page(*nodes, cursor=None):
    return {"nodes": nodes, "pageInfo": {"endCursor": cursor, "hasNextPage": bool(cursor)}}


def comment(i, **updates):
    return {
        **FIELDS,
        "id": str(i),
        "url": f"{ROOT}#discussioncomment-{i}",
        "isMinimized": False,
        "replies": page(),
        "replyTo": {"id": "1"},
        **updates,
    }


def thread(comments, **updates):
    topic = dict(FIELDS, title="Tool", number=7, url=ROOT, comments=comments)
    return {"repository": {**PUBLIC, "discussion": topic, **updates}}


def response(data, **extra):
    return BytesIO(json.dumps({"data": data, **extra}).encode())


class DiscussionTests(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, PROJECTWIKI_GITHUB_TOKEN="fake-local-token"))
        self.opener = self.enterContext(patch.object(api, "build_opener"))
        self.open = self.opener.return_value.open

    def test_independent_comments_and_replies_cursors(self):
        first = comment(1, replies=page(comment(2, author=None), cursor="r"))
        self.open.side_effect = [
            response(thread(page(first, cursor="c"))),
            response(
                {"node": comment(1, discussion={"repository": PUBLIC}, replies=page(comment(3)))}
            ),
            response(
                thread(page(comment(4, isMinimized=True), comment(5, authorAssociation="MEMBER")))
            ),
        ]
        records = api.fetch(REPO, 7)
        contexts = [r["thread"] for r in records]
        self.assertEqual(
            [c["kind"] for c in contexts], ["discussion", "comment", "reply", "reply", "comment"]
        )
        self.assertEqual(contexts[2]["role"], "unknown")
        self.assertEqual(contexts[-1]["role"], "maintainer")
        self.assertEqual(contexts[0]["author"], contexts[-1]["author"])
        self.assertTrue(all(r["source_type"] == "docs" and not r["version"] for r in records))
        self.assertNotIn("databaseId", str(records))
        requests = [call.args[0] for call in self.open.call_args_list]
        self.assertEqual(
            [json.loads(r.data)["variables"]["cursor"] for r in requests], [None, "r", "c"]
        )
        for request in requests:
            self.assertEqual(request.full_url, "https://api.github.com/graphql")
            self.assertNotIn(b"fake-local-token", request.data)
            self.assertNotIn("Authorization", request.headers)
            self.assertEqual(request.get_header("Authorization"), "Bearer fake-local-token")

    def test_reject_wrong_repository_comment_parent_and_partial_result(self):
        for data in (
            thread(page(), visibility="PRIVATE"),
            thread(page(), visibility="INTERNAL"),
            thread(page(), nameWithOwner="Other/Tool"),
            thread(page(comment(1, url=ROOT + "0#discussioncomment-1"))),
            thread(page(comment(1, replies=page(comment(2, replyTo={"id": "other"}))))),
            thread(page(comment(1), comment(1))),
            thread(page(), discussion=None),
        ):
            self.open.return_value = response(data)
            with self.assertRaises(ValueError):
                api.fetch(REPO, 7)

    def test_no_token_no_call_and_no_error_details_leak(self):
        with patch.dict(os.environ, PROJECTWIKI_GITHUB_TOKEN=""), self.assertRaises(ValueError):
            api.fetch(REPO, 7)
        self.opener.assert_not_called()
        self.open.side_effect = [
            response(thread(page()), errors=[{"message": "fake-local-token"}]),
            HTTPError(api._ENDPOINT, 302, "fake-local-token", {}, BytesIO()),
            OSError("fake-local-token"),
        ]
        for _ in range(3):
            with self.assertRaises(ValueError) as error:
                api.fetch(REPO, 7)
            self.assertNotIn("fake-local-token", str(error.exception))

    def test_repeated_cursor_and_request_budget(self):
        self.open.side_effect = [response(thread(page(cursor=c))) for c in ("a", "a", "b")]
        with self.assertRaisesRegex(ValueError, "分页"):
            api.fetch(REPO, 7)
        with patch.object(api, "_MAX_REQUESTS", 1), self.assertRaisesRegex(ValueError, "上限"):
            api.fetch(REPO, 7)
        self.assertEqual(self.open.call_count, 3)
