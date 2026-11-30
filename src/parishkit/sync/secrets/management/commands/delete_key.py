"""``parishkit-sync delete-key KEY_ID``: remove a retired master key.

Refused for the newest key (it encrypts new writes) and for any key a
stored credential still uses (wait for re-encryption after a rotation).
Otherwise it says which backups the key's removal makes unreadable and
asks for the key ID to be typed before deleting the file.
"""

import sys

from django.core.management.base import CommandError

from parishkit.sync import secrets as store
from parishkit.sync.secrets import keyring
from parishkit.sync.secrets.reencrypt import key_counts

from ._host import HostKeyCommand, flush_database


class Command(HostKeyCommand):
    """Delete one retired master key after confirmation."""

    help = "Delete a retired credential master key (where the keyring is writable)."
    action = "key_deleted"

    def add_arguments(self, parser):
        """The key to delete."""
        parser.add_argument("key_id")

    def deletable(self, key_id: str):
        """Refuse a key that is not in the keyring, is newest, or is used.

        Returns the keyring. Run once before asking and again under the
        write lock, just before deleting.
        """
        ring = store.current_keyring()
        if ring is None or key_id not in ring.keys:
            raise CommandError(f"There is no key {key_id} in the keyring.")
        if key_id == ring.newest.id:
            raise CommandError(
                f"{key_id} is the newest key, which encrypts new writes; it "
                "cannot be deleted. Rotate to a new key first."
            )
        used = key_counts().get(key_id, 0)
        if used:
            raise CommandError(
                f"{used} stored credential(s) still use {key_id}. Restart "
                "Sync and wait until re-encryption has finished (the "
                "Credentials page shows it), then try again."
            )
        return ring

    def handle(self, *args, key_id, **options):
        """Check the key may go, warn, confirm, delete."""
        stdin = options.get("stdin") or sys.stdin
        directory = self.directory()

        def change():
            """Refuse, or delete after the typed confirmation."""
            ring = self.deletable(key_id)
            self.stdout.write(
                f"Deleting {key_id} makes every database backup, and the "
                "updater's rollback snapshot, that still holds records "
                "encrypted with it unreadable, unless the key is kept "
                "elsewhere. Keep it in the password manager for as long as "
                "such backups exist. A retired key costs nothing to keep.\n"
            )
            prompt = f"Type {key_id} to delete it, or press Enter to keep it: "
            if not self.confirm(prompt, key_id, stdin):
                raise CommandError(f"Not confirmed, so {key_id} was kept.")

            def apply():
                """Re-check under the write lock, then delete the file."""
                self.deletable(key_id)
                # In the same transaction: rolled back if the delete fails.
                store.forget_escrow(key_id)
                keyring.delete(directory, key_id)

            # Records moved off this key must be on disk before it goes.
            flush_database()
            self.commit(key_id, {"newest": ring.newest.id}, apply)
            return f"deleted retired key {key_id}"

        self.run(key_id, change)
        self.stdout.write(f"\nDeleted {key_id}.\n")
