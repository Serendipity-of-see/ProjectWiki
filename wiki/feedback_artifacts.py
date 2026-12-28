"""Publish a grouping and its dependent counts as one explicit editorial operation."""

from django.conf import settings
from rest_framework.exceptions import ValidationError

from . import artifacts, grouping
from .artifact_graph import collection_sources, current_sources
from .models import Artifact
from .runtime import PROPAGATE
from .workflow import Conflict, _write

GROUPS = "feedback.groups"
COUNTS = "feedback.counts"
COUNTER = "wiki.group_counts"
COLLECTION = "software.feedback"


def current_feedback(software):
    sources = collection_sources(software.pk, COLLECTION)
    if sources is None:
        return current_sources(software.pk).none()
    return (
        sources.filter(
            entry__entity__type_key="software",
            entry__entity__type_version=1,
        )
        .select_related("entry")
        .order_by("-pk")
    )


def descriptor(choice):
    """Resolve only the trusted site's configured choice, never a path from a form."""
    if settings.PROJECTWIKI_INPUT_COLLECTIONS.get(COLLECTION) is None:
        return None
    try:
        return grouping.identity(grouping.provider(choice))
    except PROPAGATE:
        raise
    except Exception:
        return None


def _publish_counts(user, group):
    members = [set(item["members"]) for item in group.payload["groups"]]
    branch = str(group.series)
    head = artifacts.head(group.entity, COUNTS, COUNTER, branch)
    return artifacts.publish(
        user,
        entity=group.entity,
        kind=COUNTS,
        producer=COUNTER,
        algorithm_version="1.0.0",
        branch=branch,
        scope={**grouping.SCOPE, "coverage": "上游分组成员"},
        payload={
            "counts": [len(ids) for ids in members],
            "overall": len(set().union(*members)),
        },
        parent_ids=[group.pk],
        base=head.pk if head else None,
    )


def _payload(layout):
    return {
        "groups": [
            {"name": name, "members": [str(row.entry_id) for row in rows]} for name, rows in layout
        ]
    }


def publish_groups(user, software, choice, *, base):
    """Compute outside the write lock. publish() rechecks the complete input set inside it."""
    artifacts.require_editor(user)
    visible = {str(row.entry_id): row for row in current_feedback(software)}
    if not visible:
        raise ValidationError("暂无可保存的公开反馈。")
    try:
        method = grouping.provider(choice)
        info = grouping.identity(method)
        if not info:
            raise ValidationError("请选择声明了生产者和算法版本的分组方式。")
        payload = _payload(grouping.arrange(method, visible))
    except PROPAGATE:
        raise
    except Exception as exc:
        raise ValidationError("分组算法不可用，未保存任何结果。") from exc
    if descriptor(choice) != info:
        raise Conflict("分组算法已变更，请刷新后重试。")
    with _write():
        group = artifacts.publish(
            user,
            entity=software,
            kind=GROUPS,
            producer=info[0],
            algorithm_version=info[1],
            collection=COLLECTION,
            scope=grouping.SCOPE.copy(),
            payload=payload,
            input_ids=[row.pk for row in visible.values()],
            base=base,
        )
        return group, _publish_counts(user, group)


def manual_groups(user, group, names, *, base):
    """Fork labels independently of the producer while retaining exact original evidence."""
    artifacts.require_editor(user)
    if not isinstance(names, (list, tuple)):
        raise ValidationError("请按顺序填写所有组名。")
    try:
        labels = [grouping.clean_name(name) for name in names]
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    if len(set(labels)) != len(labels):
        raise ValidationError("修改后的组名不能重复。")

    with _write():
        original = (
            Artifact.objects.select_related("entity")
            .filter(pk=group.pk, kind=GROUPS, collection=COLLECTION)
            .exclude(producer="manual")
            .first()
        )
        if not original or not artifacts.usable(original):
            raise Conflict("原分组已发生变化，请刷新后再修订。")
        rows = current_feedback(original.entity).filter(pk__in=original.inputs.all())
        visible = {str(row.entry_id): row for row in rows}
        try:
            layout = grouping.restore(original.payload, visible)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationError("无法还原原分组成员，未保存修订。") from exc
        if not labels or len(labels) != len(layout):
            raise ValidationError("请逐项填写组名，不能添加或删除分组。")
        renamed = [(name, members) for name, (_, members) in zip(labels, layout, strict=True)]
        manual = artifacts.publish(
            user,
            entity=original.entity,
            kind=GROUPS,
            producer="manual",
            algorithm_version="1",
            branch=str(original.series),
            scope={**grouping.SCOPE, "coverage": "选定的原始反馈"},
            payload=_payload(renamed),
            input_ids=[row.pk for row in visible.values()],
            origin_id=original.pk,
            base=base,
        )
        return manual, _publish_counts(user, manual)
