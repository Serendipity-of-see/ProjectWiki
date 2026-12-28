"""Exercise the replacement boundary with actual catalog, browser and API reads."""

from dataclasses import FrozenInstanceError, replace
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import OperationalError
from django.test import Client, TestCase

from . import catalog
from .discovery import decisions, statistics
from .discovery.pipeline import Pipeline
from .discovery.snapshot import load_dataset
from .discovery.types import Counts, Term
from .samples import populate


def duplicate_members(data):
    return {
        key: Counts(counts.sources * 2, counts.feedback * 3)
        for key, counts in statistics.statistics(data).items()
    }


def rerank(data, q):
    return {"syncthing": 1000, "joplin-backup": 10, "obsidian": 1}


duplicate_members.api_version = rerank.api_version = 1


class DiscoveryPipelineTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        populate(User.objects.create_user("editor"), User.objects.create_user("reviewer"))
        cls.data = load_dataset()

    def pipeline(self, **choices):
        return Pipeline(self.data, choices)

    def test_one_snapshot_supports_different_policies_without_db_access(self):
        with self.assertNumQueries(0):
            product = next(p for p in self.data.products if p.slug == "joplin-backup")
            by_id = {source.entry_id: source for source in product.sources}
            for claim in product.claims:
                for ref in claim.evidence:
                    self.assertIs(ref, by_id[ref.entry_id])
            with self.assertRaises(FrozenInstanceError):
                product.sources[0].title = "新标题"

            args = {"candidates": ["joplin-backup"], "must": ["bundled"]}
            original = catalog.search(**args, pipeline=self.pipeline())["results"][0]
            changed = catalog.search(
                **args, pipeline=self.pipeline(classification="usage", judgment="corroborated")
            )["results"][0]
            self.assertEqual((original["status"], changed["status"]), ("match", "unknown"))
            self.assertNotEqual(original["category"], changed["category"])
            for key in ("slug", "counts", "claims", "new_sources"):
                self.assertEqual(original[key], changed[key])
            self.assertEqual(original["counts"]["feedback"], 2)
            self.assertEqual(
                catalog.search(**args, pipeline=self.pipeline())["results"][0], original
            )

    def test_custom_ranking_never_changes_identity_hard_section_or_evidence(self):
        registry = {
            **settings.PROJECTWIKI_METHODS,
            "retrieval": {"test": ("实验排序", f"{__name__}.rerank")},
            "statistics": {"test": ("多次引用", f"{__name__}.duplicate_members")},
        }
        baseline = catalog.search(must=["bundled"], pipeline=self.pipeline())
        expected = {row["slug"]: row for row in baseline["results"]}
        with self.settings(PROJECTWIKI_METHODS=registry), self.assertNumQueries(0):
            pipe = self.pipeline(retrieval="test", statistics="test")
            result = catalog.search("any", must=["bundled"], pipeline=pipe)
            self.assertFalse(result["warnings"])
            self.assertEqual(
                result["results"],
                [expected[key] for key in ("joplin-backup", "syncthing", "obsidian")],
            )
            narrowed = catalog.search("any", candidates=["黑曜石"], pipeline=pipe)
            self.assertEqual([r["slug"] for r in narrowed["results"]], ["obsidian"])
            self.assertEqual(
                catalog.compare(["syncthing-fork"], [], [], pipeline=pipe)[0]["slug"],
                "syncthing-fork",
            )

    def test_compare_reuses_snapshot_and_calculated_results(self):
        judge = Mock(wraps=decisions.decide, api_version=1)
        stats = Mock(wraps=statistics.statistics, api_version=1)
        with (
            patch("wiki.discovery.snapshot.load_dataset", wraps=load_dataset) as load,
            patch("wiki.discovery.decisions.decide", judge),
            patch("wiki.discovery.statistics.statistics", stats),
        ):
            page = self.client.get("/", {"must": "bundled", "compare": ["obsidian", "joplin"]})
        load.assert_called_once()
        stats.assert_called_once()
        products = stats.call_args.args[0].products
        self.assertEqual(len(page.context["compare"]), 2)
        self.assertEqual(judge.call_count, len(products))
        for call, item in zip(judge.call_args_list, products, strict=True):
            self.assertIs(call.args[0], item)

    def test_exact_condition_beats_alias_and_ambiguous_names_are_reported(self):
        a = Term("bundled", "预装", ("附带",))
        b = Term("custom", "自定义", ("bundled", "附带"))
        for terms in ((a, b), (b, a)):
            with self.subTest(terms=terms):
                result = catalog.search(
                    must=["bundled", "附带"],
                    candidates=["joplin-backup"],
                    pipeline=Pipeline(replace(self.data, conditions=terms)),
                )
                (row,) = result["results"]
                self.assertEqual(result["unrecognized"], ["附带"])
                self.assertEqual([x["verdict"] for x in row["checks"]], ["yes", "unknown"])

    def test_only_requested_products_are_judged_and_errors_remain_local(self):
        default = decisions.decide

        def except_sync(product, requirements):
            if product.slug == "syncthing":
                raise RuntimeError
            return default(product, requirements)

        judge = Mock(side_effect=except_sync, api_version=1)
        with patch("wiki.discovery.decisions.decide", judge):
            pipe = self.pipeline()
            catalog.search("no_such_product", must=["bundled"], pipeline=pipe)
            catalog.search(pipeline=pipe)
            judge.assert_not_called()
            before = catalog.search("逐次核对全部附件", must=["bundled"], pipeline=pipe)
            self.assertFalse(before["warnings"])
            self.assertEqual(
                [call.args[0].slug for call in judge.call_args_list], ["joplin-backup"]
            )
            with self.assertLogs("wiki.discovery.pipeline", "WARNING"):
                both = catalog.search(
                    candidates=["joplin-backup", "syncthing"], must=["bundled"], pipeline=pipe
                )
            self.assertEqual(judge.call_count, 2)
            self.assertEqual([row["status"] for row in both["results"]], ["match", "unknown"])
            self.assertEqual(both["methods"]["judgment"]["state"], "failed")
            self.assertEqual(
                before, catalog.search("逐次核对全部附件", must=["bundled"], pipeline=pipe)
            )

    def test_malformed_method_metadata_falls_back_to_basic(self):
        item = catalog.search(candidates=["joplin-backup"])
        for methods in (None, {"statistics": "none"}):
            with (
                self.subTest(methods=methods),
                patch("wiki.catalog.search", return_value={**item, "methods": methods}),
                self.assertLogs("wiki.runtime", "WARNING"),
            ):
                self.assertTemplateUsed(
                    self.client.get("/software/joplin-backup/"), "wiki/core/index.html"
                )

    def test_invalid_outputs_are_contained_to_their_method(self):
        cases = (
            ("classification", "classification.classify", {"bad": "虚假分类"}),
            ("judgment", "decisions.decide", ()),
            ("retrieval", "retrieval.retrieve", {"joplin-backup": True}),
            (
                "statistics",
                "statistics.statistics",
                {p.slug: Counts(("bad",), ()) for p in self.data.products},
            ),
            ("identity", "identity.align", {"黑曜石": "unknown"}),
        )
        for slot, target, invalid in cases:
            with (
                self.subTest(slot=slot),
                patch("wiki.discovery." + target, Mock(api_version=1, return_value=invalid)),
                self.assertLogs("wiki.discovery.pipeline", "WARNING"),
            ):
                result = catalog.search(
                    "Backup",
                    candidates=["joplin-backup", "黑曜石"],
                    must=["bundled"],
                    pipeline=self.pipeline(),
                )
                self.assertEqual(len(result["warnings"]), 1)
                self.assertEqual(result["methods"][slot]["state"], "failed")
                (row,) = result["results"]
                self.assertEqual(row["category"], "" if slot == "classification" else "笔记")
                self.assertEqual(row["status"], "unknown" if slot == "judgment" else "match")
                self.assertEqual(row["counts"]["feedback"], None if slot == "statistics" else 2)

    def test_bad_configuration_and_version_do_not_disable_other_slots(self):
        for path in ("missing.nonexistent", "wiki.discovery.types.normalize"):
            registry = {**settings.PROJECTWIKI_METHODS, "retrieval": {"bad": ("损坏", path)}}
            with (
                self.settings(PROJECTWIKI_METHODS=registry),
                self.assertLogs("wiki.discovery.pipeline", "WARNING"),
            ):
                result = catalog.search("Backup", pipeline=self.pipeline(retrieval="bad"))
                self.assertNotIn(path, str(result))
                self.assertEqual(result["methods"]["retrieval"]["state"], "failed")
                self.assertEqual(result["results"][0]["counts"]["feedback"], 2)

    def test_database_and_access_failures_propagate(self):
        for error in (PermissionDenied, OperationalError):
            with (
                self.subTest(error=error),
                patch(
                    "wiki.discovery.statistics.statistics", Mock(api_version=1, side_effect=error)
                ),
                self.assertRaises(error),
            ):
                catalog.search(pipeline=self.pipeline())

    def test_browser_scope_and_no_discovery_side_effects_in_basic_mode(self):
        def search(client, **params):
            return client.post("/api/v1/search", params, content_type="application/json").json()

        before = self.client.get("/entries/export/").json()["results"]
        opts = dict(action="save", identity="exact", retrieval="names", statistics="off")
        self.client.post("/plugins/discovery/", opts)
        query = {"q": "逐次核对全部附件"}
        self.assertEqual(search(self.client, **query)["total"], 0)
        self.assertEqual(search(Client(), **query)["total"], 1)
        self.assertEqual(search(self.client, candidates=["黑曜石"])["total"], 0)
        self.assertIsNone(search(self.client)["results"][0]["counts"]["feedback"])
        with patch("wiki.discovery.snapshot.load_dataset") as load:
            self.assertNotIn("methods", search(self.client, mode="basic"))
            self.client.post("/plugins/", {"action": "disable-all"})
            self.assertEqual(search(self.client)["mode"], "basic")
            load.assert_not_called()
        self.client.post("/plugins/", {"action": "reset"})
        self.assertEqual(search(self.client, candidates=["黑曜石"])["total"], 1)
        self.assertEqual(search(self.client, **query)["total"], 1)
        self.assertEqual(self.client.get("/entries/export/").json()["results"], before)
