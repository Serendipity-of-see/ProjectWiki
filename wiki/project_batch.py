"""Operator-approved catalog registration, separate from evidence review."""

from collections import Counter
from hashlib import sha256
from itertools import batched
from uuid import uuid4

from django.utils.text import slugify

from . import intake, workflow
from .follow_up import home_keys
from .import_contract import checked, read_json
from .inputs import source_identity
from .models import Entity, Software


def read_batches(paths):
    if not 1 <= len(paths) <= 5:
        raise ValueError("请选择 1 至 5 份清单。")
    merged = {}
    for path in paths:
        for row in checked(read_json(path)):
            identity = source_identity(row["url"])
            if identity in merged:
                merged[identity]["records"].extend(row["records"])
            else:
                merged[identity] = row
    return checked(list(merged.values()))


def _project(row):
    base = slugify(row["name"].replace("/", "-"))[:84] or "project"
    suffix = sha256(source_identity(row["url"]).encode()).hexdigest()[:12]
    project = Software(
        slug=f"{base}-{suffix}",
        name=row["name"],
        homepage=row["url"],
        aliases=[row["name"].rsplit("/", 1)[-1]],
        category=next(iter(row["tags"]), "外部项目"),
        summary=row["summary"],
        paths={"default": "默认用法"},
    )
    project.full_clean()
    return project


def prepare(rows):
    homes = intake.owners(True)
    taken = {
        source_identity(url)
        for url in Entity.objects.exclude(homepage="").values_list("homepage", flat=True)
    }
    reserved, _ = intake._reserved({source_identity(row["url"]) for row in rows}, False)
    projects = []
    usable = []
    counts = Counter()
    for row in rows:
        home = source_identity(row["url"])
        matches = homes.get(home, set())
        if len(matches) > 1 or (not matches and (home in taken or home in reserved)):
            counts["conflict"] += 1
            continue
        if not matches:
            project = _project(row)
            projects.append(project)
            for key in home_keys(row["url"]):
                if homes.get(key) or key in taken:
                    raise ValueError("项目别名与其他实体冲突，请拆分核对。")
                homes[key].add(project.slug)
        else:
            counts["matched"] += 1
        usable.append(row)
    # Resolve the entire batch before applying first-seen duplicate suppression.
    assignments = {}
    for row in usable:
        slug = next(iter(homes[source_identity(row["url"])]))
        for record in row["records"]:
            key = source_identity(record["url"])
            if (homes.get(key) and homes[key] != {slug}) or assignments.setdefault(
                key, slug
            ) != slug:
                raise ValueError("同一来源链接归属多个项目，请核对后再导入。")
    items = []
    for info, item in intake.plan(usable, True, True, homes=homes):
        counts[info["status"]] += 1
        if info["status"] == "new":
            items.append(item)
    return projects, items, counts


def apply(projects, items, author, *, demo_reviewer=None):
    for project in projects:
        project.save()
    for group in batched(items, 20):
        receipt = workflow.submit(
            author, dict(request_id=str(uuid4()), items=list(group)), discovery=True
        )
        for item in receipt["items"]:
            if item["status"] != "pending" or item["reused"]:
                raise ValueError("资料状态变化，请重新预览。")
            if demo_reviewer:
                workflow.review(
                    demo_reviewer,
                    item["revision_id"],
                    "accept",
                    reason="本地演示预载，未经人工核验。请按来源核对，不代表使用评价。",
                )
