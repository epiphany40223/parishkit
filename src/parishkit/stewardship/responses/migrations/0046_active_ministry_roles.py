"""Forward migration: a campaign chooses which Ministry roles count (#3369).

Its SQL is the frozen file
``schema/migrations/0253_active_ministry_roles.sql`` (prefix 0253 in the
repository-wide file sequence), read whole and never parsed. Two new functions
hold the rule; the roster reads, the two By Ministry reports and the campaign
pointer's guard use it. It ends with a DO block that refuses to commit unless all
are installed as declared. No model changes, so there is no state operation.
Reversing needs its own forward migration, so, like the baseline, it has no
reverse operation.

It depends on the migration that installs the previous frozen file, so the
files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0253_active_ministry_roles.sql"
)


class Migration(migrations.Migration):
    dependencies = [("stewardship_responses", "0045_removed_value_conflict")]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
