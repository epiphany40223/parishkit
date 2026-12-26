"""Forward migration: the parish's own questions on the Family form (#1063).

Its SQL is the frozen file ``schema/migrations/0279_family_questions.sql`` (prefix
0279 in the repository-wide file sequence), read whole and never parsed. It creates
the rule of a campaign's questions and the check of a response's answers to them, and
replaces the rule of the form's design and the guard of the answers' sections, which
call them. It ends with a DO block that refuses to commit unless exactly that is
installed. No model changes, so there is no state operation. Reversing needs its own
forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0279_family_questions.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # Installs the previous frozen file (0278, #1063), whose two functions this
        # one replaces.
        ("stewardship_responses", "0053_family_box_switches"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
