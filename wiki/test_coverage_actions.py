"""Coverage states and the narrower right to spend a discovery request."""

from dataclasses import replace
from unittest import TestCase

from .coverage_policy import evaluate
from .discovery.types import Claim, Product, Source
from .research_extensions import _action


class CoverageActionTests(TestCase):
    report = Source("r", source_type="feedback", version="1", tags=("实际使用",))
    claim = Claim("c", condition="offline", verdict="yes", evidence=(report,), version="1")
    product = Product("tool", sources=(report,), claims=(claim,))
    check = {"key": "offline", "label": "离线", "known": True, "claims": ["c"], "verdict": "yes"}

    def outcome(self, product, target="1", **changes):
        check = {**self.check, **changes}
        row = evaluate(product, [check], target, "default")[0]
        return _action(row, check, target)

    def test_each_search_type_or_pause(self):
        self.assertEqual(self.outcome(Product("tool"), verdict="unknown"), ("search", "missing"))
        self.assertEqual(self.outcome(self.product), ("search", "continued"))
        self.assertEqual(
            self.outcome(self.product, "2", claims=[], verdict="unknown"), ("search", "version")
        )
        no = replace(self.product, claims=(replace(self.claim, verdict="no"),))
        self.assertEqual(self.outcome(no, verdict="no"), ("search", "failure"))
        report = replace(self.report, tags=("持续使用",))
        enough = replace(
            self.product, sources=(report,), claims=(replace(self.claim, evidence=(report,)),)
        )
        self.assertEqual(self.outcome(enough), ("stop", "covered"))

    def test_existing_feedback_is_reviewed_before_search(self):
        for tag in ("offline", "离线"):
            extra = replace(self.report, entry_id="new", tags=(tag, "持续使用"))
            local = replace(self.product, sources=(self.report, extra))
            for product in (local, replace(local, claims=())):
                self.assertEqual(self.outcome(product), ("review", "review"))
            unrelated = replace(local, sources=(self.report, replace(extra, version="0")))
            self.assertEqual(self.outcome(unrelated), ("search", "continued"))

    def test_ambiguity_or_stale_data_requires_review(self):
        self.assertEqual(self.outcome(Product("tool"), known=False), ("review", "review"))
        for target in ("", "latest", "未知"):
            for product in (self.product, Product("tool")):
                self.assertEqual(self.outcome(product, target), ("review", "review"))
        for product in (
            replace(self.product, stale=frozenset({("default", "offline")})),
            replace(
                self.product, claims=(self.claim, replace(self.claim, entry_id="d", verdict="no"))
            ),
        ):
            self.assertEqual(self.outcome(product), ("review", "review"))

    def test_legacy_and_invalid_plugin_actions(self):
        for state in ("gap", "recheck"):
            self.assertEqual(_action({"state": state}, self.check, "1"), ("review", "review"))
        self.assertEqual(_action({"state": "enough"}, self.check, "1"), ("stop", "covered"))
        for state, action, need in (
            ("gap", "stop", "covered"),
            ("enough", "search", "missing"),
            ("gap", "search", "failure"),
            ("recheck", "search", "continued"),
        ):
            with self.assertRaises(ValueError):
                _action(dict(state=state, action=action, need=need), self.check, "1")
