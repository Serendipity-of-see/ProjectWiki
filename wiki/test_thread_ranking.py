from copy import deepcopy
from unittest import TestCase

from .thread_ranking import rank


def post(n, text, **kwargs):
    return {
        "url": f"https://github.com/org/tool/issues/{n}",
        "title": "Android Sync",
        "text": text,
        "role": "participant",
        "comments": 0,
        "snippets": [],
        "updated_at": "2026-05-01T00:00:00Z",
        "target": f"org/tool#{n}:comments",
        **kwargs,
    }


class RankingTests(TestCase):
    def test_relevance_first_then_usage_not_comment_count(self):
        rows = [
            post(1, "I stopped using the app due to crashes.", title="iOS Sync"),
            post(2, "Sync bug", comments=500),
            post(3, "I use it at work."),
            post(4, "我已经用了这个软件半年。"),
            post(5, "I stopped using the app because sync does not work."),
            post(6, "", snippets=["我已经放弃使用，因为频繁闪退。"]),
        ]
        before = deepcopy(rows)
        results = rank(rows, "android SYNC")
        self.assertEqual(rows, before)
        self.assertEqual(
            [item["url"] for item in results],
            [rows[n - 1]["url"] for n in [5, 4, 3, 6, 2, 1]],
        )
        for item in results:
            self.assertEqual(set(item), {"url", "reasons"})
        for item, label in zip(
            results[:4], ["放弃使用及原因", "持续使用", "实际使用", "评论片段"], strict=True
        ):
            self.assertIn(label, item["reasons"][-1])
            self.assertIn("待核实", item["reasons"][-1])

    def test_uncertain_or_project_claims_are_not_self_reports(self):
        rows = [
            post(1, "I have not been using this for months."),
            post(2, "> I have been using this for months."),
            post(3, "我使用这个插件两年了。", role="maintainer"),
            post(4, "I stopped using this.", role="bot"),
            post(5, "I use this.", role="unknown"),
            post(6, "我使用过吗？"),
            post(7, "This bug has been here for years."),
        ]
        ranked = rank(rows, "sync")
        self.assertEqual([item["url"] for item in ranked], [row["url"] for row in rows])
        for item in ranked:
            self.assertIn("未识别", item["reasons"][-1])

    def test_repeated_comments_do_not_raise_rank_or_inherit_author_role(self):
        clue = "I've been using the app for 5 months."
        rows = [
            post(1, "", role="maintainer", snippets=[clue]),
            post(2, "", snippets=[clue] * 20),
        ]
        ranked = rank(rows, "sync")
        self.assertEqual(ranked[0]["url"], rows[0]["url"])
        self.assertEqual(ranked[0]["reasons"], ranked[1]["reasons"])
        self.assertEqual(rank([], "sync"), [])
