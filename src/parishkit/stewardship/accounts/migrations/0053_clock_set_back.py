"""Forward migration: the site keeps working after the clock was set back (#4106).

Its SQL is the frozen file ``schema/migrations/0292_clock_set_back.sql`` (prefix 0292
in the repository-wide file sequence), read whole and never parsed. It replaces six row
guards that compare a new time with a stored one, so that a stored time which the clock
has yet to reach again no longer refuses every write: a Family form's, a portal user's,
the Family engagement record's, a task's, the source lease's and a source snapshot's.
The file ends with a DO block that refuses to commit unless each is installed as
written, with its owner, grants and settings unchanged. No row changes. Reversing needs
its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0292_clock_set_back.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # 0291's (#4098), the accounts app's previous migration and the previous
        # frozen file.
        ("stewardship_accounts", "0052_free_old_change"),
        # The newest earlier bodies of the functions, apart from the accounts app's
        # own 0206: 0002's, 0231's and 0009's.
        ("stewardship_campaigns", "0035_boundary_retry"),
        ("stewardship_source", "0004_unchanged_snapshots"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
