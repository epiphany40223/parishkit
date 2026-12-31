"""Forward migration: two alerts say where the emails that failed are (#4433).

Its SQL is the frozen file ``schema/migrations/0305_resolved_words.sql`` (prefix 0305
in the repository-wide file sequence), read whole and never parsed. It creates nothing
and changes no table: it replaces the operational alerts' content function
(``stewardship_ops_content_v2``) with the words that ``jobs/operational_content.py``
now has, and the outbox's comparison, which also takes the words they replace, a
second safeguard should an earlier release ever run on this schema. It ends with a DO
block that refuses to commit unless exactly those bodies are installed with their
owner, grants and settings unchanged. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0305_resolved_words.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration, 0299's (#4257), so the app keeps one
        # leaf, and 0304's (#4424), so that the files apply in prefix order.
        ("stewardship_jobs", "0063_alerts_cure"),
        ("stewardship_source", "0012_leave_role_index"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
