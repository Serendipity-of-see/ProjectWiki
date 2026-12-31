"""Public snapshots are sufficient to signal a possible manual reconsideration."""

import json
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from . import excluded_watch
from .discovery.types import Claim, Dataset, Product, Source, Term
from .excluded_watch import capture, compare


class ExcludedWatchTests(TestCase):
    term = Term("sync", "文件同步", ("sync",))
    items = [dict(key="sync", label="文件同步", required=True, phrase="必须文件同步")]
    ref = Source(str(uuid4()), version="1", source_type="docs")
    claim = Claim(str(uuid4()), condition="sync", verdict="yes", evidence=(ref,))
    feedback = Source(
        str(uuid4()), version="1", source_type="feedback", text="文件同步恢复了，敏感正文"
    )

    def baseline(self, claims=(), sources=(), target="1", terms=()):
        dataset = Dataset(
            (Product("app", sources=(self.ref, *sources), claims=claims), Product("other")),
            (self.term, *terms),
        )
        return capture(dataset, ["app"], self.items, target)

    def test_revisions_are_private_and_recomparable_after_json_roundtrip(self):
        before = self.baseline(sources=(self.feedback,))
        encoded = json.dumps(before, ensure_ascii=False)
        self.assertNotIn("敏感正文", encoded)
        self.assertNotIn("必须文件同步", encoded)
        self.assertEqual(compare(json.loads(encoded), before), ([], False))
        self.assertEqual(compare(None, before), ([], True))
        self.assertEqual(compare(before, self.baseline()), ([], False))
        after = self.baseline(sources=(replace(self.feedback, number=2),))
        hints, incomplete = compare(before, after)
        self.assertFalse(incomplete)
        self.assertEqual(
            hints,
            [
                dict(
                    slug="app",
                    key="sync",
                    reason="feedback",
                    entry_id=self.feedback.entry_id,
                    number=2,
                )
            ],
        )

    def test_new_support_and_changed_vote_win_over_feedback(self):
        before = self.baseline()
        now = self.baseline((self.claim,), (self.feedback,), {"app": "1"})
        self.assertEqual(compare(before, now)[0][0]["reason"], "support")
        changed = self.baseline((replace(self.claim, number=2, verdict="no"),))
        self.assertEqual(compare(now, changed)[0][0]["reason"], "changed")
        self.assertEqual(compare(now, self.baseline((replace(self.claim, number=2),))), ([], False))
        self.assertEqual(compare(now, self.baseline(target={"app": "2"})), ([], True))

    def test_unrelated_ambiguous_and_wrong_versions_do_not_trigger(self):
        terms = (Term("server", "服务器", ("sync",)),)
        before = self.baseline(terms=terms)
        now = self.baseline(
            (replace(self.claim, version="2"), replace(self.claim, condition="server")),
            (
                replace(self.feedback, text="sync"),
                replace(self.feedback, version="2"),
                replace(self.feedback, version=""),
                replace(self.feedback, source_type="release"),
            ),
            terms=terms,
        )
        self.assertEqual(compare(before, now), ([], False))
        self.assertEqual(
            compare(
                self.baseline(), self.baseline(sources=(replace(self.feedback, text="async"),))
            ),
            ([], False),
        )

    def test_budget_never_creates_phantom_new_support(self):
        with patch.object(excluded_watch, "MAX_ROWS", 1):
            before = self.baseline((self.claim,), (self.feedback,))
            now = self.baseline((self.claim,))
        self.assertEqual(compare(before, now), ([], True))
