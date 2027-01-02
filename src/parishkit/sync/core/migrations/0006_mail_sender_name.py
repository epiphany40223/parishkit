"""The name in front of the address that Sync's email comes from (#2468)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sync_core", "0005_parishsoft_organization"),
    ]

    operations = [
        migrations.AddField(
            model_name="coresettings",
            name="mail_sender_name",
            field=models.CharField(default="ParishKit Sync", max_length=70),
        ),
    ]
