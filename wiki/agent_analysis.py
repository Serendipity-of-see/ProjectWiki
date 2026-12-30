"""Read public suggestions before computing gaps. Never promote them to evidence."""

from . import ai_rules, analysis_artifacts, semantic_reuse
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


class AgentSession(Session):
    """A public request may reuse shared outputs but never private caches or models."""

    def __init__(self, rules, *, rankers=None):
        super().__init__(rules)
        self.rankers = rankers
        self.similar = []
        self.related = {}
        self.alignments = {}
        self.references = []

    def prepare_alignment(self, items, terms):
        self.alignments = analysis_artifacts.lookup(
            "align", phrases=[i["phrase"] for i in items], terms=terms, text=self.text
        )
        self.related, self.similar = semantic_reuse.suggest(
            self.rankers, self.text, items, terms, self.alignments, self.warnings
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


def annotate(rules, feedback, evidence):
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
                result = session.classify(source.text)
                state = "offline"
            except ValueError:
                state = "unresolved"
        ref["analysis"] = {"state": state, "ids": ids, "labels": result["labels"] if result else []}
    return list(dict.fromkeys(session.warnings))
