from unittest import TestCase

from .discovery.retrieval import references, retrieve
from .discovery.types import Dataset, Product, Source


class ReferenceRetrievalTests(TestCase):
    data = Dataset(
        (
            Product(
                "writer",
                homepage="https://github.com/author/DeskTool",
                sources=(
                    Source(
                        "record",
                        url="https://github.com/pbek/Exporter/issues/2189?ref=tracking#reply",
                        text="长期迁移经验",
                    ),
                ),
            ),
            Product(
                "alternative",
                homepage="https://github.com/author/DeskTool-fork",
                sources=(Source("discussion", url="https://github.com/other/Exporter/issues/29"),),
            ),
        )
    )

    def test_uses_homepage_and_reviewed_source_paths_without_changing_default_retrieval(self):
        self.assertEqual(references.api_version, 1)
        for q in (
            "https://github.com:443/AUTHOR/DeskTool.git/",
            "author/DeskTool",
            "DeskTool",
            "github.com/pbek/Exporter",
            "pbek/Exporter/issues/2189",
            "https://github.com/pbek/Exporter/issues/2189#reply",
        ):
            with self.subTest(q=q):
                self.assertEqual(set(references(self.data, q)), {"writer"})
        self.assertEqual(retrieve(self.data, "DeskTool"), {})

    def test_host_tracking_and_partial_path_are_not_repo_matches(self):
        for q in (
            "https",
            "https://github.com/",
            "github.com",
            "tracking",
            "reply",
            "author/Desk",
            "github.com/author/Desk",
            "https://github.com/author/Desk",
        ):
            with self.subTest(q=q):
                self.assertEqual(references(self.data, q), {})

    def test_plain_search_and_empty_query_preserve_default_results(self):
        for q in ("", "　", "writer", "迁移经验"):
            self.assertEqual(references(self.data, q), retrieve(self.data, q))

    def test_unmatched_slash_comparisons_still_use_full_text(self):
        data = Dataset((Product("joplin"), Product("obsidian"), Product("backup")))
        for query in ("Joplin/Obsidian", "Joplin／Backup"):
            with self.subTest(query=query):
                self.assertEqual(references(data, query), retrieve(data, query))
                self.assertEqual(len(references(data, query)), 2)

    def test_routing_segments_need_context_and_matched_paths_do_not_split(self):
        data = Dataset(
            (
                *self.data.products,
                Product("exporter", homepage="https://github.com/owner/app/pull/7"),
            )
        )
        for query in ("issues", "pull", "2189"):
            self.assertEqual(references(data, query), {})
        self.assertEqual(set(references(data, "pbek/Exporter/issues/2189")), {"writer"})
        self.assertEqual(set(references(data, "pull/7")), {"exporter"})

    def test_name_wins_over_link_and_bad_urls_do_not_break_other_records(self):
        data = Dataset(
            (
                *self.data.products,
                Product("editor", aliases=("DeskTool",), homepage="https://[invalid"),
                Product("notes", homepage="https://example.org/%E7%AC%94%E8%AE%B0/"),
            )
        )
        scores = references(data, "ＤｅｓｋＴｏｏｌ")
        self.assertGreater(scores["editor"], scores["writer"])
        self.assertEqual(set(references(data, "笔记")), {"notes"})
        self.assertEqual(references(data, "https://[invalid"), {})
