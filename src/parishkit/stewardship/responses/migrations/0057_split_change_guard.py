"""Forward migration: the check of the changes made from answers, in parts (#3904).

Its SQL is the frozen file ``schema/migrations/0308_split_change_guard.sql``
(prefix 0308 in the repository-wide file sequence), read whole and never parsed.
It creates five functions with rules that ``stewardship_response_derived_guard_v1``
held, and replaces that function, which now calls them; what it accepts, what it
refuses and its messages stay the same. It ends with a DO block that refuses to
commit unless all six are installed as written and the replaced one is still the
trigger on proposed changes, requests for information and receipts. No model
changes, so there is no state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0308_split_change_guard.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_responses", "0056_same_address"),
        # The migration that installs the previous frozen file (0307, #4434), so
        # the files apply in prefix order.
        ("stewardship_jobs", "0066_newest_alert"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
