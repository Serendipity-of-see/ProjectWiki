"""Read public suggestions before computing gaps. Never promote them to evidence."""

from uuid import UUID

from . import ai_rules, analysis_artifacts, children, runtime, semantic_reuse
from .analysis import Session


def _resolve(task, rows):
    """Inspect every variant, citing a representative of each disagreement first."""
    variants = {}
    for row in sorted(rows, key=lambda r: r["id"]):
        variants.setdefault(analysis_artifacts.signature(task, row["payload"]), row)
    if not variants:
        return "missing", [], None
    if len(variants) > 1:
        return "conflict", [row["id"] for row in list(variants.values())[:8]], None
    first = next(iter(variants.values()))
    return "shared", [first["id"]], first["payload"]


def _verified_hits(result, missing, terms):
    """No index, including a replacement host, can supply text or approve a hit."""
    if type(result) is not dict or not result.keys() <= set(missing):
        raise ValueError("Unknown index query")
    ids = set()
    for group in result.values():
        if (
            type(group) is not list
            or len(group) > 64
            or any(type(i) is not str or str(UUID(i)) != i for i in group)
            or len(set(group)) != len(group)
        ):
            raise ValueError("Invalid index candidates")
        ids.update(group)
    if not ids:
        return {}
    checked = analysis_artifacts.lookup("align", terms=terms, artifact_ids=ids)
    by_id = {r["id"]: phrase for phrase, rows in checked.items() for r in rows}
    return {
        phrase: list(dict.fromkeys(by_id[i] for i in group if i in by_id))
        for phrase, group in result.items()
    }


class AgentSession(Session):
    """A public request may reuse shared outputs but never private caches or models."""

    def __init__(self, rules, *, rankers=None, request=None):
        super().__init__(rules)
        self.request = request
        self.rankers = rankers
        self.similar = []
        self.related = {}
        self.alignments = {}
        self.references = []

    def prepare_alignment(self, items, terms):
        self.alignments = analysis_artifacts.lookup(
            "align", phrases=[i["phrase"] for i in items], terms=terms, text=self.text
        )
        missing = [i["phrase"] for i in items if not self.alignments.get(i["phrase"])]
        indexed = {}
        if missing and self.rankers and self.request and "indexes" in runtime.active(self.request):
            indexed = (
                runtime.call(
                    self.request,
                    "indexes",
                    "retrieve",
                    plugins=children.active("indexes", self.request),
                    phrases=tuple(missing),
                    validate=lambda value: _verified_hits(value, missing, terms),
                    warnings=self.warnings,
                )
                or {}
            )
            if "indexes" not in runtime.active(self.request):
                self.warnings.append("索引结果无效，已恢复近期检索。")
        self.related, self.similar = semantic_reuse.suggest(
            self.rankers, self.text, items, terms, self.alignments, self.warnings, indexed=indexed
        )

    def run(self, task, payload):
        if task == "decompose":
            text = payload["text"]
            self.text = text
            rows = analysis_artifacts.lookup(task, text=text).get(text, [])
            rows = [r for r in rows if not ai_rules.has_uncovered_text(text, r["payload"]["items"])]
        elif task == "align":
            rows = self.alignments.get(payload["phrase"]) or self.related.get(payload["phrase"], [])
        else:
            return super().run(task, payload)
        state, ids, result = _resolve(task, rows)
        if task == "align" and payload["phrase"] in self.related:
            state = "similar"
        if state == "missing":
            return super().run(task, payload)
        if state == "conflict":
            description = (
                "需求拆解" if task == "decompose" else f"「{payload['phrase'][:60]}」的功能对齐"
            )
            self.warnings.append(f"{description}存在不同分析，请人工核对。")
            result = {"items": []} if task == "decompose" else {"key": ""}
        producer = f"{task}/{state}/" + ",".join(ids)
        self.references.extend(ids)
        if producer not in self.producers:
            self.producers.append(producer)
        return ai_rules.validate(task, payload, result), producer


def annotate(rules, feedback, evidence, *, memo=None):
    """Attach hints only after the search plan has been finalized."""
    if not feedback:
        return []
    hits = analysis_artifacts.lookup("classify", revision_ids=[s.revision_id for s in feedback])
    session = Session(rules)
    for source in feedback:
        ref = evidence[source.entry_id]
        rows = hits.get(source.revision_id, [])
        state, ids, result = _resolve("classify", rows)
        if state == "missing":
            try:
                if memo is not None and rules is ai_rules:
                    result = memo.compute(
                        "classify",
                        (source.entry_id,),
                        (source.revision_id, source.text, ai_rules.ALGORITHM_VERSION),
                        lambda source=source: session.classify(source.text),
                    )
                else:
                    result = session.classify(source.text)
                state = "offline"
            except ValueError:
                state = "unresolved"
        ref["analysis"] = {"state": state, "ids": ids, "labels": result["labels"] if result else []}
    return list(dict.fromkeys(session.warnings))
