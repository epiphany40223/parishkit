"""Forward migration: a census answer taken back after it was entered (#3281).

Its SQL is the frozen file ``schema/migrations/0244_census_taken_back.sql``
(prefix 0244 in the repository-wide file sequence), read whole and never
parsed. It adds the one reading of an entered value that a response takes
back, and replaces the census guard so that such an answer may make a change.
It ends with a DO block that refuses to commit unless both are installed as
declared. No model changes, so there is no state operation. Reversing needs
its own forward migration, so, like the baseline, it has no reverse operation.

It depends on the migration that installs the previous frozen file (0243,
#3273), which is also the app's previous one, so the files apply in prefix
order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0244_census_taken_back.sql"
)


class Migration(migrations.Migration):
    dependencies = [("stewardship_responses", "0038_email_opt_out_prefill")]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
