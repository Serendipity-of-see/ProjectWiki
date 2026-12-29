from dataclasses import replace
from unittest import TestCase

from .coverage_policy import applicability, evaluate
from .discovery.types import Claim, Product, Source


class CoverageTests(TestCase):
    report = Source("r", source_type="feedback", version="2.14", tags=("持续使用",))
    check = {"key": "offline", "claims": ["c"], "verdict": "yes"}

    def product(self, *sources, key="offline", verdict="yes"):
        claim = Claim("c", condition=key, verdict=verdict, evidence=sources, version="2.14")
        return Product("joplin", sources=sources, claims=(claim,))

    def outcome(self, product, target="2.14", check=None):
        return evaluate(product, [check or self.check], target, "default")[0]

    def test_only_exact_known_version_can_pause(self):
        product = self.product(self.report)
        for target, version, expected in [
            ("2.14", "2.14", "exact"),
            ("2.14", "", "unknown"),
            ("", "2.14", "unspecified"),
            ("latest", "latest", "unspecified"),
            ("2.14", "未注明", "unknown"),
            ("2.14", "v2.14", "different"),
            ("2.14", "2.14.1", "different"),
            ("2.14", "2.14 起", "different"),
        ]:
            self.assertEqual(applicability(version, target), expected)
            outcome = self.outcome(self.product(replace(self.report, version=version)), target)
            self.assertEqual(outcome["state"], "enough" if expected == "exact" else "recheck")
        self.assertEqual(self.outcome(product, "3")["state"], "recheck")
        self.assertEqual(self.outcome(product)["evidence"], ["r"])

    def test_only_official_release_can_establish_allowlisted_fact(self):
        release = Source(
            "a",
            version="2.14",
            source_type="release",
            url="https://joplinapp.org/news/20240301-release-2-14/",
        )
        check = {**self.check, "key": "bundled"}
        product = self.product(release, key="bundled")
        self.assertEqual(self.outcome(product, check=check)["state"], "enough")
        self.assertEqual(self.outcome(product, "3", check)["state"], "recheck")
        self.assertEqual(self.outcome(self.product(release))["state"], "gap")
        for other in (
            replace(product, slug="fork"),
            self.product(replace(release, source_type="docs"), key="bundled"),
            self.product(replace(release, url="https://joplinapp.org.fake/news/"), key="bundled"),
        ):
            self.assertEqual(self.outcome(other, check=check)["state"], "gap")

    def test_dissent_and_stale_evidence_reopen_only_this_direction(self):
        product = self.product(self.report)
        claim = product.claims[0]
        no = replace(claim, entry_id="d", verdict="no")
        for case in (
            replace(product, claims=(claim, no)),
            replace(product, sources=(replace(self.report, number=2),)),
            replace(product, stale=frozenset({("default", "offline")})),
            replace(
                product,
                sources=(
                    *product.sources,
                    Source("new", source_type="experience", tags=("offline", "遇到问题")),
                ),
            ),
        ):
            self.assertEqual(self.outcome(case)["state"], "recheck")
        separate = replace(product, claims=(claim, replace(no, path="other")))
        self.assertEqual(self.outcome(separate)["state"], "enough")
        self.assertEqual(evaluate(product, [self.check], "2.14", "other")[0]["state"], "gap")

    def test_another_direction_cannot_hide_an_unresolved_report(self):
        product = self.product(self.report)
        issue = replace(self.report, entry_id="other", tags=("offline", "遇到问题"))
        other = Claim("different", condition="attachments", evidence=(issue,))
        product = replace(
            product, sources=(*product.sources, issue), claims=(*product.claims, other)
        )
        self.assertEqual(self.outcome(product)["state"], "recheck")

    def test_negative_and_unknown_directions_are_separate(self):
        issue = replace(self.report, tags=("放弃使用",))
        product = self.product(issue, verdict="no")
        checks = [
            {**self.check, "verdict": "no"},
            {**self.check, "verdict": "unknown"},
            {"key": "unknown", "verdict": "unknown"},
        ]
        rows = evaluate(product, checks, "2.14", "default")
        self.assertEqual([r["state"] for r in rows], ["enough", "recheck", "gap"])
        self.assertEqual(rows[-1]["evidence"], [])
        self.assertEqual(self.outcome(self.product(issue))["state"], "recheck")

    def test_duplicated_or_unversioned_sources_do_not_strengthen_a_claim(self):
        trial = replace(self.report, tags=("实际使用",))
        repeated = self.product(trial, trial)
        self.assertEqual(self.outcome(repeated)["state"], "gap")
        self.assertEqual(self.outcome(repeated)["evidence"], ["r"])
        mixed = self.product(self.report, Source("unknown", source_type="docs"))
        self.assertEqual(self.outcome(mixed)["state"], "recheck")
