"""Check the resume summary in isolation from the configured page layout."""

from uuid import uuid4

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from .task_changes import references


class TaskChangesTemplateTests(SimpleTestCase):
    def render(self, *, report=None, **updates):
        changes = dict(version=3, comparable=True, incomplete=False)
        changes.update(updates)
        return render_to_string(
            "wiki/task_changes.html",
            dict(
                changes=changes,
                report=report,
                labels=[("sync", "本地同步")],
                state=dict(token="temporary", excluded=["other"]),
            ),
        )

    def test_missing_baseline_and_partial_summary_do_not_claim_no_changes(self):
        self.assertIn("未发现证据或判断变化", self.render())
        for values in (dict(comparable=False), dict(incomplete=True), dict(missing=1)):
            self.assertNotIn("未发现", self.render(**values))

    def test_changed_decision_and_new_feedback_link_to_current_records(self):
        current = dict(entry_id=str(uuid4()), number=4)
        hint = dict(entry_id=str(uuid4()), number=2)
        review = dict(entry_id=str(uuid4()), number=7, title="新增回访")
        step = dict(key="sync", reason="已有问题需复核", review_sources=[review])
        source = dict(current, title="同步测试")
        row = dict(slug="app", path="default", name="App", path_label="默认")
        check = dict(key="sync", reason="当前仅限内网", citations=[source])
        change = dict(
            slug="app",
            path="default",
            key="sync",
            before=dict(verdict="yes", action="stop"),
            after=dict(verdict="unknown", action="review"),
        )
        html = self.render(
            report=dict(results=[dict(row, checks=[check], follow_up=[step])], evidence=[source]),
            decisions=[change],
            evidence=[dict(current, previous=3)],
            reconsider=[dict(hint, slug="other", key="sync", reason="feedback")],
        )
        self.assertIn("满足（复用证据）", html)
        self.assertIn("待确认（先核对）", html)
        self.assertIn("本地同步", html)
        self.assertIn("当前仅限内网", html)
        self.assertIn("已有问题需复核", html)
        self.assertIn(f"{review['entry_id']}/?revision=7", html)
        self.assertEqual(
            references({"results": [{"follow_up": [step]}]}), {review["entry_id"]: review}
        )
        self.assertIn("第 3 版 → 第 4 版", html)
        self.assertIn(f"{current['entry_id']}/?revision=4", html)
        self.assertIn(f"{hint['entry_id']}/?revision=2", html)
        self.assertNotIn("?revision=3", html)
        self.assertIn("仍处于排除状态", html)
        self.assertIn('href="#restore-label"', html)
