"""What the host key commands share: confirming, auditing and notifying.

``rotate-key`` and ``delete-key`` change the keyring, which the Sync
container mounts read-only. They run in a one-off container of the same
image, as Sync's account, that mounts the data volume and the keyring
read-write (see the credentials spec's Rotation). Like ``recover``, every
use, refused ones included, is audited (actor ``host``) and sends a
notification, so a key change nobody expected is noticed.

The irreversible step (publishing or deleting a key file) runs in
``commit``: one write transaction that writes the audit record first and
then changes the keyring. Sync's settings make every write transaction
take the database's write lock at its start (``IMMEDIATE``), and every
credential write reads the keyring inside its own transaction, so no
credential can be written with a key while a key is being published or
deleted; and if the database cannot be written, the keyring is left as
it was.
"""

import contextlib
import errno
import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, transaction

from parishkit.sync import audit, notify
from parishkit.sync import secrets as store
from parishkit.sync.secrets import keyring

ACTOR = "host"
CHECK = "If nobody expected this, check who can reach the Sync host."
# Where these commands can change the keyring.
WHERE = (
    "Run it in a one-off Sync container that mounts the keyring read-write, "
    "as Sync's account (see the Sync deployment documentation)."
)


# The errors that mean this process may not write the keyring.
DENIED = (errno.EROFS, errno.EACCES, errno.EPERM)


def problem(exc: Exception, directory) -> str:
    """Say why the keyring ``directory`` could not be changed, naming no key.

    A read-only keyring is the usual cause: the Sync container itself
    mounts it read-only.
    """
    if isinstance(exc, OSError) and exc.errno in DENIED:
        return (
            f"The keyring {directory} cannot be changed here ({exc.strerror}). {WHERE}"
        )
    if isinstance(exc, OSError):
        return f"The keyring {directory} could not be changed: {exc.strerror}."
    return str(exc)


class Changed(Exception):
    """The keyring changed, but something after the change failed (its
    audit record's commit, or flushing it to disk): never a refusal."""


def flush_database() -> None:
    """Make every committed write durable before an irreversible change.

    Sync's SQLite runs in WAL mode with ``synchronous=NORMAL``, so a commit
    (a record re-encrypted off an old key, say) may not be on disk yet. A
    full checkpoint flushes the log and the database file. A busy result
    (another connection still needs the log) is a refusal to try again,
    because the barrier did not complete.
    """
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA wal_checkpoint(FULL)")
        busy, *_ = cursor.fetchone()
    if busy:
        raise CommandError(
            "Sync's database is busy, so the change could not be made safely; "
            "nothing changed. Try again in a moment."
        )


class HostKeyCommand(BaseCommand):
    """A host key command: ``change`` does the work, this records it."""

    # Tests pass the typed confirmation in as a file.
    stealth_options = ("stdin",)
    action = ""
    keyring_path = None

    def confirm(self, prompt: str, expected: str, stdin) -> bool:
        """Ask for ``expected`` to be typed; say whether it was."""
        self.stdout.write(prompt, ending="")
        self.stdout.flush()
        return (stdin.readline() or "").strip() == expected

    def directory(self):
        """The keyring directory, or a refusal when none is configured."""
        directory = store.keyring_dir()
        if directory is None:
            raise CommandError("No keyring is configured (bootstrap keyring_dir).")
        self.keyring_path = directory
        return directory

    def commit(self, target: str, details: dict, apply) -> None:
        """Audit the change, then make it with ``apply()``, in one transaction.

        The transaction holds the write lock from its start, so ``apply``
        can re-check what it relies on without a credential write slipping
        in. If ``apply`` refuses or fails, the audit record is rolled back
        (``run`` records the refusal); if the record cannot be written,
        ``apply`` never runs. If the keyring changed but a later step
        failed (the commit, or ``apply``'s own flush to disk, reported as
        ``keyring.NotFlushed`` and audited), ``Changed`` says so.
        """
        applied = False
        not_flushed = None
        try:
            with transaction.atomic():
                audit.record(
                    f"keyring.{self.action}",
                    actor=ACTOR,
                    target=target,
                    details=details,
                )
                try:
                    apply()
                except keyring.NotFlushed as exc:
                    not_flushed = exc
                applied = True
        except DatabaseError as exc:
            if applied:
                raise Changed(
                    f"The keyring WAS changed ({self.action}, {target or 'new key'}), "
                    f"but its audit record could not be saved ({exc}). Check the "
                    "keyring and record this change by hand."
                ) from None
            raise
        if not_flushed is not None:
            raise Changed(f"{not_flushed} Check the keyring after the next restart.")
        # Make the record durable too (best effort: the change is made).
        with contextlib.suppress(DatabaseError, CommandError):
            flush_database()

    def run(self, target: str, change) -> None:
        """Run ``change()``; audit and notify the outcome, refusals too.

        ``change`` returns a summary for the notification, having called
        ``commit``, or raises ``CommandError`` with a message that names no
        key. A database that cannot be written means nothing changed,
        unless ``commit`` says the keyring changed before its commit failed.
        """
        try:
            try:
                summary = change()
            except (store.KeyringError, OSError) as exc:
                raise CommandError(problem(exc, self.keyring_path)) from None
        except Changed as exc:
            notify.send(
                logging.WARNING,
                f"Sync master key changed, with a problem: {self.action}",
                f"{exc} {CHECK}",
            )
            raise CommandError(str(exc)) from None
        except DatabaseError as exc:
            message = (
                f"The Sync database could not be written ({exc}), so nothing "
                "changed. Run this again once Sync's data volume is mounted "
                "read-write."
            )
            notify.send(
                logging.WARNING,
                f"Sync master key command failed: {self.action}",
                f"{message} {CHECK}",
            )
            raise CommandError(message) from None
        except CommandError as exc:
            note = ""
            try:
                audit.record(
                    f"keyring.{self.action}",
                    actor=ACTOR,
                    target=target,
                    outcome="refused",
                    details={"error": str(exc)},
                )
            except DatabaseError:
                # A read-only database must not hide why it was refused.
                note = (
                    " (This refusal could not be audited: the database is not "
                    "writable.)"
                )
            notify.send(
                logging.WARNING,
                f"Sync master key command refused: {self.action}",
                f"{exc}{note} {CHECK}",
            )
            if note:
                raise CommandError(f"{exc}{note}") from None
            raise
        notify.send(logging.WARNING, f"Sync master key: {summary}", CHECK)
