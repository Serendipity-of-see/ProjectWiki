from dataclasses import replace
from unittest import TestCase

from .discovery.decisions import corroborated, decide
from .discovery.types import Claim, Product, Requirement, Source, status_for
from .discovery.validation import validate_decisions

REQUIRED = Requirement("offline", "离线", required=True)
FIRST = Source("first")
SECOND = Source("second")
SUPPORT = Claim("support", condition="offline", verdict="yes", text="支持离线", evidence=(FIRST,))


class DecisionTests(TestCase):
    def test_repeated_citations_and_unrelated_votes_do_not_add_support(self):
        duplicate = replace(SUPPORT, entry_id="duplicate")
        unclear = replace(SUPPORT, entry_id="unclear", verdict="unknown", evidence=(SECOND,))
        product = Product("notes", sources=(FIRST, SECOND), claims=(SUPPORT, duplicate, unclear))

        self.assertEqual(decide(product, (REQUIRED,))[0].checks[0].verdict, "yes")
        finding = corroborated(product, (REQUIRED,))[0].checks[0]
        self.assertEqual(finding.verdict, "unknown")
        self.assertIn("两条", finding.reason)
        self.assertEqual(finding.claims, ("support", "duplicate", "unclear"))

    def test_threshold_counts_sources_in_one_or_several_claims(self):
        for claims in (
            (replace(SUPPORT, evidence=(FIRST, SECOND)),),
            (SUPPORT, replace(SUPPORT, entry_id="another", evidence=(SECOND,))),
        ):
            with self.subTest(claims=claims):
                product = Product("notes", sources=(FIRST, SECOND), claims=claims)
                finding = corroborated(product, (REQUIRED,))[0].checks[0]
                self.assertEqual((finding.verdict, finding.reason), ("yes", SUPPORT.text))

    def test_counterexamples_and_conflicting_claims_are_still_visible(self):
        negative = replace(SUPPORT, entry_id="no", verdict="no", text="需联网", evidence=(SECOND,))
        product = Product("notes", sources=(FIRST, SECOND), claims=(negative,))
        self.assertEqual(corroborated(product, (REQUIRED,))[0].checks[0].verdict, "no")
        both = replace(product, claims=(negative, SUPPORT))
        result = corroborated(both, (REQUIRED,))[0].checks[0]
        self.assertEqual(result.verdict, "unknown")
        self.assertIn("矛盾", result.reason)

    def test_evidence_must_share_a_path_and_condition(self):
        fork = replace(SUPPORT, entry_id="fork", path="nas", evidence=(SECOND,))
        other = replace(SUPPORT, entry_id="other", condition="direct", evidence=(SECOND,))
        product = Product(
            "notes",
            paths=(("nas", "经 NAS"), ("default", "默认")),
            sources=(FIRST, SECOND),
            claims=(SUPPORT, fork, other),
        )
        results = corroborated(product, (REQUIRED,))
        self.assertEqual([result.path for result in results], ["nas", "default"])
        self.assertEqual([result.checks[0].verdict for result in results], ["unknown", "unknown"])
        self.assertEqual([result.checks[0].claims for result in results], [("fork",), ("support",)])

    def test_version_selection_happens_after_applying_the_threshold(self):
        v1 = Source("v1", version="1")
        v2 = Source("v2", version="2")
        v2_extra = Source("v2-extra", version="2")
        claims = (
            replace(SUPPORT, text="v1", evidence=(v1,)),
            replace(SUPPORT, entry_id="new", text="v2", evidence=(v2,)),
        )
        product = Product("notes", sources=(v1, v2), claims=claims)
        preferred = replace(REQUIRED, required=False)
        self.assertEqual(corroborated(product, (preferred,))[0].checks[0].verdict, "unknown")
        product = replace(
            product,
            sources=(v1, v2, v2_extra),
            claims=(*claims, replace(SUPPORT, entry_id="extra", evidence=(v2_extra,))),
        )
        result = corroborated(product, (REQUIRED,))[0]
        self.assertEqual(result.version, "2")
        self.assertEqual(result.checks[0].verdict, "yes")
        self.assertEqual(result.checks[0].claims, ("new", "extra"))
        preference = corroborated(product, (preferred,))[0].checks[0]
        self.assertEqual((preference.reason, preference.claims), ("v2", ("new", "extra")))

    def test_generic_support_remains_valid_when_a_specific_release_is_added(self):
        terms = (REQUIRED, Requirement("sync", "同步", True))
        general = replace(SUPPORT, evidence=(FIRST, SECOND))
        v1 = replace(SUPPORT, entry_id="old", version="1")
        sync = replace(general, entry_id="sync", condition="sync", version="2")
        for provider in (decide, corroborated):
            for claims in ((general, sync), (general, sync, v1)):
                with self.subTest(provider=provider, claims=claims):
                    product = Product("notes", sources=(FIRST, SECOND), claims=claims)
                    results = provider(product, terms)
                    validate_decisions(product, terms, results)
                    self.assertEqual(status_for(results[0], terms), "match")
                    self.assertEqual(results[0].version, "2")
                    self.assertEqual(results[0].checks[0].claims, ("support",))

    def test_strict_rules_do_not_mix_partially_corroborated_releases(self):
        terms = (REQUIRED, Requirement("sync", "同步", True))
        claims = (
            SUPPORT,
            replace(SUPPORT, entry_id="old", version="1", evidence=(SECOND,)),
            replace(SUPPORT, entry_id="sync", condition="sync"),
            replace(SUPPORT, entry_id="new", condition="sync", version="2", evidence=(SECOND,)),
        )
        product = Product("notes", sources=(FIRST, SECOND), claims=claims)
        results = corroborated(product, terms)
        validate_decisions(product, terms, results)
        self.assertEqual(status_for(results[0], terms), "unknown")

    def test_unrecognized_term_cannot_borrow_a_matching_claim(self):
        product = Product("notes", sources=(FIRST,), claims=(SUPPORT,))
        (decision,) = decide(product, (replace(REQUIRED, known=False),))
        self.assertEqual(decision.checks[0].verdict, "unknown")
        self.assertFalse(decision.checks[0].claims)
