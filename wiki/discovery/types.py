"""Public Python contract for discovery methods, v1. No database or Django dependencies."""

import unicodedata
from dataclasses import dataclass


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


@dataclass(frozen=True, slots=True)
class Source:
    entry_id: str
    revision_id: int = 0
    number: int = 1
    title: str = ""
    text: str = ""
    version: str = ""
    url: str = ""
    checked_at: str = ""
    published_at: str = ""
    source_type: str = ""
    tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Claim:
    entry_id: str
    revision_id: int = 0
    number: int = 1
    title: str = ""
    text: str = ""
    author: str = ""
    version: str = ""
    path: str = "default"
    condition: str = ""
    verdict: str = "unknown"
    evidence: tuple[Source, ...] = ()

    @property
    def scope(self) -> str | None:
        """An empty version is unspecified. Conflicting citations are ambiguous."""
        if self.version:
            return self.version
        versions = {source.version for source in self.evidence if source.version}
        return next(iter(versions), "") if len(versions) <= 1 else None


@dataclass(frozen=True, slots=True)
class Product:
    slug: str
    name: str = ""
    homepage: str = ""
    category: str = ""
    summary: str = ""
    aliases: tuple[str, ...] = ()
    paths: tuple[tuple[str, str], ...] = (("default", "默认用法"),)
    sources: tuple[Source, ...] = ()
    claims: tuple[Claim, ...] = ()
    stale: frozenset[tuple[str, str]] = frozenset()

    @property
    def normalized_names(self) -> tuple[str, ...]:
        return tuple(normalize(name) for name in (self.slug, self.name, *self.aliases))

    @property
    def new_sources(self) -> tuple[str, ...]:
        cited = {s.entry_id for claim in self.claims for s in claim.evidence}
        return tuple(s.entry_id for s in self.sources if s.entry_id not in cited)


@dataclass(frozen=True, slots=True)
class Term:
    key: str
    label: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Dataset:
    products: tuple[Product, ...]
    conditions: tuple[Term, ...] = ()


@dataclass(frozen=True, slots=True)
class Counts:
    sources: tuple[str, ...]
    feedback: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Requirement:
    key: str
    label: str
    required: bool
    known: bool = True


@dataclass(frozen=True, slots=True)
class Finding:
    key: str
    verdict: str
    reason: str
    claims: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Decision:
    path: str
    checks: tuple[Finding, ...]
    version: str = ""
    disjoint: bool = False


def status_for(decision: Decision, requirements: tuple[Requirement, ...]) -> str:
    required = {
        check.verdict
        for check, term in zip(decision.checks, requirements, strict=True)
        if term.required
    }
    if not required:
        return "candidate"
    if "no" in required:
        return "fail"
    if decision.disjoint or "unknown" in required:
        return "unknown"
    return "match"


def rank(status: str, checks: tuple[Finding, ...], requirements: tuple[Requirement, ...]):
    """Keep hard decisions ahead of preferences and retrieval scores."""
    section = {"match": 0, "candidate": 0, "unknown": 1, "fail": 2}[status]
    supported = [
        term.required
        for check, term in zip(checks, requirements, strict=True)
        if check.verdict == "yes"
    ]
    return section, -supported.count(True), -supported.count(False)
