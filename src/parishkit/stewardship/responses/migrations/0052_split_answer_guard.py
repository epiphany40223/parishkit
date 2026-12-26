"""Forward migration: the check of a Family's saved answers in parts (#3904).

Its SQL is the frozen file ``schema/migrations/0277_split_answer_guard.sql``
(prefix 0277 in the repository-wide file sequence), read whole and never
parsed. It creates two functions with rules that
``stewardship_submission_guard_v1`` held, and replaces that function, which now
calls them; what it accepts, what it refuses and its messages stay the same. It
ends with a DO block that refuses to commit unless all three are installed as
written and the replaced one is still the trigger on responses. No model
changes, so there is no state operation. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0277_split_answer_guard.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_responses", "0051_gender_as_word"),
        # The migration that installs the previous frozen file (0276, #3903), so
        # the files apply in prefix order.
        ("stewardship_reports", "0070_one_report_function"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
