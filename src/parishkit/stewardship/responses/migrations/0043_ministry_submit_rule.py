"""Forward migration: one rule says what a submit does to Ministry requests (#3307).

Its SQL is the frozen file ``schema/migrations/0250_ministry_submit_rule.sql``
(prefix 0250 in the repository-wide file sequence), read whole and never parsed.
The application decides (``responses.ministry_rule``), so the request guard keeps
only what protects the rows, and the completeness check that judged the answers
again is dropped; the census checks know a New Member the form lacked (#3315); and
the Ministry lists count each request until somebody closes it (#3325). It ends
with a DO block that refuses to commit unless all are installed as declared. No
model changes, so there is no state operation. Reversing needs its own forward
migration, so, like the baseline, it has no reverse operation.

It depends on the migration that installs the previous frozen file, so the
files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0250_ministry_submit_rule.sql"
)


class Migration(migrations.Migration):
    dependencies = [("stewardship_responses", "0042_census_check_and_undo")]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
