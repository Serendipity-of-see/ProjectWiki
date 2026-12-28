from dataclasses import replace
from unittest import TestCase

from .discovery.types import Claim, Counts, Decision, Finding, Product, Requirement, Source
from .discovery.validation import validate_counts, validate_decisions

REPORT = Source("report", source_type="feedback", version="1")
GUIDE = Source("guide", source_type="docs", version="2")
OFFLINE = Requirement("offline", "离线", True)
SUPPORT = Claim("support", condition="offline", verdict="yes", evidence=(REPORT,))
ITEM = Product("notes", sources=(REPORT, GUIDE), claims=(SUPPORT,))
YES = Finding("offline", "yes", "支持离线", ("support",))
RESULT = Decision("default", (YES,))


class MethodValidationTests(TestCase):
    def test_count_members_are_local_and_feedback_is_a_subset(self):
        validate_counts(ITEM, Counts(("report", "report"), ("report",)))
        for counts in (
            Counts(("foreign",), ()),
            Counts(("guide",), ("report",)),
            Counts(("guide",), ("guide",)),
            Counts(["report"], ()),
            Counts(("report",), (1,)),
        ):
            with self.subTest(counts=counts), self.assertRaises((TypeError, ValueError)):
                validate_counts(ITEM, counts)

    def test_provider_must_cover_paths_and_terms_in_order_with_plain_values(self):
        class Markup(str):
            pass

        validate_decisions(ITEM, (OFFLINE,), (RESULT,))
        for decisions in (
            (),
            (RESULT, RESULT),
            (replace(RESULT, path="other"),),
            (replace(RESULT, checks=[]),),
            (replace(RESULT, disjoint=1),),
            (replace(RESULT, version=Markup("1")),),
            (replace(RESULT, checks=(replace(YES, key="other"),)),),
            (replace(RESULT, checks=(replace(YES, reason=Markup("理由")),)),),
            (replace(RESULT, checks=(replace(YES, verdict="maybe"),)),),
        ):
            with self.subTest(decisions=decisions), self.assertRaises((TypeError, ValueError)):
                validate_decisions(ITEM, (OFFLINE,), decisions)

    def test_references_must_support_the_specific_finding(self):
        for claim, check in (
            (SUPPORT, replace(YES, claims=())),
            (SUPPORT, replace(YES, claims=("foreign",), verdict="unknown")),
            (replace(SUPPORT, path="nas"), YES),
            (replace(SUPPORT, condition="sync"), YES),
            (replace(SUPPORT, verdict="no"), YES),
            (replace(SUPPORT, evidence=(REPORT, GUIDE)), YES),
        ):
            with self.subTest(claim=claim, check=check), self.assertRaises(ValueError):
                validate_decisions(
                    replace(ITEM, claims=(claim,)), (OFFLINE,), (replace(RESULT, checks=(check,)),)
                )

    def test_disjoint_versions_can_be_explained_but_never_matched(self):
        sync = replace(SUPPORT, entry_id="sync", condition="sync", evidence=(GUIDE,))
        item = replace(ITEM, claims=(SUPPORT, sync))
        terms = (OFFLINE, Requirement("sync", "同步", True))
        both = replace(RESULT, checks=(YES, Finding("sync", "yes", "支持同步", ("sync",))))
        validate_decisions(item, terms, (replace(both, disjoint=True),))
        for version in ("", "1", "2", "3"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                validate_decisions(item, terms, (replace(both, version=version),))

    def test_unscoped_support_widens_compatibility_without_inventing_versions(self):
        generic = replace(SUPPORT, entry_id="generic", evidence=(Source("other"),))
        sync = replace(SUPPORT, entry_id="sync", condition="sync", evidence=(GUIDE,))
        item = replace(
            ITEM, claims=(SUPPORT, sync, generic), sources=(*ITEM.sources, *generic.evidence)
        )
        terms = (OFFLINE, Requirement("sync", "同步", True))
        checks = (
            replace(YES, claims=("support", "generic")),
            Finding("sync", "yes", "支持同步", ("sync",)),
        )
        validate_decisions(item, terms, (replace(RESULT, checks=checks),))
        generic_only = replace(RESULT, checks=(replace(YES, claims=("generic",)),), version="42")
        with self.assertRaises(ValueError):
            validate_decisions(item, (OFFLINE,), (generic_only,))
