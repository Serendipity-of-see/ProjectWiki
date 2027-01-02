"""Local demo by default. Normal sites require an explicit key and separate database."""

import os
import tomllib
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.core.management.utils import get_random_secret_key

BASE_DIR = Path(__file__).resolve().parent.parent
PROJECTWIKI_VERSION = tomllib.loads((BASE_DIR / "pyproject.toml").read_text(encoding="utf8"))[
    "project"
]["version"]
LOCAL = BASE_DIR / ".local"
DEMO = os.environ.get("PROJECTWIKI_DEMO", "1") == "1"
DEBUG = DEMO and os.environ.get("PROJECTWIKI_DEBUG", "1") == "1"
SECRET_KEY = os.environ.get("PROJECTWIKI_SECRET", "")
if not SECRET_KEY:
    if not DEMO:
        raise ImproperlyConfigured("Set PROJECTWIKI_SECRET for non-demo use.")
    LOCAL.mkdir(mode=0o700, exist_ok=True)
    key_file = LOCAL / "demo-secret"
    if not key_file.exists():
        key_file.write_text(get_random_secret_key(), encoding="utf-8")
    SECRET_KEY = key_file.read_text(encoding="utf-8")

ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
if not DEMO:
    ALLOWED_HOSTS += os.getenv("PROJECTWIKI_HOSTS", "").split()
    SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = True

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework.authtoken",
    "wiki",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "wiki.context.site",
            ]
        },
    }
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / ("demo.sqlite3" if DEMO else "projectwiki.sqlite3"),
        "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 5},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation." + name}
    for name in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]
LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / ".local" / "static"
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = LOGOUT_REDIRECT_URL = "/"
# A deployment can omit any bundled provider, including all of them.
_BUILTINS = {
    "discovery": "wiki.catalog",
    "grouping": "wiki.grouping",
    "opinions": "wiki.opinion_groups",
    "research": "wiki.field_notes",
    "community": "wiki.communities",
    "coverage": "wiki.coverage_policy",
    "analysis": "wiki.ai_rules",
    "indexes": "wiki.search_indexes",
    "external": "wiki.external",
    "workspace": "wiki.workspace",
}
# Anonymous requests only invoke the offline provider. Model calls are operator-only.
PROJECTWIKI_SEMANTIC_PLUGINS = {"similar": "wiki.similar_needs"}
PROJECTWIKI_INDEX_PLUGINS = {"fulltext": "wiki.fulltext_index", "vector": "wiki.vector_index"}
PROJECTWIKI_EMBEDDING_ADAPTER = os.environ.get(
    "PROJECTWIKI_EMBEDDING_ADAPTER", "wiki.local_embedding"
)
PROJECTWIKI_EMBEDDING_MODEL = os.environ.get("PROJECTWIKI_EMBEDDING_MODEL", "")
PROJECTWIKI_EMBEDDING_VERSION = os.environ.get("PROJECTWIKI_EMBEDDING_VERSION", "")
if PROJECTWIKI_EMBEDDING_MODEL or PROJECTWIKI_EMBEDDING_VERSION:
    PROJECTWIKI_INDEX_PLUGINS["embedding"] = "wiki.embedding_index"
