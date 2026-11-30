"""A database lease: at most one process runs a background job at a time.

gunicorn's ``post_worker_init`` runs in every worker, and a worker that
dies is replaced, so a job started there (log retention, re-encryption)
could run twice at once. Before it runs, the job takes its lease: one
``Lease`` row per job name, holding who has it (``holder()``: host, process
and a random part, so a restarted process never mistakes an old lease for
its own) and when it expires.

Each call is one statement in its own short ``atomic()`` block, which
Sync's ``transaction_mode=IMMEDIATE`` makes an ``IMMEDIATE`` transaction,
so two processes taking the lease at once are serialised by SQLite's write
lock and exactly one wins. A holder that crashes never releases its lease;
it simply expires, and the next runner takes it over. Expiry uses the wall
clock (``time.time()``), which every process on the host shares.
"""

import os
import socket
import time
import uuid

from django.db import connections, transaction

TABLE = "sync_logs_lease"


def holder() -> str:
    """A name for this holder that no other process (or later one) shares."""
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex}"


def _changed(sql: str, params: list, using: str) -> bool:
    """Run one write statement in its own short transaction; say whether
    it changed a row."""
    with transaction.atomic(using=using), connections[using].cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.rowcount == 1


def acquire(name: str, holder: str, seconds: float, *, using: str = "default") -> bool:
    """Take the lease ``name`` for ``seconds``; say whether ``holder`` has it.

    Taken when nobody holds it, when its holder's time has run out, or when
    ``holder`` already holds it (then it is renewed).
    """
    now = time.time()
    return _changed(
        f"INSERT INTO {TABLE} (name, holder, expires_at) VALUES (%s, %s, %s) "
        "ON CONFLICT (name) DO UPDATE SET "
        "holder = excluded.holder, expires_at = excluded.expires_at "
        f"WHERE {TABLE}.expires_at <= %s OR {TABLE}.holder = excluded.holder",
        [name, holder, now + seconds, now],
        using,
    )


def renew(name: str, holder: str, seconds: float, *, using: str = "default") -> bool:
    """Extend ``holder``'s lease by ``seconds`` from now; say whether it
    still held it (not if it expired and another runner took it over)."""
    return _changed(
        f"UPDATE {TABLE} SET expires_at = %s WHERE name = %s AND holder = %s",
        [time.time() + seconds, name, holder],
        using,
    )


def expiry(name: str, *, using: str = "default") -> float | None:
    """When the lease ``name`` expires (POSIX seconds); ``None`` when
    nobody holds it."""
    with connections[using].cursor() as cursor:
        cursor.execute(f"SELECT expires_at FROM {TABLE} WHERE name = %s", [name])
        row = cursor.fetchone()
    return row[0] if row else None


def release(name: str, holder: str, *, using: str = "default") -> None:
    """Give the lease up, if ``holder`` still has it, so the next runner
    need not wait for it to expire."""
    _changed(
        f"DELETE FROM {TABLE} WHERE name = %s AND holder = %s", [name, holder], using
    )
