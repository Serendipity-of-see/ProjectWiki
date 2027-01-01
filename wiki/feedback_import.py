"""Community adapters produce review candidates, not automated verdicts."""

import re

from django.conf import settings
from django.utils.module_loading import import_string

from . import intake
from .inputs import source_identity
from .models import Software
from .thread_signals import usage_signal

_PROBLEM = re.compile(
    r"^(?:i (?:hit|experienced|encountered|ran into|keep getting)|my .{1,50} (?:failed|crashed)|"
    r"我(?:遇到|碰到|遭遇|使用时出现|一直报错))",
    re.I,
)
_FAILURE = re.compile(
    r"\b(?:crash(?:ed|es)?|errors?|issues?|problems?|bugs?|failed|failures?|lost|loss)\b|报错|崩溃|闪退|失败|丢失|故障|卡死",
    re.I,
)


def cue(text):
    label = usage_signal(text)
    if label == "放弃使用":
        for sentence in re.split(r"[.!?。！？\n]", text):
            if usage_signal(sentence) == label and re.search(
                r"\bbecause\b|\bdue to\b|因为|由于|原因是", sentence, re.I
            ):
                return "放弃使用及原因"
    first = re.split(r"[.!。！\n]", text.strip(), maxsplit=1)[0]
    if (
        _PROBLEM.match(first)
        and _FAILURE.search(first)
        and not re.search(r"[?？]|没有|从未|\b(?:never|not|no)\b", first, re.I)
    ):
        return "遇到问题"
    return label or ""


def rank(records):
    levels = {"放弃使用及原因": 5, "持续使用": 4, "遇到问题": 3, "放弃使用": 2, "实际使用": 1}
    return sorted(
        range(len(records)), key=lambda i: levels.get(cue(records[i]["text"]), 0), reverse=True
    )


def project(slug, *, catalog=None, homes=None):
    if "discovery" not in settings.PROJECTWIKI_PLUGINS:
        raise ValueError("请启用软件发现。")
    obj = Software.objects.filter(pk=slug).first() if catalog is None else catalog.get(slug)
    if homes is None:
        homes = intake.owners(True)
    if (
        not obj
        or not obj.homepage.startswith("https://")
        or homes.get(source_identity(obj.homepage)) != {slug}
    ):
        raise ValueError("需要已登记且具有唯一 HTTPS 主页的软件标识。")
    # For record-only snapshots the parent name pins the selected site identity.
    return dict(name=slug, url=obj.homepage, summary=obj.name, records=[])


def collect(search, inputs):
    if not 2 <= len(inputs) <= 3:
        raise ValueError("请提供软件标识、公开检索词和可选的保留数量。")
    row = project(inputs[0])
    limit = int(inputs[2]) if len(inputs) == 3 else 10
    if not 1 <= limit <= 20:
        raise ValueError("每轮保留 1 至 20 条材料。")
    results = search(inputs[1], min(50, limit * 3))
    if not results:
        raise ValueError("未找到可用帖子，保留原快照。")
    records = []
    for result in results:
        if set(result) != {"url", "title", "text", "published_at"}:
            raise ValueError("社区材料字段无效。")
        records.append(dict(result, source_type="docs"))
    order = import_string(settings.PROJECTWIKI_FEEDBACK_RANKING)([r.copy() for r in records])
    if (
        not isinstance(order, list)
        or not all(type(i) is int for i in order)
        or sorted(order) != list(range(len(records)))
    ):
        raise ValueError("反馈排序插件必须返回全部原始下标。")
    row["records"] = [records[i] for i in order[:limit]]
    return [row]
