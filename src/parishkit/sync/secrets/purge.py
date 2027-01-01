"""Erasing freed SQLite pages, so no plaintext outlives the stub (#2213).

The stub table once held secrets in plaintext. Dropping it (with
``secure_delete``) zeroes what it held then, but pages SQLite freed before
that, such as an earlier and longer value of a secret, keep their bytes
until reused. ``VACUUM`` rewrites the database without free pages, and a
checkpoint that truncates the write-ahead log moves the result into the
main file and empties the log.
"""

# The sentence an operator sees when another process holds the database.
BUSY = (
    "Another process has Sync's database open, so its old pages could not "
    "be erased yet. Stop Sync's web app and scheduler, then run "
    "“sudo parishkit-sync migrate” again."
)


def purge_freed_pages(cursor) -> None:
    """Rewrite the database without its free pages, and empty its log.

    ``cursor`` is a DB-API cursor on the SQLite database, outside any
    transaction (``VACUUM`` refuses to run inside one). Raises
    ``RuntimeError`` naming what to do if the checkpoint could not finish
    because another connection is reading: SQLite reports that as a busy
    result row rather than an error, and the old pages would otherwise stay
    in the log or the main file.
    """
    cursor.execute("VACUUM")
    cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    busy, *_ = cursor.fetchone()
    if busy:
        raise RuntimeError(BUSY)
