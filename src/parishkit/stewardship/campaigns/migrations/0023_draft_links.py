"""Forward migration: the Testing draft's Family links (#205, code PR 1).

Its SQL is the frozen file ``schema/migrations/0212_draft_links.sql``
(prefix 0212 in the repository-wide file sequence), read whole and never
parsed. It creates
``stewardship_draft_links_v1``, the definer through which source promotion
makes the current Testing draft's links, and replaces the campaign runtime,
token activation, issuance and gate-release guards, the campaign
transition guard and effect, the token campaign effects, Confirm
Production's guard and effect and the catch-up allocation guard
(``stewardship_catchup_allocation_v1``), so go-live prepares, replaces and
discards no link. It drops the UNIQUE constraint of
``stewardship_production_confirmation.generation_id`` and makes
``preparation_id`` nullable. It refuses to run while a go-live is in
progress or the draft has a building or ready generation, and ends with a
DO block that refuses to commit unless all of it is installed as declared.
The state operations record the two fields' new shape, so
``makemigrations --check`` stays clean. Reversing needs its own forward
migration.
"""

from pathlib import Path

import django.db.models.deletion
from django.db import migrations, models

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0212_draft_links.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # The campaigns app's previous migration, so the app keeps one leaf.
        ("stewardship_campaigns", "0022_family_send_stop"),
        # The migration that installs the previous frozen file, so the frozen
        # files apply in prefix order.
        ("stewardship_jobs", "0046_resend_after_reminder"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="productionconfirmation",
                    name="preparation",
                    field=models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="stewardship_campaigns.productiontokenpreparation",
                    ),
                ),
                migrations.AlterField(
                    model_name="productionconfirmation",
                    name="generation",
                    field=models.ForeignKey(
                        db_index=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="stewardship_campaigns.familyaccesstokengeneration",
                    ),
                ),
            ],
        ),
    ]
