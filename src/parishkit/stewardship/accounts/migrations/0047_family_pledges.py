"""Forward migration: the Family pledges designation (#3018).

Its SQL is the frozen file ``schema/migrations/0228_family_pledges.sql``
(prefix 0228, a number assigned centrally), read whole and never parsed. It
adds ``stewardship_address_rule.pledges`` (false by default, true only on a
Staff user's row, ``address_rule_pledges``) and the invoker function
``stewardship_pledges_authorized_v1(uuid)``, and replaces in place the
policy projection, the export request authorization, the financial and
directory export captures, the pledge review guard and Open form's
assisted sign-in so each needs the designation. It ends with a DO block
that refuses to commit unless all of it is installed as declared. The state
operations record the column and the check in Django's model state, so
``makemigrations --check`` stays clean. Reversing needs its own forward
migration.
"""

from pathlib import Path

from django.db import migrations, models
from django.db.models.functions import Coalesce
from django.db.models.lookups import Exact

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0228_family_pledges.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The accounts app's previous migration, so the app keeps one leaf.
        ("stewardship_accounts", "0046_ministry_leader_list"),
        # The migration that installs the previous frozen file (0227, #2996),
        # so the files apply in prefix order (0226, #2990, is an ancestor
        # of it through the jobs app's chain).
        ("stewardship_reports", "0061_directory_column_sorts"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.AddField(
                    model_name="addressrule",
                    name="pledges",
                    field=models.BooleanField(db_default=False, default=False),
                ),
                migrations.AddConstraint(
                    model_name="addressrule",
                    constraint=models.CheckConstraint(
                        condition=models.Q(pledges=False)
                        | Exact(Coalesce("role", models.Value("")), "staff"),
                        name="address_rule_pledges",
                    ),
                ),
            ],
        ),
    ]
