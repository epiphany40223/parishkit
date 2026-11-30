"""The audit record's module, its full-text index and the append-only triggers.

* ``module`` (indexed with ``at``) is for the Audit page's module filter.
* ``sync_audit_auditrecord_fts`` is an FTS5 external-content index over
  ``action``, ``target`` and ``details``. Triggers keep it in step with the
  table, so retention's deletes remove index entries with their rows.
* ``sync_audit_gate`` is a one-row table. Its ``open`` flag is 0 except
  inside retention's own transaction (``audit.retention_gate``), and the
  ``BEFORE UPDATE``/``BEFORE DELETE`` triggers refuse any change to an
  audit record while it is 0. That catches ``QuerySet.update()`` and
  ``delete()`` and raw SQL, which bypass the model's own refusals.
* A ``BEFORE INSERT`` trigger refuses an insert that names an existing
  ``id`` while the gate is shut. ``INSERT OR REPLACE`` (and ``REPLACE
  INTO``) would otherwise overwrite a record: SQLite's REPLACE deletes the
  conflicting row without firing delete triggers (``recursive_triggers``
  is off), so neither the refusal nor the index's delete trigger runs.
  An UPSERT (``ON CONFLICT DO UPDATE``) is refused by it too, and its
  update would fire ``BEFORE UPDATE`` anyway.

The SQL is written out here, not imported, so the migration stays frozen.
AddField runs first: on SQLite it rebuilds the table, which would drop any
trigger already on it.
"""

from django.db import migrations, models

TABLE = "sync_audit_auditrecord"
FTS = f"{TABLE}_fts"
COLUMNS = "action, target, details"
NEW = "new.action, new.target, new.details"
OLD = "old.action, old.target, old.details"
REFUSED = "audit records are append-only"

FORWARD = [
    f"CREATE VIRTUAL TABLE {FTS} USING fts5("
    f"{COLUMNS}, content='{TABLE}', content_rowid='id')",
    # Index the records written before this migration.
    f"INSERT INTO {FTS}({FTS}) VALUES ('rebuild')",
    f"CREATE TRIGGER {FTS}_insert AFTER INSERT ON {TABLE} BEGIN "
    f"INSERT INTO {FTS}(rowid, {COLUMNS}) VALUES (new.id, {NEW}); END",
    f"CREATE TRIGGER {FTS}_delete AFTER DELETE ON {TABLE} BEGIN "
    f"INSERT INTO {FTS}({FTS}, rowid, {COLUMNS}) "
    f"VALUES ('delete', old.id, {OLD}); END",
    f"CREATE TRIGGER {FTS}_update AFTER UPDATE ON {TABLE} BEGIN "
    f"INSERT INTO {FTS}({FTS}, rowid, {COLUMNS}) "
    f"VALUES ('delete', old.id, {OLD}); "
    f"INSERT INTO {FTS}(rowid, {COLUMNS}) VALUES (new.id, {NEW}); END",
    "CREATE TABLE sync_audit_gate ("
    "id INTEGER PRIMARY KEY CHECK (id = 1), "
    "open INTEGER NOT NULL DEFAULT 0 CHECK (open IN (0, 1)))",
    "INSERT INTO sync_audit_gate (id, open) VALUES (1, 0)",
    # IS NOT 1 also refuses when the gate row is missing.
    f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
    "WHEN (SELECT open FROM sync_audit_gate WHERE id = 1) IS NOT 1 "
    f"BEGIN SELECT RAISE(ABORT, '{REFUSED}'); END",
    f"CREATE TRIGGER {TABLE}_no_delete BEFORE DELETE ON {TABLE} "
    "WHEN (SELECT open FROM sync_audit_gate WHERE id = 1) IS NOT 1 "
    f"BEGIN SELECT RAISE(ABORT, '{REFUSED}'); END",
    # A new record's id is -1 here when SQLite assigns it, so only an
    # insert naming an existing id (a REPLACE or an UPSERT) is refused.
    f"CREATE TRIGGER {TABLE}_no_replace BEFORE INSERT ON {TABLE} "
    "WHEN (SELECT open FROM sync_audit_gate WHERE id = 1) IS NOT 1 "
    f"AND EXISTS (SELECT 1 FROM {TABLE} WHERE id = new.id) "
    f"BEGIN SELECT RAISE(ABORT, '{REFUSED}'); END",
]

REVERSE = [
    f"DROP TRIGGER {TABLE}_no_replace",
    f"DROP TRIGGER {TABLE}_no_delete",
    f"DROP TRIGGER {TABLE}_no_update",
    "DROP TABLE sync_audit_gate",
    f"DROP TRIGGER {FTS}_update",
    f"DROP TRIGGER {FTS}_delete",
    f"DROP TRIGGER {FTS}_insert",
    f"DROP TABLE {FTS}",
]


class Migration(migrations.Migration):
    dependencies = [
        ("sync_audit", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="auditrecord",
            name="module",
            field=models.CharField(blank=True, default="", max_length=100),
        ),
        migrations.AddIndex(
            model_name="auditrecord",
            index=models.Index(fields=["module", "at"], name="sync_audit_module_at"),
        ),
        migrations.RunSQL(FORWARD, REVERSE),
    ]
