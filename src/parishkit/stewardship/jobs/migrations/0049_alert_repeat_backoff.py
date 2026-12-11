"""Forward migration: repeated operational alert notices back off (#2986).

Its SQL is the frozen file ``schema/migrations/0226_alert_repeat_backoff.sql``
(prefix 0226 in the repository-wide file sequence), read whole and never
parsed. It replaces the operational episode state trigger
(``stewardship_ops_incident_state_v1``, 0214's body) so an open CRITICAL
episode repeats after a gap equal to its age at its last notice, at least
its bound suppression window and at most a day, and an overdue parish data
episode (``source_stale``) does not repeat while a notified ParishSoft
refresh failure (``source_refresh_failed``) is open. The backup key change
rule (#2637) is unchanged. The rule reads only episode rows, so an episode
already open when it commits follows it at its next observation, with no
row written. The file ends with a DO block that refuses to commit unless
the new body is installed with its trigger, owner and grants unchanged. No
model changes, so there are no state operations. Reversing needs its own
forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0226_alert_repeat_backoff.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration; its 0047 installs 0214, the
        # previous replacement of this function.
        ("stewardship_jobs", "0048_testing_credentials"),
        # The migration that installs the previous frozen file on main
        # (0225, #2919), so the files apply in prefix order.
        ("stewardship_audit", "0014_cancel_event_author"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
