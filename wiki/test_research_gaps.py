"""Network boundaries and the feedback-to-stop transition, using real public revisions."""

import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from . import external_github, intake, workflow
from .models import Revision, Software
from .samples import populate
from .test_workflow import account, claim, post, source
from .thread_ranking import rank


def run_plan(*args, slug="joplin", version="2.14"):
    output = StringIO()
    call_command("research_gaps", slug, "--target-version", version, *args, stdout=output)
    return json.loads(output.getvalue())


class ResearchGapTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.editor = account("editor", "edit_analysis")
        cls.reviewer = account("reviewer", "review_source")
        populate(cls.editor, cls.reviewer)

    def setUp(self):
        self.enterContext(self.settings(LOCAL=Path(self.enterContext(TemporaryDirectory()))))
        self.discover = self.enterContext(
            patch.object(external_github, "discover_threads", return_value=([], []))
        )

    def test_auto_recalls_candidates_and_only_searches_confirmed_gaps(self):
        text = "无需另装备份插件，最好长期恢复附件"
        response = self.client.post(
            "/api/v1/auto-research", {"text": text}, content_type="application/json"
        )
        report = response.json()["report"]
        self.assertIn("joplin", [r["slug"] for r in report["results"]])
        self.assertTrue(
            all(s["action"] == "review" for r in report["results"] for s in r["follow_up"])
        )
        self.assertTrue(response.json()["history"]["warnings"])
        self.discover.assert_not_called()
        plan = run_plan("--text", text, "--preview")
        self.assertEqual(
            [(s["required"], s["action"]) for s in plan["follow_up"]],
            [(True, "stop"), (False, "search")],
        )
        self.discover.assert_called_once_with(
            "laurent22/joplin", "restore attachments", discussions=False
        )

    def test_auto_no_search_on_covered_unsafe_or_unknown_phrases(self):
        for text in (
            "无需另装备份插件",
            "不需要长期恢复附件",
            "仅在 Android 上长期恢复附件",
            "长期恢复附件，禁止联网",
            "完全未知",
            "长期恢复附件？",
        ):
            with self.subTest(text=text):
                self.assertFalse(run_plan("--text", text, "--collect")["searches"])
        with self.assertRaises(CommandError):
            run_plan("--text", "长期恢复附件", "--must", "history", "--preview")
        self.discover.assert_not_called()

    def test_auto_unlabelled_local_hit_prompts_review_before_discovery(self):
        call_command("sync_indexes", stdout=StringIO())
        pending = post(
            self.editor,
            source(
                software="joplin",
                source_type="feedback",
                version="2.14",
                tags=[],
                text="我试过长期恢复附件，仍有问题。",
            ),
        )
        with self.captureOnCommitCallbacks(execute=True):
            accepted = workflow.review(self.reviewer, pending["revision_id"], "accept")
        plan = run_plan("--text", "长期恢复附件", "--preview")
        self.assertIn(
            str(accepted.pk),
            [r["id"] for r in plan["history"]["results"] if r["kind"] == "feedback"],
        )
        step = plan["follow_up"][0]
        self.assertEqual(step["action"], "review")
        self.assertEqual(step["review_sources"][0]["entry_id"], str(accepted.entry_id))
        self.assertFalse(step["evidence"])
        self.discover.assert_not_called()
        workflow.review(self.reviewer, accepted.pk, "withdraw", reason="撤回")
        self.assertEqual(
            run_plan("--text", "长期恢复附件", "--preview")["follow_up"][0]["action"], "search"
        )
        self.discover.assert_called_once()

    def test_auto_checks_adverse_feedback_before_stopping(self):
        pending = post(
            self.editor,
            source(
                software="joplin",
                source_type="feedback",
                version="2.14",
                tags=["遇到问题"],
                text="随附备份插件无法启动。",
            ),
        )
        workflow.review(self.reviewer, pending["revision_id"], "accept")
        step = run_plan("--text", "无需另装备份插件", "--collect")["follow_up"][0]
        self.assertEqual(step["action"], "review")
        self.assertTrue(step["review_sources"])
        self.discover.assert_not_called()

    def test_auto_natural_language_keeps_shared_conditions_and_scope(self):
        text = "我想找一款支持按月保留的软件"
        data = self.client.post(
            "/api/v1/auto-research", {"text": text}, content_type="application/json"
        ).json()
        self.assertTrue(data["report"]["results"])
        self.assertEqual(data["report"]["results"][0]["checks"][0]["key"], "monthly")
        self.assertFalse(
            run_plan("--text", "我想找一款支持按月保留的安卓软件", "--preview")["follow_up"]
        )
        self.discover.assert_not_called()

    def test_auto_does_not_upgrade_plain_text_to_markdown(self):
        from .models import Condition

        Condition.objects.get_or_create(
            key="markdown",
            defaults=dict(label="笔记原稿为本地 Markdown 文件", aliases=["本地纯文本"]),
        )
        result = run_plan("--text", "本地纯文本", "--preview")
        self.assertFalse(result["follow_up"])
        self.discover.assert_not_called()

    def test_auto_rejects_untrusted_scope_and_execution_flags(self):
        for args in (
            {"candidate": "Joplin"},
            {"target_version": "2.14"},
            {"collect": True},
            {"project": "owner/repo"},
        ):
            response = self.client.post(
                "/api/v1/auto-research",
                {"text": "长期恢复附件", **args},
                content_type="application/json",
            )
            self.assertEqual(response.status_code, 400)
        self.discover.assert_not_called()

    def test_covered_negative_or_unknown_never_triggers_blanket_discovery(self):
        plan = run_plan("--must", "bundled", "--prefer", "unknown private text", "--collect")
        self.assertEqual([i["action"] for i in plan["follow_up"]], ["stop", "review"])
        self.assertTrue(plan["follow_up"][0]["evidence"])
        self.assertFalse(plan["searches"])
        self.assertEqual(
            run_plan("--must", "attachments", "--collect", version="latest")["follow_up"][0][
                "action"
            ],
            "review",
        )
        self.discover.assert_not_called()

    def test_read_only_web_and_command_mixed_directions(self):
        args = ["--must", "bundled", "--must", "attachments", "--prefer", "长期恢复附件"]
        plan = run_plan(*args)
        self.assertEqual(len(plan["follow_up"]), 2)
        response = self.client.get(
            "/research/",
            {"candidates": "joplin", "must": ["bundled", "attachments"], "target_version": "2.14"},
        )
        self.assertContains(response, "restore attachments")
        self.discover.assert_not_called()
        run_plan(*args, "--preview")
        self.discover.assert_called_once_with(
            "laurent22/joplin", "restore attachments", discussions=False
        )

    def test_reread_after_review_claim_and_revision_change(self):
        def action():
            return run_plan("--must", "attachments", "--collect")["follow_up"][0]["action"]

        self.assertEqual(action(), "search")
        pending = post(
            self.editor,
            source(
                software="joplin",
                source_type="feedback",
                version="2.14",
                tags=["attachments", "持续使用"],
                text="持续恢复附件半年",
            ),
        )
        self.assertEqual(action(), "search")
        accepted = workflow.review(self.reviewer, pending["revision_id"], "accept")
        self.assertEqual(action(), "review")
        step = run_plan("--must", "attachments")["follow_up"][0]
        self.assertFalse(step["evidence"])
        self.assertEqual(step["review_sources"][0]["entry_id"], str(accepted.entry_id))
        post(
            self.editor,
            claim(accepted.pk, software="joplin", condition="attachments", version="2.14"),
        )
        self.assertEqual(action(), "stop")
        self.discover.assert_called_with(
            "laurent22/joplin", "restore attachments", discussions=False
        )
        self.assertEqual(self.discover.call_count, 2)
        workflow.review(self.reviewer, accepted.pk, "withdraw", reason="撤回依据")
        self.assertNotEqual(action(), "stop")

    @override_settings(PROJECTWIKI_THREAD_QUERIES={"attachments": "backup", "history": "backup"})
    def test_same_query_merged_and_no_application_writes(self):
        before = Revision.objects.count()
        plan = run_plan("--must", "attachments", "--prefer", "history", "--collect")
        self.assertEqual(plan["searches"][0]["conditions"], ["attachments", "history"])
        self.assertEqual(Revision.objects.count(), before)
        self.discover.assert_called_once()

    def test_ambiguous_repository_is_not_a_route_or_owner(self):
        repo = "https://github.com/laurent22/joplin"
        record = [dict(name="Joplin", summary="Details", url=repo)]
        self.assertEqual(intake.preview(record)[0]["software"], "joplin")
        Software.objects.create(slug="ambiguous", name="Other", homepage=repo)
        self.assertFalse(intake.preview(record)[0]["software"])
        self.assertFalse(run_plan("--must", "attachments", "--collect")["searches"])
        self.discover.assert_not_called()

    def test_no_coverage_no_network(self):
        with self.settings(PROJECTWIKI_PLUGINS={}), self.assertRaises(CommandError):
            run_plan("--must", "attachments", "--collect")
        self.discover.assert_not_called()

    def test_uploaded_screenshot_cannot_qualify_for_attachment_research(self):
        self.discover.return_value = (
            [
                dict(
                    url="https://github.com/laurent22/joplin/issues/8",
                    title="Restore text",
                    text="I used v2.14 for months. https://github.com/user-attachments/assets/123",
                    role="participant",
                    snippets=[],
                    target="laurent22/joplin#8:comments",
                )
            ],
            [],
        )
        with patch.object(external_github, "collect") as read:
            result = run_plan("--must", "attachments", "--collect")
            self.assertEqual(result["searches"][0]["attempts"], 0)
            read.assert_not_called()

    def test_selected_thread_does_not_close_gap_without_public_review(self):
        self.discover.return_value = (
            [
                dict(
                    url="https://github.com/laurent22/joplin/issues/9",
                    title="Restore attachments",
                    text="I used v2.14 for months.",
                    role="participant",
                    snippets=[],
                    target="laurent22/joplin#9:comments",
                )
            ],
            [],
        )
        before = Revision.objects.count()
        with patch.object(
            external_github,
            "collect",
            return_value=(
                [dict(name="Joplin", summary="test", url="https://github.com/laurent22/joplin")],
                {},
                0,
            ),
        ) as fetch:
            result = run_plan("--must", "bundled", "--must", "attachments", "--collect")
            self.assertEqual(result["searches"][0]["attempts"], 1)
            self.assertEqual(fetch.call_args.args[0], ["laurent22/joplin#9:comments"])
        self.assertEqual(Revision.objects.count(), before)
        self.assertEqual(run_plan("--must", "attachments")["follow_up"][0]["action"], "search")

    def test_focus_ranking_does_not_treat_similar_versions_as_equal(self):
        def row(url, body):
            return dict(
                url=url,
                title="backup",
                text=body,
                role="participant",
                snippets=[],
                focus={"version": "2.14", "needs": ["continued"]},
            )

        rows = [
            row("1", "I used v2.140 for months."),
            row("2", "I stopped using 2.14 because of crashes."),
            row("3", "I used 2.14 for months."),
        ]
        self.assertEqual([x["url"] for x in rank(rows, "backup")], ["3", "2", "1"])
