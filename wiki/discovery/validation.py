"""Validate provider references against the authorized snapshot, before rendering."""

from .types import Claim, Counts, Decision, Finding, Product, Requirement, status_for


def compatible_versions(supported: list[set[str]]) -> set[str]:
    """Unscoped support never restricts another condition to a specific release."""
    restricted = [versions for versions in supported if versions and "" not in versions]
    if restricted:
        return set.intersection(*restricted)
    # Try concrete releases separately even if every condition has generic support.
    return (set().union(*supported) - {""}) or {""}


def _ids(values: tuple[str, ...]) -> set[str]:
    if type(values) is not tuple or any(type(value) is not str for value in values):
        raise TypeError("Expected a tuple of plain entry IDs")
    return set(values)


def validate_counts(product: Product, counts: Counts) -> None:
    if type(counts) is not Counts:
        raise TypeError("Expected Counts")
    sources = _ids(counts.sources)
    feedback = _ids(counts.feedback)
    available = {row.entry_id: row.source_type for row in product.sources}
    if not feedback <= sources <= available.keys():
        raise ValueError("Count contains an unrelated source")
    if any(available[key] not in {"feedback", "experience"} for key in feedback):
        raise ValueError("Non-feedback source counted as feedback")


def _support(
    check: Finding, term: Requirement, decision: Decision, claims: dict[str, Claim]
) -> set[str]:
    if (
        type(check) is not Finding
        or type(check.key) is not str
        or check.key != term.key
        or type(check.reason) is not str
        or not check.reason.strip()
        or type(check.verdict) is not str
        or check.verdict not in {"yes", "no", "unknown"}
    ):
        raise ValueError("Invalid or misplaced condition finding")

    votes, versions = set(), set()
    for key in _ids(check.claims):
        claim = claims.get(key)
        if (
            not term.known
            or not claim
            or claim.path != decision.path
            or claim.condition != term.key
        ):
            raise ValueError("Unrelated claim cited")
        if check.verdict == "unknown" or claim.verdict == "unknown":
            continue
        scope = claim.scope
        if scope is None or (scope and decision.version and scope != decision.version):
            raise ValueError("Claim cannot establish this version")
        votes.add(claim.verdict)
        versions.add(scope)
    if check.verdict != "unknown" and votes != {check.verdict}:
        raise ValueError("Missing or contradictory support")
    return versions


def validate_decisions(
    product: Product, requirements: tuple[Requirement, ...], decisions: tuple[Decision, ...]
) -> None:
    if type(decisions) is not tuple:
        raise TypeError("Expected a tuple of decisions")
    claims = {row.entry_id: row for row in product.claims}
    for (path, _), decision in zip(product.paths, decisions, strict=True):
        if (
            type(decision) is not Decision
            or type(decision.path) is not str
            or decision.path != path
            or type(decision.version) is not str
            or type(decision.disjoint) is not bool
            or type(decision.checks) is not tuple
        ):
            raise ValueError("Invalid or misplaced path decision")
        supported = []
        for term, check in zip(requirements, decision.checks, strict=True):
            versions = _support(check, term, decision, claims)
            if term.required and versions:
                supported.append(versions)

        # Disjoint findings may be displayed together, but must never become a match.
        if status_for(decision, requirements) == "match":
            common = compatible_versions(supported)
            if not common or (decision.version and decision.version not in common):
                raise ValueError("No common version supports this match")
