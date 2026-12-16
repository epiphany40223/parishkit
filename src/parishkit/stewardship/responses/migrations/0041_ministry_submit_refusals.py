"""Forward migration: submits refused over a Ministry request (#3307).

Its SQL is the frozen file ``schema/migrations/0246_ministry_submit_refusals.sql``
(prefix 0246 in the repository-wide file sequence), read whole and never
parsed. It settles which New Members' Ministry requests a response may withdraw
or replace, and lets one leave an open request as the form showed it, whatever
decision it showed. It ends with a DO block that refuses to commit
unless both functions are installed as declared. No model changes, so there is
no state operation. Reversing needs its own forward migration, so, like the
baseline, it has no reverse operation.

It depends on the migration that installs the previous frozen file (0245,
#3292), which is also the app's previous one, so the files apply in prefix
order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0246_ministry_submit_refusals.sql"
)


class Migration(migrations.Migration):
    dependencies = [("stewardship_responses", "0040_census_reports_taken_back")]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
