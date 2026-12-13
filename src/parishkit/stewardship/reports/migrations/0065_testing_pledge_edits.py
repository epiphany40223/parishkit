"""Forward migration: the Testing figures count a reviewer's Edit of a
Testing pledge (#3173, part of #3151).

Its SQL is the frozen file ``schema/migrations/0239_testing_pledge_edits.sql``
(prefix 0239 in the repository-wide file sequence), read whole and never
parsed. It adds the answers-scoped twins of the two narrow definers the
pledge figures read their Edits in force through: 0184's
``stewardship_pledge_edits_in_force_v1`` (the campaign statistics) and
0185's ``stewardship_fact_pledge_edits_v1`` (the day-by-day figures), so
the Response dashboard and a report email count a rehearsal's Edits as
Financial stewardship does. The originals stay, unchanged, for Production
and every other caller. It ends with a DO block that refuses to commit
unless both are installed as declared. No model changes, so there is no
state operation. Reversing needs its own forward migration, so, like the
baseline, it has no reverse operation.

It lives in the reports app, beside 0184's and 0185's migrations, and
depends on the migration that installs the previous frozen file (0238, the
responses app's 0035), whose scoped pledge selection it reads, so the files
apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0239_testing_pledge_edits.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0064_testing_pledge_reads"),
        # The migration that installs the previous frozen file (0238, #3151).
        ("stewardship_responses", "0035_testing_review_streams"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
