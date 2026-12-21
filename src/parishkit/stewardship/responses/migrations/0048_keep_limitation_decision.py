"""Forward migration: a No that nobody gave ends no limitation decision (#3495).

Its SQL is the frozen file ``schema/migrations/0258_keep_limitation_decision.sql``
(prefix 0258, assigned in the repository-wide file sequence), read whole and never
parsed. It replaces ``stewardship_limitation_in_force_v1``, so that a decision on a
"cannot participate" answer stands when a later response only has a No for a person
whom the submitted page did not ask about. It ends with a DO block that refuses to
commit unless exactly that body is installed with the function's owner, grants and
settings unchanged. No model changes, so there is no state operation. Reversing
needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0258_keep_limitation_decision.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_responses", "0047_nameless_new_member"),
        # The migration that installs the previous frozen file, so the files apply
        # in prefix order.
        ("stewardship_reports", "0067_unseen_member_answer"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
