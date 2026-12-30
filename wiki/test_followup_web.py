"""The research page explains a plan without executing it or printing it twice."""

from unittest.mock import patch

from django.test import TestCase


class FollowUpWebTests(TestCase):
    def render_plan(self, *actions):
        row = {
            "slug": "example",
            "name": "Example",
            "path_label": "本地同步",
            "threads": [],
            "topics": [],
            "documents": [],
            "coverage": [{"label": "旧版重复判断", "state": "enough"}],
            "follow_up": list(actions),
        }
        page = {"results": [row], "relations": [], "evidence": [], "total": 1}
        with (
            patch("wiki.research_views.report", return_value=page),
            patch("wiki.external_github.discover_threads") as search,
        ):
            response = self.client.get(
                "/research/", {"q": "同步需求", "target_version": "2", "candidates": "example"}
            )
            search.assert_not_called()
        return response

    def test_plan_displays_only_actionable_queries_and_keeps_user_scope(self):
        response = self.render_plan(
            dict(action="stop", label="离线", required=True, reason="已有记录", query="skip-it"),
            dict(action="review", label="版本", reason="确认版本", query="check-first"),
            dict(
                action="search",
                label="备份",
                reason="缺少持续反馈",
                project="team/app",
                query="WebDAV <b>sync</b>",
            ),
        )
        for text in (
            "不会自动联网搜索",
            "离线 · 暂缓重复查证",
            "版本 · 优先核对",
            "备份 · 建议补查",
            "缺少持续反馈",
            "team/app",
            "WebDAV &lt;b&gt;sync&lt;/b&gt;",
            'type="hidden" name="q" value="同步需求"',
        ):
            self.assertContains(response, text, count=1)
        for text in ("旧版重复判断", "skip-it", "check-first", "<b>sync</b>"):
            self.assertNotContains(response, text)

    def test_empty_plan_cannot_promise_coverage(self):
        response = self.render_plan()
        self.assertContains(response, "不能据此判定证据充分")
        self.assertNotContains(response, "暂缓重复查证")
