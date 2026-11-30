"""Record which master keys an administrator confirmed as escrowed (#2213).

Adds ``EscrowConfirmation``: one row per key ID with the fingerprint that
was confirmed. Keys in the keyring without a matching row get the blocking
escrow notice on every signed-in page until an administrator confirms
them, so an install that finished setup before this migration is asked
once.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sync_secrets", "0004_credential_slots"),
    ]

    operations = [
        migrations.CreateModel(
            name="EscrowConfirmation",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("key_id", models.CharField(max_length=40, unique=True)),
                ("fingerprint", models.CharField(max_length=40)),
                ("confirmed_by", models.CharField(blank=True, max_length=254)),
                ("confirmed_at", models.DateTimeField()),
            ],
        ),
    ]
