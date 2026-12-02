"""Forward migration: the Ministries page's Ministry leaders tabs (#2418).

Its SQL is the frozen file ``schema/migrations/0207_ministry_leader_list.sql``
(prefix 0207, a number assigned centrally), read whole and never parsed. It
adds one SECURITY DEFINER function,
``stewardship_ministry_leader_list_v1(text, uuid)``: one row per ParishSoft
Ministry leader address, with the Name and Member DUID of the Member that
names it and the Ministries it leads, read from the one leaders definition.
It answers only a live Administrator Admin session, takes no address and
records an audit event for each call. It ends with a DO block that refuses
to commit unless the function is installed as declared. No model changes,
so there is no state operation. Reversing needs its own forward migration,
so, like the baseline, it has no reverse operation.

It follows the users swap (#952), so its definer is granted only once it is
applied (runtime_grants.CLOSURE_FUNCTIONS).
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0207_ministry_leader_list.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The accounts app's previous migration, which installs 0205. 0206
        # is assigned to another open change; whichever merges last
        # re-points this so the files apply in prefix order.
        ("stewardship_accounts", "0044_setup_final_load_again"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
