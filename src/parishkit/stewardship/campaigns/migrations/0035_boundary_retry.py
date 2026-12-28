"""Forward migration: a failed start or close of the campaign can be retried (#4074).

Its SQL is the frozen file ``schema/migrations/0290_boundary_retry.sql`` (prefix 0290 in
the repository-wide file sequence), read whole and never parsed. It replaces two
functions: ``stewardship_task_type_creators_v1`` lets the web login create a
``campaign_boundary`` task, and ``stewardship_task_login_guard_v1`` admits that only as
the retry of a failed run. The file ends with a DO block that refuses to commit unless
both are installed as written, with owners, grants and settings unchanged. No row
changes. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0290_boundary_retry.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, 0289's (#4056), so the app keeps
        # one leaf and the files apply in prefix order.
        ("stewardship_campaigns", "0034_reminder_again"),
        # The newest earlier bodies of the two functions: 0205's and 0271's.
        ("stewardship_accounts", "0044_setup_final_load_again"),
        ("stewardship_reports", "0068_drop_exact_exports"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
