"""Forward migration: a removed value is confirmed (#3293), and an answer
replaces the open change of its field, whichever response it is on (#3295).

Its SQL is the frozen file ``schema/migrations/0249_census_check_and_undo.sql``
(prefix 0249 in the repository-wide file sequence), read whole and never
parsed. It adds the refresh checks' reading of a value, in which a blank and no
value are one, and makes the check's guard use it; it lets the census guard find
a field's newest change while it is open; and it reads a value the form showed
from such a change, then set back, as taken back. It ends with a DO block that
refuses to commit unless all are installed as declared. No model changes, so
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
    / "0249_census_check_and_undo.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_responses", "0041_card_answers"),
        # The migration that installs the previous frozen file (0248), so the
        # files apply in prefix order.
        ("stewardship_jobs", "0050_family_submit_failure"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
