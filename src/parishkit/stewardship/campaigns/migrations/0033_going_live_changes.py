"""Forward migration: a user or leader added while going live stops nothing (#4026).

Its SQL is the frozen file ``schema/migrations/0285_going_live_changes.sql``
(prefix 0285 in the repository-wide file sequence), read whole and never parsed. It
replaces four functions: the deletion of Testing data and its recovery no longer
need the configuration recorded at Start, and a confirmation uses the one in use
now, refusing one whose sample test no longer shows what goes out. It ends with a
DO block that refuses to commit unless exactly that is installed. No row and no
model changes, so there is no state operation. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0285_going_live_changes.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_campaigns", "0032_own_family_pages"),
        # The migration that installs the previous frozen file (0284, #3214), so
        # the files apply in prefix order.
        ("stewardship_audit", "0017_update_settings_audit"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
