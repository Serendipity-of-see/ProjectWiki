from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from . import catalog
from .models import Revision, Software
from .samples import populate


class ExploreTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        populate(User.objects.create_user("editor"), User.objects.create_user("reviewer"))

    def test_categories_count_keyword_matches_before_selection_and_paging(self):
        Software.objects.create(slug="alpha", name="alpha", category="写作", summary="整理笔记")
        with patch("wiki.catalog.PAGE_SIZE", 2), self.assertNumQueries(4):
            data = catalog.explore(q="笔记", category="笔记", sort="name", page=2)
        self.assertEqual(
            data["categories"], [{"name": "笔记", "count": 4}, {"name": "写作", "count": 1}]
        )
        self.assertEqual((data["catalog_total"], data["total"], data["pages"]), (5, 4, 2))
        self.assertEqual([item["slug"] for item in data["results"]], ["obsidian", "qownnotes"])
        empty = self.client.get("/", {"q": "笔记", "category": "同步"}).context
        self.assertEqual(
            (empty["category"], empty["total"], empty["catalog_total"]), ("同步", 0, 5)
        )

    def test_explore_keeps_api_results_and_uses_summary_for_new_software(self):
        Software.objects.create(slug="alpha", name="alpha", category="写作", summary="写作工具")
        data = self.client.get("/", {"sort": "invalid"}).context
        self.assertEqual((data["category"], data["sort"]), ("", "relevance"))
        self.assertEqual((data["catalog_total"], data["total"]), (7, 7))
        api = self.client.post("/api/v1/search", {}, content_type="application/json").json()
        self.assertNotIn("categories", api)
        summaries = set()
        for row, other in zip(data["results"], api["results"], strict=True):
            self.assertEqual({k: v for k, v in row.items() if k != "short_summary"}, other)
            if row["slug"] == "alpha":
                self.assertEqual(row["short_summary"], row["summary"])
            else:
                self.assertTrue(17 <= len(row["short_summary"]) <= 28)
                summaries.add(row["short_summary"])
        self.assertEqual(len(summaries), 6)

    def test_sort_within_status_sections_only(self):
        # Give Syncthing more sources but fewer feedback records than QOwnNotes.
        Revision.objects.filter(
            entry__entity_id="syncthing", attributes__source_type="feedback"
        ).update(attributes={"source_type": "docs", "tags": []})
        for sort in ("name", "feedback", "sources"):
            with self.subTest(sort=sort):
                data = self.client.get("/", {"must": "markdown", "sort": sort}).context
                self.assertEqual(data["sort"], sort)
                self.assertEqual([key for key, _ in data["sections"]], ["match", "unknown"])
                self.assertEqual(data["results"][0]["slug"], "obsidian")
                items = data["sections"][1][1]
                if sort == "name":
                    names = [row["name"] for row in items]
                    self.assertEqual(names, sorted(names, key=str.casefold))
                else:
                    values = [row["counts"][sort] for row in items]
                    self.assertEqual(values, sorted(values, reverse=True))

    @patch("wiki.catalog.PAGE_SIZE", 1)
    def test_compare_keeps_selection_across_keywords_categories_and_pages(self):
        selected = ["syncthing", "joplin", "joplin-backup", "qownnotes"]
        data = self.client.get(
            "/",
            {
                "q": "Joplin",
                "category": "笔记",
                "sort": "name",
                "page": 2,
                "compare": selected,
            },
        ).context
        self.assertEqual([row["slug"] for row in data["results"]], ["joplin-backup"])
        self.assertEqual([row["slug"] for row in data["compare"]], selected)
        self.assertEqual(data["offpage"], ["syncthing", "joplin", "qownnotes"])
