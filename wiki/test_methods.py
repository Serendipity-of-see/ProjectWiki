from dataclasses import replace

from django.contrib.auth.models import User
from django.test import TestCase

from .discovery import classification, identity, retrieval, statistics
from .discovery.snapshot import load_dataset
from .discovery.types import Counts, Dataset, Product, Source
from .samples import populate


class DiscoveryMethodTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        populate(User.objects.create_user("editor"), User.objects.create_user("reviewer"))
        cls.data = load_dataset()

    def test_methods_reuse_one_snapshot_without_database_access(self):
        with self.assertNumQueries(0):
            for method in (
                classification.classify,
                classification.by_usage,
                statistics.statistics,
                statistics.external_only,
            ):
                self.assertEqual(method.api_version, 1)
                self.assertEqual(set(method(self.data)), {p.slug for p in self.data.products})
            for search in (retrieval.retrieve, retrieval.names_only):
                self.assertEqual(search.api_version, 1)
                self.assertEqual(search(self.data, "  "), {p.slug: 1 for p in self.data.products})
                self.assertEqual(search(self.data, "ＪＯＰＬＩＮ　 备份")["joplin-backup"], 100)
                self.assertIn("obsidian", search(self.data, "怎么使用黑曜石"))
            for identify in (identity.align, identity.exact_ids):
                self.assertEqual(identify.api_version, 1)
                self.assertEqual(identify(self.data, ("obsidian",)), {"obsidian": "obsidian"})

    def test_usage_classification_does_not_change_searchable_category(self):
        self.assertEqual(classification.classify(self.data)["syncthing"], "同步")
        usage = classification.by_usage(self.data)
        self.assertEqual(usage["syncthing"], "多种用法")
        self.assertEqual(usage["syncthing-fork"], "单一用法")
        data = Dataset((Product("test", category="桌面程序"),))
        self.assertEqual(classification.by_usage(data)["test"], "单一用法")
        self.assertEqual(retrieval.retrieve(data, "桌面程序"), {"test": 1})
        self.assertEqual(retrieval.retrieve(data, "单一用法"), {})

    def test_extended_search_reads_published_sources_tags_and_condition_aliases(self):
        for query, slug in (
            ("逐次核对全部附件", "joplin-backup"),
            ("在线条件", "syncthing"),
            ("不经第三台设备存储", "syncthing"),
        ):
            with self.subTest(query=query):
                self.assertEqual(retrieval.retrieve(self.data, query), {slug: 1})
                self.assertEqual(retrieval.names_only(self.data, query), {})
        self.assertEqual(retrieval.retrieve(self.data, "模拟误读"), {})

    def test_count_distinct_source_entries_only_within_each_product(self):
        counts = statistics.statistics(self.data)
        self.assertEqual(len(counts["syncthing"].sources), 3)
        self.assertEqual(len(counts["syncthing"].feedback), 2)
        self.assertEqual(counts["syncthing-fork"].feedback, ())
        report = Source("report", source_type="feedback", url="https://example.org/1")
        local = Source("local", source_type="experience")
        docs = Source("docs", source_type="docs", url="https://example.org/help")
        sources = (report, replace(report, revision_id=2), local, docs)
        data = Dataset((Product("test", sources=sources),))
        self.assertEqual(
            statistics.statistics(data)["test"],
            Counts(("report", "local", "docs"), ("report", "local")),
        )
        self.assertEqual(
            statistics.external_only(data)["test"], Counts(("report", "docs"), ("report",))
        )

    def test_alignment_prefers_exact_ids_and_skips_ambiguous_candidates(self):
        url = "https://SYNCTHING.NET:443"
        candidates = ("syncthing-fork", " 黑曜石 ", url, "unknown")
        self.assertEqual(
            identity.align(self.data, candidates),
            {"syncthing-fork": "syncthing-fork", " 黑曜石 ": "obsidian", url: "syncthing"},
        )
        self.assertEqual(
            identity.exact_ids(self.data, candidates), {"syncthing-fork": "syncthing-fork"}
        )
        first = Product("a", name="编辑器", homepage=url)
        second = Product("b", aliases=("a", "编辑器"), homepage="https://syncthing.net/")
        ambiguous = Dataset((first, second))
        self.assertEqual(identity.align(ambiguous, ("a", "编辑器", url)), {"a": "a"})

    def test_homepage_preserves_distinct_paths_and_rejects_invalid_ports_and_userinfo(self):
        url = "https://example.org/Fork"
        data = Dataset((Product("fork", homepage=url),))
        candidates = (
            url,
            url.lower(),
            "https://example.org:invalid/Fork",
            "https://user@example.org/Fork",
            "https://[example.org/Fork",
        )
        self.assertEqual(identity.align(data, candidates), {url: "fork"})
