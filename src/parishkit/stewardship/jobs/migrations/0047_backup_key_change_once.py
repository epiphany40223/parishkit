"""Forward migration: a backup key change is announced once (#2637).

Its SQL is the frozen file ``schema/migrations/0214_backup_key_change_once.sql``
(prefix 0214 in the repository-wide file sequence; renumbered at train time
if the sequence moved), read whole and never parsed. It replaces the
operational episode state and notice triggers
(``stewardship_ops_incident_state_v1``, ``stewardship_ops_incident_notice_v1``)
so a ``backup_key_changed`` episode sends only its opening (or escalation)
notice: it never repeats while it stays open for the two-day key-change
window, and its resolution sends nothing. Every other kind is unchanged.
The rules read only the episode's kind, so an episode already open when it
commits sends nothing more either, with no row written. The file ends with
a DO block that refuses to commit unless both new bodies are installed with
their triggers, owners and grants unchanged. No model changes, so there
are no state operations. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0214_backup_key_change_once.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, which owns the operational
        # incident table these triggers guard.
        ("stewardship_jobs", "0046_resend_after_reminder"),
        # The migration that installs the previous frozen file on main
        # (0213, #2548), so the files apply in prefix order.
        ("stewardship_audit", "0009_backup_key_openssl"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
