"""Explicit publication of analysis on a single verified, public revision."""

from collections import defaultdict
from copy import deepcopy

from django.conf import settings
from rest_framework.exceptions import ValidationError

from . import ai_rules, artifacts
from .analysis import API_VERSION, Session, terms_snapshot
from .artifact_graph import active_direct, current_sources
from .models import Artifact, Revision, artifact_phrase
from .runtime import PROPAGATE
from .workflow import Conflict, _digest

KINDS = {task: "analysis." + task for task in ("classify", "decompose", "align")}


def dictionary_digest():
    return _digest(terms_snapshot())


def _input(revision, task, phrase):
    entity = revision.entry.entity
    if entity is None or task not in KINDS:
        raise ValidationError("请指定关联对象的原始修订和支持的任务。")
    # Never accept a caller's in-memory edits, even from an installed plugin.
    source = current_sources(entity.pk).filter(pk=revision.pk).first()
    if not source:
        raise Conflict("只能共享当前已核验的公开原文。")
    if task == "align":
        if not ai_rules.intact_phrase(source.text, phrase):
            raise ValidationError("请指定原文中的连续短语，保留否定与偏好，最多 600 字。")
        terms = terms_snapshot()
        digest = _digest(terms)
        return {"phrase": phrase, "terms": terms}, {
            "phrase": phrase,
            "dictionary": digest,
            "context_dependencies": {"analysis.terms": digest},
        }
    if (
        phrase
        or not source.text.strip()
        or len(source.text) > (600 if task == "decompose" else 10000)
    ):
        raise ValidationError("请检查正文长度，只有对齐任务允许指定短语。")
    return {"text": source.text}, {}


def _producer(task, rules, cached_model):
    if cached_model:
        provider, model, version = settings.PROJECTWIKI_AI_TASKS[task]
        path = settings.PROJECTWIKI_AI_PROVIDERS[provider]
        if provider == "rules" or not model.strip():
            raise ValueError
        display = f"{provider}/{model}"
        identity = ["model", provider, path, model]
    else:
        display = "rules" if rules is ai_rules else rules.__name__
        version = str(getattr(rules, "ALGORITHM_VERSION", API_VERSION))
        identity = ["offline", rules.__name__]
    return "analysis." + _digest(identity), display, version


def share(user, revision, task, *, rules, phrase="", cached_model=False):
    """Reuse first. Neither a missing cache nor a failed plugin can change the producer."""
    artifacts.require_editor(user)
    payload, context = _input(revision, task, phrase)
    entity = revision.entry.entity
    try:
        producer, display, version = _producer(task, rules, cached_model)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ValidationError("请检查分析插件和模型配置。") from exc
    scope = {"schema": API_VERSION, "display": display, **context}
    branch = _digest([revision.pk, version, API_VERSION, context])
    existing = artifacts.head(entity, KINDS[task], producer, branch)
    if existing:
        if not artifacts.usable(existing):
            raise Conflict("该算法在此输入上的结果已撤销或失效。")
        try:
            ai_rules.validate(task, payload, existing.payload)
        except (ValueError, TypeError) as exc:
            raise ValidationError("现有结果不符合当前分析约定。") from exc
        return existing

    try:
        if cached_model:
            session = Session(rules, read_cache=True)
            result = session.cached_result(task, payload)
            if result is None:
                raise ValidationError("没有匹配的已校验模型缓存，未发起推理。")
        else:
            result = rules.analyze(task, deepcopy(payload), model="")
        clean = ai_rules.validate(task, payload, result)
        if task == "decompose" and ai_rules.has_uncovered_text(payload["text"], clean["items"]):
            scope["warning"] = "拆分未覆盖全部原文，请核对是否遗漏限制或需求。"
    except PROPAGATE:
        raise
    except Exception as exc:
        raise ValidationError("分析失败或输出不合法，未共享。") from exc
    return artifacts.publish(
        user,
        entity=entity,
        kind=KINDS[task],
        producer=producer,
        algorithm_version=version,
        scope=scope,
        payload=clean,
        input_ids=[revision.pk],
        branch=branch,
        base=None,
    )


