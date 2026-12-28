"""Exercise real signed-in editor actions and public, read-only result history."""

from unittest.mock import patch

from django.test import Client, TestCase

from . import workflow
from .models import Artifact
from .samples import populate
from .test_workflow import account


class ArtifactViewTests(TestCase):
    detail = "/software/joplin-backup/"
    page = detail + "results/"
    publish = {"action": "publish", "choice": "source", "base": ""}

    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        populate(cls.editor, cls.reviewer)

    def setUp(self):
        self.client.force_login(self.editor)

    def save(self, **fields):
        response = self.client.post(self.page, fields)
        self.assertRedirects(response, self.page, fetch_redirect_response=False)
        return self.client.get(self.page)

    def test_public_graph_links_to_exact_input_without_authorizing_writes(self):
        self.assertContains(self.client.get(self.detail), self.page)
        self.assertContains(self.client.get(self.page), "保存按功能分组")
        self.assertFalse(Artifact.objects.exists())
        self.save(**{**self.publish, "choice": "feature"})
        visitor = Client()
        page = visitor.get(self.page)
        self.assertContains(page, "wiki.by_feature")
        self.assertContains(page, "wiki.group_counts")
        self.assertContains(page, "去重合计 <strong>2</strong>")
        self.assertNotContains(page, "确认撤销")
        self.assertNotContains(page, "保存按功能分组")
        (card,) = page.context["cards"]
        self.assertEqual(len(card["groups"]), 3)
        for ref in card["inputs"]:
            self.assertContains(page, f"/entries/{ref['entry_id']}/?revision={ref['number']}")
        for user in (None, self.reviewer):
            if user:
                visitor.force_login(user)
            self.assertEqual(visitor.post(self.page, self.publish).status_code, 403)
        self.assertEqual(Artifact.objects.count(), 2)

    def test_manual_result_survives_withdrawal_and_republication(self):
        (card,) = self.save(**self.publish).context["cards"]
        names = ["<本站反馈>"]
        manual = {"action": "manual", "artifact": card["id"], "base": "", "names": names}
        self.save(**manual)
        self.assertEqual(
            self.client.post(self.page, {**manual, "names": ["其他"]}).status_code, 409
        )
        page = self.save(action="withdraw", artifact=card["id"])
        self.assertContains(page, "已撤销")
        self.assertContains(page, "&lt;本站反馈&gt;")
        self.assertNotContains(page, "<本站反馈>")
        self.assertEqual(
            {r["producer"]: r["state"] for r in page.context["cards"]},
            {"manual": "active", "wiki.by_source": "withdrawn"},
        )
        self.assertEqual(self.client.post(self.page, self.publish).status_code, 409)
        page = self.save(**{**self.publish, "base": card["id"]})
        self.assertContains(page, "按来源分组 · 第 2 版")
        self.assertContains(page, "上一版 · 第 1 版")

    def test_hidden_input_hides_history_and_blocks_cross_product_writes(self):
        (card,) = self.save(**self.publish).context["cards"]
        withdraw = {"action": "withdraw", "artifact": card["id"]}
        other = "/software/syncthing/results/"
        self.assertEqual(self.client.post(other, withdraw).status_code, 404)
        source = card["inputs"][0]
        workflow.review(self.reviewer, source["revision_id"], "withdraw", reason="撤回示例")
        page = Client().get(self.page)
        self.assertNotContains(page, card["id"])
        self.assertNotContains(page, source["title"])
        self.assertEqual(self.client.post(self.page, withdraw).status_code, 404)
        self.assertNotContains(self.client.get(self.page), card["id"])
        replacement = self.save(**self.publish)
        self.assertNotContains(replacement, card["id"])
        self.assertContains(replacement, "按来源分组 · 第 2 版")
        self.assertContains(replacement, "去重合计 <strong>1</strong>")

    def test_conflict_does_not_render_inputs_withdrawn_during_publication(self):
        from . import grouping

        (card,) = self.save(**self.publish).context["cards"]
        source = card["inputs"][0]
        arrange = grouping.arrange

        def withdraw(method, visible):
            layout = arrange(method, visible)
            workflow.review(self.reviewer, source["revision_id"], "withdraw", reason="撤回示例")
            return layout

        with patch("wiki.grouping.arrange", side_effect=withdraw):
            response = self.client.post(self.page, {**self.publish, "choice": "feature"})
        self.assertNotContains(response, card["id"], status_code=409)
        self.assertNotContains(response, source["entry_id"], status_code=409)
        self.assertNotContains(response, source["title"], status_code=409)

    def test_plugin_runtime_and_request_validation(self):
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.editor)
        self.assertEqual(csrf.post(self.page, self.publish).status_code, 403)
        for fields in (
            {"choice": "wiki.grouping.by_source"},
            {"choice": ["feature", "source"]},
            {"action": "unknown"},
            {"payload": "injected"},
            {"base": "abc"},
        ):
            self.assertEqual(self.client.post(self.page, self.publish | fields).status_code, 400)
        self.assertFalse(Artifact.objects.exists())
        self.save(**self.publish)
        self.client.post("/plugins/", {"action": "save", "enabled": "discovery"})
        page = self.client.get(self.page)
        self.assertContains(page, "版本来源与依赖")
        self.assertNotContains(page, "保存按功能分组")
        self.assertEqual(self.client.post(self.page, self.publish).status_code, 404)
        self.client.post("/plugins/", {"action": "disable-all"})
        self.assertEqual(self.client.get(self.page).status_code, 404)
        self.assertEqual(self.client.post(self.page, self.publish).status_code, 404)
