"""Preserve existing relation UUIDs and bind their initial version to the exact source."""

import django.utils.timezone
from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def backfill(apps, schema_editor):
    alias = schema_editor.connection.alias
    relations = apps.get_model("wiki", "Relation").objects.using(alias).order_by("pk")
    Version = apps.get_model("wiki", "RelationVersion")
    while page := list(relations[:250]):
        Version.objects.using(alias).bulk_create([
            Version(
                relation_id=row.pk, number=1, kind=row.kind, title=row.title,
                evidence_id=row.evidence_id, author_id=None, created_at=None,
            ) for row in page
        ])
        relations = relations.filter(pk__gt=page[-1].pk)


def check_downgrade(apps, schema_editor):
    versions = apps.get_model("wiki", "RelationVersion").objects.using(schema_editor.connection.alias)
    if versions.exclude(
        number=1, author__isnull=True, created_at__isnull=True,
        kind=models.F("relation__kind"), title=models.F("relation__title"),
        evidence_id=models.F("relation__evidence_id"),
    ).exists():
        raise IrreversibleError("旧结构无法保留软件关系的版本或维护记录，请使用升级前的备份。")


class Migration(migrations.Migration):
    dependencies = [
        ("wiki", "0003_artifacts"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="RelationVersion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("number", models.PositiveIntegerField()),
                ("kind", models.CharField(max_length=40)),
                ("title", models.CharField(max_length=180)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now, null=True)),
                ("author", models.ForeignKey(null=True, on_delete=models.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("evidence", models.ForeignKey(on_delete=models.PROTECT, to="wiki.revision")),
                ("relation", models.ForeignKey(on_delete=models.PROTECT, related_name="versions", to="wiki.relation")),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(condition=models.Q(number__gt=0), name="relation_number_positive"),
                    models.UniqueConstraint(fields=("relation", "number"), name="relation_version_number"),
                ],
            },
        ),
        migrations.RunPython(backfill, check_downgrade),
    ]
