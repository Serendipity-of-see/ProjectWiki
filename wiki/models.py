"""Stable identities, immutable submitted contents and version-specific evidence."""

import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models import Q

USER = settings.AUTH_USER_MODEL


class ResearchTask(models.Model):
    """An explicitly saved, account-private research baseline."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="research_tasks")
    title = models.CharField(max_length=120)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)
    snapshot = models.JSONField()

    class Meta:
        indexes = [models.Index(fields=["owner", "-updated_at"], name="wiki_task_owner_time")]


def default_paths():
    return {"default": "默认用法"}


class Entity(models.Model):
    """A stable public identity. Its type owns the meaning of the extra fields."""

    slug = models.SlugField(primary_key=True, max_length=100)
    name = models.CharField(max_length=160)
    homepage = models.URLField(max_length=1000, blank=True)
    type_key = models.CharField(max_length=100, default="core.entity")
    type_version = models.PositiveIntegerField(default=1)
    attributes = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(type_version__gt=0), name="entity_type_version")
        ]

    def __str__(self):
        return self.name


class SoftwareManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(type_key="software", type_version=1)


def _attribute(key, default):
    def read(instance):
        return instance.attributes.get(key, default())

    def write(instance, value):
        instance.attributes[key] = value

    return property(read, write)


class Software(Entity):
    """Version 1 catalog adapter. A proxy shares the identity and table of Entity."""

    objects = SoftwareManager()
    aliases = _attribute("aliases", list)
    summary = _attribute("summary", str)
    category = _attribute("category", str)
    paths = _attribute("paths", default_paths)

    class Meta:
        proxy = True

    def __init__(self, *args, **kwargs):
        # Django materializes existing instances positionally (possibly with deferred fields).
        if not args:
            kwargs["type_key"] = "software"
            kwargs["type_version"] = 1
        super().__init__(*args, **kwargs)

    def save(self, **kwargs):
        if self.type_key != "software" or self.type_version != 1:
            raise ValidationError("不能通过软件目录更改实体类型或版本。")
        if self._state.adding:
            # A string primary key would otherwise let Django update an unrelated entity.
            kwargs["force_insert"] = True
            return super().save(**kwargs)
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        with transaction.atomic(using=using):
            if not Software.objects.using(using).select_for_update().filter(pk=self.pk).exists():
                raise ValidationError("该软件已不可编辑。")
            return super().save(**kwargs)


class Condition(models.Model):
    key = models.SlugField(primary_key=True, max_length=80)
    label = models.CharField(max_length=180)
    aliases = models.JSONField(default=list)

    def __str__(self):
        return self.label


class Entry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=12, choices=[("source", "原始资料"), ("claim", "分析")])
    type_key = models.CharField(max_length=100, default="core.source")
    entity = models.ForeignKey(
        Entity, models.PROTECT, related_name="entries", null=True, blank=True
    )
    owner = models.ForeignKey(USER, models.PROTECT)
    identity = models.CharField(max_length=1000, null=True, unique=True)
    current = models.ForeignKey("Revision", models.PROTECT, null=True, related_name="+")
    visible = models.BooleanField(default=True)
    simulated = models.BooleanField(default=False)

    class Meta:
        permissions = [
            ("review_source", "核验原始资料"),
            ("edit_analysis", "维护站点分析"),
        ]


class Revision(models.Model):
    entry = models.ForeignKey(Entry, models.PROTECT, related_name="revisions")
    number = models.PositiveIntegerField()
    base = models.PositiveIntegerField(default=0)
    author = models.ForeignKey(USER, models.PROTECT)
    status = models.CharField(max_length=16, default="pending", db_index=True)
    title = models.CharField(max_length=180)
    text = models.TextField()
    version = models.CharField(max_length=80, blank=True)
    url = models.URLField(max_length=1000, blank=True)
    type_version = models.PositiveIntegerField(default=1)
    attributes = models.JSONField(default=dict, blank=True)
    published_at = models.DateField(null=True, blank=True)
    evidence = models.ManyToManyField("self", symmetrical=False, related_name="uses")
    trusted = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    checked_at = models.DateTimeField(null=True)
    fingerprint = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(type_version__gt=0), name="revision_type_version"),
            models.UniqueConstraint(fields=["entry", "number"], name="revision_per_entry"),
            models.UniqueConstraint(
                fields=["entry", "base", "fingerprint"],
                condition=Q(status="pending"),
                name="same_pending_revision",
            ),
        ]


class Relation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source = models.ForeignKey(Entity, models.PROTECT, related_name="outgoing")
    target = models.ForeignKey(Entity, models.PROTECT, related_name="incoming")
    kind = models.CharField(max_length=40)
    title = models.CharField(max_length=180)
    evidence = models.ForeignKey(Revision, models.PROTECT)


class Submission(models.Model):
    user = models.ForeignKey(USER, models.PROTECT)
    request_id = models.UUIDField()
    digest = models.CharField(max_length=64)
    items = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "request_id"], name="submission_idempotency")
        ]


class Review(models.Model):
    revision = models.ForeignKey(Revision, models.PROTECT, related_name="reviews")
    user = models.ForeignKey(USER, models.PROTECT)
    action = models.CharField(max_length=15)
    reason = models.TextField(blank=True)
    keep_old = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)


def artifact_phrase():
    # SQLite uses an expression index only when the same literal JSON path is used.
    return models.Func(
        "scope",
        template="json_extract(%(expressions)s, '$.phrase')",
        output_field=models.TextField(),
    )


class Artifact(models.Model):
    """One content version. Only lifecycle timestamps and withdrawal actor can change."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    series = models.UUIDField(default=uuid.uuid4, editable=False)
    number = models.PositiveIntegerField()
    entity = models.ForeignKey(Entity, models.PROTECT, related_name="artifacts")
    kind = models.CharField(max_length=100)
    producer = models.CharField(max_length=120)
    algorithm_version = models.CharField(max_length=80)
    branch = models.CharField(max_length=120, blank=True)
    collection = models.CharField(max_length=100, blank=True)
    scope = models.JSONField(default=dict)
    payload = models.JSONField(default=dict)
    fingerprint = models.CharField(max_length=64)
    author = models.ForeignKey(USER, models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    # Editorial history and calculation dependencies have deliberately different edges.
    previous = models.OneToOneField("self", models.PROTECT, null=True, related_name="successor")
    origin = models.ForeignKey("self", models.PROTECT, null=True, related_name="adaptations")
    inputs = models.ManyToManyField(Revision, related_name="artifacts")
    parents = models.ManyToManyField("self", symmetrical=False, related_name="dependents")
    superseded_at = models.DateTimeField(null=True)
    stale_at = models.DateTimeField(null=True)
    withdrawn_at = models.DateTimeField(null=True)
    withdrawn_by = models.ForeignKey(USER, models.PROTECT, null=True, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["series", "number"], name="artifact_version"),
            models.UniqueConstraint(
                fields=["entity", "kind", "producer", "branch"],
                condition=Q(superseded_at__isnull=True),
                name="artifact_one_head",
            ),
            models.CheckConstraint(condition=Q(number__gt=0), name="positive_artifact_number"),
        ]
        indexes = [
            models.Index(fields=["entity", "collection"], name="artifact_collection"),
            models.Index("kind", artifact_phrase(), name="artifact_phrase"),
            models.Index(fields=["kind", "-created_at", "id"], name="artifact_recent"),
        ]


from .relation_versions import RelationVersion  # noqa: E402,F401
