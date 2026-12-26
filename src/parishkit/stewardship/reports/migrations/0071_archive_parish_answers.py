"""Forward migration: the archive's answers to the parish's own questions (#1063).

Its SQL is the frozen file ``schema/migrations/0280_archive_parish_answers.sql``
(prefix 0280 in the repository-wide file sequence), read whole and never parsed. It
creates one definer function, with which the general worker reads the answers for the
campaign archive workbook, and ends with a DO block that refuses to commit unless
exactly that is installed. No model changes, so there is no state operation. Reversing
needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0280_archive_parish_answers.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # Installs the previous frozen file (0279, #1063).
        ("stewardship_responses", "0054_family_questions"),
        ("stewardship_reports", "0070_one_report_function"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
