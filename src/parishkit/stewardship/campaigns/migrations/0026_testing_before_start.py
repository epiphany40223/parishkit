"""Forward migration: Testing opens the Family portal before the start (#3143).

Its SQL is the frozen file
``schema/migrations/0231_testing_before_start.sql`` (prefix 0231 in the
repository-wide file sequence), read whole and never parsed. It replaces the
five functions that repeated the Testing draft's start date: the scheduler's
rehearsal initialization, the Family's own sign-in, Open form's sign-in, and
the guards on opening and submitting the Family form. It ends with a DO
block that refuses to commit unless each is installed as declared with its
owner, grants and settings unchanged. No model changes, so there is no state
operation. Reversing needs its own forward migration, so, like the baseline,
it has no reverse operation.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0231_testing_before_start.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, so the app keeps one leaf.
        ("stewardship_campaigns", "0025_carry_send_stop"),
        # The migration that installs the previous frozen file (0230, #3064),
        # so the files apply in prefix order.
        ("stewardship_reports", "0062_report_facts_takeover"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
