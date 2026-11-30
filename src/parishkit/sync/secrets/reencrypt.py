"""Re-encrypting stored credentials to the newest master key (#2213).

After ``rotate-key`` adds a key, new writes use it at once (the keyring is
read on every use), and Sync re-encrypts every older record to it in the
background when it starts (``start``, from gunicorn's worker start). Each
record is its own transaction, so a stop part-way loses nothing and the
next start carries on. The start and the finish are audited with counts
per key, never a value. ``key_counts`` gives the Credentials page the key
IDs in use and how many records each still holds.
"""

import logging
import threading

from django.db import connections, transaction

from parishkit.sync import audit

from . import KeyringError, current_keyring, sealed_of
from .crypto import CredentialUnavailable

LOGGER = logging.getLogger(__name__)
ACTOR = "re-encryption"
# The count key for records whose key ID is not text.
MALFORMED = "(malformed)"


def key_counts() -> dict[str, int]:
    """How many stored records each master key encrypts, by key ID."""
    from django.db.models import Count

    from .models import Credential

    counts: dict[str, int] = {}
    rows = Credential.objects.values("key_id").annotate(records=Count("pk"))
    for row in rows.order_by("key_id"):
        # SQLite lets an altered record hold bytes or a number as its key
        # ID; count those together under a name the audit log can store.
        key_id = row["key_id"] if isinstance(row["key_id"], str) else MALFORMED
        counts[key_id] = counts.get(key_id, 0) + row["records"]
    return counts


def _reencrypt_one(pk: int) -> bool | None:
    """Move one record to the newest key; say whether it moved.

    ``None`` means it could not be read (its key is gone, or it was altered,
    even to the wrong column type): it is left as it is, and counted. The
    keyring is read inside the write transaction, like ``put``, so a key
    rotated in or deleted meanwhile is seen. The write only lands if the
    record is unchanged since it was read, so a value saved meanwhile is
    never overwritten with the old one.
    """
    from .models import Credential

    with transaction.atomic():
        ring = current_keyring()
        row = Credential.objects.filter(pk=pk).first()
        if ring is None or row is None or row.key_id == ring.newest.id:
            return False
        sealed = sealed_of(row)
        try:
            if sealed is None:
                raise CredentialUnavailable()
            value = ring.decrypt(row.name, sealed)
        except CredentialUnavailable:
            return None
        fresh = ring.encrypt(row.name, value)
        moved = Credential.objects.filter(
            pk=pk, key_id=row.key_id, nonce=row.nonce
        ).update(key_id=fresh.key_id, nonce=fresh.nonce, ciphertext=fresh.ciphertext)
        return bool(moved)


def run() -> dict[str, int] | None:
    """Re-encrypt every record not on the newest key; return the tallies.

    Returns ``None`` when there is nothing to do (no key, or every record
    is on the newest key), else ``moved``, ``unreadable`` and ``left``
    (records still on older keys). Audited at the start and the finish.
    """
    from .models import Credential

    try:
        ring = current_keyring()
    except KeyringError as exc:
        LOGGER.warning("Re-encryption skipped: %s", exc)
        return None
    if ring is None:
        return None
    stale = list(
        Credential.objects.exclude(key_id=ring.newest.id)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    if not stale:
        return None
    before = {k: n for k, n in key_counts().items() if k != ring.newest.id}
    audit.record(
        "keyring.reencryption_started",
        actor=ACTOR,
        target=ring.newest.id,
        details={"records_by_key": before},
    )
    tally = {"moved": 0, "unreadable": 0}
    for pk in stale:
        try:
            moved = _reencrypt_one(pk)
        except KeyringError:
            moved = None  # the keyring broke part-way: count it, carry on
        if moved is None:
            tally["unreadable"] += 1
        elif moved:
            tally["moved"] += 1
    left = sum(n for k, n in key_counts().items() if k != ring.newest.id)
    tally["left"] = left
    audit.record(
        "keyring.reencryption_finished",
        actor=ACTOR,
        target=ring.newest.id,
        outcome="ok" if not left else "incomplete",
        details=tally,
    )
    if tally["unreadable"]:
        LOGGER.warning(
            "Re-encryption left %d record(s) it could not read on older keys.",
            tally["unreadable"],
        )
    return tally


def _run_in_thread() -> None:
    """Run once in the background thread, logging (not raising) a failure."""
    try:
        run()
    except Exception:
        LOGGER.exception("Re-encryption failed; it will try again at the next start.")
    finally:
        # This thread's own database connection.
        connections.close_all()


def start() -> threading.Thread:
    """Start re-encryption in a background thread, and return the thread."""
    thread = threading.Thread(target=_run_in_thread, name="sync-reencrypt", daemon=True)
    thread.start()
    return thread
