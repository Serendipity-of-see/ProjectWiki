"""Preview or append a bundled research case to the isolated demo, never a live site."""

import json
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.management import BaseCommand, CommandError
from django.db import connection, transaction
from rest_framework.exceptions import APIException

from wiki import workflow
from wiki.inputs import Source, source_identity
from wiki.models import Entity, Entry, Revision, Software
from wiki.software_types import SoftwareSource

CASE = Path(__file__).resolve().parents[2] / "research_sync.json"
COMMUNITY = CASE.with_name("research_community.json")
REASON = "演示预载，非人工审核。请按原文链接核对使用条件、日期和版本。"


def _require_demo():
    path = settings.BASE_DIR / "demo.sqlite3"
    if (
        not settings.DEMO
        or connection.vendor != "sqlite"
        or Path(connection.settings_dict["NAME"]) != path
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_nlink != 1
    ):
        raise CommandError("只允许在已初始化的本机专用演示库运行。")
    if "discovery" not in settings.PROJECTWIKI_PLUGINS:
        raise CommandError("请先在站点启用软件发现。")


def _source(slug, row):
    if row["kind"] not in ("feedback", "docs"):
        raise CommandError("调研包仅允许公开反馈和文档。")
    item = {
        "kind": "source",
        "software": slug,
        "source_type": row["kind"],
        "published_at": row["date"] or None,
        **{key: row[key] for key in ("title", "text", "version", "url", "tags")},
    }
    SoftwareSource().run_validation(item)
    return item


def _plan(case):
    """Never resubmit a URL reserved by a pending, corrected or withdrawn entry."""
    projects, items, seen = [], [], set()
    reused = 0
    homes = {}
    for slug, homepage in Entity.objects.exclude(homepage="").values_list("slug", "homepage"):
        homes.setdefault(source_identity(homepage), set()).add(slug)
    # Rejection releases Entry.identity. Preserve that decision even on a later demo import.
    rejected = {
        source_identity(url)
        for url in Revision.objects.filter(status="rejected")
        .exclude(url="")
        .values_list("url", flat=True)
    }
    for slug, spec in case.items():
        validator = Source()
        homepage = validator.validate_url(validator.fields["url"].run_validation(spec["homepage"]))
        if (
            not homepage
            or not isinstance(spec["sources"], list)
            or not spec["sources"]
            or not isinstance(spec["aliases"], list)
            or not all(
                isinstance(value, str) and value.strip()
                for value in (spec["name"], spec["summary"], spec["path"], *spec["aliases"])
            )
        ):
            raise CommandError(f"{slug} 的调研包缺少必要信息。")
        home = source_identity(homepage)
        owners = homes.setdefault(home, set())
        existing = Entity.objects.filter(pk=slug).first()
        if owners - {slug} or (
            existing
            and (
                slug not in owners or existing.type_key != "software" or existing.type_version != 1
            )
        ):
            raise CommandError(f"{slug} 的标识、类型或官网存在冲突，未写入。")
        if not existing:
            software = Software(
                slug=slug,
                name=spec["name"],
                homepage=homepage,
                category="同步",
                aliases=spec["aliases"],
                summary=spec["summary"],
                paths={"default": spec["path"]},
            )
            software.full_clean()
            projects.append(software)
            owners.add(slug)
        for row in spec["sources"]:
            item = _source(slug, row)
            identity = source_identity(item["url"])
            if identity in seen:
                raise CommandError(f"{slug} 的调研包内有重复出处，未写入。")
            seen.add(identity)
            prior = Entry.objects.filter(identity=identity).first()
            if prior and (
                prior.entity_id != slug
                or prior.type_key != "software.source"
                or prior.kind != "source"
            ):
                raise CommandError(f"{slug} 的出处已属于其他对象或词条类型，未写入。")
            if prior or identity in rejected:
                reused += 1
            else:
                items.append(item)
    return projects, items, reused


class Command(BaseCommand):
    help = "预览内置笔记同步调研包。--apply 仅追加本机演示资料。"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--community", action="store_true", help="同时载入跨社区回访及问题样本")

    def handle(self, *args, **options):
        _require_demo()
        apply = options["apply"]
        try:
            case = json.loads(CASE.read_text(encoding="utf-8"))
            if not isinstance(case, dict) or not case:
                raise CommandError("内置调研包格式错误。")
            if options["community"]:
                for slug, rows in json.loads(COMMUNITY.read_text(encoding="utf-8")).items():
                    case[slug]["sources"].extend(rows)
            with transaction.atomic() if apply else nullcontext():
                author = User.objects.get(username="editor", is_active=True)
                reviewer = User.objects.get(username="reviewer", is_active=True)
                if not reviewer.has_perm("wiki.review_source"):
                    raise CommandError("演示审核账号缺少核验权限。")
                projects, items, reused = _plan(case)
                if apply:
                    for project in projects:
                        project.save()
                    for item in items:
                        receipt = workflow.submit(
                            author, {"request_id": str(uuid4()), "items": [item]}
                        )
                        result = receipt["items"][0]
                        if result["reused"] or result["status"] != "pending":
                            raise CommandError("资料状态有变化，请重新预览。")
                        workflow.review(reviewer, result["revision_id"], "accept", reason=REASON)
        except User.DoesNotExist as exc:
            raise CommandError("请先用 seed_demo 初始化本机演示账号。") from exc
        except (APIException, ValidationError, OSError, KeyError, TypeError, ValueError) as exc:
            raise CommandError(f"无法载入调研包，未写入。{exc}") from exc
        mode = "已导入" if apply else "仅预览，未写入。确认后可用 --apply 导入"
        return (
            f"{mode}。新增软件 {len(projects)}，复用软件 {len(case) - len(projects)}，"
            f"新增原始资料 {len(items)}，已有出处跳过 {reused}（含待审、拒绝及撤回）。"
        )
