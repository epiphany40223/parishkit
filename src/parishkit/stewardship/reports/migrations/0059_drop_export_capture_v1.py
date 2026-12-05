"""Forward migration: drop the dead Ministry export capture v1 (#2584).

Its SQL is the frozen file ``schema/migrations/0218_drop_export_capture_v1.sql``
(prefix 0218 in the repository-wide file sequence), read whole and never
parsed. It drops ``stewardship_ministry_export_capture_v1``, which no
trigger has called since 0064 moved the capture to v2, and ends with a DO
block that refuses to commit unless v1 is gone and v2 and its trigger are
still installed. No model changes, so there are no state operations.
Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0218_drop_export_capture_v1.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The reports app's previous migration (#2581's 0058, frozen 0217),
        # so the app keeps one leaf and the files apply in prefix order.
        ("stewardship_reports", "0058_drop_packet_capture"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
