"""Forward migration: the newest of several waiting alerts is enough (#4434).

Its SQL is the frozen file ``schema/migrations/0307_newest_alert.sql`` (prefix 0307 in
the repository-wide file sequence), read whole and never parsed. It creates nothing and
changes no table: it replaces the outbox's guard of an alert's email
(``stewardship_ops_dispatch_write_v1``), which now also takes the cancel of an unsent
one when a later alert about the same problem was delivered to the same person. It ends
with a DO block that refuses to commit unless exactly that body is installed with its
owner, grants and settings unchanged and the outbox still asks it. Reversing needs its
own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0307_newest_alert.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # 0306's (#4453, #4457), so that the files apply in prefix order.
        ("stewardship_jobs", "0065_clock_and_alert"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
