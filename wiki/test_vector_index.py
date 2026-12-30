"""SQLite sidecar plugin contract without a Django database."""

import sqlite3
from unittest import TestCase

from . import vector_index as index


class VectorIndexTests(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        index.setup(self.db)

    def test_cjk_and_english_overlap_and_normalization(self):
        index.insert(
            self.db,
            {
                1: "恢复笔记附件",
                2: "恢复附件",
                3: "LOCAL ＭＡＲＫＤＯＷＮ files",
                4: "markdown editor",
                5: "按月保留",
            },
        )
        self.assertEqual(index.search(self.db, "恢复附件", 8), [2, 1])
        self.assertEqual(index.search(self.db, "local markdown FILES", 8), [3, 4])
        self.assertEqual(index.search(self.db, "markdowns", 8), [4, 3])
        self.assertEqual(index.search(self.db, "加密同步", 8), [])
        self.assertEqual(index.search(self.db, "  ?! ", 8), [])

    def test_updates_removals_and_transaction_ownership(self):
        index.insert(self.db, {1: "错时同步", 2: "附件管理"})
        self.db.commit()
        index.setup(self.db)
        index.insert(self.db, {1: "附件管理"})
        index.remove(self.db, [2, 3, 3])
        self.assertEqual(index.search(self.db, "错时同步", 8), [])
        self.assertEqual(index.search(self.db, "附件管理", 8), [1])
        index.insert(self.db, {1: ""})
        self.assertEqual(index.search(self.db, "附件管理", 8), [])
        self.db.rollback()
        self.assertEqual(index.search(self.db, "附件管理", 8), [2])
        self.assertEqual(index.search(self.db, "错时同步", 8), [1])

    def test_limits_stable_ties_and_rare_feature_among_common_postings(self):
        index.insert(self.db, {i: "local" for i in reversed(range(400))})
        index.insert(self.db, {500: "local calendar", 501: "calendar"})
        self.assertEqual(index.search(self.db, "local calendar", 2), [500, 501])
        self.assertEqual(index.search(self.db, "local", 3), [0, 1, 2])
        for limit in (0, -1):
            self.assertEqual(index.search(self.db, "local", limit), [])

    def test_storage_has_no_plaintext_and_bounded_lookup(self):
        text = "distinctive-private-token"
        index.insert(self.db, {1: text})
        self.assertNotIn("distinctive", "\n".join(self.db.iterdump()))
        statements = []
        self.db.set_trace_callback(statements.append)
        index.search(self.db, " ".join(map(str, range(800))), 8)
        self.assertLessEqual(len(statements), 97)
        self.assertTrue(all("WHERE" in sql for sql in statements))
