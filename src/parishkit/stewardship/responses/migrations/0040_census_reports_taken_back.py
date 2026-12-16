"""Forward migration: a report taken back after it was entered (#3292).

Its SQL is the frozen file ``schema/migrations/0245_census_reports_taken_back.sql``
(prefix 0245 in the repository-wide file sequence), read whole and never
parsed. It adds the one reading of an entered report (a Member moved or
deceased, a death date, a New Member) that a response takes back, lets the
census guard admit its change, and lets that change stay open on later
responses. It ends with a DO block that refuses to commit unless all three are
installed as declared. No model changes, so there is no state operation.
Reversing needs its own forward migration, so, like the baseline, it has no
reverse operation.

It depends on the migration that installs the previous frozen file (0244,
#3281), which is also the app's previous one, so the files apply in prefix
order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0245_census_reports_taken_back.sql"
)


class Migration(migrations.Migration):
    dependencies = [("stewardship_responses", "0039_census_taken_back")]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
