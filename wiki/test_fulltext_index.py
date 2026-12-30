"""Run the lexical plugin against a real, temporary SQLite database."""

import sqlite3
from unittest import TestCase

from . import fulltext_index as index


class FullTextIndexTests(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        index.setup(self.db)

    def test_mixed_script_short_queries_and_rank(self):
        index.insert(self.db, {9: "Joplin同步备份", 3: "每月备份", 7: "JOPLIN export"})
        self.assertEqual(index.search(self.db, "Ｊｏｐｌｉｎ备份", 1), [9])
        self.assertEqual(set(index.search(self.db, "备", 10)), {3, 9})
        self.assertEqual(index.search(self.db, "同步", 10), [9])
        self.assertEqual(index.search(self.db, "export", 10), [7])
        self.assertEqual(index.search(self.db, "port", 10), [])

    def test_update_remove_and_transaction_ownership(self):
        self.db.execute("BEGIN")
        index.setup(self.db)
        index.insert(self.db, {1: "安卓同步", 2: "同步"})
        index.insert(self.db, {1: "手机导出"})
        index.remove(self.db, [2, 2, 100])
        self.assertEqual(index.search(self.db, "同步", 10), [])
        self.assertEqual(index.search(self.db, "导出", 10), [1])
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(index.search(self.db, "导出", 10), [])

    def test_match_syntax_is_literal(self):
        index.insert(self.db, {3: "monthly retention", 4: "near or not"})
        for text in ("", "\0", '""*^()[]:（！）', "---"):
            self.assertEqual(index.search(self.db, text, 10), [])
        self.assertEqual(index.search(self.db, '"NEAR"() OR NOT *', 10), [4])
        self.assertEqual(index.search(self.db, '":monthly); --', 10), [3])
        self.assertEqual(index.search(self.db, "month*", 10), [])

    def test_stable_bounded_results(self):
        index.insert(self.db, {i: "导出" for i in range(300, 0, -1)})
        self.assertEqual(index.search(self.db, "导出", 2), [1, 2])
        for count in (0, -1, True):
            self.assertEqual(index.search(self.db, "导出", count), [])
        hits = index.search(self.db, "导出" + " ".join(map(str, range(10000))), 2**64)
        self.assertEqual(hits, list(range(1, index._MAX_RESULTS + 1)))
