"""Forward migration: the daily limit's resume time follows the relay (#2541).

Its SQL is the frozen file ``schema/migrations/0209_relay_daily_resume.sql``
(prefix 0209, assigned in the repository-wide file sequence), read whole and
never parsed. It creates nothing and changes no table: it replaces 0076's
``stewardship_family_daily_resume_v1()`` in place, copied whole, with the
Family limit 8,800 (``DAILY_SEND_LIMIT - RESERVED_SENDS`` for the Google
Workspace SMTP relay) in place of 1,600, and ends with a DO block that
refuses to commit unless the new limit is installed with the function's
grants, owner and settings unchanged. No model changes, so there is no
state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0209_relay_daily_resume.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration (frozen 0202), so the app keeps
        # one leaf.
        ("stewardship_jobs", "0043_family_signin_abuse_title"),
        # The migration that installs the previous frozen file, so the files
        # apply in prefix order: 0206 on this branch; re-pointed to the
        # migration that installs 0208 when the pull requests holding 0207
        # and 0208 (#2522, #2532) merge first.
        ("stewardship_accounts", "0045_drop_address_match"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
