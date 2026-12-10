"""Forward migration: the export's Summary admits its fifth row (#2922).

Its SQL is the frozen file
``schema/migrations/0224_participation_unattributed_row.sql`` (prefix 0224
in the repository-wide file sequence), read whole and never parsed. It
replaces ``stewardship_participation_export_capture_v1`` (0142's body) so a
participation export's Summary capture admits 2, 4 or 5 Population rows:
with giving enabled the Response dashboard's Population row gains the Not
attached to a current Family line, and the export carries all the data on
the page. It ends with a DO block that refuses to commit unless it is
installed as declared with its grants unchanged. No model changes, so
there is no state operation. Reversing needs its own forward migration, so,
like the baseline, it has no reverse operation.

It lives in the reports app, which owns the capture (0142, this app's
0036), and depends on the migration that installs the previous frozen file
(0223, the source app's 0011), so the files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0224_participation_unattributed_row.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0059_drop_export_capture_v1"),
        # The source app's migration that installs the previous frozen file
        # (0223, #2922), so the files apply in prefix order.
        ("stewardship_source", "0011_unattributed_giving"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
