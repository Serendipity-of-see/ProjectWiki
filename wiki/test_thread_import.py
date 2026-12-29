"""Discussion context stays local. Only the selected source may enter review."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import TestCase, override_settings

from . import workflow
from .import_contract import checked
from .models import Revision, Software
from .test_workflow import account
from .thread_meta import metadata

ROOT = "https://github.com/Team/Tool/issues/8"
USER = {"id": 32, "type": "User", "login": "skip-name"}


def discussion():
    records = []
    for n, text in enumerate(["我已经用了这个插件半年。", "我已经放弃使用了。"], 1):
        records.append(
            {
                "title": f"演示评论 {n}",
                "text": text,
                "url": f"{ROOT}#issuecomment-{n}",
                "published_at": f"2026-01-0{n}",
                "thread": metadata(ROOT, USER, "NONE", "comment"),
            }
        )
    return [
        {
            "name": "Tool",
            "summary": "测试用讨论",
            "url": ROOT.split("/issues/")[0],
            "records": records,
        }
    ]


class ThreadImportTests(TestCase):
    def setUp(self):
        self.enterContext(self.settings(LOCAL=Path(self.enterContext(TemporaryDirectory()))))
        self.rows = discussion()
        self.enterContext(patch("wiki.external_github.snapshot", return_value=self.rows))
        self.client.force_login(account("writer"))
        Software.objects.create(slug="tool", name="Tool", homepage=self.rows[0]["url"])

    def view(self, mode="signals"):
        return self.client.get("/imports/", {"source": "github", "filter": mode, "thread": ROOT})

    def send(self, key, label=None):
        data = {"source": "github", "selected": key}
        if label:
            data["label_" + key] = label
        return self.client.post("/imports/", data)

    def test_explicit_label_and_review_keep_context_out_of_public_data(self):
        response = self.view()
        first, last = response.context["page"]
        self.assertContains(response, "放弃使用线索")
        self.assertEqual(last["signal"]["related"], [first["url"]])
        author = self.rows[0]["records"][0]["thread"]["author"]
        self.assertNotContains(response, author)
        self.assertEqual(self.send(first["key"], "随便标注").status_code, 409)
        self.assertEqual(self.send(first["key"], "持续使用").status_code, 302)
        pending = Revision.objects.get()
        self.assertEqual(pending.status, "pending")
        self.assertEqual(pending.attributes, {"source_type": "feedback", "tags": ["持续使用"]})
        self.assertNotIn(author, str(pending.attributes))
        workflow.review(account("reviewer", "review_source"), pending.pk, "accept")
        self.assertEqual(self.view("unchanged").context["page"][0]["url"], first["url"])
        self.rows[0]["records"][0]["text"] = "修正正文"
        change = self.view("changed").context["page"][0]
        self.assertEqual(change["source_type"], "feedback")
        self.assertEqual(self.send(change["key"]).status_code, 302)
        self.assertEqual(Revision.objects.get(status="pending").attributes, pending.attributes)

    def test_reclassification_keeps_topic_but_replaces_old_usage(self):
        self.rows[0]["records"][0]["tags"] = ["同步"]
        first = self.view().context["page"][0]
        self.send(first["key"], "持续使用")
        workflow.review(account("reviewer", "review_source"), Revision.objects.get().pk, "accept")
        self.rows[0]["records"][0]["text"] = "我已经停止使用。"
        changed = self.view("changed").context["page"][0]
        self.assertEqual(self.send(changed["key"], "放弃使用").status_code, 302)
        self.assertCountEqual(
            Revision.objects.get(status="pending").attributes["tags"], ["同步", "放弃使用"]
        )

    def test_role_change_invalidates_selection_and_bot_cannot_be_labeled(self):
        key = self.view().context["page"][0]["key"]
        self.rows[0]["records"][0]["thread"] = metadata(ROOT, {"type": "Bot"}, "NONE", "comment")
        self.assertEqual(self.send(key, "持续使用").status_code, 409)
        bot = self.view("threads").context["page"][0]
        self.assertFalse(bot["signal"])
        self.assertEqual(self.send(bot["key"], "持续使用").status_code, 409)
        self.assertFalse(Revision.objects.exists())

    @override_settings(PROJECTWIKI_THREAD_SIGNALS="")
    def test_default_classification_does_not_infer_feedback(self):
        first = self.view("threads").context["page"][0]
        self.assertFalse(first["signal"])
        self.assertEqual(self.send(first["key"]).status_code, 302)
        self.assertEqual(Revision.objects.get().attributes, {"source_type": "docs", "tags": []})

    @override_settings(PROJECTWIKI_THREAD_SIGNALS="wiki.invalid.summarize")
    def test_broken_plugin_does_not_suppress_sources(self):
        with self.assertLogs("wiki.import_views", "WARNING"):
            response = self.view("threads")
        self.assertContains(response, "线索分析不可用")
        self.assertEqual(len(response.context["page"]), 2)

    def test_scope_and_thread_validation(self):
        thread = self.rows[0]["records"][0]["thread"]
        self.assertNotEqual(
            thread["author"],
            metadata("https://github.com/team/other/issues/1", USER, "NONE", "issue")["author"],
        )
        self.assertEqual(
            thread["author"],
            metadata("https://github.com/team/tool/discussions/1", USER, "NONE", "discussion")[
                "author"
            ],
        )
        thread["url"] = "https://example.org/other"
        with self.assertRaises(ValueError):
            checked(self.rows)
