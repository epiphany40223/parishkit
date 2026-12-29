"""Forward migration: decisions and the Family directory read less (#4243).

Its SQL is the frozen file ``schema/migrations/0298_guard_speed.sql`` (prefix 0298 in
the repository-wide file sequence), read whole and never parsed. It creates nothing
and changes no table: it replaces the guard of Ministry decisions
(``stewardship_ministry_revision_guard_v1``), which reads the actor's authority once
per row, and the directory selection (``stewardship_directory_report_v2``), which
looks each head of a household up by key. Every decision, refusal and row stays the
same. It ends with a DO block that refuses to commit unless exactly those bodies are
installed with their owner, grants and settings unchanged. Reversing needs its own
forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0298_guard_speed.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The reports app's previous migration, 0293's (#4128), so the app keeps one
        # leaf, and 0297's (#4195), so that the files apply in prefix order.
        ("stewardship_reports", "0073_report_prior_answers"),
        ("stewardship_jobs", "0062_alert_words"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
