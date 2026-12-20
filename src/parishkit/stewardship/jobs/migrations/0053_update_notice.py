"""Forward migration: the server's own notice of a failed update (#3590).

Its SQL is the frozen file ``schema/migrations/0261_update_notice.sql``
(prefix 0261 in the repository-wide file sequence), read whole and never
parsed. It creates ``stewardship_update_notice`` (one row per run of the
server's updater that Administrators were, or could not be, told about) and
its invoker guard trigger, and replaces nothing. It ends with a DO block that
refuses to commit unless all of it is installed as declared. The state
operation records the model, so ``makemigrations --check`` stays clean.
Reversing needs its own forward migration.

It follows the users swap (#952), so its table is granted only once it is
applied (runtime_grants.CLOSURE_TABLES).
"""

from pathlib import Path

from django.db import migrations, models
from django.db.models.functions import Now

import parishkit.stewardship.storage

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0261_update_notice.sql"
)


class Migration(migrations.Migration):
    # The jobs app's previous migration, which installs the previous frozen
    # file (0260, #3553), so the files apply in prefix order.
    dependencies = [("stewardship_jobs", "0052_update_alerts")]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.CreateModel(
                    name="UpdateNotice",
                    fields=[
                        (
                            "id",
                            models.CharField(
                                max_length=16, primary_key=True, serialize=False
                            ),
                        ),
                        ("outcome", models.CharField(max_length=16)),
                        (
                            "created_at",
                            parishkit.stewardship.storage.UTCDateTimeField(
                                db_default=Now()
                            ),
                        ),
                        ("state", models.CharField(max_length=16)),
                        (
                            "state_at",
                            parishkit.stewardship.storage.UTCDateTimeField(
                                db_default=Now()
                            ),
                        ),
                    ],
                    options={
                        "db_table": "stewardship_update_notice",
                        "constraints": [
                            models.CheckConstraint(
                                condition=models.Q(id__regex=r"^[0-9a-f]{16}$"),
                                name="update_notice_run",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(
                                    outcome__in=(
                                        "refused",
                                        "deferred",
                                        "abandoned",
                                        "failed",
                                        "interrupted",
                                    )
                                ),
                                name="update_notice_outcome",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(
                                    state__in=(
                                        "sending",
                                        "sent",
                                        "undelivered",
                                        "unknown",
                                    )
                                ),
                                name="update_notice_state",
                            ),
                        ],
                    },
                ),
            ],
        ),
    ]
