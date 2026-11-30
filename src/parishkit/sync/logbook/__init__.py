"""Sync's log: the table, its queued handler and the log context (#2215).

Code logs with ``logging.getLogger("parishkit.sync....")``; LOGGING routes
``parishkit.sync`` at INFO and above to ``SyncLogHandler``, which queues
each record for one writer thread (``writer``), and the console gets only
WARNING and above plus ``extra={"console": True}`` (``ConsoleFilter``).
``context(module=, job=, run=, step=, source=)`` tags every record logged
inside it; ``extra={"fields": {...}}`` adds a record's JSON fields, with
secret-named values redacted. ``flush()`` waits for the queue to be
written. Audit records never come this way: see ``parishkit.sync.audit``.

Retention (``logbook.retention``) keeps the log, the audit trail and the
database file within their limits; ``alerts()`` gives its standing
findings for the Dashboard (``logbook.health``).

``query`` reads the log and audit tables for the Logs and Audit pages
(filters, keyset pages, the tail and export chunks, in short reads);
``search`` turns the search box into a safe FTS5 query; ``export`` and
``views`` stream the exports and answer the tail.
"""

from .handler import ConsoleFilter, SyncLogHandler, context, redact
from .health import alerts
from .writer import flush

__all__ = ["ConsoleFilter", "SyncLogHandler", "alerts", "context", "flush", "redact"]
