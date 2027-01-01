"""Generate bounded, inspectable repository searches without calling a model."""

import re

from .discovery.retrieval import needs
from .discovery.types import Dataset, Product
from .import_contract import checked
from .inputs import source_identity
from .models import Software

TOPICS = (
    (
        ("桌面自动化", "电脑操控", "电脑操作", "桌面控制", "computer use", "控制电脑", "skydive"),
        ("computer use agent", "desktop automation"),
    ),
    (
        ("编程助手", "编程代理", "辅助编程", "代码助手", "ai 编程", "ai编程", "coding agent"),
        ("coding agent", "code assistant"),
    ),
    (("笔记", "知识库", "知识管理"), ("note taking", "personal knowledge base")),
    (("文件同步", "同步文件", "文件夹同步"), ("file synchronization", "peer to peer sync")),
    (("备份", "增量备份"), ("incremental backup", "backup tool")),
)


def queries(text, keywords=()):
    text = text.strip()
    if not text or len(text) > 600 or not text.isprintable():
        raise ValueError("需求须为 1 至 600 字的单行文本。")
    planned = [word.strip() for word in keywords]
    if not planned:
        hits = [words for terms, words in TOPICS if any(t in text.casefold() for t in terms)]
        planned = list(dict.fromkeys(w for group in zip(*hits, strict=True) for w in group))[:3]
        if "skydive" in text.casefold():
            planned = ["skydive", *planned[:2]]
        if not planned:
            planned = [re.sub(r"[^\w .+-]", " ", text).strip()]
    if not 1 <= len(planned) <= 3 or any(
        not w or len(w) > 100 or not w.isprintable() for w in planned
    ):
        raise ValueError("请用 --keyword 指定最多三组公开检索词，每组 1 至 100 字。")
    return list(dict.fromkeys(planned))


def local_matches(text, words, limit):
    data = Dataset(
        tuple(
            Product(
                p.slug,
                name=p.name,
                homepage=p.homepage,
                summary=p.summary,
                aliases=tuple(p.aliases),
                category=p.category,
            )
            for p in Software.objects.all()
        )
    )
    scores = {}
    for product in data.products:
        if any(
            len(word) >= 4 and " " not in word and word.casefold() in product.name.casefold()
            for word in words
        ):
            scores[product.slug] = 50
    for q in [text, *words]:
        for slug, score in needs(data, q).items():
            scores[slug] = max(scores.get(slug, 0), score)
    return sorted(scores, key=scores.get, reverse=True)[:limit]


def collect(adapter, words, limit):
    search = getattr(adapter, "search_projects", None)
    if not callable(search):
        raise ValueError("该来源未启用或未实现项目搜索。")
    found = {}
    for word in words:
        rows = search(word, limit)
        if not isinstance(rows, list) or len(rows) > limit:
            raise ValueError("来源返回了无效的候选列表。")
        for row in checked(rows) if rows else ():
            found.setdefault(source_identity(row["url"]), row)
    return checked(list(found.values())) if found else []
