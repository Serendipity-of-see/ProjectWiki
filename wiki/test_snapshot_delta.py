from copy import deepcopy

from django.test import SimpleTestCase

from .import_contract import checked
from .snapshot_delta import reconcile

HOME = "https://github.com/Team/Tool"
REPORT = {"title": "故障", "text": "导出失败", "url": HOME + "/issues/7", "tags": ["安卓", "导出"]}
PROJECT = {
    "name": "Tool",
    "summary": "导出笔记",
    "url": HOME,
    "tags": ["笔记", "导出"],
    "updated_at": "2025-01-01",
}
OTHER = {"name": "Other", "summary": "同步笔记", "url": "https://example.org/other"}


def sample(*records, **changes):
    return {**PROJECT, "records": list(records), **changes}


class SnapshotDeltaTests(SimpleTestCase):
    def test_incremental_preserves_unfetched_records_and_projects(self):
        extra = {**REPORT, "url": REPORT["url"] + "#post"}
        old = checked([sample(REPORT, extra), OTHER])
        updated = {**REPORT, "text": "已解决"}
        new = {**REPORT, "url": HOME + "/issues/8"}
        fetched = checked([sample(updated, new, summary="新简介", updated_at="2025-04-02")])
        rows, counts = reconcile(old, fetched)
        self.assertEqual(
            rows,
            checked(
                [sample(updated, extra, new, summary="新简介", updated_at="2025-04-02"), OTHER]
            ),
        )
        self.assertEqual(counts, {"added": 1, "changed": 2, "unchanged": 0, "removed": 0})
        replay, counts = reconcile(rows, fetched)
        self.assertEqual(replay, rows)
        self.assertEqual(counts, {"added": 0, "changed": 0, "unchanged": 3, "removed": 0})

    def test_legacy_project_and_explicit_replacement(self):
        old = checked([sample(REPORT), OTHER])
        fetched = checked([PROJECT])
        self.assertEqual(
            reconcile(old, fetched), (old, {"added": 0, "changed": 0, "unchanged": 1, "removed": 0})
        )
        rows, counts = reconcile(old, fetched, replace=True)
        self.assertEqual(rows, fetched)
        self.assertEqual(counts, {"added": 0, "changed": 0, "unchanged": 1, "removed": 2})

    def test_equivalent_aliases_and_duplicates_keep_original_observation(self):
        old = checked([sample(REPORT)])
        alias = {
            **REPORT,
            "url": REPORT["url"].lower() + "?utm_source=feed",
            "tags": REPORT["tags"][::-1],
        }
        fetched = checked(
            [
                sample(
                    alias,
                    updated_at="2025-04-02",
                    url=HOME.lower() + ".git/",
                    tags=PROJECT["tags"][::-1],
                ),
                sample(REPORT),
            ]
        )
        before = deepcopy((old, fetched))
        rows, counts = reconcile(old, fetched)
        self.assertEqual(rows, old)
        self.assertEqual(counts, {"added": 0, "changed": 0, "unchanged": 2, "removed": 0})
        rows[0]["records"][0]["tags"].clear()
        self.assertEqual((old, fetched), before)

    def test_two_partial_rows_can_add_records_to_one_project(self):
        followup = {**REPORT, "url": REPORT["url"] + "#followup"}
        rows, counts = reconcile([], checked([sample(REPORT), sample(followup, REPORT)]))
        self.assertEqual(rows, checked([sample(REPORT, followup)]))
        self.assertEqual(counts, {"added": 3, "changed": 0, "unchanged": 0, "removed": 0})

    def test_reject_conflicting_content_or_ownership(self):
        moved = {**OTHER, "records": [REPORT]}
        for batch in (
            [PROJECT, {**PROJECT, "summary": "其他简介"}],
            [sample(REPORT, {**REPORT, "version": "2"})],
            [sample(REPORT), moved],
            [sample({**REPORT, "url": HOME})],
            [sample({**REPORT, "url": OTHER["url"]}), OTHER],
        ):
            with self.subTest(batch=batch), self.assertRaises(ValueError):
                reconcile([], checked(batch))
        for replace in (False, True):
            with self.subTest(replace=replace), self.assertRaises(ValueError):
                reconcile(checked([sample(REPORT)]), checked([moved]), replace=replace)
