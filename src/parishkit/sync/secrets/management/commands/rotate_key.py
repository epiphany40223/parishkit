"""``parishkit-sync rotate-key``: add a new master key, escrowed first.

The new key is written under a pending name that Sync ignores, its facts
and the command that shows it are printed, and only once the administrator
types its key ID (confirming it is in the password manager) is it put in
place and recorded as escrowed. From then on new writes use it;
restarting Sync re-encrypts the stored credentials to it in the
background. Older keys stay, retired, for backups (``delete-key`` removes
one deliberately). Without the confirmation the pending key is removed
and nothing changes.
"""

import shlex
import sys

from django.core.management.base import CommandError

from parishkit.sync import secrets as store
from parishkit.sync.secrets import keyring

from ._host import ACTOR, HostKeyCommand


def not_newer(key_id: str, newest: str) -> CommandError:
    """The refusal for a new key that would not become the newest.

    Key IDs are times, and the newest (latest) key encrypts. An ID that is
    not later than the newest one means the clock is behind the one that
    made it, or another rotation finished meanwhile.
    """
    return CommandError(
        f"The new key {key_id} would not be the newest key ({newest} is "
        "newer), so nothing changed. Check this machine's clock, or whether "
        "someone else just rotated the key, then try again."
    )


class Command(HostKeyCommand):
    """Add a new master key once it is confirmed as escrowed."""

    help = "Add a new credential master key (where the keyring is writable)."
    action = "rotated"

    def handle(self, *args, **options):
        """Write a pending key, ask for its ID, then put it in place."""
        stdin = options.get("stdin") or sys.stdin
        directory = self.directory()
        done = {}

        def change():
            """Check, write the pending key, confirm, then publish it."""
            previous = store.current_keyring()
            if previous is None:
                raise CommandError(
                    "There is no master key yet; create the first one with "
                    f"“{store.CREATE_KEY_COMMAND}”."
                )
            key = keyring.create(directory, pending=True)
            try:
                if key.id <= previous.newest.id:
                    raise not_newer(key.id, previous.newest.id)
                path = store.host_path(keyring.pending_name(key.id))
                self.stdout.write(
                    f"New master key {key.id} (fingerprint {key.fingerprint}) "
                    "is written but not in use yet.\n"
                    "Save it in the parish password manager now. To show it:\n"
                    f"  sudo cat {shlex.quote(path)}\n"
                )
                prompt = f"Type {key.id} once it is saved, or press Enter to cancel: "
                if not self.confirm(prompt, key.id, stdin):
                    raise CommandError(
                        f"Not confirmed, so the new key {key.id} was removed; "
                        "nothing changed."
                    )

                def apply():
                    """Publish, unless a newer key arrived while we waited.

                    The typed key ID is the escrow confirmation, so the new
                    key is recorded as escrowed (the pages' escrow notice
                    never asks about it). The record is written before the
                    publish, in ``commit``'s transaction: a refused publish
                    rolls it back with the audit record, and a key that is
                    published but not flushed to disk (``NotFlushed``,
                    which ``commit`` lets commit) is still recorded.
                    """
                    ring = store.current_keyring()
                    if ring is not None and key.id <= ring.newest.id:
                        raise not_newer(key.id, ring.newest.id)
                    facts = store.EscrowKey(
                        key.id, store.host_path(f"{key.id}.key"), key.fingerprint
                    )
                    store.confirm_escrow([facts], actor=ACTOR)
                    keyring.publish(directory, key.id)

                details = {
                    "fingerprint": key.fingerprint,
                    "previous": previous.newest.id,
                }
                self.commit(key.id, details, apply)
            except BaseException:
                # Refused or interrupted (Ctrl-C) before it was put in place:
                # leave nothing behind. A cleanup failure is reported on its
                # own and never replaces the error that got us here.
                try:
                    keyring.discard(directory, key.id)
                except (OSError, store.KeyringError) as cleanup:
                    self.stderr.write(
                        f"The pending key file could not be removed ({cleanup}); "
                        "remove it by hand."
                    )
                raise
            done.update(key=key.id, previous=previous.newest.id)
            return f"rotated to {key.id}"

        self.run("", change)
        self.stdout.write(
            f"\n{done['key']} now encrypts new writes. Restart Sync: it then "
            "re-encrypts the stored credentials to it in the background (the "
            "Credentials page shows the progress). The previous key "
            f"{done['previous']} stays in the keyring, retired, because older "
            "backups need it; keep it in the password manager too.\n"
        )
