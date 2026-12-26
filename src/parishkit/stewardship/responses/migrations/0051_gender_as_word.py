"""Forward migration: a gender is compared as a word (#3717).

Its SQL is the frozen file ``schema/migrations/0268_gender_as_word.sql`` (prefix 0268
in the repository-wide file sequence), read whole and never parsed. It replaces the
comparison key of a census change's values, ``stewardship_refresh_value_key_v1``, so
that ParishSoft's code for a gender (F) equals the word a change holds (Female), and
``stewardship_census_entry_taken_back_v1``, which now compares by that key too. It
ends with a DO block that refuses to commit unless both are installed as declared,
with owner, grants and settings unchanged. No row and no model changes, so there is no
state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0268_gender_as_word.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_responses", "0050_automatic_by_hand"),
        # The migration that installs the previous frozen file (0267, #3783), so
        # the files apply in prefix order.
        ("stewardship_campaigns", "0031_resume_paused_reports"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
