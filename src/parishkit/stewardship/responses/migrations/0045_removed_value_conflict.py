"""Forward migration: a blank and a null are one value to every census check (#3327).

Its SQL is the frozen file ``schema/migrations/0252_removed_value_conflict.sql``
(prefix 0252 in the repository-wide file sequence), read whole and never parsed.
It replaces the census completeness check and the census guard, so that each
compares a field's values as the refresh checks do (0249). It ends with a DO block
that refuses to commit unless both are installed as declared. No model changes, so
there is no state operation. Reversing needs its own forward migration, so, like
the baseline, it has no reverse operation.

It depends on the migration that installs the previous frozen file, so the
files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0252_removed_value_conflict.sql"
)


class Migration(migrations.Migration):
    dependencies = [("stewardship_responses", "0044_ignored_member_requests")]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
