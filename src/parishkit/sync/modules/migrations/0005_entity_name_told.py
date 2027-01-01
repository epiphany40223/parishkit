from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("sync_modules", "0004_entity_name_unsure"),
    ]

    operations = [
        migrations.AddField(
            model_name="entityname",
            name="told_at",
            field=models.DateTimeField(null=True),
        ),
    ]
