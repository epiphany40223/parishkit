"""Forward migration: alerts say what to do on the page they link (#4195).

Its SQL is the frozen file ``schema/migrations/0297_alert_words.sql`` (prefix 0297 in
the repository-wide file sequence), read whole and never parsed. It creates nothing
and changes no table: it replaces the operational alerts' content function
(``stewardship_ops_content_v2``) with the words that ``jobs/operational_content.py``
now has, and the outbox's comparison (``stewardship_ops_render_matches_v1``), which
also takes the sentences of the release before, a second safeguard should that ever
run on this schema. It ends with a DO block that refuses to commit unless exactly
those bodies are installed with their owner, grants and settings unchanged. Reversing
needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0297_alert_words.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, 0295's (#4141), so the app keeps one
        # leaf, and 0296's (#4168), so that the files apply in prefix order.
        ("stewardship_jobs", "0061_clock_alert"),
        ("stewardship_campaigns", "0037_family_test_counts"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
