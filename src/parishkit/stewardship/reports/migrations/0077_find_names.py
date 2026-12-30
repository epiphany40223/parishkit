"""Forward migration: a Family is found by more of its Members' names (#4379).

Its SQL is the frozen file ``schema/migrations/0303_find_names.sql`` (prefix 0303 in
the repository-wide file sequence), read whole and never parsed. It replaces two
functions: the reader of what was typed, and the directory's selection, which also
searches middle and maiden names, suffixes and names written as one word. It ends with
a DO block that refuses to commit unless exactly that is installed. No row and no
model changes, so there is no state operation. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0303_find_names.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The migration that installs the previous frozen file (0302, #4371), so
        # the files apply in prefix order.
        ("stewardship_reports", "0076_pledge_put_back"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
