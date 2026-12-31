"""Forward migration: a resume after the clock was set back, and Go live in the alert
about a failed refresh (#4453, #4457).

Its SQL is the frozen file ``schema/migrations/0306_clock_and_alert.sql`` (prefix 0306
in the repository-wide file sequence), read whole and never parsed. It creates nothing
and changes no table: it replaces the guard of the order in time of a campaign's pauses
and resumes (``stewardship_control_time_v1``), the operational alerts' content function
with the words that ``jobs/operational_content.py`` now has, and the outbox's
comparison, which also takes the words they replace. It ends with a DO block that
refuses to commit unless exactly those bodies are installed with their owner, grants and
settings unchanged and the guard is attached. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0306_clock_and_alert.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # 0305's (#4433), so that the files apply in prefix order.
        ("stewardship_jobs", "0064_resolved_words"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
