"""Forward migration: census changes and Ministry requests can be reviewed in
Testing (#3151 slice 3).

Its SQL is the frozen file ``schema/migrations/0235_testing_review_actions.sql``
(prefix 0235 in the repository-wide file sequence), read whole and never
parsed. It adds the one rule that says whether answers may be reviewed now
(``stewardship_answers_open_v1``: live ones, or the current rehearsal's while
the go-live gate is open) and the rehearsal a parish-added census change
belongs to (``stewardship_addition_rehearsal_v1``), and replaces the census,
Ministry, Update ParishSoft plan and refresh check guards so each asks that
rule where it admitted live answers only. The review wizard's run guard also
refuses a run while go-live deletes the Testing records. It ends with a DO
block that refuses to commit unless all of it is installed as declared. No
model changes, so there is no state operation. Reversing needs its own
forward migration, so, like the baseline, it has no reverse operation.

It lives in the responses app and depends on the migration that installs the
previous frozen file, 0234 (the reports app's 0064), so the files apply in
prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0235_testing_review_actions.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_responses", "0033_commitment_roster_date"),
        ("stewardship_reports", "0064_testing_pledge_reads"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