def signature(task, payload):
    if task == "classify":
        return _digest([sorted(payload["labels"]), payload["quote"]])
    if task == "decompose":
        return _digest(sorted((i["phrase"], i["required"]) for i in payload["items"]))
    return _digest(payload)


def _checked_rows(entity, rows):
    """Validate third-party records in batches before passing them to other plugins."""
    candidates = [
        row
        for row in rows
        if row["entity"] == entity.pk
        and row["kind"] in KINDS.values()
        and len(row["inputs"]) == 1
        and not row["parents"]
    ]
    ids = {row["inputs"][0]["revision_id"] for row in candidates}
    texts = dict(
        Revision.objects.filter(pk__in=ids, entry__entity=entity).values_list("pk", "text")
    )
    yield from _validated_rows(candidates, texts)


def active_summaries(query):
    """Batch direct, current analyses across projects without loading unrelated graphs."""
    rows = []
    texts = {}
    for item, source in active_direct(
        query.filter(kind__in=KINDS.values()).select_related("entity")
    ):
        texts[source.pk] = source.text
        rows.append(
            dict(
                id=str(item.pk),
                kind=item.kind,
                state="active",
                scope=item.scope,
                inputs=[{"revision_id": source.pk}],
                payload=item.payload,
                producer=item.producer,
                algorithm_version=item.algorithm_version,
                entity=item.entity_id,
                name=item.entity.name,
            )
        )
    yield from _validated_rows(rows, texts)


def _validated_rows(candidates, texts):
    terms = None
    for row in candidates:
        task = row["kind"].split(".")[1]
        if row["state"] == "withdrawn":
            yield task, row
            continue
        scope = row["scope"]
        if scope.get("schema") != API_VERSION or not isinstance(scope.get("display"), str):
            continue
        try:
            text = texts[row["inputs"][0]["revision_id"]]
            payload = {"text": text}
            if task == "align":
                phrase = scope["phrase"]
                digest = scope["dictionary"]
                if (
                    not ai_rules.intact_phrase(text, phrase)
                    or not isinstance(digest, str)
                    or not digest
                    or scope.get("context_dependencies") != {"analysis.terms": digest}
                ):
                    continue
                if terms is None:
                    terms = terms_snapshot()
                # Historical keys may since have disappeared from the live dictionary.
                payload = {
                    "phrase": phrase,
                    "terms": terms
                    if row["state"] == "active"
                    else [{"key": row["payload"]["key"]}],
                }
            elif "phrase" in scope or "dictionary" in scope:
                continue
            ai_rules.validate(task, payload, row["payload"])
        except (KeyError, TypeError, ValueError):
            continue
        yield task, row


def compare(software, *, rows=None):
    """Group comparable runs by exact input. History is visible but never votes."""
    groups = defaultdict(list)
    for task, row in _checked_rows(
        software, artifacts.public_results(software) if rows is None else rows
    ):
        scope = row["scope"]
        key = (row["inputs"][0]["revision_id"], task, scope.get("phrase"), scope.get("dictionary"))
        groups[key].append(row)
    result = []
    for (_, task, _, _), runs in groups.items():
        active = [
            r for r in runs if r["state"] == "active" and r["scope"].get("schema") == API_VERSION
        ]
        signatures = {signature(task, r["payload"]) for r in active}
        result.append(
            {
                "input": runs[0]["inputs"][0],
                "task": task,
                "rows": runs,
                "different": len(signatures) > 1,
                "reusable": len(active),
            }
        )
    return result


