"""How many sign-ins may wait for Google at one time in a web process (#4109).

A sign-in asks Google twice from within its web request: for its token, then
for the certificates. Each wait keeps a web thread, which Families use too (2
processes of 8). If Google hangs, a request lasts at least 5 seconds, and
longer when Google's name has several addresses, each tried for as long, or
when an answer trickles in. Without a limit, 16 sign-ins would hold every
thread.

- At most ``PLACES`` requests of a process are with Google, and at most half of
  its threads, however long Google takes.
- The next one waits up to ``WAIT_SECONDS`` for a place, then ends as a
  sign-in that failed at Google does: its state is used up, it counts against
  nobody's network, and the person starts again.

The short wait is for a room of leaders who press together while Google is
well. With the default 8 threads at most 4 wait behind 4, and in order
of arrival each has its place within one request to Google, a fraction of a
second. Nobody is refused until those take over 2 seconds; without the wait
most of such a room would be. While Google hangs, the 20 callbacks that a
network's token bucket lets through at once keep the other threads for 2
seconds if both processes share them, and for about 8 if one gets them all.
"""

from collections import deque
from contextlib import contextmanager
from threading import Event, Lock
from time import monotonic

import requests

PLACES = 4
WAIT_SECONDS = 2
# At most one log line in this long from one web process.
LOG_SECONDS = 60


class Places:
    """A semaphore that serves in order of arrival.

    ``threading``'s own lets a thread that gives its place back take it again
    before the one it woke. With many sign-ins of two requests each, some then
    waited many times as long as Google took, and were refused.
    """

    def __init__(self, count):
        self.lock, self.free, self.queue = Lock(), count, deque()

    def acquire(self, timeout):
        """Whether a place came free in time; if so, ``release`` it."""
        with self.lock:
            if self.free:
                self.free -= 1
                return True
            turn = Event()
            self.queue.append(turn)
        try:
            turn.wait(timeout)
        except BaseException:
            # Nothing is known to raise here, but a place would be lost for good.
            if self._handed_over(turn):
                self.release()
            raise
        return self._handed_over(turn)

    def _handed_over(self, turn):
        """Whether ``turn`` got a place, if at the last moment; else it leaves."""
        with self.lock:
            if not turn.is_set():
                self.queue.remove(turn)
            return turn.is_set()

    def release(self):
        """Hand the place to whoever has waited longest, or free it."""
        with self.lock:
            if self.queue:
                self.queue.popleft().set()
            else:
                self.free += 1


_places = Places(PLACES)
_log_lock = Lock()
_logged = None


class GoogleBusy(requests.RequestException):
    """Too many sign-ins were waiting for Google, so this one didn't ask."""


def limit_google_places(web_threads):
    """At web startup: at most half of this process's threads are at Google."""
    global _places
    _places = Places(max(1, min(PLACES, web_threads // 2)))


@contextmanager
def google_place():
    """Hold a place for one request to Google; ``GoogleBusy`` if none comes free."""
    places = _places
    if not places.acquire(WAIT_SECONDS):
        raise GoogleBusy("Too many sign-ins are waiting for Google.")
    try:
        yield
    finally:
        places.release()


def busy_line_due():
    """Whether this process may log another ``GoogleBusy`` now."""
    global _logged
    with _log_lock:
        now = monotonic()
        if _logged is not None and now - _logged < LOG_SECONDS:
            return False
        _logged = now
        return True
