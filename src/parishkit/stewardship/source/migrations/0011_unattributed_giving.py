"""Forward migration: store the giving no current Family holds (#2922).

Its SQL is the frozen file ``schema/migrations/0223_unattributed_giving.sql``
(prefix 0223 in the repository-wide file sequence), read whole and never
parsed. It creates ``stewardship_source_unattributed`` (model
``SourceUnattributed``, one payload version per in-period anonymous or
unlisted pledge or contribution) and ``stewardship_snapshot_unattributed``
(model ``SnapshotUnattributed``, its snapshot membership) with the shared
payload and membership guards, and replaces the membership guard, the
snapshot corpus evidence and the expired setup's payload disposal so they
know the new collection. It ends with a DO block that refuses to commit
unless all of it is installed as declared. The state operations record the
two models in Django's model state, so ``makemigrations --check`` stays
clean. Reversing needs its own forward migration.

It follows the users swap (#952), so its tables are granted only once it is
applied (runtime_grants.CLOSURE_TABLES).
"""

import uuid
from pathlib import Path

import django.db.models.deletion
import django.db.models.functions.datetime
from django.db import migrations, models

import parishkit.stewardship.observability
import parishkit.stewardship.storage

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0223_unattributed_giving.sql"
)


def _durable_fields():
    """The fields every immutable record starts with, fresh for each model."""
    return [
        (
            "id",
            models.UUIDField(
                default=uuid.uuid4, editable=False, primary_key=True, serialize=False
            ),
        ),
        (
            "created_at",
            parishkit.stewardship.storage.UTCDateTimeField(
                db_default=django.db.models.functions.datetime.Now(), editable=False
            ),
        ),
        ("actor_id", models.UUIDField(blank=True, editable=False, null=True)),
        (
            "correlation_id",
            models.UUIDField(
                db_index=True,
                default=parishkit.stewardship.observability.current_correlation,
                editable=False,
            ),
        ),
    ]


class Migration(migrations.Migration):
    dependencies = [
        # The source app's previous migration, so the app keeps one leaf.
        ("stewardship_source", "0010_snapshot_statistics"),
        # The migration that installs the previous frozen file (0222), so
        # the frozen files apply in prefix order.
        ("stewardship_audit", "0013_shifted_scan_reason"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.CreateModel(
                    name="SourceUnattributed",
                    fields=[
                        *_durable_fields(),
                        ("organization_id", models.PositiveBigIntegerField()),
                        ("source_key", models.CharField(max_length=200)),
                        ("digest", models.CharField(max_length=64)),
                        ("canonical", models.TextField()),
                        ("fund_key", models.CharField(db_index=True, max_length=200)),
                        ("kind", models.CharField(max_length=16)),
                        ("reason", models.CharField(max_length=16)),
                    ],
                    options={
                        "db_table": "stewardship_source_unattributed",
                        "abstract": False,
                        "constraints": [
                            models.UniqueConstraint(
                                fields=("organization_id", "source_key", "digest"),
                                name="sourceunattributed_identity_digest",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(
                                    ("organization_id__gt", 0),
                                    models.Q(("source_key", ""), _negated=True),
                                    ("digest__regex", "^[0-9a-f]{64}$"),
                                ),
                                name="sourceunattributed_valid_identity",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(
                                    ("kind__in", ("pledge", "contribution"))
                                ),
                                name="source_unattributed_kind",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(
                                    ("reason__in", ("anonymous", "unlisted"))
                                ),
                                name="source_unattributed_reason",
                            ),
                        ],
                    },
                ),
                migrations.CreateModel(
                    name="SnapshotUnattributed",
                    fields=[
                        *_durable_fields(),
                        ("source_key", models.CharField(max_length=200)),
                        (
                            "snapshot",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.PROTECT,
                                to="stewardship_source.sourcesnapshot",
                            ),
                        ),
                        (
                            "payload",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.PROTECT,
                                to="stewardship_source.sourceunattributed",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "stewardship_snapshot_unattributed",
                        "abstract": False,
                        "constraints": [
                            models.UniqueConstraint(
                                fields=("snapshot", "source_key"),
                                name="snapshotunattributed_identity",
                            )
                        ],
                    },
                ),
            ],
        ),
    ]
