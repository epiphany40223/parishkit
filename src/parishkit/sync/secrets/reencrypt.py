"""Re-encrypting stored credentials to the newest master key (#2213).

After ``rotate-key`` adds a key, new writes use it at once (the keyring is
read on every use), and Sync re-encrypts every older record to it in the
background when it starts (``start``, from gunicorn's worker start). Each
record is its own transaction, so a stop part-way loses nothing and the
next start carries on. The start and the finish are audited with counts
per key, never a value. ``key_counts`` gives the Credentials page the key
IDs in use and how many records each still holds, and ``progress`` how far
re-encryption has come and whether a run is going on now.
"""

import logging
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from django.db import connections, transaction

from parishkit.sync import audit
from parishkit.sync.logbook import lease

from . import KeyringError, current_keyring, sealed_of
from .crypto import CredentialUnavailable

LOGGER = logging.getLogger(__name__)
ACTOR = "re-encryption"
LEASE = "reencrypt"
# Credentials are few and small, so a run takes seconds and never renews
# its lease; the lease only keeps a crashed run's successor waiting this
# long (it then takes over, ``_run_in_thread``).
LEASE_SECONDS = 600.0
# How many times a start tries for the lease, waiting for it to expire
# between tries, before it leaves the rest to the next start.
ATTEMPTS = 3
# How long past the lease's expiry a waiting start tries again.
RETRY_GRACE_SECONDS = 5.0
# Patched by tests, so waiting for a lease takes no real time.
_sleep = time.sleep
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


@dataclass(frozen=True)
class Progress:
    """Where re-encryption stands, for the Credentials page.

    ``keys`` are the keyring's key IDs, oldest first, and ``newest`` the one
    that encrypts (``None`` without a key); ``counts`` are ``key_counts()``.
    Three kinds of record can never move, so they are counted as "can't be
    read" rather than as waiting: ``unreadable`` ones are on a key the
    keyring no longer holds, ``malformed`` ones have a key ID that is not
    even text, and ``damaged`` (the key ID of each, one per record) are on
    a key the keyring holds but cannot be decrypted with it (their
    ciphertext or nonce was altered, or copied from another record).

    ``started_at`` and ``finished_at`` are when re-encryption to the newest
    key last started and last finished (their audit records), or ``None``.
    """

    keys: tuple[str, ...]
    newest: str | None
    counts: dict[str, int]
    started_at: datetime | None
    finished_at: datetime | None = None
    damaged: tuple[str, ...] = ()

    @property
    def total(self) -> int:
        """Every stored record."""
        return sum(self.counts.values())

    @property
    def on_newest(self) -> int:
        """Records already on the newest key."""
        return self.counts.get(self.newest, 0) if self.newest else 0

    @property
    def malformed(self) -> int:
        """Records whose key ID is not text (``MALFORMED``)."""
        return self.counts.get(MALFORMED, 0)

    @property
    def unreadable(self) -> int:
        """Records on a key ID the keyring does not hold."""
        return sum(
            n for k, n in self.counts.items() if k != MALFORMED and k not in self.keys
        )

    @property
    def cannot_read(self) -> int:
        """Every record no key can read: ``unreadable``, ``malformed`` and
        ``damaged`` (wherever it is, the newest key included)."""
        return self.unreadable + self.malformed + len(self.damaged)

    @property
    def pending(self) -> int:
        """Records on an older key the keyring still holds that it can
        decrypt: those that move."""
        stuck = sum(1 for key_id in self.damaged if key_id != self.newest)
        return self.total - self.on_newest - self.malformed - self.unreadable - stuck

    @property
    def running(self) -> bool:
        """Whether a run to the newest key started and has not finished.

        Every run audits its finish, even one that stops on an error
        (``run``), so a start not followed by a finish is a run going on.
        """
        return self.started_at is not None and (
            self.finished_at is None or self.finished_at < self.started_at
        )

    @property
    def reencrypting(self) -> bool:
        """Whether records are moving to the newest key now: some can move
        and a run is going on. Records that can never move do not count,
        or the page would say "Re-encrypting" for ever."""
        return self.newest is not None and self.pending > 0 and self.running

    @property
    def waiting(self) -> bool:
        """Whether records that can move wait for Sync's next start: no run
        has started since the rotation, or the last one finished (or
        stopped on an error) with some left."""
        return self.newest is not None and self.pending > 0 and not self.running


