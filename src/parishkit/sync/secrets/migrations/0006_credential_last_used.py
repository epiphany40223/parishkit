"""Record when a job last used each credential (#2213, the Credentials page).

Adds ``Credential.last_used_at``: empty for every existing record, set by
``slots.value_for`` at most once a minute.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sync_secrets", "0005_escrow_confirmations"),
    ]

    operations = [
        migrations.AddField(
            model_name="credential",
            name="last_used_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
