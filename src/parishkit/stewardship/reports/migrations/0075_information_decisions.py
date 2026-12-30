"""Forward migration: an export of Additional information holds each decision (#4321).

Its SQL is the frozen file ``schema/migrations/0300_information_decisions.sql``
(prefix 0300 in the repository-wide file sequence), read whole and never parsed. It
creates nothing and changes no table: it replaces the selection of the requests
(``stewardship_information_report_v3``), whose rows now also say what the latest Staff
decision was, who made it and when, so that a file drawn from a capture can. It ends
with a DO block that refuses to commit unless exactly that body is installed with its
owner, grants and settings unchanged. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0300_information_decisions.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The reports app's previous migration, 0298's (#4243), so the app keeps one
        # leaf, and 0299's (#4257), so that the files apply in prefix order.
        ("stewardship_reports", "0074_guard_speed"),
        ("stewardship_jobs", "0063_alerts_cure"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
