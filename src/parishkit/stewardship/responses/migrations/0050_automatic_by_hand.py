"""Forward migration: the database admits an Automatic change Entered by hand (#3713).

Its SQL is the frozen file ``schema/migrations/0262_automatic_by_hand.sql`` (prefix
0262, assigned in the repository-wide file sequence), read whole and never parsed.
It replaces ``stewardship_proposal_resolution_guard_v1``, so that Entered by hand is
admitted for an approved, pending census change that the ParishSoft update could
write too. The service still refuses that mark, so nothing changes on the site yet.
It ends with a DO block that refuses to commit unless exactly that body is installed
with the function's owner, grants and settings unchanged. No model changes, so there
is no state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0262_automatic_by_hand.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_responses", "0049_limitation_answers_kept"),
        # The migration that installs the previous frozen file, so the files apply
        # in prefix order.
        ("stewardship_jobs", "0053_update_notice"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
