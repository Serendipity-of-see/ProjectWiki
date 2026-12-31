"""Pure condition providers. Inputs are public snapshots, outputs refer to claim IDs only."""

from collections import defaultdict

from .types import Claim, Decision, Finding, Product, Requirement, rank, status_for
from .validation import compatible_versions

type ScopedClaims = list[tuple[Claim, str | None]]


def _corroborated(eligible: ScopedClaims) -> tuple[Claim, ...]:
    # Preferences and disjoint paths can be evaluated without a selected version.
    # Two citations that apply to different releases must not corroborate each other.
    sources = defaultdict(set)
    for claim, scope in eligible:
        if scope is not None and claim.verdict == "yes":
            sources[scope].update(source.entry_id for source in claim.evidence)
    unversioned = sources.get("", set())
    for version in sorted(sources.keys() - {""}) or [""]:
        if len(unversioned | sources[version]) >= 2:
            return tuple(
                claim
                for claim, scope in eligible
                if claim.verdict == "yes" and scope in {"", version}
            )
    return ()


def _check(
    product: Product,
    path: str,
    key: str,
    group: ScopedClaims,
    version: str,
    *,
    strict: bool,
) -> Finding:
    eligible = [
        (claim, scope)
        for claim, scope in group
        if scope is not None and (not version or not scope or scope == version)
    ]
    if not eligible:
        mixed = tuple(claim.entry_id for claim, scope in group if scope is None)
        if mixed:
            return Finding(
                key, "unknown", "依据涉及多个版本，分析未注明适用版本，需先核对。", mixed
            )
        if group:
            reason = f"现有判断针对其他版本，尚需核对版本 {version}。"
        elif (path, key) in product.stale:
            reason = "原始依据已变更，相关判断需要复查。"
        elif product.new_sources:
            reason = "有新材料待整理，此条件还没有可用判断。"
        else:
            reason = "尚无这一用法下的对应判断。"
        return Finding(key, "unknown", reason)

    claims = tuple(claim.entry_id for claim, _ in eligible)
    votes = {claim.verdict for claim, _ in eligible} - {"unknown"}
    if len(votes) > 1:
        return Finding(key, "unknown", "同一用法有相互矛盾的判断，需核对各自适用范围。", claims)
    verdict = next(iter(votes), "unknown")
    if strict and verdict == "yes":
        supporting = _corroborated(eligible)
        if not supporting:
            return Finding(key, "unknown", "需要至少两条不同的原始资料支持同一用法和版本。", claims)
        claims = tuple(claim.entry_id for claim in supporting)
        reason = supporting[0].text
    else:
        reason = next(claim.text for claim, _ in eligible if claim.verdict == verdict)
    reason = reason.strip() or "详见引用资料。"
    return Finding(key, verdict, reason, claims)


def _path(
    product: Product,
    path: str,
    requirements: tuple[Requirement, ...],
    groups: dict[tuple[str, str], ScopedClaims],
    *,
    strict: bool,
    memo=None,
) -> Decision:
    supported = []
    for item in requirements:
        if item.required and item.known:
            versions = {
                scope
                for claim, scope in groups[path, item.key]
                if scope is not None and claim.verdict == "yes"
            }
            if versions:
                supported.append(versions)
    common = compatible_versions(supported)

    def finding(item, version):
        group = groups[path, item.key]

        def compute():
            return _check(product, path, item.key, group, version, strict=strict)

        if memo is None:
            return compute()
        result = memo.compute(
            "finding",
            (product.slug, path, item.key, version),
            (
                strict,
                item,
                group,
                (path, item.key) in product.stale,
                bool(product.new_sources) if not group else False,
            ),
            compute,
        )
        # Durable tasks keep claim references, never the cited author's prose.
        if not result.reason and result.verdict in {"yes", "no"}:
            reason = next(
                c.text
                for c, _ in group
                if c.entry_id in result.claims and c.verdict == result.verdict
            )
            return Finding(
                result.key, result.verdict, reason.strip() or "详见引用资料。", result.claims
            )
        return result

    def evaluate(version: str) -> Decision:
        checks = tuple(
            finding(item, version)
            if item.known
            else Finding(item.key, "unknown", "尚未识别此条件。")
            for item in requirements
        )
        return Decision(path, checks, version=version, disjoint=not common)

    def priority(result: Decision):
        return rank(status_for(result, requirements), result.checks, requirements)

    # Preserve each check for inspection even if no single version satisfies all of them.
    return min(map(evaluate, sorted(common) or [""]), key=priority)


def _decisions(
    product: Product, requirements: tuple[Requirement, ...], *, strict: bool, memo=None
) -> tuple[Decision, ...]:
    groups: dict[tuple[str, str], ScopedClaims] = defaultdict(list)
    for claim in product.claims:
        groups[claim.path, claim.condition].append((claim, claim.scope))

    return tuple(
        _path(product, path, requirements, groups, strict=strict, memo=memo)
        for path, _ in product.paths
    )


def decide(
    product: Product, requirements: tuple[Requirement, ...], *, memo=None
) -> tuple[Decision, ...]:
    """Accept supported judgments in a common path and compatible version."""
    return _decisions(product, requirements, strict=False, memo=memo)


def corroborated(
    product: Product, requirements: tuple[Requirement, ...], *, memo=None
) -> tuple[Decision, ...]:
    """Require two distinct original records per affirmative finding."""
    return _decisions(product, requirements, strict=True, memo=memo)


decide.api_version = corroborated.api_version = 1
decide.round_api = corroborated.round_api = 1
