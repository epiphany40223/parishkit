"""Forward migration: a failed report-facts rebuild is a known failure (#3061).

Its SQL is the frozen file ``schema/migrations/0229_report_facts_failure.sql``
(prefix 0229 in the repository-wide file sequence), read whole and never
parsed. It replaces ``stewardship_safe_context_v1`` (0227's body) so the
``failure`` key admits ``report_facts``: the worker's CRITICAL
``task_failed`` entry when a report_facts run fails for good, which opens
the Background task failed incident. The worker already writes failure
``task_failed`` CRITICAL entries, so no grant changes. It ends with a DO
block that refuses to commit unless it is installed as declared with its
grants and settings unchanged. No model changes, so there is no state
operation. Reversing needs its own forward migration, so, like the
baseline, it has no reverse operation.

It lives in the audit app, which owns the audit context, and depends on
the migration that installs the previous frozen file (0228, #3018, the
accounts app's 0047), so the files apply in prefix order. The newest
earlier frozen file replacing this function (0227, the reports app's
0061) is an ancestor of it through that migration. That puts it in the
users swap's closure; the swap test puts its body back after the reruns
that bring back older ones.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0229_report_facts_failure.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_audit", "0014_cancel_event_author"),
        # The migration that installs the previous frozen file (0228,
        # #3018), so the files apply in prefix order. The previous
        # replacement of this function (0227, #2996, reports 0061) is an
        # ancestor of it.
        ("stewardship_accounts", "0047_family_pledges"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
