"""Share an analysis of an approved revision or withdraw one published result."""

import json
from uuid import UUID

from django.contrib.auth import get_user_model
from django.core.management import BaseCommand, CommandError
from django.http import HttpRequest
from rest_framework.exceptions import APIException

from wiki import analysis_artifacts, artifacts, runtime
from wiki.models import Artifact, Revision


def _publish(editor, task, revision, phrase, cached_model):
    if task not in analysis_artifacts.KINDS or revision is None or not 0 < revision < 2**63:
        raise CommandError("请指定分析任务和有效的原始修订编号。")
    if (task == "align") != (phrase is not None) or (phrase is not None and not phrase.strip()):
        raise CommandError("仅 align 任务须指定非空的 --phrase 原文片段。")
    rules = runtime.active(HttpRequest()).get("analysis")
    if rules is None:
        raise CommandError("分析插件未启用。")
    row = Revision.objects.select_related("entry__entity").filter(pk=revision).first()
    if row is None:
        raise CommandError("找不到此修订。")
    return analysis_artifacts.share(
        editor, row, task, rules=rules, phrase=phrase or "", cached_model=cached_model
    )


class Command(BaseCommand):
    help = "共享公开修订的分析结果，或按结果编号撤销。仅使用站内规则或已有模型缓存。"

    def add_arguments(self, parser):
        parser.add_argument("task", nargs="?", choices=analysis_artifacts.KINDS)
        parser.add_argument("revision", nargs="?", type=int)
        parser.add_argument("--editor", required=True, help="拥有维护站点分析权限的账号")
        parser.add_argument("--phrase", help="align 要匹配的连续原文")
        parser.add_argument("--cached-model", action="store_true", help="只用已有模型缓存")
        parser.add_argument("--withdraw", type=UUID, help="撤销指定分析结果，无需任务与修订编号")

    def handle(self, *args, **options):
        editor = get_user_model().objects.filter(username=options["editor"], is_active=True).first()
        if not editor or not editor.has_perm("wiki.edit_analysis"):
            raise CommandError("请指定具有维护站点分析权限的有效账号。")
        target = options["withdraw"]
        task, revision = options["task"], options["revision"]
        phrase, cached_model = options["phrase"], options["cached_model"]
        try:
            if target is not None:
                if task is not None or revision is not None or phrase is not None or cached_model:
                    raise CommandError("撤销操作不能与发布参数混用。")
                if not Artifact.objects.filter(
                    pk=target, kind__in=analysis_artifacts.KINDS.values()
                ).exists():
                    raise CommandError("找不到此分析结果。")
                item = artifacts.withdraw(editor, target)
            else:
                item = _publish(editor, task, revision, phrase, cached_model)
        except APIException as exc:
            raise CommandError(str(exc.detail)) from exc
        result = {
            "id": str(item.pk),
            "kind": item.kind,
            "producer": item.producer,
            "algorithm_version": item.algorithm_version,
            "withdrawn": item.withdrawn_at is not None,
        }
        self.stdout.write(json.dumps(result, ensure_ascii=False))
