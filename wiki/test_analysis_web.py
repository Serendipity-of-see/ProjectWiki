"""Editor-only sharing and public comparison from the same revision."""

from unittest.mock import patch

from django.test import Client, TestCase

from . import ai_rules, analysis_artifacts, workflow
from .feedback_artifacts import current_feedback
from .models import Artifact, Software
from .samples import populate
from .test_workflow import account


class AnalysisWebTests(TestCase):
    page = "/software/joplin-backup/results/"
    other = "/software/syncthing/results/"

    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        populate(cls.editor, cls.reviewer)
        cls.row = current_feedback(Software.objects.get(pk="joplin-backup")).first()
        cls.share = {"action": "classify", "revision": cls.row.pk}

    def setUp(self):
        self.client.force_login(self.editor)

    def test_share_compare_and_withdraw_only_one_algorithm(self):
        self.assertContains(self.client.get(self.page), "按站内规则归类并共享")
        with (
            self.settings(PROJECTWIKI_AI_TASKS={"classify": ("deepseek", "test", "1")}),
            patch("wiki.ai_providers.deepseek") as service,
        ):
            for _ in range(2):
                self.assertRedirects(self.client.post(self.page, self.share), self.page)
            service.assert_not_called()
        first = Artifact.objects.get()
        quote = self.row.text[:10]
        with (
            patch.object(ai_rules, "ALGORITHM_VERSION", "2", create=True),
            patch.object(
                ai_rules, "analyze", return_value={"labels": ["实际使用"], "quote": quote}
            ),
        ):
            self.assertRedirects(self.client.post(self.page, self.share), self.page)
        visitor = Client()
        page = visitor.get(self.page)
        self.assertContains(page, "算法结果有差异")
        self.assertContains(page, "2 项可复用")
        self.assertContains(page, quote)
        self.assertContains(page, f"/entries/{self.row.entry_id}/?revision={self.row.number}")
        self.assertNotContains(page, "撤销这项分析")
        withdraw = {"action": "withdraw_analysis", "artifact": first.pk}
        self.assertEqual(visitor.post(self.page, withdraw).status_code, 403)
        self.assertEqual(self.client.post(self.other, withdraw).status_code, 404)
        self.assertRedirects(self.client.post(self.page, withdraw), self.page)
        page = visitor.get(self.page)
        self.assertContains(page, "1 项可复用")
        self.assertContains(page, "已撤销")
        self.assertNotContains(page, "算法结果有差异")
        workflow.review(self.reviewer, self.row.pk, "withdraw", reason="隐藏反馈")
        self.assertNotContains(visitor.get(self.page), str(first.pk))
        self.assertEqual(self.client.post(self.page, self.share).status_code, 404)

    def test_other_tasks_display_source_text_and_dictionary(self):
        for task, args in (("decompose", {}), ("align", {"phrase": self.row.text[:8]})):
            analysis_artifacts.share(self.editor, self.row, task=task, rules=ai_rules, **args)
        page = Client().get(self.page)
        self.assertContains(page, "需求拆解")
        self.assertContains(page, "功能对齐")
        self.assertContains(page, "词表指纹")
        self.assertContains(page, self.row.text[:8])

    def test_scope_fields_permission_and_plugin_are_checked(self):
        self.assertEqual(Client().post(self.page, self.share).status_code, 403)
        self.assertEqual(self.client.post(self.other, self.share).status_code, 404)
        for extra in (
            {"revision": 2**64},
            {"revision": ["1", "2"]},
            {"payload": "{}"},
            {"model": "deepseek"},
        ):
            self.assertEqual(self.client.post(self.page, self.share | extra).status_code, 400)
        self.client.post("/plugins/", {"action": "save", "enabled": "discovery"})
        self.assertNotContains(self.client.get(self.page), "按站内规则归类并共享")
        self.assertEqual(self.client.post(self.page, self.share).status_code, 404)
        self.assertFalse(Artifact.objects.exists())