def progress(damaged: Iterable[str] | None = None) -> Progress:
    """Read re-encryption's progress from the database and the keyring only.

    Gunicorn runs several workers and re-encryption runs in one of them, so
    nothing in a process's memory can say how far it got: the records'
    key IDs, whether they can be decrypted and the audit trail can.

    ``damaged`` is the key ID of every record that could not be decrypted
    (one per record). The Credentials page passes those of
    ``credentials.listing``, which decrypts every record for its
    fingerprint anyway, so each record is decrypted once per page; without
    it, the records are read here. Only those on a key the keyring holds
    count as damaged (the others are ``unreadable`` or ``malformed``).
    Raises ``KeyringError`` when the keyring is unusable.
    """
    ring = current_keyring()
    newest = ring.newest.id if ring else None
    keys = tuple(ring.keys) if ring else ()
    if damaged is None:
        from .credentials import listing

        damaged = [item.key_id for item in listing() if item.fingerprint is None]
    return Progress(
        keys=keys,
        newest=newest,
        counts=key_counts(),
        started_at=(
            audit.last_at("keyring.reencryption_started", target=newest)
            if newest
            else None
        ),
        finished_at=(
            audit.last_at("keyring.reencryption_finished", target=newest)
            if newest
            else None
        ),
        damaged=tuple(sorted(key_id for key_id in damaged if key_id in keys)),
    )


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
    (records still on older keys). Audited at the start and the finish,
    also when an error stops it part-way (outcome ``failed``; the error is
    raised again), so the audit trail always shows whether a run is going
    on (``Progress.running``).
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
    try:
        for pk in stale:
            try:
                moved = _reencrypt_one(pk)
            except KeyringError:
                moved = None  # the keyring broke part-way: count it, carry on
            if moved is None:
                tally["unreadable"] += 1
            elif moved:
                tally["moved"] += 1
    except Exception:
        # Anything else stops the run (the database went away, say). Its
        # finish is still audited, as failed, so the Credentials page does
        # not show a run going on for ever; the next start carries on.
        try:
            _finish(ring.newest.id, tally, "failed")
        except Exception:
            LOGGER.exception("Re-encryption could not audit that it stopped.")
        raise
    _finish(ring.newest.id, tally)
    if tally["unreadable"]:
        LOGGER.warning(
            "Re-encryption left %d record(s) it could not read on older keys.",
            tally["unreadable"],
        )
    return tally


def _finish(newest: str, tally: dict[str, int], outcome: str = "") -> None:
    """Audit a run's finish with its tallies (counts only, never a value).

    ``tally`` gains ``left``, the records still on older keys. The outcome
    is ``failed`` for a run that stopped on an error, else ``ok`` with
    nothing left or ``incomplete``.
    """
    left = sum(n for k, n in key_counts().items() if k != newest)
    tally["left"] = left
    audit.record(
        "keyring.reencryption_finished",
        actor=ACTOR,
        target=newest,
        outcome=outcome or ("ok" if not left else "incomplete"),
        details=tally,
    )


def _left() -> bool:
    """Whether any record is on a key other than the newest (an unusable
    keyring counts as yes: ``run`` then says what is wrong)."""
    from .models import Credential

    try:
        ring = current_keyring()
    except KeyringError:
        return True
    return ring is not None and (
        Credential.objects.exclude(key_id=ring.newest.id).exists()
    )


def _wait_for_lease() -> None:
    """Wait until the ``reencrypt`` lease expires, and a little more.

    The holder may be a run going on in another process, or one that died
    (a worker killed mid-run never releases its lease), so the log says
    both; once it expires, this start takes it over.
    """
    expires = lease.expiry(LEASE)
    seconds = max(0.0, (expires or 0.0) - time.time()) + RETRY_GRACE_SECONDS
    LOGGER.info(
        "Re-encryption's lease is held by another process, which may be a run "
        "that died; it tries again in %.0f seconds.",
        seconds,
        extra={"fields": {"seconds": seconds}},
    )
    _sleep(seconds)


def _run_in_thread() -> None:
    """Run once in the background thread, logging (not raising) a failure.

    Only under the ``reencrypt`` lease (``logbook.lease``): every gunicorn
    worker calls ``start``, and two runs at once would audit two starts
    and finishes. A start that finds the lease held waits for it to expire
    and tries again, while records are left on older keys, up to
    ``ATTEMPTS`` tries (then it logs that it gave up, and the next start
    carries on): a run that died holding the lease leaves no one else to
    finish it. Each record's move stands alone (``run``), so a run that
    outlives the lease is still safe, only noisier.
    """
    holder = lease.holder()
    started = time.monotonic()
    try:
        for attempt in range(ATTEMPTS):
            if attempt:
                if not _left():
                    return
                _wait_for_lease()
            if lease.acquire(LEASE, holder, LEASE_SECONDS):
                try:
                    run()
                finally:
                    lease.release(LEASE, holder)
                return
        elapsed = time.monotonic() - started
        LOGGER.warning(
            "Re-encryption gave up waiting for its lease after %d tries over "
            "%.0f seconds; another process kept it. The next start carries on.",
            ATTEMPTS,
            elapsed,
            extra={"fields": {"attempts": ATTEMPTS, "seconds": elapsed}},
        )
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