# Narrow, reviewed equivalences. Search aliases alone do not authorize substitution.
PROJECTWIKI_EQUIVALENT_PHRASES = {
    "monthly": ("按月保留", "每月留一份", "每月保留一份", "每个月保存一份备份"),
    "offline": ("错时同步", "两端错时上线也能同步", "设备不同时在线也能同步"),
    "retention": ("保留策略", "备份保留规则"),
}
# Search aliases can be broader than the condition. Only approve specific auto mappings.
PROJECTWIKI_AUTO_PHRASES = {
    **PROJECTWIKI_EQUIVALENT_PHRASES,
    "attachments": ("长期恢复附件", "长期恢复全部附件"),
    "bundled": ("随附备份插件", "无需额外装插件"),
    "per_folder": ("按目录分流", "按文件夹限制网络"),
}
PROJECTWIKI_AI_PROVIDERS = {
    "ollama": "wiki.ai_providers.ollama",
    "deepseek": "wiki.ai_providers.deepseek",
}
PROJECTWIKI_AI_TASKS = {
    task: (
        os.getenv(f"PROJECTWIKI_AI_{task.upper()}_PROVIDER", "rules"),
        os.getenv(f"PROJECTWIKI_AI_{task.upper()}_MODEL", ""),
        os.getenv(f"PROJECTWIKI_AI_{task.upper()}_VERSION", "1"),
    )
    for task in ("decompose", "align", "classify")
}
# Curated aliases only. Never infer a repository from a product name or a comment.
PROJECTWIKI_SOURCE_ALIASES = {
    "https://joplinapp.org/": ("https://github.com/laurent22/joplin",),
    "https://joplinapp.org/plugins/plugin/io.github.jackgruber.backup/": (
        "https://github.com/JackGruber/joplin-plugin-backup",
    ),
    "https://www.qownnotes.org/": ("https://github.com/pbek/QOwnNotes",),
    "https://syncthing.net/": ("https://github.com/syncthing/syncthing",),
}
PROJECTWIKI_THREAD_QUERIES = {
    "monthly": "monthly backup",
    "attachments": "restore attachments",
    "history": "JEX history",
    "retention": "backup retention",
    "bundled": "backup plugin",
    "markdown": "Markdown",
    "offline": "offline sync",
    "direct": "direct connection",
    "per_folder": "folder network",
}
PROJECTWIKI_THREAD_RANKING = os.getenv("PROJECTWIKI_THREAD_RANKING", "wiki.thread_ranking.rank")
PROJECTWIKI_THREAD_SIGNALS = os.getenv(
    "PROJECTWIKI_THREAD_SIGNALS", "wiki.thread_signals.summarize"
)
PROJECTWIKI_FEEDBACK_RANKING = "wiki.feedback_import.rank"
PROJECTWIKI_EXTERNAL_SOURCES = {
    "github": "wiki.external_github",
    "catalog": "wiki.external_catalog",
    "hn": "wiki.feedback_hn",
    "forum": "wiki.feedback_forum",
    "agent": "wiki.external_agent",
}
_ENABLED = {x.strip() for x in os.getenv("PROJECTWIKI_PLUGINS", ",".join(_BUILTINS)).split(",")}
PROJECTWIKI_PLUGINS = {
    key: os.getenv(f"PROJECTWIKI_{key.upper()}_PROVIDER", path)
    for key, path in _BUILTINS.items()
    if key in _ENABLED
}
# Trusted module paths are site configuration. Browser cookies only contain the short IDs.
PROJECTWIKI_METHODS = {
    "identity": {
        "default": ("标识、别名与主页", "wiki.discovery.identity.align"),
        "exact": ("仅匹配标识", "wiki.discovery.identity.exact_ids"),
    },
    "classification": {
        "default": ("沿用登记分类", "wiki.discovery.classification.classify"),
        "usage": ("按用法数量分类", "wiki.discovery.classification.by_usage"),
    },
    "retrieval": {
        "default": ("名称与词条全文", "wiki.discovery.retrieval.retrieve"),
        "names": ("仅名称、别名与标识", "wiki.discovery.retrieval.names_only"),
        "references": ("全文与来源链接", "wiki.discovery.retrieval.references"),
        "needs": ("需求短语与来源链接", "wiki.discovery.retrieval.needs"),
    },
    "judgment": {
        "default": ("按版本与用法判断", "wiki.discovery.decisions.decide"),
        "corroborated": ("肯定结论需两条资料", "wiki.discovery.decisions.corroborated"),
    },
    "statistics": {
        "default": ("按原始词条去重", "wiki.discovery.statistics.statistics"),
        "external": ("只统计外部来源", "wiki.discovery.statistics.external_only"),
    },
}
PROJECTWIKI_METHOD_DEFAULTS = {}
PROJECTWIKI_SEARCH_HINTS = {
    "needs": "用一句话描述需求，也可以输入仓库路径",
    "references": "搜索名称、功能、仓库路径或来源链接",
    "names": "搜索软件名称、别名或标识",
}
for _slot, _choices in PROJECTWIKI_METHODS.items():
    _choices["off"] = ("停用", "")
    _prefix = f"PROJECTWIKI_{_slot.upper()}"
    if _custom := os.getenv(f"{_prefix}_PROVIDER"):
        _choices["custom"] = ("站点自定义", _custom)
    PROJECTWIKI_METHOD_DEFAULTS[_slot] = os.getenv(
        f"{_prefix}_METHOD", "custom" if _custom else "default"
    )

# Presets reference registry IDs. Omitted method slots follow the live site defaults.
PROJECTWIKI_PROFILES = {
    "user": {
        "label": "普通用户",
        "description": "按需求筛选软件，查看同一功能下的使用反馈。",
        "enabled": [
            "discovery",
            "grouping",
            "opinions",
            "research",
            "community",
            "coverage",
            "analysis",
            "indexes",
            "external",
            "workspace",
        ],
        "grouping": "feature",
    },
    "developer": {
        "label": "开发者",
        "description": "用仓库路径找项目，追溯组件关系和原始讨论。",
        "enabled": [
            "discovery",
            "grouping",
            "opinions",
            "research",
            "community",
            "coverage",
            "analysis",
            "indexes",
            "external",
            "workspace",
        ],
        "view": "developer",
        "methods": {"classification": "usage", "retrieval": "references"},
        "layout": "grid",
        "grouping": "source",
    },
}

# Extra source schemas are installed by the site, independent of optional readers.
PROJECTWIKI_ENTRY_TYPES = tuple(
    path.strip() for path in os.getenv("PROJECTWIKI_ENTRY_TYPES", "").split(",") if path.strip()
)
# Named source sets let a producer declare that newly admitted members change its output.
# Extra collection filters may narrow the declared domain but never widen it.
PROJECTWIKI_COLLECTION_LIMITS = {
    "software.feedback": {
        "entry__type_key": "software.source",
        "type_version": 1,
        "attributes__source_type__in": ("feedback", "experience"),
    }
}
PROJECTWIKI_INPUT_COLLECTIONS = {"software.feedback": {}}
PROJECTWIKI_CONTEXT_PROVIDERS = {"analysis.terms": "wiki.analysis_artifacts.dictionary_digest"}
FEEDBACK_GROUPER = os.getenv("PROJECTWIKI_GROUPER", "wiki.grouping.by_source")
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.TokenAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
}
