"""Move the v1 catalog into typed records without replacing any entry or revision."""

from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def _batches(query):
    # Materialize each page before updating it. SQLite doesn't isolate an open
    # SELECT from writes to the same table on that connection.
    query = query.order_by("pk")
    while page := list(query[:200]):
        yield page
        query = query.filter(pk__gt=page[-1].pk)


def copy_catalog(apps, schema_editor):
    db = schema_editor.connection.alias
    software = apps.get_model("wiki", "Software").objects.using(db)
    Entity = apps.get_model("wiki", "Entity")
    entries = apps.get_model("wiki", "Entry").objects.using(db)
    revisions = apps.get_model("wiki", "Revision").objects.using(db)

    for page in _batches(software):
        Entity.objects.using(db).bulk_create([
            Entity(
                slug=obj.pk, name=obj.name, homepage=obj.homepage, type_key="software",
                attributes={
                    "aliases": obj.aliases, "category": obj.category,
                    "summary": obj.summary, "paths": obj.paths,
                },
            ) for obj in page
        ])
    if entries.exclude(kind__in=("source", "claim")).exists():
        raise ValueError("发现未知的旧词条类型，请先核对数据。")
    entries.filter(kind="source").update(type_key="software.source")
    entries.filter(kind="claim").update(type_key="software.claim")

    for page in _batches(revisions.exclude(status="withdrawn").select_related("entry")):
        for row in page:
            if row.entry.kind == "source":
                if row.condition_id is not None or row.path != "default" or row.verdict:
                    raise ValueError(f"原始资料 {row.pk} 含分析专属字段，请先核对数据。")
                row.attributes = {"source_type": row.source_type, "tags": row.tags}
            else:
                if row.source_type or row.tags:
                    raise ValueError(f"分析 {row.pk} 含原始资料专属字段，请先核对数据。")
                row.attributes = {
                    "condition": row.condition_id, "path": row.path, "verdict": row.verdict,
                }
        revisions.bulk_update(page, ["attributes"])


def restore_software(apps, schema_editor):
    # Reverse after recreating the old table, before pointing foreign keys back.
    db = schema_editor.connection.alias
    entities = apps.get_model("wiki", "Entity").objects.using(db)
    Software = apps.get_model("wiki", "Software")
    for page in _batches(entities):
        Software.objects.using(db).bulk_create([
            Software(slug=obj.pk, name=obj.name, homepage=obj.homepage, **obj.attributes)
            for obj in page
        ])


def restore_revisions(apps, schema_editor):
    db = schema_editor.connection.alias
    revisions = apps.get_model("wiki", "Revision").objects.using(db)
    for page in _batches(revisions.exclude(status="withdrawn")):
        for row in page:
            data = row.attributes
            row.source_type = data.get("source_type", "")
            row.tags = data.get("tags", [])
            row.condition_id = data.get("condition")
            row.path = data.get("path", "default")
            row.verdict = data.get("verdict", "")
        revisions.bulk_update(page, ["source_type", "tags", "condition", "path", "verdict"])


def check_downgrade(apps, schema_editor):
    """The previous schema cannot store unrelated types, versions or unknown keys."""
    db = schema_editor.connection.alias
    entities = apps.get_model("wiki", "Entity").objects.using(db)
    entries = apps.get_model("wiki", "Entry").objects.using(db)
    revisions = apps.get_model("wiki", "Revision").objects.using(db)
    if (
        entities.exclude(type_key="software", type_version=1).exists()
        or entries.filter(entity__isnull=True).exists()
        or entries.exclude(
            models.Q(kind="source", type_key="software.source")
            | models.Q(kind="claim", type_key="software.claim")
        ).exists()
        or revisions.exclude(type_version=1).exists()
    ):
        raise IrreversibleError("旧版无法表示当前实体或词条类型，已停止回退。")

    def require_keys(query, allowed):
        for data in query.values_list("attributes", flat=True).iterator():
            if not isinstance(data, dict) or data.keys() - allowed:
                raise IrreversibleError("旧版无法保存扩展属性，已停止回退。")

    require_keys(entities, {"aliases", "category", "paths", "summary"})
    require_keys(revisions.filter(status="withdrawn"), set())
    active = revisions.exclude(status="withdrawn")
    require_keys(active.filter(entry__kind="source"), {"source_type", "tags"})
    require_keys(active.filter(entry__kind="claim"), {"condition", "path", "verdict"})


class Migration(migrations.Migration):
    dependencies = [("wiki", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="Entity",
            fields=[
                ("slug", models.SlugField(max_length=100, primary_key=True, serialize=False)),
                ("name", models.CharField(max_length=160)),
                ("homepage", models.URLField(blank=True, max_length=1000)),
                ("type_key", models.CharField(default="core.entity", max_length=100)),
                ("type_version", models.PositiveIntegerField(default=1)),
                ("attributes", models.JSONField(blank=True, default=dict)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(type_version__gt=0), name="entity_type_version"
                    )
                ],
            },
        ),
        migrations.RenameField(model_name="entry", old_name="software", new_name="entity"),
        migrations.AddField(
            model_name="entry", name="type_key",
            field=models.CharField(default="core.source", max_length=100),
        ),
        migrations.AddField(
            model_name="revision", name="type_version", field=models.PositiveIntegerField(default=1)
        ),
        migrations.AddField(
            model_name="revision", name="attributes", field=models.JSONField(blank=True, default=dict)
        ),
        migrations.AddConstraint(
            model_name="revision",
            constraint=models.CheckConstraint(
                condition=models.Q(type_version__gt=0), name="revision_type_version"
            ),
        ),
        migrations.RunPython(copy_catalog, restore_revisions),
        migrations.AlterField(
            model_name="entry", name="entity",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=models.PROTECT,
                related_name="entries", to="wiki.entity",
            ),
        ),
        migrations.AlterField(
            model_name="relation", name="source",
            field=models.ForeignKey(
                on_delete=models.PROTECT, related_name="outgoing", to="wiki.entity"
            ),
        ),
        migrations.AlterField(
            model_name="relation", name="target",
            field=models.ForeignKey(
                on_delete=models.PROTECT, related_name="incoming", to="wiki.entity"
            ),
        ),
        migrations.RunPython(migrations.RunPython.noop, restore_software),
        migrations.DeleteModel(name="Software"),
        migrations.CreateModel(
            name="Software", fields=[], options={"proxy": True, "indexes": [], "constraints": []},
            bases=("wiki.entity",),
        ),
        migrations.RemoveField(model_name="revision", name="source_type"),
        migrations.RemoveField(model_name="revision", name="tags"),
        migrations.RemoveField(model_name="revision", name="condition"),
        migrations.RemoveField(model_name="revision", name="path"),
        migrations.RemoveField(model_name="revision", name="verdict"),
        migrations.RunPython(migrations.RunPython.noop, check_downgrade),
    ]
