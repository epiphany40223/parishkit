"""Forward migration: an audit record may hold the update settings (#3214).

Its SQL is the frozen file ``schema/migrations/0284_update_settings_audit.sql``
(prefix 0284 in the repository-wide file sequence), read whole and never parsed.
It replaces ``stewardship_context_action_v1`` in place, which then admits
``update_settings`` and ``previous_update_settings``, each held to one pattern
(``update_policy.LINE``). It ends with a DO block that refuses to commit unless the
function is installed as written with its owner, grants and settings unchanged. No
model changes, so there is no state operation. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0284_update_settings_audit.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_audit", "0016_split_audit_check"),
        # The migration that installs the previous frozen file (0283, #3766), so
        # the files apply in prefix order.
        ("stewardship_jobs", "0059_incident_ends"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
