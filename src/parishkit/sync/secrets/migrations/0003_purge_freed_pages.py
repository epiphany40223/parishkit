"""Erase the freed pages the plaintext stub left behind (#2213).

``VACUUM`` cannot run inside a transaction, so this is its own migration,
not atomic. Django records it as applied only once it succeeds, so if it
fails (no disk space for the rewrite, another process holding the
database), the next ``parishkit-sync migrate`` runs it again.
"""

from django.db import migrations


def purge(apps, schema_editor):
    """Run the purge on SQLite (Sync's only database)."""
    from parishkit.sync.secrets.purge import purge_freed_pages

    if schema_editor.connection.vendor != "sqlite":
        return
    with schema_editor.connection.cursor() as cursor:
        purge_freed_pages(cursor)


class Migration(migrations.Migration):
    atomic = False
    dependencies = [("sync_secrets", "0002_encrypted_credentials")]
    operations = [migrations.RunPython(purge, migrations.RunPython.noop)]
