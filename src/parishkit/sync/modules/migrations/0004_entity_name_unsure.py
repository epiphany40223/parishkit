from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sync_modules", "0003_entity_names"),
    ]

    operations = [
        migrations.AddField(
            model_name="entityname",
            name="unsure_at",
            field=models.DateTimeField(null=True),
        ),
    ]
