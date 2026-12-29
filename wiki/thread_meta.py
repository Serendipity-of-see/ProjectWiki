"""Local-only discussion context. No account names or identifiers enter proposals."""

import re
from urllib.parse import urlsplit

from django.utils.crypto import salted_hmac


def metadata(url, user, association, kind):
    user = user or {}
    uid = user.get("id")
    author = ""
    role = "unknown"
    if user.get("type") == "Bot":
        role = "bot"
    elif user.get("type") == "User" and type(uid) is int and uid > 0:
        # Scope pseudonyms to one repository and installation.
        repo = "/".join(urlsplit(url).path.lower().split("/")[:3])
        author = salted_hmac("wiki.github.author", f"{repo}:{uid}", algorithm="sha256").hexdigest()
        if association in ("OWNER", "MEMBER", "COLLABORATOR"):
            role = "maintainer"
        elif association in ("NONE", "CONTRIBUTOR", "FIRST_TIMER", "FIRST_TIME_CONTRIBUTOR"):
            role = "participant"
    return {"url": url, "role": role, "author": author, "kind": kind}


def validate_thread(value, source):
    if (
        not isinstance(value, dict)
        or value.keys() != {"url", "role", "author", "kind"}
        or not all(isinstance(v, str) for v in value.values())
    ):
        raise ValueError("讨论上下文字段无效")
    url = value["url"]
    kind = value["kind"]
    if (
        not url
        or url != source.split("#")[0]
        or kind not in ("issue", "discussion", "comment", "reply")
        or (kind in ("comment", "reply")) != bool(urlsplit(source).fragment)
        or value["role"] not in ("participant", "maintainer", "bot", "unknown")
        or not re.fullmatch(r"(?:[a-f0-9]{64})?", value["author"])
    ):
        raise ValueError("讨论链接或作者标识无效")
    return dict(value)
