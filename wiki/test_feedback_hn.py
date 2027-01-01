import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from .feedback_hn import search_feedback, snapshot
from .import_contract import MAX_BYTES


class CommentSearchTests(SimpleTestCase):
    row = dict(
        objectID="123",
        author="user",
        story_title="A &amp; B",
        created_at="2026-03-04T01:00:00+02:00",
        comment_text='I use <a href="https://invalid.example">Joplin</a><p>for years.<script>bad</script>',
    )

    def setUp(self):
        self.opener = self.enterContext(patch("wiki.feedback_hn.build_opener")).return_value
        self.read = self.opener.open.return_value.__enter__.return_value.read

    def test_public_excerpts_deduplicated(self):
        self.read.return_value = json.dumps(
            dict(
                hits=[
                    dict(
                        self.row,
                        comment_text="<blockquote><pre>I stopped using it because of a bug.</pre></blockquote><code>test</code>",
                    ),
                    self.row,
                    self.row,
                    dict(self.row, objectID="0&fake"),
                    dict(self.row, comment_text=None),
                ]
            )
        ).encode()
        self.assertEqual(
            search_feedback("C++ & x", 5),
            [
                dict(
                    title="A & B",
                    url="https://news.ycombinator.com/item?id=123",
                    text="I use Joplin for years.",
                    published_at="2026-03-03",
                )
            ],
        )
        req = self.opener.open.call_args.args[0]
        self.assertNotIn("Authorization", req.headers)
        self.assertEqual(
            parse_qs(urlsplit(req.full_url).query),
            dict(query=["C++ & x"], tags=["comment"], hitsPerPage=["5"]),
        )
        self.read.assert_called_once_with(MAX_BYTES + 1)

    def test_invalid_parameters_and_failed_requests(self):
        for q, n in [("", 1), ("a\nb", 1), ("foo", True), ("foo", 51)]:
            with self.assertRaises(ValueError):
                search_feedback(q, n)
        self.opener.open.assert_not_called()
        for raw in [b"{", b" " * (MAX_BYTES + 1), b'{"hits":[{}]}']:
            self.read.return_value = raw
            with self.assertRaises(ValueError):
                search_feedback("app", 1)
        self.opener.open.side_effect = HTTPError("", 429, "limit", {}, None)
        with self.assertRaisesMessage(ValueError, "429"):
            search_feedback("app", 1)

    def test_snapshot_has_no_network(self):
        with TemporaryDirectory() as folder, self.settings(LOCAL=Path(folder)):
            self.assertEqual(snapshot(), [])
            (Path(folder) / "external-hn.json").write_text('[{"name":"Test"}]')
            self.assertEqual(snapshot(), [dict(name="Test")])
        self.opener.open.assert_not_called()
