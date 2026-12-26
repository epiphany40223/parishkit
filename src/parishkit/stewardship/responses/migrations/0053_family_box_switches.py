"""Forward migration: a switch for each of the form's three "cannot" boxes (#1063).

Its SQL is the frozen file ``schema/migrations/0278_family_box_switches.sql``
(prefix 0278 in the repository-wide file sequence), read whole and never
parsed. It creates the rule of a campaign's design of the Family form and the check
that no response says Yes to a box that is off, and replaces the campaign pointer
guard and the guard of the answers' sections, which call them. It ends with a DO
block that refuses to commit unless exactly that is installed. No model changes, so
there is no state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0278_family_box_switches.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # Installs the previous frozen file (0277, #3904), so the files apply in
        # prefix order.
        ("stewardship_responses", "0052_split_answer_guard"),
        # Creates the rule of the form's pages (0274, #1063).
        ("stewardship_campaigns", "0032_own_family_pages"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
