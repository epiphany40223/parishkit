"""What a Family's own request waits for, and for how long (#3753).

Two waits, each with its own limit. Nothing here is used by background work,
an Admin page or a command: their waits stay as they were.

**The work lock.** Opening the form and Submit do all their work while holding
the one work-order lock, and wait for it first. ``FamilyWaits.transaction``
bounds only that wait. The lock is the first thing the transaction asks for, so
a request that is ended has read and written nothing: its form stays open, and
the same answers can be sent again. Once the lock is granted the limit is
gone, before any other statement, so a Submit that has begun saving is never
ended by it.

**A settings change.** For a moment while one is applied, every check of the
settings fails (``activation_hold``, #429). ``FamilyWaits.through_change`` runs
the request's step again until the change has finished. Between tries it holds
no transaction and no lock, since the change needs the work lock itself.

The numbers, against the others that a request meets:

- The page abandons a Submit after 60 seconds and must then say that it is
  uncertain (``ANSWER_MS``, family-v1.js, #3736); it gives the form's load as
  long, then offers Try again (#4005). The proxy gives up after 380
  seconds and the web server after 370 (``RuntimeBudget``).
- One request waits at most ``LOCK_SECONDS`` for the lock over all its tries,
  and about ``CHANGE_SECONDS`` for a change: some 31 seconds. That leaves the
  page's limit about 29 for the work itself, which takes 1 to 2. Once a web
  thread has the request, the server so answers first, with a definite
  "nothing was saved". Time spent queued for a thread comes on top.
- Ten Submits in one second during a large send make the last wait about 13
  seconds (an estimate), so ``LOCK_SECONDS`` ends no wait of a normal busy day.
- A change takes about 1 second, and 2 to 4 during a send (an estimate).

A waiting request keeps its web thread. The lock's limit does not keep threads
free: one long holder can still fill all 16 (2 processes of 8), but each comes
back after 25 seconds. The wait for a change is held to ``CHANGE_PLACES`` in
each process, and to half its threads. A Family that finds no place is told at
once to try again. With 100 Families in a change of 4 seconds, up to 8 wait and
get through; at about one request a second nearly all do (estimates).

A change that lasts longer than ``CHANGE_SECONDS`` costs most Families that wait
and then the same refusal. That is better than refusing at once, since a change
is usually over in 2 to 4 seconds.
"""

import logging
from contextlib import contextmanager, suppress
from threading import BoundedSemaphore, Lock
from time import monotonic

from django.db import connection

from .accounts.authority import AuthorityChanging
from .activation_hold import TIMEOUT_NAME, wait_out_activation
from .campaigns.work_locks import work_transaction
from .observability import Event, emit

LOCK_SECONDS = 25
CHANGE_SECONDS = 5
CHANGE_PLACES = 4
# A try after a change always gets this long for the lock, even when the
# first try used up nearly all of LOCK_SECONDS.
LEAST_LOCK_SECONDS = 1
# At most one durable entry in this long from one web process; it carries the
# count of the waits ended since the one before.
RECORD_SECONDS = 60
# How long a refused Family's answer may wait for that entry's write.
RECORD_WRITE_SECONDS = 2

_places = BoundedSemaphore(CHANGE_PLACES)


def limit_places(web_threads):
    """At web startup: at most half of this process's threads wait for a change."""
    global _places
    _places = BoundedSemaphore(max(1, min(CHANGE_PLACES, web_threads // 2)))


class _Ended:
    """This process's ended lock waits, for the durable entry's pace."""

    def __init__(self):
        self.lock = Lock()
        self.count = 0
        self.recorded = None

    def due(self):
        """Count one; the count to record now, or None while it is too soon."""
        with self.lock:
            self.count += 1
            now = monotonic()
            if self.recorded is not None and now - self.recorded < RECORD_SECONDS:
                return None
            count, self.count, self.recorded = self.count, 0, now
            return count


_ended = _Ended()


class FamilyWaits:
    """The waits of one request; ``lock`` names its lock limit in the log."""

    def __init__(self, lock=None):
        self.lock = lock
        self.waited = 0.0

    @contextmanager
    def transaction(self):
        """``work_transaction``, giving up on the lock at this request's limit.

        Raises ``work_locks.WorkOrderBusy`` with nothing read or written.
        """
        limit = max(LEAST_LOCK_SECONDS, LOCK_SECONDS - self.waited)
        started = monotonic()
        with work_transaction(wait_seconds=limit):
            self.waited += monotonic() - started
            yield

    def through_change(self, step):
        """``step()``, run again while a settings change is being applied.

        ``step`` must be safe to repeat: it finishes, or raises with its own
        transaction rolled back. ``AuthorityChanging`` leaves here when the
        change outlasts CHANGE_SECONDS or every place is taken. A place is kept
        until the last try has ended, its own wait for the work lock included.
        """
        places = _places
        try:
            return step()
        except AuthorityChanging:
            # In a caller's transaction, waiting would hold its locks.
            if connection.in_atomic_block:
                raise
            if not places.acquire(blocking=False):
                # Not a wait that ran out, but the same line with no wait, so
                # that the log shows why the Family was refused.
                emit(
                    Event.TASK_TIMED_OUT,
                    level=logging.WARNING,
                    timeout=TIMEOUT_NAME,
                    limit_seconds=0,
                    elapsed_seconds=0,
                )
                raise
        try:
            return wait_out_activation(step, limit=CHANGE_SECONDS, durable=False)
        finally:
            places.release()

    def record_ended(self, error):
        """Log a ``WorkOrderBusy``: what was ended, its limit and its wait.

        Each has its WARNING line in the process log. System logs gets at most
        one WARNING a minute from each process, with their count, so ten at
        once neither flood it nor wait for each other's write. A WARNING opens
        no incident and sends no alert, and nothing here names a Family.
        Called after the transaction has rolled back. Never raises: an entry
        that cannot be written must not cost the Family its answer.
        """
        with suppress(Exception):
            self._record(round(error.limit), round(error.elapsed))

    def _record(self, limit, elapsed):
        """The line, then the durable entry when one is due."""
        from .audit.timeouts import record_timeout_within

        facts = {"limit_seconds": limit, "elapsed_seconds": elapsed}
        emit(Event.TASK_TIMED_OUT, level=logging.WARNING, timeout=self.lock, **facts)
        count = _ended.due()
        if count is not None:
            record_timeout_within(
                RECORD_WRITE_SECONDS,
                Event.TASK_TIMED_OUT,
                what="lock_timeout",
                level="WARNING",
                count=count,
                process_log=False,
                **facts,
            )
