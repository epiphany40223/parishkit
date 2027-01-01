"""Forward migration: three alerts name the IT person, as the portal's pages do (#4493).

Its SQL is the frozen file ``schema/migrations/0310_it_person.sql`` (prefix 0310 in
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
    Path(__file__).resolve().parents[2] / "schema" / "migrations" / "0310_it_person.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, which also installs the previous frozen
        # file (0309, #4488), so the files apply in prefix order.
        ("stewardship_jobs", "0067_cleanup_alert"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
