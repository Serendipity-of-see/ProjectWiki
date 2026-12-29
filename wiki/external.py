"""Read public project leads without network calls, evidence writes or software creation."""

import json
import logging
import re
from datetime import date
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.core.validators import URLValidator

from .discovery.retrieval import needs
from .discovery.types import Dataset, Product
from .inputs import source_identity
from .runtime import PROPAGATE

PLUGIN_API = 1
MAX_BYTES = 1024 * 1024
logger = logging.getLogger(__name__)
validate_url = URLValidator(schemes=["https"])


def provider(key):
    if (
        not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", key)
        or key not in settings.PROJECTWIKI_EXTERNAL_SOURCES
    ):
        raise ValueError("来源未登记")
    module = import_module(settings.PROJECTWIKI_EXTERNAL_SOURCES[key])
    if module.SOURCE_API != 1 or not callable(module.snapshot):
        raise ValueError("来源接口版本不符")
    return module


def read_json(path):
    if not path.is_file():
        raise ValueError("需要 JSON 文件")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("清单超过 1 MiB")
    return json.loads(data.decode("utf-8-sig"))


def snapshot_file(key):
    path = settings.LOCAL / f"external-{key}.json"
    if not path.exists():
        path = Path(__file__).with_name(f"external_{key}.json")
    return read_json(path)


def _text(value, limit):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or not value.isprintable()
    ):
        raise ValueError("字段为空、过长或包含控制字符")
    return value.strip()


def checked(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise ValueError("每个来源需要 1 至 500 个项目")
    clean = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() - {
            "name",
            "summary",
            "url",
            "tags",
            "updated_at",
        }:
            raise ValueError("清单字段不符合约定")
        url = _text(row["url"], 1024)
        validate_url(url)
        if not url.startswith("https://") or urlsplit(url).username is not None or "\\" in url:
            raise ValueError("项目链接不能包含凭据或反斜杠")
        tags = row.get("tags", [])
        if not isinstance(tags, list) or len(tags) > 32:
            raise ValueError("标签格式无效")
        stamp = row.get("updated_at", "")
        clean.append(
            {
                "name": _text(row["name"], 160),
                "url": url,
                "summary": _text(row["summary"], 600),
                "tags": [_text(tag, 64) for tag in tags],
                "updated_at": date.fromisoformat(stamp).isoformat() if stamp != "" else "",
            }
        )
    return clean


def discover(q, products):
    """A lead can point to an existing product only by a unique matching homepage."""
    leads = {}
    for key in settings.PROJECTWIKI_EXTERNAL_SOURCES:
        try:
            rows = checked(provider(key).snapshot())
        except PROPAGATE:
            raise
        except Exception:
            logger.warning("Skipping external source %s", key, exc_info=True)
            continue
        for row in rows:
            identity = source_identity(row["url"])
            if identity in leads:
                leads[identity]["tags"].extend([row["name"], *row["tags"]])
            else:
                leads[identity] = {**row, "origin": key}
    inventory = tuple(
        Product(
            url,
            name=row["name"],
            homepage=url,
            summary=row["summary"],
            aliases=tuple(row["tags"]),
            paths=(),
        )
        for url, row in leads.items()
    )
    scores = needs(Dataset(inventory), q)
    urls = sorted(scores, key=scores.get, reverse=True)[:12]
    owners = {}
    for product in products:
        if product.homepage:
            owners.setdefault(source_identity(product.homepage), set()).add(product.slug)
    results = []
    for url in urls:
        row = leads[url]
        row.pop("tags")
        matches = owners.get(url, set())
        results.append({**row, "slug": next(iter(matches)) if len(matches) == 1 else ""})
    return results
