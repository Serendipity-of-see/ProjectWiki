from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase

from . import contracts
from .discovery.types import Source
from .opinion_groups import aggregate, summarize


def opinion(polarity, quote, reason, feature="同步"):
    return dict(polarity=polarity, quote=quote, reason=reason, feature=feature)


def record(key, text, *opinions, url="", version="1", number=2):
    return dict(entry_id=key, number=number, url=url, text=text, opinions=opinions, version=version)


class OpinionGroupsTests(TestCase):
    def test_mixed_review_is_one_overall_category_and_features_keep_both_sides(self):
        fast = opinion("positive", "快", "速度快")
        rows = [
            record(
                "a",
                "快而且稳定，但附件导出慢",
                fast,
                fast,
                opinion("positive", "稳定", "稳定"),
                opinion("negative", "附件导出慢", "耗时", "导出"),
            ),
            record("b", "同步失败", opinion("negative", "失败", "失败")),
        ]
        original = deepcopy(rows)
        result = aggregate(rows)
        self.assertEqual(original, rows)
        self.assertEqual(result, aggregate(reversed(rows)))
        self.assertEqual(result["opinion_count"], 4)
        self.assertEqual(
            (result["positive"], result["negative"], result["mixed"], result["neutral"]),
            (0, 1, 1, 0),
        )
        self.assertEqual(result["unknown"], 0)
        # The mixed review counts on both sides of the index: 1 / (1 + 2) = 33%.
        self.assertEqual(result["index"], 33)
        self.assertEqual(
            {f["feature"]: (f["positive"], f["negative"], f["index"]) for f in result["features"]},
            {"同步": (1, 1, 50), "导出": (0, 1, 0)},
        )
        self.assertEqual(
            [group["polarity"] for group in result["groups"]], ["positive", "negative"]
        )
        positive, negative = result["groups"]
        self.assertEqual((positive["count"], negative["count"]), (1, 2))
        self.assertEqual(len(positive["reasons"]), 2)
        self.assertEqual(negative["reasons"][0]["reason"], "失败")

    def test_same_source_and_explicit_reposts_merge_but_same_words_stay_separate(self):
        url = "https://example.org/page"
        rows = [
            record("a", "Fast sync", opinion("positive", "Fast", "快"), url=url),
            record("b", "好快", opinion("positive", "快", "快"), url=url + "?utm_source=x"),
            record(
                "c",
                "同步快，转载自 https://example.org/page",
                opinion("positive", "同步快", "快"),
                url="https://other.org/post",
            ),
            record("d", "Fast sync", opinion("positive", "Fast", "快")),
            record("e", "Fast sync", opinion("positive", "Fast", "快"), url="https://third.org/p"),
        ]
        result = aggregate(rows)
        # a, b and the explicit repost c are one source. d and e differ only in wording.
        self.assertEqual((result["total"], result["unique"], result["positive"]), (5, 3, 3))
        self.assertEqual(result["index"], 100)
        reason = result["groups"][0]["reasons"][0]
        self.assertEqual(reason["count"], 3)
        self.assertEqual([ref["entry_id"] for ref in reason["refs"]], ["a", "b", "c", "d", "e"])
        self.assertEqual(reason["refs"][0], dict(entry_id="a", number=2, quote="Fast"))

    def test_unknown_is_not_negative_and_neutral_does_not_move_the_index(self):
        neutral = opinion("neutral", "用了", "使用记录")
        url = "https://example.org/thread"
        rows = [
            record("a", "用了", neutral, url=url + "#1"),
            record("b", "用了", neutral, url=url + "#2", version="2"),
            record("c", "没有足够信息"),
        ]
        result = aggregate(rows)
        self.assertEqual(
            (result["unique"], result["neutral"], result["unknown"], result["positive"]),
            (3, 2, 1, 0),
        )
        self.assertIsNone(result["index"])
        self.assertIsNone(result["features"][0]["index"])
        self.assertEqual(result["groups"][0]["polarity"], "neutral")
        empty = aggregate([])
        self.assertEqual((empty["total"], empty["unique"], empty["unknown"]), (0, 0, 0))
        self.assertIsNone(empty["index"])
        self.assertEqual((empty["groups"], empty["features"]), ([], []))

    def test_duplicate_row_for_one_entry_counts_once_but_keeps_all_quotes(self):
        first = record("a", "快，很快", opinion("positive", "快", "快"), number=2)
        second = record("a", "快，很快", opinion("positive", "很快", "很快"), number=3)
        result = aggregate([first, second])
        self.assertEqual((result["total"], result["unique"], result["opinion_count"]), (2, 1, 2))
        self.assertEqual(result["positive"], 1)
        self.assertEqual(
            sorted(
                ref["number"]
                for group in result["groups"]
                for reason in group["reasons"]
                for ref in reason["refs"]
            ),
            [2, 3],
        )

    def test_untraceable_or_incomplete_opinion_rejected(self):
        for bad in (
            opinion("mixed", "失败", "失败"),
            opinion("negative", "超时", "失败"),
            opinion("negative", "", "失败"),
            opinion("negative", "失败", "失败", ""),
            opinion("negative", "失败", ""),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                aggregate([record("a", "失败", bad)])
        with self.assertRaises(ValueError):
            aggregate([record("a", "失败", "not a mapping")])

    def test_summarize_reads_public_sources_and_reports_producer_versions(self):
        rows = (
            Source(
                "one",
                number=2,
                title="反馈一",
                text="同步很慢。界面很好用。",
                url="https://example.org/one",
            ),
            Source("two", text="没有评价"),
        )
        result = summarize(rows)
        self.assertEqual(
            (result["total"], result["unique"], result["opinion_count"], result["index"]),
            (2, 2, 2, 50),
        )
        self.assertEqual(result["groups"][0]["reasons"][0]["refs"][0]["entry_id"], "one")
        self.assertEqual(len(result["producers"]), 2)
        self.assertIn("v1", result["producers"][0])


class OpinionContractTests(TestCase):
    def setUp(self):
        self.source = Source(
            "a",
            number=2,
            title="同步反馈",
            text="同步很慢。",
            url="https://example.org/a",
            published_at="2026-06-01",
            version="2.14",
        )
        self.row = SimpleNamespace(
            entry_id="a",
            number=2,
            title="同步反馈",
            url="https://example.org/a",
            published_at="2026-06-01",
            version="2.14",
            text="同步很慢。",
        )
        self.valid = summarize((self.source,))

    def test_valid_output_uses_server_metadata_not_plugin_supplied_links(self):
        result = contracts.opinions(self.valid, (self.row,))
        ref = result["groups"][0]["reasons"][0]["refs"][0]
        self.assertEqual(
            ref,
            dict(
                entry_id="a",
                number=2,
                quote="同步很慢。",
                title="同步反馈",
                url="https://example.org/a",
                published_at="2026-06-01",
                version="2.14",
            ),
        )
        self.assertEqual(result["producers"], self.valid["producers"])

    def test_inconsistent_or_untraceable_output_is_rejected(self):
        cases = {
            "quote": lambda data: data["groups"][0]["reasons"][0]["refs"][0].update(
                quote="原文没有这句"
            ),
            "number": lambda data: data["groups"][0]["reasons"][0]["refs"][0].update(number=3),
            "index": lambda data: data.update(index=99),
            "total": lambda data: data.update(total=2),
            "feature index": lambda data: data["features"][0].update(index=50),
            "reason count": lambda data: data["groups"][0]["reasons"][0].update(count=2),
            "producer": lambda data: data.update(producers=[""]),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                data = deepcopy(self.valid)
                mutate(data)
                with self.assertRaises(ValueError):
                    contracts.opinions(data, (self.row,))
