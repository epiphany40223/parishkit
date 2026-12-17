"""Forward migration: a Family's name in household order (#3300).

Its SQL is the frozen file ``schema/migrations/0246_household_order_names.sql``
(prefix 0246 in the repository-wide file sequence), read whole and never
parsed. It creates ``stewardship_household_order_v1``, the one SQL twin of
``parishsoft.household_order``, and replaces every selection that builds a
Family's name so its heads follow it. It ends with a DO block that refuses to
commit unless everything is installed as declared. No model changes, so there
is no state operation. Reversing needs its own forward migration, so, like the
baseline, it has no reverse operation.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0246_household_order_names.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The reports app's previous migration, so the app keeps one leaf.
        ("stewardship_reports", "0065_testing_pledge_edits"),
        # The migration that installs the previous frozen file (0245), so the
        # files apply in prefix order.
        ("stewardship_responses", "0040_census_reports_taken_back"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
