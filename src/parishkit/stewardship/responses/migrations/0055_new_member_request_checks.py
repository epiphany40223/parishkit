"""Forward migration: a refresh checks a New Member's Ministry requests (#3714).

Its SQL is the frozen file ``schema/migrations/0282_new_member_request_checks.sql``
(prefix 0282 in the repository-wide file sequence), read whole and never parsed. It
creates the reading of such a request in a snapshot, which the refresh asks too, and
replaces the refresh check guard, which admits a check judged by it. It ends with a
DO block that refuses to commit unless exactly that is installed. No row and no model
changes, so there is no state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0282_new_member_request_checks.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_responses", "0054_family_questions"),
        # The migration that installs the previous frozen file (0281, #527), so
        # the files apply in prefix order.
        ("stewardship_accounts", "0051_campaign_setup_file"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
