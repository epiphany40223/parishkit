"""Forward migration: a pledge put back over a reviewer's Edit is heard (#4371).

Its SQL is the frozen file ``schema/migrations/0302_pledge_put_back.sql`` (prefix
0302 in the repository-wide file sequence), read whole and never parsed. It replaces
two selections: a later response that sends the decided pledge again, from a form that
showed a reviewer's value, ends the decision, and ParishSoft's amount to compare with
is the one at that response. It ends with a DO block that refuses to commit unless
exactly that is installed. No row and no model changes, so there is no state operation.
Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0302_pledge_put_back.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0075_information_decisions"),
        # The migration that installs the previous frozen file (0301, #4361), so
        # the files apply in prefix order.
        ("stewardship_responses", "0056_same_address"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
