"""The ParishSoft organization that is the parish's (#2219)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sync_core", "0004_concurrent_runs"),
    ]

    operations = [
        migrations.AddField(
            model_name="coresettings",
            name="parishsoft_organization_id",
            field=models.PositiveBigIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="coresettings",
            name="parishsoft_organization",
            field=models.CharField(blank=True, default="", max_length=500),
        ),
        migrations.AddField(
            model_name="coresettings",
            name="parishsoft_checked_key",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
    ]
