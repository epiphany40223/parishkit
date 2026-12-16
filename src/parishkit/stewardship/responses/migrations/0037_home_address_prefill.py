"""Forward migration: the Family form's home address from ParishSoft (#3257).

Its SQL is the frozen file ``schema/migrations/0242_home_address_prefill.sql``
(prefix 0242 in the repository-wide file sequence), read whole and never
parsed. It adds the one SQL reading of ParishSoft's primary address and
replaces the four functions that read or compare a home address. It ends with
a DO block that refuses to commit unless all of it is installed as declared.
No model changes, so there is no state operation. Reversing needs its own
forward migration, so, like the baseline, it has no reverse operation.

It depends on the migration that installs the previous frozen file, so the
files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0242_home_address_prefill.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The migration that installs the previous frozen file (0241, #3256).
        ("stewardship_campaigns", "0030_commitment_overlap"),
        # The responses app's previous migration, so the app keeps one leaf.
        ("stewardship_responses", "0036_optional_language"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
