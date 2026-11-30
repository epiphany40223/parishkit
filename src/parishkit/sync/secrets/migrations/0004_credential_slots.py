"""Module credentials: their label and status facts, and slot bindings (#2213).

Adds what the Credentials page and module pages show about a credential
(label, when its provider last accepted it, when its token expires, when a
refresh failed) and ``SlotBinding``, which fills a module's credential slot.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sync_secrets", "0003_purge_freed_pages"),
    ]

    operations = [
        migrations.AddField(
            model_name="credential",
            name="checked_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="credential",
            name="expires_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="credential",
            name="label",
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name="credential",
            name="refresh_failed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.CreateModel(
            name="SlotBinding",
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
                ("module", models.CharField(max_length=100)),
                ("slot", models.CharField(max_length=100)),
                ("bound_by", models.CharField(blank=True, max_length=254)),
                ("bound_at", models.DateTimeField(auto_now=True)),
                (
                    "credential",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="bindings",
                        to="sync_secrets.credential",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("module", "slot"), name="one_binding_per_slot"
                    )
                ],
            },
        ),
    ]
