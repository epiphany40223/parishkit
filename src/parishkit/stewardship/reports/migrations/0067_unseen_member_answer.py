"""Forward migration: a No that nobody gave shares no contact details (#3490).

Its SQL is the frozen file ``schema/migrations/0257_unseen_member_answer.sql``
(prefix 0257, assigned in the repository-wide file sequence), read whole and
never parsed. It replaces ``stewardship_ministry_packet_v1`` and ``_v2`` and
``stewardship_ministry_report_v3`` and ``_v5``, so that a Ministry's leaders go by
a Member's earlier "Cannot participate" answer when the Family's later response
only has a No for a Member whom the submitted page did not ask about. It ends with a DO
block that refuses to commit unless exactly those bodies are installed with each
function's owner, grants and settings unchanged. No model changes, so there is no
state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0257_unseen_member_answer.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_reports", "0066_household_order_names"),
        # The migration that installs the previous frozen file, so the files apply
        # in prefix order.
        ("stewardship_responses", "0047_nameless_new_member"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
