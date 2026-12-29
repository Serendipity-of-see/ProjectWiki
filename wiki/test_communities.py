import json
from pathlib import Path
from unittest import TestCase

from .communities import aggregate
from .discovery.types import Source


def note(key, url="", text="", tags=("冲突",)):
    return Source(key, url=url, text=text, tags=tags, source_type="feedback")


class CommunityTests(TestCase):
    def test_topic_aliases_and_discussion_links_preserve_all_comments(self):
        a = note("a", "https://one.org/t/slug/39/1", "遇到冲突")
        b = note("b", "https://one.org/t/39/2", "恢复", ("同步冲突", "后续回访"))
        c = note("c", "https://github.com/a/b/issues/42", "工作区冲突", ("配置冲突",))
        d = note("d", c.url + "#issuecomment-1", "更新")
        (topic,) = aggregate((a, b, c, d, a))
        self.assertEqual(
            topic,
            {
                "topic": "冲突",
                "groups": [["a", "b"], ["c", "d"]],
                "communities": ["github.com", "one.org"],
            },
        )
        self.assertEqual([topic], aggregate((d, c, b, a)))

    def test_reposted_text_and_explicit_links_merge_transitively(self):
        a = note("a", "https://one.org/story", "原文  内容")
        b = note("b", "https://two.org/post", "转自：https://one.org/story?utm_medium=x。")
        c = note("c", "https://three.org/post", "转载自 https://two.org/post")
        d = note("d", "https://four.org/post", " 原文 内容 ")
        e = note("e", "https://five.org/post", "另一个讨论可参考 https://one.org/story")
        (topic,) = aggregate((a, b, c, d, e))
        self.assertEqual(topic["groups"], [["a", "b", "c", "d"], ["e"]])
        self.assertEqual(len(topic["communities"]), 5)

    def test_empty_inputs_do_not_create_spurious_duplicates(self):
        self.assertEqual(aggregate(()), [])
        (topic,) = aggregate((note("a", tags=()), note("b", tags=("持续使用",))))
        self.assertEqual(topic, {"topic": "其他反馈", "groups": [["a"], ["b"]], "communities": []})

    def test_community_case_preserves_versions_and_separates_threads(self):
        def load(name):
            return json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"))[
                "remotely-save"
            ]

        extra = load("research_community.json")
        self.assertEqual({s["version"] for s in extra}, {"0.3.25", "0.5.25"})
        rows = load("research_sync.json")["sources"] + extra
        notes = tuple(
            note(s["url"], s["url"], s["text"], tuple(s["tags"]))
            for s in rows
            if s["kind"] == "feedback"
        )
        topics = {group["topic"]: group for group in aggregate(notes)}
        webdav = topics["WebDAV 同步"]
        self.assertEqual(webdav["communities"], ["forum.obsidian.md", "github.com"])
        self.assertEqual(sorted(map(len, webdav["groups"])), [1, 1, 1, 2])
        self.assertEqual(topics["附件"]["communities"], webdav["communities"])
        self.assertEqual(topics["S3 同步"]["communities"], ["forum.obsidian.md"])
