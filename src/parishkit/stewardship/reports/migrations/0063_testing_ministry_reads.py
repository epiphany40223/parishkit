"""Forward migration: Ministry requests reads the answers that count now (#3151).

Its SQL is the frozen file ``schema/migrations/0233_testing_ministry_reads.sql``
(prefix 0233 in the repository-wide file sequence), read whole and never
parsed. It adds scoped twins of the follow-up selection and the Ministry
report selection (``stewardship_ministry_followup_v3`` and ``_v4``,
``stewardship_ministry_report_v5`` and ``_v6``), each a copy of its newest
definition that reads one answers scope (a mode and a rehearsal epoch) where
its twin reads live answers only, so Ministry requests can list a Testing
rehearsal's requests while the site is in Testing mode. The earlier
functions stay, unchanged, for Production and every other caller. It ends
with a DO block that refuses to commit unless the four are installed as
declared with their twins' owner, grants and settings. No model changes,
so there is no state operation. Reversing needs its own forward migration,
so, like the baseline, it has no reverse operation.

It lives in the reports app, which owns both selections' last replacement
(0198, this app's 0054), and depends on the migration that installs the
previous frozen file this branch knows (0230, this app's 0062), so the
files apply in prefix order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0233_testing_ministry_reads.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0062_report_facts_takeover"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
