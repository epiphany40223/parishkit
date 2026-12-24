"""Forward migration: offline recovery of a designated Staff user (#3720).

Its SQL is the frozen file
``schema/migrations/0263_recover_designated_staff.sql`` (prefix 0263, assigned
in the repository-wide file sequence), read whole and never parsed. It
replaces the guard on recovery requests, ``stewardship_recovery_request_v1``,
so that raising a Staff user who has the Family pledges designation (#3018) to
Administrator may also take the designation's key off, which only Staff may
carry. It ends with a DO block that refuses to commit unless exactly that body
is installed with the function's owner, grants and settings unchanged. No
model changes, so there is no state operation. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0263_recover_designated_staff.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_accounts", "0048_leaders_no_jit"),
        # The migration that installs the previous frozen file (0262, #3713), so
        # the files apply in prefix order.
        ("stewardship_responses", "0050_automatic_by_hand"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
