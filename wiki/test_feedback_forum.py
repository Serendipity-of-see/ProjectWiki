import json
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from django.test import SimpleTestCase

from .feedback_forum import FORUMS, search_feedback
from .import_contract import MAX_BYTES


class ForumTests(SimpleTestCase):
    topic = dict(id=9, title="Sync &amp; storage", visible=True, archetype="regular")
    post = dict(
        topic_id=9,
        post_number=2,
        username="private",
        blurb="@writer I <b>use</b> this a@b.c https://example.org/",
        created_at="2025-01-11T01:00:00+02:00",
    )

    def setUp(self):
        self.opener = self.enterContext(patch("wiki.feedback_forum.build_opener")).return_value
        self.read = self.opener.open.return_value.__enter__.return_value.read

    def test_public_only_and_stable_post_links(self):
        posts = [
            self.post,
            self.post,
            dict(self.post, topic_id=10),
            dict(self.post, post_number=True),
            dict(self.post, created_at="invalid", post_number=4),
        ]
        self.read.return_value = json.dumps(
            dict(posts=posts, topics=[self.topic, dict(self.topic, id=10, visible=False)])
        ).encode()
        for site, origin in FORUMS.items():
            (record,) = search_feedback(site + ":sync 问题", 5)
            req = self.opener.open.call_args.args[0]
            self.assertTrue(req.full_url.startswith(origin + "/search.json?"))
            self.assertEqual(parse_qs(urlsplit(req.full_url).query), {"q": ["sync 问题"]})
            self.assertNotIn("Authorization", req.headers)
            self.read.assert_called_with(MAX_BYTES + 1)
            self.assertEqual(
                record,
                dict(
                    title="Sync & storage",
                    url=origin + "/t/-/9/2",
                    text="I use this",
                    published_at="2025-01-10",
                ),
            )

    def test_rejects_unsafe_targets_and_query_syntax(self):
        for query, n in [
            ("joplin:x", True),
            ("joplin:x", 51),
            ("unknown:sync", 3),
            ("joplin:https://evil", 2),
            ("joplin:test\nx", 3),
            ("joplin:@a", 2),
            ("joplin:", 2),
        ]:
            with self.assertRaises(ValueError):
                search_feedback(query, n)
        self.opener.open.assert_not_called()

    def test_limits_and_network_errors(self):
        self.read.return_value = b'{"posts":[],"topics":[]}'
        self.assertEqual(search_feedback("obsidian:sync", 1), [])
        for raw in [b"[]", b"a" * (MAX_BYTES + 1), b'{"posts":[{}],"topics":[]}']:
            self.read.return_value = raw
            with self.assertRaises(ValueError):
                search_feedback("syncthing:sync", 1)
        self.opener.open.side_effect = HTTPError("test", 429, "slow", {}, None)
        with self.assertRaisesRegex(ValueError, "429"):
            search_feedback("syncthing:sync", 1)
