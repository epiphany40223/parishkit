"""Forward migration: an open limitation stays listed when nobody answered (#3497).

Its SQL is the frozen file ``schema/migrations/0259_limitation_answers_kept.sql``
(prefix 0259, assigned in the repository-wide file sequence), read whole and never
parsed. It creates ``stewardship_limitations_given_v1``, the rule of which "cannot"
answers count now, and replaces ``stewardship_limitations_report_v3`` and the guard
of a decision, which ask it. It ends with a DO block that refuses to commit unless
exactly those bodies are installed, with each replaced function's owner, grants and
settings unchanged. No model changes, so there is no state operation. Reversing
needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0259_limitation_answers_kept.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The migration that installs the previous frozen file, so the files apply
        # in prefix order.
        ("stewardship_responses", "0048_keep_limitation_decision"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
