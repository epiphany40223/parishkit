"""Forward migration: report_facts takes over an unleased exact build (#3064).

Its SQL is the frozen file ``schema/migrations/0230_report_facts_takeover.sql``
(prefix 0230 in the repository-wide file sequence), read whole and never
parsed. It replaces ``stewardship_fact_runtime_binding_v1`` (0196's body)
so an ordinary report_facts claim may adopt an exact export's or report
email's building generation once none of that owner's runs holds a live
lease, not only once the owner's root is terminal. It ends with a DO block
that refuses to commit unless it is installed as declared with its owner,
grants and settings unchanged. No model changes, so there is no state
operation. Reversing needs its own forward migration, so, like the
baseline, it has no reverse operation.

It lives in the reports app, which owns the fact generations and the
previous replacement of this function (0196, this app's 0055), and depends
on the migration that installs the previous frozen file (0229, #3061, the
audit app's 0015), so the files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0230_report_facts_takeover.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0061_directory_column_sorts"),
        # The audit app's migration that installs the previous frozen file
        # (0229, #3061), so the files apply in prefix order.
        ("stewardship_audit", "0015_report_facts_failure"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
