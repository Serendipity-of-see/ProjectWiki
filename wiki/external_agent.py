"""Read public source drafts prepared by a user's Agent. Never follow supplied links."""

import re
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings

from .external_catalog import plan_targets as plan_targets
from .feedback_forum import FORUMS
from .feedback_import import project
from .import_contract import read_json, snapshot_file
from .inputs import source_identity
from .intake import owners
from .models import Software


def _permalink(url):
    if not isinstance(url, str):
        raise ValueError("需要公开链接。")
    parts = urlsplit(url)
    match = re.fullmatch(r"/t/[^/]+/([1-9]\d*)/([1-9]\d*)/?", parts.path)
    if (
        match
        and "https://" + parts.netloc in FORUMS.values()
        and parts.scheme == "https"
        and not parts.query
        and not parts.fragment
    ):
        return f"https://{parts.netloc}/t/-/{match[1]}/{match[2]}"
    return url


SOURCE_API = 1
CHILD_LABEL = "Agent 公开资料"
RECORDS_ONLY = True


def snapshot():
    return snapshot_file("agent") if (settings.LOCAL / "external-agent.json").exists() else []


def refresh(inputs):
    (path,) = plan_targets(inputs)
    data = read_json(Path(path))
    if (
        not isinstance(data, dict)
        or set(data) != {"items"}
        or not isinstance(data["items"], list)
        or not 1 <= len(data["items"]) <= 200
    ):
        raise ValueError("Agent 草稿仅接受 items 数组，1 至 200 条。")
    projects = {}
    slugs = {
        item["software"]
        for item in data["items"]
        if isinstance(item, dict) and isinstance(item.get("software"), str)
    }
    catalog = Software.objects.in_bulk(slugs)
    homes = owners(True)
    for item in data["items"]:
        if (
            not isinstance(item, dict)
            or item.get("kind") != "source"
            or item.get("source_type") not in ("feedback", "docs", "release")
            or not isinstance(item.get("software"), str)
            or item.keys()
            - {
                "kind",
                "software",
                "title",
                "text",
                "url",
                "published_at",
                "version",
                "source_type",
                "tags",
            }
        ):
            raise ValueError("只接受已登记项目的新增公开资料，不接受判断、修改或审核字段。")
        slug = item["software"]
        if slug not in projects:
            projects[slug] = project(slug, catalog=catalog, homes=homes)
        record = {k: v for k, v in item.items() if k not in ("kind", "software")}
        record["url"] = _permalink(record.get("url"))
        if source_identity(record["url"]) in homes:
            raise ValueError("资料链接不能占用项目主页。")
        projects[slug]["records"].append(record)
    return list(projects.values())
