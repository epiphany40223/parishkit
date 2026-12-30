"""Forward migration: a home address typed another way is the same address (#4361).

Its SQL is the frozen file ``schema/migrations/0301_same_address.sql`` (prefix 0301
in the repository-wide file sequence), read whole and never parsed. It creates the
comparison of two addresses by place, Python's ``home_address.place_key``, and
replaces the refresh check guard, which admits a Confirmed by it. It ends with a DO
block that refuses to commit unless exactly that is installed. No row and no model
changes, so there is no state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0301_same_address.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_responses", "0055_new_member_request_checks"),
        # The migration that installs the previous frozen file (0300, #4321), so
        # the files apply in prefix order.
        ("stewardship_reports", "0075_information_decisions"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
