"""Forward migration: the current Ministry leaders are read with JIT off (#3373).

Its SQL is the frozen file ``schema/migrations/0254_leaders_no_jit.sql``
(prefix 0254 in the repository-wide file sequence), read whole and never
parsed. It sets ``jit=off`` on ``stewardship_ministry_leaders_v1`` with
``ALTER FUNCTION ... SET``, which keeps its body, rights and grants, as the
report functions do, so a database whose two single-row pointer tables have
no statistics does not compile the leader query on every Admin request and
every other caller. It ends with a DO block that refuses to commit unless the
function is installed as declared. No row changes and no model changes, so
there is no state operation. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0254_leaders_no_jit.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The accounts app's previous migration, so the app keeps one leaf.
        ("stewardship_accounts", "0047_family_pledges"),
        # The migration that installs the previous frozen file (0253,
        # #3369), so the files apply in prefix order.
        ("stewardship_responses", "0046_active_ministry_roles"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
