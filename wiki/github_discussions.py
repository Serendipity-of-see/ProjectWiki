"""Read one public GitHub Discussion with its two independently paged reply levels."""

import json
import os
import re
from datetime import datetime
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from .external_github import _NoRedirect
from .import_contract import MAX_BYTES
from .thread_meta import metadata

_ENDPOINT = "https://api.github.com/graphql"
_MAX_REQUESTS = 12
_FRAGMENTS = """
fragment Post on Comment {
  body publishedAt authorAssociation
  author { __typename ... on User { databaseId } }
}
fragment Replies on DiscussionCommentConnection {
  pageInfo { hasNextPage endCursor }
  nodes { url isMinimized replyTo { id } ...Post }
}
"""
_QUERY = (
    """
query($owner:String!, $name:String!, $number:Int!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    visibility nameWithOwner
    discussion(number:$number) {
      number title url ...Post
      comments(first:20, after:$cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id url isMinimized ...Post
          replies(first:10) { ...Replies }
        }
      }
    }
  }
}
"""
    + _FRAGMENTS
)
_MORE = (
    """
query($id:ID!, $cursor:String!) {
  node(id:$id) {
    ... on DiscussionComment {
      id url discussion { repository { visibility nameWithOwner } }
      replies(first:50, after:$cursor) { ...Replies }
    }
  }
}
"""
    + _FRAGMENTS
)


def _request(query, variables):
    token = os.environ.get("PROJECTWIKI_GITHUB_TOKEN", "")
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise ValueError("采集 Discussions 需要在命令环境配置 PROJECTWIKI_GITHUB_TOKEN。")
    request = Request(
        _ENDPOINT,
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "ProjectWiki"},
    )
    request.add_unredirected_header("Authorization", "Bearer " + token)
    try:
        with build_opener(_NoRedirect()).open(request, timeout=10) as response:
            data = response.read(MAX_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        raise ValueError(f"GitHub Discussions 请求失败（HTTP {exc.code}）。") from None
    except OSError:
        raise ValueError("GitHub Discussions 连接失败。") from None
    if len(data) > MAX_BYTES:
        raise ValueError("GitHub Discussions 响应超过 1 MiB。")
    result = json.loads(data)
    if result.get("errors") or not result.get("data"):
        raise ValueError("GitHub Discussions 未返回完整结果，请检查读取权限和请求限额。")
    return result["data"]


def _check_repository(value, repo):
    if value["visibility"] != "PUBLIC" or value["nameWithOwner"] != repo:
        raise ValueError("讨论必须属于所选公开仓库。")


def _pages(first, more):
    seen = set()
    page = first
    while True:
        yield from page["nodes"]
        info = page["pageInfo"]
        if info["hasNextPage"] is False:
            return
        cursor = info["endCursor"]
        if info["hasNextPage"] is not True or not cursor or cursor in seen:
            raise ValueError("GitHub Discussions 分页信息异常。")
        seen.add(cursor)
        page = more(cursor)


def _record(node, root, kind):
    url = node["url"]
    if kind == "discussion":
        title = node["title"]
    else:
        match = re.fullmatch(re.escape(root) + r"#discussioncomment-([1-9][0-9]*)", url)
        if not match:
            raise ValueError("评论链接与讨论不匹配。")
        if node["isMinimized"] is not False:
            return None
        title = f"GitHub Discussions {'评论' if kind == 'comment' else '回复'} #{match[1]}"
    author = node["author"]
    user = {"id": author.get("databaseId"), "type": author["__typename"]} if author else None
    return {
        "url": url,
        "title": title,
        "text": node["body"],
        "published_at": datetime.fromisoformat(node["publishedAt"]).date().isoformat(),
        "tags": ["GitHub Discussions"],
        "source_type": "docs",
        "version": "",
        "thread": metadata(root, user, node["authorAssociation"], kind),
    }


def fetch(repo, number):
    owner, name = repo.split("/")
    root = f"https://github.com/{repo}/discussions/{number}"
    requests = 0

    def request(query, **variables):
        nonlocal requests
        requests += 1
        if requests > _MAX_REQUESTS:
            raise ValueError("讨论超过单串采集请求上限，未保存部分结果。")
        return _request(query, variables)

    def thread(cursor):
        repository = request(_QUERY, owner=owner, name=name, number=number, cursor=cursor)[
            "repository"
        ]
        _check_repository(repository, repo)
        topic = repository["discussion"]
        if topic["number"] != number or topic["url"] != root:
            raise ValueError("讨论编号或链接不匹配。")
        return topic

    def replies(parent, cursor):
        node = request(_MORE, id=parent["id"], cursor=cursor)["node"]
        _check_repository(node["discussion"]["repository"], repo)
        if node["id"] != parent["id"] or node["url"] != parent["url"]:
            raise ValueError("回复所属评论已改变。")
        return node["replies"]

    try:
        topic = thread(None)
        records = [_record(topic, root, "discussion")]
        for comment in _pages(topic["comments"], lambda c: thread(c)["comments"]):
            if record := _record(comment, root, "comment"):
                records.append(record)
            for reply in _pages(comment["replies"], lambda c, parent=comment: replies(parent, c)):
                if reply["replyTo"]["id"] != comment["id"]:
                    raise ValueError("回复不属于当前评论。")
                if record := _record(reply, root, "reply"):
                    records.append(record)
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
        raise ValueError("GitHub Discussions 数据不完整。") from None
    if len({item["url"] for item in records}) != len(records):
        raise ValueError("讨论分页存在重复记录，请重新采集。")
    return records
