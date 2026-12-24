"""What ``/status`` tells an outside monitor: ok or not ok (#3764).

Alerts are made by a task that the scheduler queues and the worker runs, so
neither can tell of its own death; somebody outside has to ask. The rules, and
what each state answers and how fast, are in the operations spec, "Status for
an outside monitor". The answer never says which part failed. That is one line
in this process's log when a part stops, when a check hangs, or when all is
well again, never one for each ask.

Reading only, and one asker at a time (``HealthProbe``): the last answer serves
everyone else, so no number of callers costs more than one short database
connection for each web process every ``TTL_SECONDS``.
"""

import logging
from math import ceil
from threading import Lock
from time import monotonic

from .health_probe import HealthProbe
from .observability import Event, FailureKind, emit, emit_failure

# How long one asker waits for a new answer, how long an answer serves every
# caller, and how old the last one may be once a check has passed that wait.
WAIT_SECONDS = 3
TTL_SECONDS = 15
STALE_SECONDS = 60
# The read's own SQL limits.
STATEMENT_SECONDS = 2
LOCK_SECONDS = 1

# What the log calls each part that can fail.
PARTS = {
    "database": FailureKind.STATUS_DATABASE,
    "valkey": FailureKind.STATUS_VALKEY,
    "worker": FailureKind.STATUS_WORKER,
    "scheduler": FailureKind.STATUS_SCHEDULER,
    "mail-dispatch": FailureKind.STATUS_MAIL_SENDER,
    "mail-halted": FailureKind.STATUS_MAIL_HALTED,
}
# Not a part, but logged like one: a check that passed WAIT_SECONDS.
HUNG = "hung"


def _failing_services():
    """The background services that System health shows as not running, and a
    halted mail sender while Families' emails are due.

    A halt ends only when a person acts. In Testing, or between campaigns, it
    would otherwise alarm day and night with no email due.
    """
    from django.db import connection

    from .accounts.runtime_models import SystemConfiguration
    from .accounts.sessions import database_now
    from .jobs.service_status_models import ServiceStatus
    from .system_health import BACKGROUND_SERVICES, failing_services

    with connection.cursor() as cursor:
        cursor.execute(f"SET statement_timeout='{STATEMENT_SECONDS}s'")
        cursor.execute(f"SET lock_timeout='{LOCK_SECONDS}s'")
    rows = ServiceStatus.objects.filter(service__in=BACKGROUND_SERVICES).values()
    failing = failing_services(list(rows), database_now())
    if (
        "mail-halted" in failing
        and not SystemConfiguration.objects.filter(
            mode="production", current_campaign__state__in=("scheduled", "active")
        ).exists()
    ):
        return tuple(name for name in failing if name != "mail-halted")
    return failing


def _timing(error, started):
    """How long a failed check took and, if a SQL limit stopped it, which one."""
    from .jobs.broker import sql_timeout_kind

    detail = {"elapsed_seconds": max(1, ceil(monotonic() - started))}
    kind = sql_timeout_kind(error)
    if kind in {"statement_timeout", "lock_timeout"}:
        limit = STATEMENT_SECONDS if kind == "statement_timeout" else LOCK_SECONDS
        detail |= {"timeout": kind, "limit_seconds": limit}
    return detail


def failing_parts(client):
    """Each part that keeps the site from its work, with its log details.

    With no answer from the database nothing is known of the services, so only
    the database is named. ``client`` is web's own Valkey connection.
    """
    failing = {}
    started = monotonic()
    try:
        failing.update((service, {}) for service in _failing_services())
    except Exception as error:
        failing["database"] = _timing(error, started)
    started = monotonic()
    try:
        if client.ping() is not True:
            raise ValueError("Valkey did not answer.")
    except Exception as error:
        failing["valkey"] = _timing(error, started)
    return failing


class OutsideStatus:
    """One web process's answer, and what it last logged about it."""

    def __init__(self):
        """Nothing is known, so nothing is ok, until the first ask."""
        self.probe = HealthProbe(
            timeout=WAIT_SECONDS, ttl=TTL_SECONDS, stale=STALE_SECONDS
        )
        # What was last logged. A check's own thread and an asker's both log.
        self.failing = frozenset()
        self.lock = Lock()

    def ok(self, client):
        """Whether the site can do its work, by the last check (``HealthProbe``)."""
        answer = self.probe.read(lambda: self._observe(client), unavailable=False)
        elapsed = self.probe.overdue()
        if elapsed is not None:
            self._hung(elapsed)
        return answer

    def _hung(self, elapsed):
        """Log a check that passed its time, once until all is well again.

        Such a check has no result to log, perhaps never: PostgreSQL stuck on
        a dead disk ends no statement at its limit (PS-R-014).
        """
        with self.lock:
            if HUNG in self.failing:
                return
            self.failing |= {HUNG}
            emit(
                Event.REQUEST_COMPLETED,
                level=logging.ERROR,
                failure_kind=FailureKind.STATUS_HUNG,
                limit_seconds=WAIT_SECONDS,
                elapsed_seconds=ceil(elapsed),
            )

    def _observe(self, client):
        """Check every part, on the probe's one thread and its own connection."""
        from django.db import connections

        try:
            failing = failing_parts(client)
        finally:
            try:
                connections.close_all()
            except Exception as error:
                # The answer stands, whatever closing the connection did.
                emit_failure(
                    error, event=Event.REQUEST_COMPLETED, level=logging.WARNING
                )
        self._log(failing)
        return not failing

    def _log(self, failing):
        """One line for each part that has stopped since, or that all is well."""
        with self.lock:
            for part in failing.keys() - self.failing:
                emit(
                    Event.REQUEST_COMPLETED,
                    level=logging.ERROR,
                    failure_kind=PARTS[part],
                    **failing[part],
                )
            if self.failing and not failing:
                emit(Event.REQUEST_COMPLETED, failure_kind=FailureKind.STATUS_OK_AGAIN)
            hung = self.failing & {HUNG} if failing else frozenset()
            self.failing = frozenset(failing) | hung
