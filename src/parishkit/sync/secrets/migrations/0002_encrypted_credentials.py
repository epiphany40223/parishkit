"""Replace the plaintext secret stub with encrypted credentials (#2213).

One migration, so SQLite applies it in one transaction: the new table is
made, every stub value is encrypted into it under the newest master key,
and only then is the stub table dropped. With stub values but no master
key it stops, and the transaction leaves the stub untouched, so nothing is
lost: create a key on the host and migrate again. It is reversible only
while no credential is stored: reversing would otherwise write secrets back
out in plaintext, which it never does.

Dropping a table does not erase it: SQLite leaves freed pages as they
were, so a copy of the file could still hold the plaintext. So the
migration turns on ``secure_delete`` (freed content is zeroed) for its
connection, overwrites each stub value, and deletes the rows before the
table goes. Pages freed before that keep their old bytes, so the next
migration (``0003_purge_freed_pages``) runs ``VACUUM`` outside the
transaction.
"""

from django.conf import settings
from django.db import migrations, models

from parishkit.sync.secrets.crypto import check_name
from parishkit.sync.secrets.keyring import load


def encrypt_stub_values(apps, schema_editor):
    """Seal each stub row into a Credential with the newest master key."""
    stub = apps.get_model("sync_secrets", "PlaintextSecretStub")
    credential = apps.get_model("sync_secrets", "Credential")
    if schema_editor.connection.vendor == "sqlite":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("PRAGMA secure_delete = ON")
    rows = list(stub.objects.order_by("pk"))
    if not rows:
        return
    ring = load(getattr(settings, "SYNC_KEYRING_DIR", None))
    if ring is None:
        raise RuntimeError(
            "Stored secrets must be encrypted, but there is no credential "
            "master key. Run “sudo parishkit-sync create-key” on the host, then "
            "run “sudo parishkit-sync migrate” again; nothing has changed."
        )
    for row in rows:
        sealed = ring.encrypt(check_name(row.name), row.value.encode("utf-8"))
        credential.objects.create(
            name=row.name,
            key_id=sealed.key_id,
            nonce=sealed.nonce,
            ciphertext=sealed.ciphertext,
            set_by="migration",
        )
        # Overwrite, then delete: no copy of the plaintext stays behind.
        stub.objects.filter(pk=row.pk).update(value="\0" * len(row.value))
    stub.objects.all().delete()


def refuse_with_credentials(apps, schema_editor):
    """Allow going back only when there is nothing to write out in plaintext."""
    if apps.get_model("sync_secrets", "Credential").objects.exists():
        raise RuntimeError(
            "Stored credentials would have to be written out in plaintext to "
            "undo this migration; delete them first if that is really meant."
        )


class Migration(migrations.Migration):
    dependencies = [("sync_secrets", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="Credential",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("name", models.CharField(max_length=100, unique=True)),
                ("kind", models.CharField(default="secret", max_length=40)),
                ("key_id", models.CharField(max_length=40)),
                ("nonce", models.BinaryField()),
                ("ciphertext", models.BinaryField()),
                ("set_by", models.CharField(blank=True, max_length=254)),
                ("set_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.RunPython(encrypt_stub_values, refuse_with_credentials),
        migrations.DeleteModel(name="PlaintextSecretStub"),
    ]
