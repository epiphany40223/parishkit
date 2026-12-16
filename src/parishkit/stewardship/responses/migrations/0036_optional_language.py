"""Forward migration: a Member's primary spoken language may be blank (#3258).

Its SQL is the frozen file ``schema/migrations/0240_optional_language.sql``
(prefix 0240 in the repository-wide file sequence), read whole and never
parsed. It replaces the submission guard, ``stewardship_submission_guard_v1``,
so the language is no longer among the Member fields a response must answer.
It ends with a DO block that refuses to commit unless the new rule is
installed as declared. No model changes, so there is no state operation.
Reversing needs its own forward migration, so, like the baseline, it has no
reverse operation.

It depends on the migration that installs the previous frozen file (0239,
the reports app's 0065), so the files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0240_optional_language.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_responses", "0035_testing_review_streams"),
        # The migration that installs the previous frozen file (0239, #3173).
        ("stewardship_reports", "0065_testing_pledge_edits"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
