"""Bounded single-flight observations keep monitoring off request worker threads."""

from threading import Lock, Thread
from time import monotonic


class HealthProbe:
    """Cache one observation; even a permanently hung probe owns at most one thread.

    Only the caller starting a refresh waits, for at most the explicit deadline.
    Other callers receive the last fresh observation or an unavailable result.
    This bounds response latency even when filesystem or network IO cannot be
    cancelled. Results never authorize application work or replace its admission.

    With ``stale``, many callers at once are not told of an outage nobody saw.
    While a refresh is within its deadline, the others get the last observation
    however old it is, or wait with it when there is none yet, which happens
    once in a process's life. Past the deadline, the last observation answers
    only while it is less than ``stale`` old: a refresh that hangs is a failure.
    """

    def __init__(self, *, timeout=2, ttl=3, stale=0):
        self.timeout, self.ttl, self.stale = timeout, ttl, stale
        self.lock, self.running = Lock(), False
        self.value, self.completed = None, float("-inf")
        # The refresh now running, and when it began.
        self.thread, self.began = None, float("-inf")

    def read(self, probe, *, unavailable):
        """Return a recent value or start just one bounded-wait refresh."""
        with self.lock:
            now = monotonic()
            if now - self.completed < self.ttl:
                return self.value
            if self.running:
                first = self.stale and self.completed == float("-inf")
                wait = self.began + self.timeout - now if first else 0
                if wait <= 0:
                    return self._last(unavailable)
            else:
                thread = Thread(
                    target=self._run, args=(probe, unavailable), daemon=True
                )
                try:
                    thread.start()
                except Exception:
                    return unavailable
                self.thread, self.began, self.running = thread, now, True
                wait = self.timeout
            thread = self.thread
        thread.join(wait)
        with self.lock:
            return self.value if not self.running else self._last(unavailable)

    def _last(self, unavailable):
        """The last observation while ``stale`` allows it; the caller holds the lock."""
        now = monotonic()
        if not self.stale or self.completed == float("-inf"):
            return unavailable
        in_time = self.running and now - self.began < self.timeout
        return (
            self.value if in_time or now - self.completed < self.stale else unavailable
        )

    def overdue(self):
        """How long the running refresh has taken once past its deadline, else None."""
        with self.lock:
            elapsed = monotonic() - self.began
            return elapsed if self.running and elapsed >= self.timeout else None

    def cached(self, *, unavailable=None):
        """Read only fresh evidence without starting or waiting for another probe."""
        with self.lock:
            return (
                self.value if monotonic() - self.completed < self.ttl else unavailable
            )

    def _run(self, probe, unavailable):
        """Do not retain exception objects or private values in failed observations."""
        try:
            value = probe()
        except Exception:
            value = unavailable
        with self.lock:
            self.value, self.completed, self.running = value, monotonic(), False