def comparison_page(entity, before=None, *, size=20):
    """Keep all algorithms on one revision together when paging the public API."""
    revisions = Revision.objects.filter(
        entry__entity=entity,
        entry__kind="source",
        entry__visible=True,
        entry__simulated=False,
        entry__current__isnull=False,
        checked_at__isnull=False,
        status__in=("published", "superseded"),
        artifacts__kind__in=KINDS.values(),
        artifacts__entity=entity,
    )
    if before is not None:
        revisions = revisions.filter(pk__lt=before)
    keys = list(revisions.order_by("-pk").values_list("pk", flat=True).distinct()[: size + 1])
    ids = Artifact.objects.filter(
        entity=entity, kind__in=KINDS.values(), inputs__pk__in=keys[:size]
    ).values_list("pk", flat=True)
    return {
        "software": entity.pk,
        "comparisons": compare(entity, rows=artifacts.public_results(entity, ids=ids)),
        "next_before": keys[size - 1] if len(keys) > size else None,
    }


def lookup(
    task, *, text=None, phrases=None, terms=None, revision_ids=None, recent=None, artifact_ids=None
):
    """Read a batch of exact task inputs, validating graph state before returning suggestions."""
    query = Artifact.objects.filter(kind=KINDS[task])
    if task == "align" and artifact_ids is not None:
        digest = _digest(terms)
        query = query.filter(pk__in=artifact_ids, scope__dictionary=digest)
    elif task == "align" and recent:
        digest = _digest(terms)
        query = query.filter(
            scope__dictionary=digest,
            inputs__entry__visible=True,
            inputs__entry__simulated=False,
            inputs__status="published",
            inputs__checked_at__isnull=False,
        ).order_by("-created_at", "pk")
    elif task == "align" and phrases:
        digest = _digest(terms)
        query = query.alias(index_phrase=artifact_phrase()).filter(
            index_phrase__in=phrases, scope__dictionary=digest
        )
    elif task == "decompose" and text:
        query = query.filter(inputs__text=text)
    elif task == "classify" and revision_ids:
        query = query.filter(inputs__pk__in=revision_ids)
    else:
        return {}
    matches = defaultdict(list)
    for item, source in active_direct(query, limit=recent):
        scope = item.scope
        if scope.get("schema") != API_VERSION or not isinstance(scope.get("display"), str):
            continue
        if task == "align":
            key = scope.get("phrase")
            if (
                (not recent and artifact_ids is None and key not in phrases)
                or not ai_rules.intact_phrase(source.text, key)
                or scope.get("context_dependencies") != {"analysis.terms": digest}
            ):
                continue
            if (
                text is not None
                and source.text != text
                and not (
                    ai_rules.independent_clause(source.text, key)
                    and ai_rules.independent_clause(text, key)
                )
            ):
                continue
            payload = {"phrase": key, "terms": terms}
        else:
            key = source.pk if task == "classify" else source.text
            if "phrase" in scope or "dictionary" in scope or (task == "decompose" and key != text):
                continue
            payload = {"text": source.text}
        try:
            clean = ai_rules.validate(task, payload, item.payload)
        except (TypeError, ValueError):
            continue
        match = {"id": str(item.pk), "payload": clean}
        if task == "align":
            match["standalone"] = source.text.strip().rstrip("。").strip() == key
        matches[key].append(match)
    return matches


def reusable(entity, task, *, producer=None, algorithm_version=None):
    """Index active suggestions by revision. Consumers must retain the artifact id as a parent."""
    if task not in KINDS:
        raise ValueError("未知分析任务。")
    matches = defaultdict(list)
    ids = Artifact.objects.filter(
        entity=entity, kind=KINDS[task], withdrawn_at=None, superseded_at=None, stale_at=None
    ).values_list("pk", flat=True)
    for _, row in _checked_rows(entity, artifacts.public_results(entity, ids=ids)):
        if (
            row["kind"] != KINDS[task]
            or row["state"] != "active"
            or (producer is not None and row["producer"] != producer)
            or (algorithm_version is not None and row["algorithm_version"] != algorithm_version)
        ):
            continue
        matches[row["inputs"][0]["revision_id"]].append(row)
    return dict(matches)
