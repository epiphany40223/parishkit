"""Forward migration: a new Member may lack a name until the next form (#3472).

Its SQL is the frozen file ``schema/migrations/0256_nameless_new_member.sql``
(prefix 0256, assigned in the repository-wide file sequence), read whole and
never parsed. It replaces the submission guard,
``stewardship_submission_guard_v1``, so that a Member whom ParishSoft listed
while the form was open may stay without a first name, last name or gender,
where ParishSoft has none. It ends with a DO block that refuses to commit
unless exactly that body is installed with the function's owner, grants and
settings unchanged. No model changes, so there is no state operation.
Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0256_nameless_new_member.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        ("stewardship_responses", "0046_active_ministry_roles"),
        # The migration that installs the previous frozen file (0255, #3455),
        # so the files apply in prefix order.
        ("stewardship_jobs", "0051_signin_alert_titles"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
