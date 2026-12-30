"""Operator-only inference on one requirement or one explicitly selected feedback item."""

import json
import sys

from django.core.management import BaseCommand, CommandError
from django.http import HttpRequest

from wiki import children, runtime
from wiki.analysis import Session
from wiki.import_contract import checked


def _source(request, key, url):
    parent = runtime.active(request).get("external")
    adapter = children.active("external", request).get(key)
    if not adapter or not callable(getattr(parent, "load", None)):
        raise CommandError("请检查数据导入与来源插件。")
    rows = checked(parent.load(adapter))
    texts = [
        r["text"]
        for row in rows
        for r in row["records"]
        if r["url"] == url and r.get("thread", {}).get("role") == "participant"
    ]
    if len(texts) != 1:
        raise CommandError("请指定快照中一条普通参与者的完整原文链接。")
    return texts[0]


class Command(BaseCommand):
    help = (
        "分析需求或单条反馈。默认离线；显式 --use-models 时允许向站点配置的模型发送原文及匹配词表。"
    )

    def add_arguments(self, parser):
        parser.add_argument("kind", choices=("need", "feedback"))
        parser.add_argument("text", nargs="?", help="待分析文本；传 - 从标准输入读取")
        parser.add_argument("--source")
        parser.add_argument("--url")
        parser.add_argument("--use-models", action="store_true")

    def handle(self, *args, **options):
        request = HttpRequest()
        providers = runtime.active(request)
        need = options["kind"] == "need"
        if "analysis" not in providers or (
            need and not {"discovery", "research"} <= providers.keys()
        ):
            raise CommandError("所需插件未启用。")
        session = Session(providers["analysis"], use_models=options["use_models"])
        text = options["text"]
        limit = 600 if need else 10000
        try:
            if options["source"] is not None or options["url"] is not None:
                if need or text is not None or not (options["source"] and options["url"]):
                    raise CommandError("快照分析请使用 feedback --source 来源 --url 完整原文链接。")
                text = _source(request, options["source"], options["url"])
            elif text == "-":
                text = sys.stdin.read(limit + 1)
            if not text or not text.strip() or len(text) > limit:
                raise CommandError(f"请提供 1 至 {limit} 字的原文。")
            if need:
                result = session.requirements(text)
            else:
                result = {
                    "mode": "feedback",
                    **session.classify(text),
                    "warnings": session.warnings,
                }
        except (OSError, TypeError, ValueError, KeyError) as exc:
            raise CommandError("请检查原文、来源格式或分析插件配置。") from exc
        result.update(model_calls=session.calls, cache_hits=session.hits)
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))
