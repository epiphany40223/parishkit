"""Forward migration: the directory sorts by three more columns (#2996).

Its SQL is the frozen file ``schema/migrations/0227_directory_column_sorts.sql``
(prefix 0227 in the repository-wide file sequence), read whole and never
parsed. It replaces ``stewardship_directory_report_v2`` (0194's body) so the
Campaign Family directory also sorts by envelope number, Campaign email
deliverable and Responded, each either way, and
``stewardship_safe_context_v1`` (0225's body) so the directory's audit entry
records those sorts. It ends with a DO block that refuses to commit unless
both are installed as declared with their grants unchanged. No model
changes, so there is no state operation. Reversing needs its own forward
migration, so, like the baseline, it has no reverse operation.

It lives in the reports app, which owns the directory selection (0050, this
app's 0012), and depends on the migration that installs the previous frozen
file (0226, the jobs app's 0049, #2990), so the files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0227_directory_column_sorts.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0060_participation_unattributed_row"),
        # The jobs app's migration that installs the previous frozen file
        # (0226, #2990), so the files apply in prefix order.
        ("stewardship_jobs", "0049_alert_repeat_backoff"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
