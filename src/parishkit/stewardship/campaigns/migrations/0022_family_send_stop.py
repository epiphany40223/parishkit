"""Forward migration: Stop this send (#531).

Its SQL is the frozen file ``schema/migrations/0208_family_send_stop.sql``
(prefix 0208 in the repository-wide file sequence), read whole and never
parsed. It creates ``stewardship_family_send_stop`` (model
``FamilySendStop``, an Administrator's stop of one Family send, keyed in
Testing by the rehearsal it was made in) with its
guard and effect triggers, the private readers of a send's work and the
predicate whether a send is stopped, a trigger that refuses any new
occurrence or claim of a stopped send, and replaces the paused-delivery
resume plan (``stewardship_delivery_family_recovery``) so that it plans
nothing for a stopped send. It ends with a DO block that refuses to commit
unless all of it is installed as declared. The state operations record the
model in Django's model state, so ``makemigrations --check`` stays clean.
Reversing needs its own forward migration.

It follows the users swap (#952), so its table and its preview reader are
granted only once it is applied (runtime_grants.CLOSURE_TABLES and
CLOSURE_FUNCTIONS).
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
    / "0208_family_send_stop.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, so the app keeps one leaf.
        ("stewardship_campaigns", "0021_archive_settles_mail"),
        # The migration that installs the previous frozen file on main
        # (0205); 0206 and 0207 belong to open pull requests and are
        # ordered at merge time.
        ("stewardship_accounts", "0044_setup_final_load_again"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.CreateModel(
                    name="FamilySendStop",
                    fields=[
                        (
                            "id",
                            models.UUIDField(
                                default=uuid.uuid4,
                                editable=False,
                                primary_key=True,
                                serialize=False,
                            ),
                        ),
                        (
                            "created_at",
                            parishkit.stewardship.storage.UTCDateTimeField(
                                db_default=django.db.models.functions.datetime.Now(),
                                editable=False,
                            ),
                        ),
                        (
                            "actor_id",
                            models.UUIDField(blank=True, editable=False, null=True),
                        ),
                        (
                            "correlation_id",
                            models.UUIDField(
                                db_index=True,
                                default=parishkit.stewardship.observability.current_correlation,
                                editable=False,
                            ),
                        ),
                        ("mode", models.CharField(max_length=16)),
                        ("production_cycle", models.PositiveBigIntegerField()),
                        ("session_id", models.UUIDField()),
                        (
                            "authenticated_at",
                            parishkit.stewardship.storage.UTCDateTimeField(),
                        ),
                        (
                            "preview_at",
                            parishkit.stewardship.storage.UTCDateTimeField(),
                        ),
                        (
                            "expires_at",
                            parishkit.stewardship.storage.UTCDateTimeField(),
                        ),
                        ("expected_runtime_version", models.PositiveBigIntegerField()),
                        ("impact", models.JSONField()),
                        (
                            "campaign",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.PROTECT,
                                to="stewardship_campaigns.campaign",
                            ),
                        ),
                        (
                            "definition",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.PROTECT,
                                to="stewardship_campaigns.scheduledefinition",
                            ),
                        ),
                        (
                            "revision",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.PROTECT,
                                to="stewardship_campaigns.schedulerevision",
                            ),
                        ),
                        (
                            "rehearsal_epoch",
                            models.ForeignKey(
                                null=True,
                                on_delete=django.db.models.deletion.PROTECT,
                                to="stewardship_campaigns.rehearsalepoch",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "stewardship_family_send_stop",
                        "constraints": [
                            models.UniqueConstraint(
                                fields=(
                                    "definition",
                                    "revision",
                                    "mode",
                                    "production_cycle",
                                    "rehearsal_epoch",
                                ),
                                name="family_send_stop_once",
                                nulls_distinct=False,
                            ),
                            models.CheckConstraint(
                                condition=models.Q(
                                    ("mode__in", ["testing", "production"])
                                ),
                                name="family_send_stop_mode",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(
                                    ("mode", "production"),
                                    ("production_cycle", 0),
                                    _connector="OR",
                                ),
                                name="family_send_stop_cycle",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(
                                    ("mode", "testing"),
                                    ("rehearsal_epoch__isnull", True),
                                    _connector="OR",
                                ),
                                name="family_send_stop_epoch",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(
                                    ("expected_runtime_version__gte", 1)
                                ),
                                name="family_send_stop_version",
                            ),
                        ],
                    },
                ),
            ],
        ),
    ]
