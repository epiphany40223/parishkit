"""Forward migration: a Family is found by any of its words (#4045).

Its SQL is the frozen file ``schema/migrations/0286_family_search_words.sql``
(prefix 0286 in the repository-wide file sequence), read whole and never parsed. It
creates ``stewardship_search_fold_v1`` and ``stewardship_family_search_v1``, which say
how a search is read, and replaces the directory selection that uses them. It ends
with a DO block that refuses to commit unless exactly that is installed. No row and
no model changes, so there is no state operation. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0286_family_search_words.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0071_archive_parish_answers"),
        # The migration that installs the previous frozen file (0285, #4026), so
        # the files apply in prefix order.
        ("stewardship_campaigns", "0033_going_live_changes"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
