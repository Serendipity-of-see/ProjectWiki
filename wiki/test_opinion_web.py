from django.conf import settings
from django.test import TestCase

from .samples import populate
from .test_workflow import account, batch, source
from .workflow import review, submit

PLUGIN_API = 1


def summarize(feedback):
    """Broken provider installed only for this test module through test settings."""
    return {"total": len(feedback)}


class OpinionWebTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        cls.writer = account("writer")
        populate(cls.editor, cls.reviewer)
        cls.submit_feedback(
            "待审反馈不进入评价",
            "同步很慢，运行崩溃。",
            "https://example.org/opinion/pending",
            review_it=False,
        )
        cls.records = [
            cls.submit_feedback(
                "同步慢但连接稳定",
                "同步很慢，附件导出不便。但同步效果良好。",
                "https://example.org/opinion/1",
                version="2.14",
                published_at="2026-06-01",
            ),
            cls.submit_feedback(
                "运行稳定但占内存",
                "运行稳定，配置方便，但内存占用高。",
                "https://example.org/opinion/2",
                version="2.14",
                published_at="2026-06-02",
            ),
            cls.submit_feedback(
                "安装配置顺利",
                "运行稳定，配置方便。",
                "https://example.org/opinion/3",
                published_at="2026-06-03",
            ),
            cls.submit_feedback(
                "同步失败且剪藏失效",
                "同步失败，网页剪藏失效。",
                "https://example.org/opinion/4",
                version="3.0",
                published_at="2026-06-04",
            ),
            cls.submit_feedback(
                "只有使用记录",
                "没有足够评价信息。",
                "https://example.org/opinion/5",
            ),
        ]

    @classmethod
    def submit_feedback(cls, title, text, url, *, version="", published_at="", review_it=True):
        optional = {}
        if version:
            optional["version"] = version
        if published_at:
            optional["published_at"] = published_at
        item = source(
            software="joplin",
            title=title,
            text=text,
            url=url,
            source_type="feedback",
            tags=["实际使用"],
            **optional,
        )
        receipt = submit(cls.writer, batch(item))["items"][0]
        if review_it:
            review(cls.reviewer, receipt["revision_id"], "accept")
        return receipt

    def test_detail_page_shows_overall_categories_features_and_traceable_reasons(self):
        page = self.client.get("/software/joplin/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "功能评价与反馈原因")
        self.assertContains(page, "wiki/opinions.css")
        self.assertNotContains(page, "待审反馈不进入评价")
        opinions = page.context["opinions"]
        self.assertEqual(
            (
                opinions["total"],
                opinions["unique"],
                opinions["opinion_count"],
                opinions["positive"],
                opinions["negative"],
                opinions["mixed"],
                opinions["neutral"],
                opinions["unknown"],
                opinions["index"],
            ),
            (5, 5, 10, 1, 1, 2, 0, 1, 50),
        )
        self.assertEqual(
            {
                item["feature"]: (item["positive"], item["negative"], item["index"])
                for item in opinions["features"]
            },
            {
                "同步": (1, 2, 33),
                "数据导出": (0, 1, 0),
                "稳定性": (2, 0, 100),
                "安装配置": (2, 0, 100),
                "资源占用": (0, 1, 0),
                "网页剪藏": (0, 1, 0),
            },
        )
        groups = {group["polarity"]: group for group in opinions["groups"]}
        self.assertEqual(list(groups), ["positive", "negative"])
        # Mixed reviews appear on both sides of the sentiment views.
        self.assertEqual((groups["positive"]["count"], groups["negative"]["count"]), (3, 3))
        slow = next(item for item in groups["negative"]["reasons"] if item["reason"] == "同步缓慢")
        self.assertEqual(slow["count"], 1)
        ref = slow["refs"][0]
        self.assertEqual(ref["quote"], "同步很慢，附件导出不便。")
        self.assertEqual(ref["title"], "同步慢但连接稳定")
        self.assertEqual(ref["url"], "https://example.org/opinion/1")
        self.assertEqual(ref["published_at"], "2026-06-01")
        self.assertEqual(ref["version"], "2.14")
        self.assertContains(page, "同步很慢，附件导出不便。")
        self.assertContains(page, "观点摘录规则 v1")
        self.assertContains(page, f'href="/entries/{ref["entry_id"]}/?revision=1"')
        self.assertContains(page, "核对原帖")
        self.assertContains(page, "基于 5 条公开反馈")

    def test_disabling_browser_plugin_keeps_feedback_and_removes_opinions_only(self):
        response = self.client.post("/plugins/", {"action": "save", "enabled": ["discovery"]})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        page = self.client.get("/software/joplin/")
        self.assertEqual(page.status_code, 200)
        self.assertIsNone(page.context["opinions"])
        self.assertNotContains(page, "功能评价与反馈原因")
        self.assertNotContains(page, "wiki/opinions.css")
        self.assertContains(page, "同步慢但连接稳定")
        self.assertContains(page, "以下逐条展示原文")

    def test_failed_opinion_plugin_hides_section_without_hiding_feedback(self):
        providers = dict(settings.PROJECTWIKI_PLUGINS)
        providers["opinions"] = __name__
        with (
            self.settings(PROJECTWIKI_PLUGINS=providers),
            self.assertLogs("wiki.runtime", "WARNING"),
        ):
            page = self.client.get("/software/joplin/")
        self.assertEqual(page.status_code, 200)
        self.assertIsNone(page.context["opinions"])
        self.assertNotContains(page, "功能评价与反馈原因")
        self.assertNotContains(page, "wiki/opinions.css")
        self.assertContains(page, "同步慢但连接稳定")
