"""Forward migration: Pledges, Financial stewardship and Limitations read the
answers that count now (#3151).

Its SQL is the frozen file ``schema/migrations/0234_testing_pledge_reads.sql``
(prefix 0234 in the repository-wide file sequence), read whole and never
parsed. It adds two functions, the scoped twins of the Financial stewardship
selection (``stewardship_financial_report_v2``) and the Limitations selection
(``stewardship_limitations_report_v3``), each a copy of its newest definition
that reads one answers scope (a mode and a rehearsal epoch) where its
original reads live answers only, so those pages, Pledges and the Family
hub's Financial tab can list a Testing rehearsal's answers while the site is
in Testing mode. The originals stay, unchanged, for Production and every
other caller. It ends with a DO block that refuses to commit unless both are
installed as declared with their originals' owner, grants and settings. No
model changes, so there is no state operation. Reversing needs its own
forward migration, so, like the baseline, it has no reverse operation.

It lives in the reports app and depends on the migration that installs the
previous frozen file, 0233 (this app's 0063), so the files apply in prefix
order.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0234_testing_pledge_reads.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0063_testing_ministry_reads"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
