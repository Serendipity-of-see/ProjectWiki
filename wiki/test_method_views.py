"""Check display of discovery results independently of the active workspace layout."""

from django.contrib.auth.models import User
from django.test import TestCase

from .samples import populate


class MethodViewTests(TestCase):
    detail = "/software/joplin-backup/"

    @classmethod
    def setUpTestData(cls):
        populate(User.objects.create_user("editor"), User.objects.create_user("reviewer"))

    def choose(self, **methods):
        response = self.client.post("/plugins/discovery/", {"action": "save", **methods})
        self.assertRedirects(response, "/plugins/", fetch_redirect_response=False)

    def test_unknown_is_not_zero_and_no_stale_filters_survive(self):
        self.choose(classification="off", statistics="off")
        page = self.client.get(
            "/", {"category": "笔记", "sort": "feedback", "compare": ["joplin", "joplin-backup"]}
        )
        self.assertContains(page, "未分类")
        self.assertContains(page, "<td>未统计</td>", count=2)
        self.assertNotContains(page, "反馈最多")
        self.assertNotContains(page, "资料最多")
        self.assertNotContains(page, "None")
        self.assertEqual((page.context["total"], page.context["category"]), (6, ""))
        self.assertEqual(page.context["sort"], "relevance")
        self.client.post("/preferences/", {"layout": "grid"}, HTTP_ACCEPT="application/json")
        self.assertContains(self.client.get("/"), "反馈未统计", count=6)
        detail = self.client.get(self.detail)
        self.assertContains(detail, '<span class="category">未分类</span>')
        self.assertContains(detail, "未统计")
        self.assertTrue(detail.context["feedback"])

    def test_selected_category_and_notes_follow_the_candidate(self):
        self.choose(classification="usage", statistics="external")
        page = self.client.get("/", {"compare": "joplin-backup"})
        detail = self.client.get(self.detail)
        category = page.context["compare"][0]["category"]
        self.assertIn(category, {"多种用法", "单一用法"})
        self.assertContains(detail, f'<span class="category">{category}</span>')
        for response in (page, detail):
            self.assertContains(response, "更换算法")
            self.assertContains(response, "反馈")
            self.assertNotContains(response, "未统计")

    def test_stricter_rule_applies_to_list_comparison_and_detail_with_same_citation(self):
        query = {"must": "bundled", "compare": "joplin-backup"}
        before = self.client.get(self.detail, query).context["item"]
        self.assertEqual(before["status"], "match")
        self.choose(judgment="corroborated")
        page = self.client.get("/", query)
        detail = self.client.get(self.detail, query)
        for response in (page, detail):
            self.assertContains(response, "肯定结论需两条资料")
            self.assertContains(response, "需要至少两条不同的原始资料")
        result = next(row for row in page.context["results"] if row["slug"] == "joplin-backup")
        for row in (result, page.context["compare"][0], detail.context["item"]):
            self.assertEqual(row["status"], "unknown")
            self.assertEqual(row["checks"][0]["citations"], before["checks"][0]["citations"])

    def test_discovery_without_workspace_shows_the_same_unavailable_statistics(self):
        self.choose(statistics="off")
        self.client.post("/plugins/", {"action": "save", "enabled": "discovery"})
        page = self.client.get("/")
        self.assertTemplateUsed(page, "wiki/core/results.html")
        self.assertContains(page, "资料和反馈未统计", count=6)

    def test_full_plugin_shutdown_does_not_show_discovery_preferences_or_sorting(self):
        self.choose(classification="usage", statistics="external")
        self.client.post("/plugins/", {"action": "disable-all"})
        page = self.client.get("/", {"sort": "feedback", "category": "单一用法"})
        self.assertTemplateUsed(page, "wiki/core/index.html")
        self.assertNotContains(page, 'name="sort"')
        self.assertNotContains(page, "更换算法")
        self.assertNotContains(page, "单一用法")
