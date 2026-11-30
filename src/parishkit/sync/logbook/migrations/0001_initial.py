"""The log table and its FTS5 full-text index over ``message`` and ``fields``.

The index is external-content (it reads the text from the table), kept in
step by triggers, so retention's deletes remove index entries with their
rows. The SQL is written out here, not imported, so the migration stays
frozen.
"""

from django.db import migrations, models

TABLE = "sync_logs_logrecord"
FTS = f"{TABLE}_fts"
COLUMNS = "message, fields"
NEW = "new.message, new.fields"
OLD = "old.message, old.fields"

FORWARD = [
    f"CREATE VIRTUAL TABLE {FTS} USING fts5("
    f"{COLUMNS}, content='{TABLE}', content_rowid='id')",
    f"CREATE TRIGGER {FTS}_insert AFTER INSERT ON {TABLE} BEGIN "
    f"INSERT INTO {FTS}(rowid, {COLUMNS}) VALUES (new.id, {NEW}); END",
    f"CREATE TRIGGER {FTS}_delete AFTER DELETE ON {TABLE} BEGIN "
    f"INSERT INTO {FTS}({FTS}, rowid, {COLUMNS}) "
    f"VALUES ('delete', old.id, {OLD}); END",
    f"CREATE TRIGGER {FTS}_update AFTER UPDATE ON {TABLE} BEGIN "
    f"INSERT INTO {FTS}({FTS}, rowid, {COLUMNS}) "
    f"VALUES ('delete', old.id, {OLD}); "
    f"INSERT INTO {FTS}(rowid, {COLUMNS}) VALUES (new.id, {NEW}); END",
]

REVERSE = [
    f"DROP TRIGGER {FTS}_update",
    f"DROP TRIGGER {FTS}_delete",
    f"DROP TRIGGER {FTS}_insert",
    f"DROP TABLE {FTS}",
]


class Migration(migrations.Migration):
    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="LogRecord",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("at", models.DateTimeField(db_index=True)),
                ("level", models.PositiveSmallIntegerField()),
                ("logger", models.CharField(max_length=200)),
                ("module", models.CharField(blank=True, default="", max_length=100)),
                ("job", models.CharField(blank=True, default="", max_length=100)),
                ("run", models.CharField(blank=True, default="", max_length=100)),
                ("step", models.CharField(blank=True, default="", max_length=100)),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("web", "Web"),
                            ("scheduler", "Scheduler"),
                            ("host", "Host"),
                            ("job", "Job"),
                        ],
                        max_length=20,
                    ),
                ),
                ("message", models.TextField()),
                ("fields", models.JSONField(default=dict)),
            ],
            options={
                "ordering": ["-id"],
                "indexes": [
                    models.Index(fields=["module", "at"], name="sync_logs_module_at")
                ],
            },
        ),
        migrations.RunSQL(FORWARD, REVERSE),
    ]
