"""Forward migration: the alert about a failed deletion of the Testing data says what to
do (#4488).

Its SQL is the frozen file ``schema/migrations/0309_cleanup_alert.sql`` (prefix 0309 in
the repository-wide file sequence), read whole and never parsed. It creates nothing and
changes no table: it replaces the operational alerts' content function
(``stewardship_ops_content_v2``) with the words that ``jobs/operational_content.py`` now
has, and the outbox's comparison, which also takes the words they replace. It ends with
a DO block that refuses to commit unless exactly those bodies are installed with their
owner, grants and settings unchanged. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0309_cleanup_alert.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_jobs", "0066_newest_alert"),
        # The migration that installs the previous frozen file (0308, #3904), so
        # the files apply in prefix order.
        ("stewardship_responses", "0057_split_change_guard"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
