"""Forward migration: the latest-data participation export goes (#3902).

Its SQL is the frozen file ``schema/migrations/0271_drop_exact_exports.sql``
(prefix 0271 in the repository-wide file sequence), read whole and never
parsed. It refuses to run while such an export is unfinished or could still be
retried. Otherwise it drops the export's three tables, its column in
``stewardship_export_discard``, twelve functions and the worker's right to
create an export, and replaces thirteen functions without their part for it. It
ends with a DO block that refuses to commit unless all of that holds. The state
operations remove the three models and the field. Reversing needs its own
forward migration.
"""

from pathlib import Path

import django.db.models.deletion
from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0271_drop_exact_exports.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_reports", "0067_unseen_member_answer"),
        # The migration that installs the previous frozen file (0270, #3868), so
        # the files apply in prefix order.
        ("stewardship_jobs", "0057_follow_up_halt_log"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="exportdiscard", name="export_discard_one_request"
                ),
                migrations.RemoveField(
                    model_name="exportdiscard", name="exact_request"
                ),
                migrations.AlterField(
                    model_name="exportdiscard",
                    name="request",
                    field=models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="stewardship_reports.exportrequest",
                    ),
                ),
                migrations.DeleteModel(name="ExactExportResolution"),
                migrations.DeleteModel(name="ExactExportCancellation"),
                migrations.DeleteModel(name="ExactExportRequest"),
            ],
        )
    ]
