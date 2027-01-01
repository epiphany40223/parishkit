"""How long an update waits for the jobs that run (#2214)."""

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sync_core", "0002_retention_limits"),
    ]

    operations = [
        migrations.AddField(
            model_name="coresettings",
            name="drain_limit_minutes",
            field=models.PositiveIntegerField(
                default=60,
                validators=[
                    django.core.validators.MinValueValidator(10),
                    django.core.validators.MaxValueValidator(120),
                ],
            ),
        ),
    ]
