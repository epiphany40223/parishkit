"""Store an answer of the mail service although the database drops out (#4097).

An email is handed over once, and its answer is known only to the process that
sent it. If PostgreSQL restarts, or the connection breaks, while that answer is
being stored, the transaction is lost and the answer is not: this process still
holds it, so it waits a moment and stores it again. Nothing is sent again.

**How long.** ``WAIT_SECONDS`` from the first loss, one try a second. A restart
takes a few seconds. The wait fits what is left of every claim:

- A single email's lease (60 s, renewed every 20 s by its own thread) has about
  40 s left when a renewal first fails.
- A batch's lease (240 s) has at least 30 s left when its last helper has ended
  (``SEND_CUTOFF_SECONDS`` plus 30 s of helper), and nearly always minutes.
- The process's liveness probe allows 90 s: a helper's 30 s, this wait and one
  last connection attempt (5 s) stay under it.

**Who else may act.** The claim, not this wait, is the authority: every try
checks it in SQL. If it has run out, the try is refused and ends the wait.
Recovery never sends such an email; it marks it "Not sure it arrived". So
neither side can send it a second time.

**No lock is held while waiting.** Each try is a whole transaction of its own,
and the caller takes its control lock inside the try, so a Family's Submit, the
other mail process and this task's lease renewal go on.
"""

import logging
from time import monotonic, sleep

from django.db import connection

from parishkit.stewardship.observability import emit_failure

from .connection_reuse import drop_unusable

WAIT_SECONDS = 30
PAUSE_SECONDS = 1


def open_session():
    """This thread's working database session, opened now if there is none.

    Taken before a try, for ``session_lost`` after it.
    """
    drop_unusable()
    connection.ensure_connection()
    return connection.connection


def session_lost(session):
    """Whether the try that began on ``session`` failed because it ended.

    A refusal leaves the session as it is. A lost one is None by now, or
    already another one: Django opens it at the end of the lost transaction
    if the database is back by then. ``session`` is None if none could be
    opened.
    """
    drop_unusable()
    return session is None or connection.connection is not session


class Patience:
    """One wait for the database, shared by all tries to store some answers."""

    def __init__(self):
        """The time starts at the first loss, not here."""
        self.until = None

    def over(self):
        """Whether the wait has begun and leaves no time for another try."""
        return self.until is not None and monotonic() + PAUSE_SECONDS >= self.until

    def again(self, error):
        """Pause and return True if another try is worthwhile, else False."""
        if self.until is None:
            self.until = monotonic() + WAIT_SECONDS
            emit_failure(error, level=logging.WARNING)
        if self.over():
            return False
        sleep(PAUSE_SECONDS)
        return True


def store_outcome(store, patience=None):
    """Return ``store()``, called again while the database is away.

    ``store`` must be one transaction that checks the claim and the state it
    expects. Its own error is raised at once when the database is there, and
    when the wait is over. If a commit worked but its confirmation was lost,
    the next try is refused as already settled, and recovery finishes the task
    from what is stored.
    """
    patience = patience or Patience()
    while True:
        session = None
        try:
            # Also replaces one that ended while the email was sent (#365).
            session = open_session()
            return store()
        except Exception as error:
            if not session_lost(session) or not patience.again(error):
                raise
