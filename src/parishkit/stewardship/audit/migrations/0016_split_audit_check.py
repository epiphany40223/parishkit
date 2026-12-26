"""Forward migration: the check of the audit records' details in parts (#3904).

Its SQL is the frozen file ``schema/migrations/0272_split_audit_check.sql``
(prefix 0272 in the repository-wide file sequence), read whole and never
parsed. It creates five functions with rules that
``stewardship_safe_context_v1`` held, and replaces that function, which now
calls them; every answer stays the same. It ends with a DO block that refuses
to commit unless all six are installed as written, every login may execute
them, and both CHECK constraints still call the replaced one. No model
changes, so there is no state operation. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0272_split_audit_check.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_audit", "0015_report_facts_failure"),
        # The migration that installs the previous frozen file (0271, #3902), so
        # the files apply in prefix order.
        ("stewardship_reports", "0068_drop_exact_exports"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
