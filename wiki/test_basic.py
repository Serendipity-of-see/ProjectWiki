from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.http import Http404
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from . import basic
from .models import Entry, Review, Revision, Software


@override_settings(PROJECTWIKI_PLUGINS=())
class BasicTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user("owner")
        cls.entity = Software.objects.create(
            slug="app",
            name="MyApp",
            homepage="https://example.org/home",
            category="插件分类",
            summary="插件摘要",
            aliases=["插件别名"],
        )
        cls.entry = Entry.objects.create(
            kind="source", entity=cls.entity, type_key="software.source", owner=cls.owner
        )
        cls.revision(1, "superseded", "历史正文")
        cls.revision(2, "superseded", "竞争提案", checked=False)
        cls.current = cls.revision(3, "published", "正文与链接", title="发布公告")
        cls.entry.current = cls.current
        cls.entry.save()
        cls.revision(4, "pending", "待审核")
        cls.revision(5, "rejected", "已拒绝")
        cls.revision(6, "withdrawn", "已撤回")

    @classmethod
    def revision(cls, number, status, text, *, title=None, checked=True):
        return Revision.objects.create(
            entry=cls.entry,
            number=number,
            author=cls.owner,
            status=status,
            title=title or text,
            text=text,
            url="https://example.org/news",
            checked_at=timezone.now() if checked else None,
            attributes={"tags": ["插件标签"]},
        )

    def test_only_projected_fields_and_literal_matches(self):
        with CaptureQueriesContext(connection) as queries:
            data = basic.search()
        sql = " ".join(query["sql"] for query in queries)
        for field in ("category", "summary", "aliases", "tags", "condition", "verdict", "paths"):
            self.assertNotIn(field, sql)
        self.assertEqual((data["mode"], data["total"]), ("basic", 2))
        entity, source = data["results"]
        self.assertEqual(
            entity,
            {
                "kind": "software",
                "type_key": "software",
                "type_version": 1,
                "object_id": "app",
                "title": "MyApp",
                "url": self.entity.homepage,
            },
        )
        self.assertEqual(source["object_id"], str(self.entry.pk))
        self.assertEqual(source["label"], "来源已核对")
        for q, total in [
            ("myAPP", 2),
            ("公告", 1),
            ("正文", 1),
            ("/news", 1),
            ("/home", 1),
            ("插件", 0),
            ("历史", 0),
            ("%", 0),
        ]:
            with self.subTest(q=q):
                self.assertEqual(basic.search(q)["total"], total)

    def test_visibility_applies_to_current_and_old_revisions(self):
        for changes in (
            {"kind": "claim"},
            {"simulated": True},
            {"visible": False},
            {"current": None},
        ):
            with self.subTest(**changes):
                Entry.objects.filter(pk=self.entry.pk).update(**changes)
                self.assertEqual(basic.search()["total"], 1)
                for number in (None, 1, 3):
                    with self.assertRaises(Http404):
                        basic.object_data(self.entry.pk, number)
                self.entry.save()
        Revision.objects.filter(pk=self.current.pk).update(checked_at=None)
        self.assertEqual(basic.search()["total"], 1)
        with self.assertRaises(Http404):
            basic.object_data(self.entry.pk, 1)

    def test_self_review_and_independent_verification_are_distinct(self):
        Review.objects.create(action="accept", user=self.owner, revision=self.current)
        self.assertEqual(basic.object_data(self.entry.pk)["label"], "本人审核")
        Review.objects.create(
            action="verify", user=User.objects.create_user("reviewer"), revision=self.current
        )
        self.assertEqual(basic.search("公告")["results"][0]["label"], "已独立复核")

    @patch("wiki.basic.PAGE_SIZE", 1)
    def test_web_api_and_unpaged_json_export(self):
        page = self.client.get("/", {"q": "MyApp", "page": 2, "category": "其他"})
        self.assertContains(page, "发布公告")
        self.assertNotContains(page, "插件分类")
        self.assertNotContains(page, "插件摘要")
        self.assertEqual((page.context["page"], page.context["pages"]), (2, 2))
        response = self.client.post(
            "/api/v1/search", {"q": "MyApp", "page": 2}, content_type="application/json"
        ).json()
        self.assertEqual(response["mode"], "basic")
        self.assertEqual(response["results"][0]["object_id"], str(self.entry.pk))
        output = self.client.get("/entries/export/", {"q": "MyApp", "page": 2})
        self.assertIn("attachment", output["Content-Disposition"])
        self.assertEqual(len(output.json()["results"]), 2)
        self.assertNotContains(output, "历史正文")
        self.assertNotContains(output, "插件")
        self.assertEqual(
            self.client.get("/entries/export/?q=home").json()["results"][0]["object_id"], "app"
        )
        self.assertEqual(self.client.get("/entries/export/?q=none").json()["results"], [])

    def test_export_keeps_distinct_ids_with_identical_titles_across_batches(self):
        Software.objects.bulk_create(Software(slug=f"item-{i}", name="App") for i in range(501))
        rows = self.client.get("/entries/export/").json()["results"]
        self.assertEqual(len({row["object_id"] for row in rows}), 503)
        self.assertEqual(rows[-1]["object_id"], str(self.entry.pk))

    @override_settings(PROJECTWIKI_PLUGINS={"discovery": "wiki.catalog"})
    def test_basic_detail_links_preserve_mode_and_search_with_discovery_installed(self):
        listing = self.client.get("/entries/", {"q": "MyApp"})
        self.assertContains(listing, 'href="/entries/">清空搜索')
        url = f"/entries/{self.entry.pk}/?mode=basic"
        self.assertContains(listing, f"{url}&amp;q=MyApp&amp;page=1")
        detail = self.client.get(f"{url}&q=MyApp&page=1&revision=1")
        self.assertTemplateUsed(detail, "wiki/core/record.html")
        self.assertContains(detail, 'href="/entries/?q=MyApp&amp;page=1"')
        self.assertContains(detail, f'href="{url}&amp;q=MyApp&amp;page=1"')

    def test_only_public_history_is_addressable(self):
        path = f"/entries/{self.entry.pk}/"
        detail = self.client.get(path)
        self.assertContains(detail, "历史正文")
        for private in ("竞争提案", "待审核", "已拒绝", "已撤回"):
            self.assertNotContains(detail, private)
        self.assertContains(self.client.get(path, {"revision": 1}), "查看当前修订")
        api = f"/api/v1/objects/{self.entry.pk}"
        self.assertFalse(self.client.get(api, {"revision": 1}).json()["current"])
        for number in (2, 4, 5, 6, 0, "abc", "9" * 100):
            for url in (path, api):
                with self.subTest(url=url, number=number):
                    self.assertEqual(self.client.get(url, {"revision": number}).status_code, 404)
