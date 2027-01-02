"""How many jobs run at the same time (#2214)."""

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sync_core", "0003_drain_limit"),
    ]

    operations = [
        migrations.AddField(
            model_name="coresettings",
            name="concurrent_runs",
            field=models.PositiveIntegerField(
                default=1,
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(3),
                ],
            ),
        ),
    ]
