"""Forward migration: keep a stopped send stopped when its email changes (#2553).

Its SQL is the frozen file ``schema/migrations/0216_carry_send_stop.sql``
(prefix 0216 in the repository-wide file sequence), read whole and never
parsed. It adds ``stewardship_family_send_stop_carry_v1``, the definer
trigger on each schedule selection record that copies a stop in force
(``FamilySendStop``, 0208) to the new revision when a change replaces a
stopped revision with one that differs only in its email, and replaces
0208's stop guard with a branch that admits such a carried stop only from
inside that activation. It ends with a DO block that refuses to commit
unless all of it is installed as declared. No model changes: a carried
stop names the stop it was carried from in its ``impact``. Reversing needs
its own forward migration.

It follows the users swap (#952): its new function is in the users-swap
closure (test_users_swap_postgresql's CLOSURE_CREATED), granted to no login.
"""

from pathlib import Path

from django.db import migrations

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0216_carry_send_stop.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, so the app keeps one leaf;
        # it also installs the previous frozen file (0215, #2580), so the
        # files apply in prefix order.
        ("stewardship_campaigns", "0024_testing_credentials"),
        # The jobs app's latest migration (#2580's model-state record of
        # 0215), so the whole graph stays linear.
        ("stewardship_jobs", "0048_testing_credentials"),
    ]

    operations = [migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))]
