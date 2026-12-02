"""Forward migration: drop the verified-address match schema (#2387).

Its SQL is the frozen file ``schema/migrations/0206_drop_address_match.sql``
(prefix 0206 in the repository-wide file sequence; renumbered at train time
if the sequence moved), read whole and never parsed. Sign-in through another
verified address (#2343) was removed before Production turned it on, so the
file drops what 0200, 0203 and 0204 added: the match table and its guards,
the in-use definer, the grant match trigger, the security event's match
columns and checks (``activation_id`` is required again), the portal user's
``sign_in_email`` and the two audit context keys. It refuses to run while
any match or its trace exists, restores the earlier guard and alert content
bodies, and ends with a DO block that refuses to commit unless all of it is
installed as declared. The state operations record the same model changes,
so ``makemigrations --check`` stays clean. Reversing needs its own forward
migration.

It follows the users swap (#952), so the table and definer it drops leave
the swap closure registries (runtime_grants.CLOSURE_TABLES,
CLOSURE_FUNCTIONS and CLOSURE_COLUMNS) with it.
"""

from pathlib import Path

import django.db.models.deletion
from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0206_drop_address_match.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The accounts app's previous migration, which installs 0205 (the
        # frozen file just before this one's 0206).
        ("stewardship_accounts", "0044_setup_final_load_again"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="policysecurityevent",
                    name="policy_security_event_source",
                ),
                migrations.RemoveConstraint(
                    model_name="policysecurityevent",
                    name="policy_security_event_account",
                ),
                migrations.RemoveConstraint(
                    model_name="policysecurityevent",
                    name="policy_security_event_replaced",
                ),
                migrations.RemoveField(
                    model_name="policysecurityevent",
                    name="address_match",
                ),
                migrations.RemoveField(
                    model_name="policysecurityevent",
                    name="account_email",
                ),
                migrations.RemoveField(
                    model_name="policysecurityevent",
                    name="replaced_account_email",
                ),
                migrations.RemoveField(
                    model_name="policysecurityevent",
                    name="replaced_login_at",
                ),
                migrations.AlterField(
                    model_name="policysecurityevent",
                    name="activation",
                    field=models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="stewardship_accounts.configurationactivation",
                    ),
                ),
                migrations.DeleteModel(name="AddressMatch"),
                migrations.RemoveField(
                    model_name="portaluser",
                    name="sign_in_email",
                ),
            ],
        ),
    ]
