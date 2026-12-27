"""Forward migration: last year's starting file on a new site (#527).

Its SQL is the frozen file ``schema/migrations/0281_campaign_setup_file.sql``
(prefix 0281 in the repository-wide file sequence), read whole and never parsed.
It creates ``stewardship_campaign_setup_file`` (at most one row, the uploaded file)
and its guard (a current Administrator, while the first campaign may be created).
The file ends with a DO block that refuses to commit unless all of it is installed
as declared. The state operation records the table in Django's model state, so
``makemigrations --check`` stays clean. Reversing needs its own forward migration.
"""

from pathlib import Path

from django.db import migrations, models
from django.db.models.functions import Now

import parishkit.stewardship.storage

FROZEN_SQL = (
    Path(__file__).resolve().parents[2]
    / "schema"
    / "migrations"
    / "0281_campaign_setup_file.sql"
)


class Migration(migrations.Migration):
    dependencies = [
        # This app's previous migration, so the app keeps one leaf.
        ("stewardship_accounts", "0050_configuration_palette"),
        # The migration that installs the previous frozen file (0280, #1063), so
        # the files apply in prefix order.
        ("stewardship_reports", "0071_archive_parish_answers"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(FROZEN_SQL.read_text(encoding="utf-8"))
            ],
            state_operations=[
                migrations.CreateModel(
                    name="CampaignSetupUpload",
                    fields=[
                        (
                            "id",
                            models.SmallIntegerField(
                                default=1,
                                editable=False,
                                primary_key=True,
                                serialize=False,
                            ),
                        ),
                        ("version", models.BigIntegerField(default=1)),
                        ("name", models.CharField(max_length=200)),
                        ("sha256", models.CharField(max_length=64)),
                        ("data", models.BinaryField()),
                        ("uploaded_by", models.UUIDField()),
                        (
                            "uploaded_at",
                            parishkit.stewardship.storage.UTCDateTimeField(
                                db_default=Now()
                            ),
                        ),
                    ],
                    options={
                        "db_table": "stewardship_campaign_setup_file",
                        "constraints": [
                            models.CheckConstraint(
                                condition=models.Q(id=1),
                                name="campaign_setup_file_one",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(name__regex=r"^[^[:cntrl:]/]+$"),
                                name="campaign_setup_file_name",
                            ),
                            models.CheckConstraint(
                                condition=models.Q(sha256__regex=r"^[0-9a-f]{64}$"),
                                name="campaign_setup_file_sha256",
                            ),
                        ],
                    },
                ),
            ],
        ),
    ]
