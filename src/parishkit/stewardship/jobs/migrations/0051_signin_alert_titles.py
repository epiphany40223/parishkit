"""Forward migration: three alert titles say sign-in, not login (#3455).

Its SQL is the frozen file ``schema/migrations/0255_signin_alert_titles.sql``
(prefix 0255, assigned in the repository-wide file sequence), read whole and
never parsed. It creates nothing and changes no table: it replaces the
operational alert content function ``stewardship_ops_content_v2`` in place,
copied whole from 0251, with the titles of ``admin_abuse``,
``limiter_unavailable`` and ``limiter_state_lost`` as
``jobs/operational_content.py`` now renders them. It ends with a DO block that
refuses to commit unless exactly that body is installed with the function's
owner, grants and settings unchanged. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0255_signin_alert_titles.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The jobs app's previous migration (frozen 0248), so the app keeps
        # one leaf.
        ("stewardship_jobs", "0050_family_submit_failure"),
        # The migration that installs the previous frozen file (0254, #3373),
        # so the files apply in prefix order.
        ("stewardship_accounts", "0048_leaders_no_jit"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
