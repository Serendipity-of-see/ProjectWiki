"""Default discovery provider shared by the website and the Agent endpoint."""

from collections import Counter, defaultdict

from django.core.paginator import Paginator

from .discovery.pipeline import Pipeline
from .discovery.projection import candidate
from .discovery.snapshot import load_dataset
from .discovery.types import Requirement, normalize
from .relation_versions import current_relations
from .visibility import effective, readable

__all__ = ["compare", "effective", "explore", "readable", "search"]

PAGE_SIZE = 12
SHORT_SUMMARIES = {
    "joplin": "在桌面上用笔记本整理日常记录和附件",
    "joplin-backup": "为 Joplin 笔记制作和管理 JEX 备份",
    "qownnotes": "在桌面上编写和整理 Markdown 笔记",
    "obsidian": "用双向链接串联本地笔记库中的知识点",
    "syncthing": "在多台设备之间直接同步指定的文件夹",
    "syncthing-fork": "在安卓设备上按文件夹设置同步网络条件",
}


PLUGIN_API = 1
METHOD_API = 1


def _conditions(terms, must, prefer):
    by_key = {term.key: term for term in terms}
    aliases = defaultdict(set)
    for term in terms:
        for value in (term.key, term.label, *term.aliases):
            aliases[normalize(value)].add(term.key)
    selected, missing = {}, []
    for required, values in ((True, must), (False, prefer)):
        for value in values or ():
            normalized = normalize(value)
            # Preserve explicit IDs even when another condition has a colliding alias.
            term = by_key.get(value.strip())
            matches = aliases.get(normalized, set())
            if term is None and len(matches) == 1:
                term = by_key[next(iter(matches))]
            key = term.key if term else normalized
            identity = (bool(term), key)
            if not key or identity in selected:
                continue
            if not term:
                missing.append(value)
            selected[identity] = Requirement(
                key, term.label if term else value, required, bool(term)
            )
    return tuple(selected.values()), missing


def related_software(slugs):
    """Provide one public, bidirectional relation list to the website and the Agent."""
    return current_relations(slugs)


def _ranked(pipeline, q, must, prefer, candidates=None, *, exact=False):
    if not exact:
        pipeline.begin()
    requirements, missing = _conditions(pipeline.data.conditions, must, prefer)
    allowed = set(candidates) if exact else pipeline.identify(candidates)
    scores = pipeline.scores(q)
    categories = pipeline.categories()
    counts = pipeline.counts()
    ranked = [
        candidate(
            item,
            requirements,
            pipeline.decisions(item, requirements),
            scores[item.slug],
            categories.get(item.slug, ""),
            counts.get(item.slug),
        )
        for item in pipeline.data.products
        if item.slug in allowed and item.slug in scores
    ]
    return ranked, missing


def _page(ranked, missing, preset, page, pipeline):
    paginator = Paginator([result for _, result in sorted(ranked)], PAGE_SIZE)
    current = paginator.get_page(page)
    return {
        **pipeline.metadata(),
        "results": current.object_list,
        "total": paginator.count,
        "page": current.number,
        "pages": paginator.num_pages,
        "unrecognized": missing,
        "preset": preset,
        "relations": related_software([row["slug"] for row in current.object_list])
        if preset == "developer"
        else [],
    }


def search(q="", must=None, prefer=None, preset="user", candidates=None, page=1, *, pipeline=None):
    """Only explicit conditions affect the decision section."""
    pipeline = pipeline or Pipeline(load_dataset())
    ranked, missing = _ranked(pipeline, q, must, prefer, candidates)
    return _page(ranked, missing, preset, page, pipeline)


def explore(
    q="",
    must=None,
    prefer=None,
    preset="user",
    page=1,
    category="",
    sort="relevance",
    *,
    pipeline=None,
):
    """Count keyword matches before applying the selected category and page."""
    pipeline = pipeline or Pipeline(load_dataset())
    ranked, missing = _ranked(pipeline, q, must, prefer)
    total = len(ranked)
    counts = Counter(row["category"] for _, row in ranked if row["category"])
    if not pipeline.categories():
        category = ""
    if category:
        ranked = [(rank, row) for rank, row in ranked if row["category"] == category]

    # Keep the decision section first, breaking ties by the original relevance rank.
    if sort == "name":
        ranked = [((rank[0], normalize(row["name"]), rank), row) for rank, row in ranked]
    elif sort in {"feedback", "sources"} and pipeline.counts():
        ranked = [((rank[0], -row["counts"][sort], rank), row) for rank, row in ranked]
    else:
        sort = "relevance"

    data = _page(ranked, missing, preset, page, pipeline)
    for row in data["results"]:
        row["short_summary"] = SHORT_SUMMARIES.get(row["slug"], row["summary"])
    return {
        **data,
        "categories": [{"name": name, "count": count} for name, count in counts.most_common()],
        "catalog_total": total,
        "category": category,
        "sort": sort,
    }


def compare(selected, must, prefer, *, pipeline=None):
    """Selection order and membership are independent of the current results page."""
    if not selected:
        return []
    pipeline = pipeline or Pipeline(load_dataset())
    ranked, _ = _ranked(pipeline, "", must, prefer, selected, exact=True)
    items = {row["slug"]: row for _, row in ranked}
    return [items[slug] for slug in selected if slug in items]
