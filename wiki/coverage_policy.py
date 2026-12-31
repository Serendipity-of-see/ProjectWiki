"""Conservative pause advice for a single question, usage path and exact release."""

from .discovery.types import Product, normalize

PLUGIN_API = 1
ROUND_API = 1
FEEDBACK = {"feedback", "experience"}
ISSUES = {"遇到问题", "放弃使用"}
# A release can establish a narrow historical fact, never the experience of using it.
RELEASE_FACTS = {("joplin", "bundled"): "https://joplinapp.org/news/"}
# These conditions expressly ask for longitudinal experience even before a claim exists.
LONG_TERM_CONDITIONS = {"attachments"}
UNPINNED = {"", "*", "?", "unknown", "n/a", "latest", "最新版", "最新", "未知", "未注明"}


def applicability(version: str, target_version: str) -> str:
    """Version strings are opaque. Never infer compatible releases or ranges."""
    if target_version.strip().casefold() in UNPINNED:
        return "unspecified"
    if version.strip().casefold() in UNPINNED:
        return "unknown"
    return "exact" if version.strip() == target_version.strip() else "different"


def _direction(product, check, target, path, sources, pending):
    key = check["key"]
    claims = [c for c in product.claims if c.path == path and c.condition == key]
    chosen = set(check.get("claims", ()))
    selected = [c for c in claims if c.entry_id in chosen]
    refs = {
        ref.entry_id: ref
        for claim in selected
        for ref in claim.evidence
        if sources.get(ref.entry_id) == ref
    }

    related = [
        s
        for s in pending
        if s.entry_id not in refs and {key, check.get("label")}.intersection(s.tags)
    ]

    def result(state, reason, need="review"):
        if state == "enough":
            need = "covered"
        elif need != "review" and applicability("", target) == "unspecified":
            need, reason = "review", "请先指定要核对的目标版本。"
        elif need != "review" and any(applicability(s.version, target) == "exact" for s in related):
            need, reason = "review", "已有同版本相关反馈未纳入此判断，请先核对站内原文。"
        action = {"covered": "stop", "review": "review"}.get(need, "search")
        return {
            "key": key,
            "state": state,
            "reason": reason,
            "evidence": list(refs),
            "action": action,
            "need": need,
        }

    if not check.get("known", True):
        return result("gap", "条件未识别，请先匹配到站内条件。")
    if (path, key) in product.stale:
        return result("recheck", "相关判断的依据已变化，先复核原始修订。")
    if not claims:
        if key in LONG_TERM_CONDITIONS:
            return result("gap", "需补查目标版本下该用法的长期使用经历。", "continued")
        return result("gap", "此条件和用法缺少有效判断，需补查相关资料。", "missing")
    # The decision pipeline excludes out-of-scope claims before projecting checks.
    if all(applicability(c.scope or "", target) == "different" for c in claims):
        return result("recheck", "现有判断仅涉及其他版本，需补查目标版本。", "version")
    verdict = check["verdict"]
    if verdict not in {"yes", "no"}:
        return result("recheck", "条件仍待核对，请检查证据缺口或冲突。")
    if (
        not selected
        or len(selected) != len(chosen)
        or any(
            not c.evidence or any(refs.get(s.entry_id) != s for s in c.evidence) for c in selected
        )
    ):
        return result("recheck", "找不到对应的有效引用，请核对用法和修订。")
    if applicability("", target) == "unspecified":
        return result("recheck", "请指定目标版本后再判断能否沿用。")
    # Inspect other public claims too. A replacement decision method may omit a dissenting one.
    if any(
        c.verdict != verdict and applicability(c.scope or "", target) != "different" for c in claims
    ):
        return result("recheck", "同一用法有冲突或未决判断，先核对适用范围。")
    if any(ISSUES.intersection(s.tags) for s in related):
        return result("recheck", "有相关问题反馈尚未纳入判断，先查后续处置。")
    if any(applicability(s.version, target) != "exact" for s in refs.values()) or any(
        c.version and applicability(c.version, target) != "exact" for c in selected
    ):
        return result("recheck", "判断或原文涉及其他版本或版本不明，需补查目标版本。", "version")

    reports = [s for s in refs.values() if s.source_type in FEEDBACK]
    if verdict == "yes":
        if any(ISSUES.intersection(s.tags) for s in reports):
            return result("recheck", "同一判断引用了问题记录，需确认问题是否影响该用法。")
        official = RELEASE_FACTS.get((product.slug, key))
        if official and any(
            s.source_type == "release" and s.url.startswith(official) for s in refs.values()
        ):
            return result("enough", "同版本官方发行公告和站点判断已确认随附，仅暂缓此项查证。")
        if not any("持续使用" in s.tags for s in reports):
            return result("gap", "缺少目标版本下持续使用的反馈。", "continued")
        return result("enough", "同版本、同用法已有判断和持续使用反馈，可暂缓重复核查。")
    if not any(ISSUES.intersection(s.tags) for s in reports):
        return result("gap", "需核对目标版本下的实际失败或弃用经历。", "failure")
    return result("enough", "同版本、同用法已有否定判断和问题反馈，可暂缓重复查证。")


def evaluate(product: Product, checks, target_version: str, path: str, *, memo=None) -> list[dict]:
    """Return advice in check order without changing eligibility or counting votes."""
    sources = {s.entry_id: s for s in product.sources}
    pending = [
        s
        for s in product.sources
        if s.source_type in FEEDBACK and applicability(s.version, target_version) != "different"
    ]

    def assess(check):
        def compute():
            return _direction(product, check, target_version, path, sources, pending)

        if memo is None:
            return compute()
        key = check["key"]
        claims = [c for c in product.claims if c.path == path and c.condition == key]
        term = memo.terms.get(key)
        words = (
            tuple(normalize(v) for v in (term.label, *term.aliases) if v.strip()) if term else ()
        )
        related = [
            s
            for s in pending
            if {key, check.get("label")}.intersection(s.tags)
            or any(word in normalize(f"{s.title} {s.text}") for word in words)
        ]
        dependencies = (
            # A generic "new material" message may change for an unrelated condition.
            {k: check.get(k) for k in ("key", "known", "label", "required", "claims", "verdict")},
            claims,
            related,
            term,
            (path, key) in product.stale,
            target_version,
            RELEASE_FACTS.get((product.slug, key)),
            key in LONG_TERM_CONDITIONS,
        )
        return memo.compute("coverage", (product.slug, path, key), dependencies, compute)

    return [assess(check) for check in checks]
