"""Candidate references must be stronger than token overlap or vector similarity."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, TestCase, override_settings

from .candidate_selection import select
from .discovery.snapshot import load_dataset
from .discovery.types import Claim, Dataset, Product, Source, Term
from .samples import populate
from .test_workflow import account


def choose(data, text="我想找一款支持按月保留的软件", hits=()):
    history = {"results": list(hits)}
    return select(SimpleNamespace(data=data), text, history, {"must": ["monthly"], "prefer": []})


class SelectionTests(SimpleTestCase):
    def setUp(self):
        self.data = Dataset(
            (
                Product("claim", claims=(Claim("negative", condition="monthly", verdict="no"),)),
                Product("catalog", summary="支持每月留一份"),
                Product("review", sources=(Source("s", text="按月保留曾经丢失过文件"),)),
                Product("history"),
                Product("weak", summary="支持更多软件，每月更新"),
            ),
            (Term("monthly", "每月留一份", ("按月保留", "软件", "sync")),),
        )

    def test_exact_features_and_negative_claims_only(self):
        self.assertEqual(choose(self.data), ["claim", "review", "catalog"])
        rows = [
            {"software": "weak", "title": "按月", "excerpt": "保留软件，async"},
            {"software": "history", "title": "备份", "excerpt": "如何按月保留？"},
            {"software": "missing", "title": "按月保留", "excerpt": ""},
        ]
        self.assertEqual(choose(self.data, hits=rows), ["claim", "review", "catalog", "history"])

    def test_named_project_not_a_prefix_or_generic_word(self):
        data = Dataset(
            (
                Product("base", name="Joplin"),
                Product("backup", name="Joplin Backup"),
                Product("app", name="软件"),
            )
        )
        self.assertEqual(choose(data, text="软件 JOPLIN Backup"), ["backup"])
        self.assertEqual(choose(data, text="Joplin 和 Joplin Backup"), ["backup", "base"])
        self.assertFalse(choose(data, text="JoplinX 软件"))

    @override_settings(PROJECTWIKI_CANDIDATE_SELECTOR="custom.pick")
    def test_replacement_and_invalid_result_fallback(self):
        method = Mock(api_version=1, return_value=["weak"])
        with patch("wiki.candidate_selection.import_string", return_value=method):
            self.assertEqual(choose(self.data), ["weak"])
            method.return_value = []
            self.assertEqual(choose(self.data), [])
            for invalid in (["absent"], ["weak", "weak"], "weak"):
                method.return_value = invalid
                with self.assertLogs("wiki.candidate_selection", "WARNING"):
                    self.assertEqual(choose(self.data), ["claim", "review", "catalog"])


class CatalogSelectionTests(TestCase):
    def test_monthly_backup_even_without_an_index(self):
        populate(account("editor", "edit_analysis"), account("reviewer", "review_source"))
        data = load_dataset()
        self.assertEqual(choose(data), ["joplin-backup"])
        unrelated = {"software": "syncthing", "title": "同步文件", "excerpt": "这是很好的软件"}
        self.assertEqual(choose(data, hits=[unrelated]), ["joplin-backup"])
