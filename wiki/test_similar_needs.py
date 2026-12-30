from unittest import TestCase

from .similar_needs import rank


class SimilarNeedsTests(TestCase):
    def test_aliases_cross_languages_and_preserve_sources(self):
        terms = [
            {"key": "monthly", "label": "逐月存档", "aliases": ["按月保留", "monthly archive"]}
        ]
        candidates = ["需要按月备份", "逐月存档", "bimonthly", "MONTHLY archive", "按月保留"]
        self.assertEqual(
            rank("按月保留", candidates, terms), ["按月保留", "逐月存档", "MONTHLY archive"]
        )

    def test_lexical_overlap_filters_unrelated_requests(self):
        self.assertEqual(
            rank("必须支持恢复附件", ["希望恢复所有附件", "必须支持自动更新"], []),
            ["希望恢复所有附件"],
        )
        self.assertEqual(
            rank(
                "I need local Ｍａｒｋｄｏｗｎ files",
                ["I need PDF files", "Local markdown notes"],
                [],
            ),
            ["Local markdown notes"],
        )
        self.assertEqual(rank(" ", [" "], []), [])

    def test_stable_ties_distinct_results_and_limit(self):
        candidates = [f"按月保留备份 {i}" for i in range(12)]
        self.assertEqual(rank("按月保留备份", [candidates[0], *candidates], []), candidates[:8])
