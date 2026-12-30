"""Dense sidecar contract, without installing or fetching any real model."""

import json
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from . import embedding_index as index
from . import local_embedding


class EmbeddingTests(SimpleTestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.encode = Mock()
        adapter = SimpleNamespace(EMBEDDING_API=1, encode=self.encode)
        self.enterContext(patch.dict(sys.modules, {"test_encoder": adapter}))
        self.enterContext(
            self.settings(
                PROJECTWIKI_EMBEDDING_ADAPTER="test_encoder",
                PROJECTWIKI_EMBEDDING_MODEL="fake",
                PROJECTWIKI_EMBEDDING_VERSION="1",
            )
        )
        index.setup(self.db)

    def test_semantics_order_update_delete_and_rollback(self):
        vectors = {"恢复": [1, 0], "restore": [2, 0], "backup": [3, 4], "delete": [-1, 0]}
        self.encode.side_effect = lambda texts, **kwargs: [vectors[t] for t in texts]
        index.insert(self.db, {3: "backup", 2: "restore", 1: "restore", 4: "delete"})
        self.assertEqual(index.search(self.db, "恢复", 5), [1, 2, 3])
        self.assertNotIn("restore", "\n".join(self.db.iterdump()))
        self.db.commit()
        index.insert(self.db, {2: "delete", 1: " "})
        index.remove(self.db, [3, 3])
        self.assertEqual(index.search(self.db, "恢复", 5), [])
        self.db.rollback()
        self.assertEqual(index.search(self.db, "恢复", 2), [1, 2])

    def test_batches_identity_and_limits(self):
        self.encode.side_effect = lambda texts, **kwargs: [[1.0]] * len(texts)
        index.insert(self.db, {i: "a" for i in range(400)})
        self.assertGreater(self.encode.call_count, 1)
        for call in self.encode.call_args_list:
            self.assertLessEqual(len(call.args[0]), 16)
            self.assertEqual(call.kwargs, {"model": "fake", "version": "1"})
        self.assertEqual(index.search(self.db, "a", 2**64), list(range(256)))
        self.encode.reset_mock()
        self.assertEqual(index.search(self.db, " ", 3), [])
        self.assertEqual(index.search(self.db, "a", 0), [])
        self.encode.assert_not_called()
        identity = json.dumps(index.index_identity())
        with self.settings(PROJECTWIKI_EMBEDDING_VERSION="2"):
            self.assertNotEqual(identity, json.dumps(index.index_identity()))

    def test_reject_malformed_or_changed_dimensions(self):
        for rows in ([], [[]], [[0]], [[float("nan")]], [[float("inf")]], [[True]], [[0] * 9000]):
            self.encode.return_value = rows
            with self.assertRaises(ValueError):
                index.insert(self.db, {1: "x"})
        self.encode.return_value = [[1, 2]]
        index.insert(self.db, {1: "x"})
        self.encode.return_value = [[1]]
        with self.assertRaises(ValueError):
            index.insert(self.db, {2: "y"})
        with self.assertRaises(ValueError):
            index.search(self.db, "x", 1)

    def test_local_only_and_versioned_loading(self):
        factory = Mock()
        factory.return_value.encode.return_value.tolist.return_value = [[1]]
        self.addCleanup(local_embedding._load.cache_clear)
        with (
            TemporaryDirectory() as path,
            self.settings(
                PROJECTWIKI_EMBEDDING_ADAPTER="wiki.local_embedding",
                PROJECTWIKI_EMBEDDING_MODEL=path,
            ),
            patch.dict(
                sys.modules, {"sentence_transformers": SimpleNamespace(SentenceTransformer=factory)}
            ),
        ):
            index.insert(self.db, {1: "x"})
            self.assertEqual(index.search(self.db, "x", 1), [1])
            factory.assert_called_once_with(
                local_embedding.resolve_model(path),
                device="cpu",
                local_files_only=True,
                trust_remote_code=False,
            )
            with self.settings(PROJECTWIKI_EMBEDDING_VERSION="2"):
                index.search(self.db, "x", 1)
            self.assertEqual(factory.call_count, 2)
            with (
                self.settings(PROJECTWIKI_EMBEDDING_MODEL="https://example.org/model"),
                self.assertRaises(ValueError),
            ):
                index.index_identity()
            with self.settings(PROJECTWIKI_EMBEDDING_VERSION=""), self.assertRaises(ValueError):
                index.index_identity()
            local_embedding._load.cache_clear()
            with (
                patch.dict(sys.modules, {"sentence_transformers": None}),
                self.assertRaises(ImportError),
            ):
                index.search(self.db, "x", 1)
