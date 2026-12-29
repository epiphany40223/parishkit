"""Forward migration: the alerts that said least lead to the cure (#4257).

Its SQL is the frozen file ``schema/migrations/0299_alerts_cure.sql`` (prefix 0299 in
the repository-wide file sequence), read whole and never parsed. It creates nothing
and changes no table: it replaces the content functions of the operational alerts
(``stewardship_ops_content_v2``) and of the security notices
(``stewardship_security_content_v2``) with the words that
``jobs/operational_content.py`` and ``jobs/security_content.py`` now have, and the
outbox's two comparisons, which also take the words they replace, a second safeguard
should an earlier release ever run on this schema. It ends with a DO block that
refuses to commit unless exactly those bodies are installed with their owner, grants
and settings unchanged. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0299_alerts_cure.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, 0297's (#4195), so the app keeps one
        # leaf, and 0298's (#4243), so that the files apply in prefix order.
        ("stewardship_jobs", "0062_alert_words"),
        ("stewardship_reports", "0074_guard_speed"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
