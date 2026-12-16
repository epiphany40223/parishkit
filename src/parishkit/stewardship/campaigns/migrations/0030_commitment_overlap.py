"""Forward migration: a commitment period may overlap the campaign (#3256).

Its SQL is the frozen file ``schema/migrations/0241_commitment_overlap.sql``
(prefix 0241 in the repository-wide file sequence), read whole and never
parsed. It replaces the guard on stored campaign and schedule rows without
the check that refused a commitment period overlapping the campaign unless
the retired confirmation (#2293) was stored. It ends with a DO block that
refuses to commit unless it is installed as declared, with its owner, grants
and settings unchanged. No model changes, so there is no state operation.
Reversing needs its own forward migration, so, like the baseline, it has no
reverse operation.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0241_commitment_overlap.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, so the app keeps one leaf.
        ("stewardship_campaigns", "0029_testing_exports"),
        # The migration that installs the previous frozen file (0240, #3258),
        # so the files apply in prefix order.
        ("stewardship_responses", "0036_optional_language"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
