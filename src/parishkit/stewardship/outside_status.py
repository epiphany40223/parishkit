"""What ``/status`` tells an outside monitor: ok or not ok (#3764).

Alerts are made by a task that the scheduler queues and the worker runs, so
neither can tell of its own death; somebody outside has to ask. The rules, and
what each state answers and how fast, are in the operations spec, "Status for
an outside monitor". The answer never says which part failed. That is one line
in this process's log when a part stops, when a check hangs, or when all is
well again, never one for each ask.

One asker at a time (``HealthProbe``): the last answer serves everyone else, so
no number of callers costs more than one short database connection for each web
process every ``TTL_SECONDS``. A check only reads, but for one short-lived
Valkey key that it sets while the disk is nearly full, and deletes once it has
room (``DISK_KEY``).
"""

import logging
from math import ceil
from threading import Lock
from time import monotonic

from .disk_space import CLEAR_BY, NEARLY_FULL, DiskSpace, disk_state
from .health_probe import HealthProbe
from .observability import (
    Event,
    FailureKind,
    debug_swallowed,
    emit,
    emit_failure,
)

# How long one asker waits for a new answer, how long an answer serves every
# caller, and how old the last one may be once a check has passed that wait.
WAIT_SECONDS = 3
TTL_SECONDS = 15
STALE_SECONDS = 60
# The read's own SQL limits.
STATEMENT_SECONDS = 2
LOCK_SECONDS = 1

# There while a web process found the disk nearly full in the last
# ``DISK_HOLD_SECONDS``. In Valkey, so that the web processes agree: each asks
# at its own times, and a monitor that hears now one, now the other would
# otherwise be told of a new failure again and again.
DISK_KEY = "stewardship:ops:v1:disk-nearly-full"
DISK_HOLD_SECONDS = 600

# What the log calls each part that can fail.
PARTS = {
    "database": FailureKind.STATUS_DATABASE,
    "valkey": FailureKind.STATUS_VALKEY,
    "worker": FailureKind.STATUS_WORKER,
    "scheduler": FailureKind.STATUS_SCHEDULER,
    "mail-dispatch": FailureKind.STATUS_MAIL_SENDER,
    "mail-halted": FailureKind.STATUS_MAIL_HALTED,
    "disk": FailureKind.STATUS_DISK,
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


def _disk_nearly_full(disk, client):
    """Whether the ``DiskSpace`` is nearly full, by System health's own limit.

    It stays so for ``DISK_HOLD_SECONDS`` after the last reading below the
    limit, unless the disk has ``CLEAR_BY`` more than the limit: space that
    moves about the limit then gives one failure, not many. A disk that could
    not be read is no evidence, so it begins and ends nothing. One without the
    database is not judged, since the site may well go on when it is full.

    ``client`` is None when Valkey does not answer; the reading then decides.
    """
    if disk.database_elsewhere:
        return False
    full = disk.state() == NEARLY_FULL
    roomy = (
        disk.free is not None
        and disk_state(disk.total, disk.free - CLEAR_BY) != NEARLY_FULL
    )
    if client is None:
        return full
    try:
        if full:
            client.set(DISK_KEY, 1, ex=DISK_HOLD_SECONDS)
        elif roomy:
            # Else a later reading nearer the limit, or none, would find it.
            client.delete(DISK_KEY)
        else:
            return client.exists(DISK_KEY) == 1
    except Exception:
        debug_swallowed("The disk's last state could not be kept or read.")
    return full


def failing_parts(client, disk=DiskSpace):
    """Each part that keeps the site from its work, with its log details.

    With no answer from the database nothing is known of the services, so only
    the database is named. ``client`` is web's own Valkey connection, and
    ``disk`` gives the ``DiskSpace``, by default one that is not known.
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
    if _disk_nearly_full(disk(), None if "valkey" in failing else client):
        failing["disk"] = {}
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

    def ok(self, client, disk=DiskSpace):
        """Whether the site can do its work, by the last check (``HealthProbe``)."""
        answer = self.probe.read(lambda: self._observe(client, disk), unavailable=False)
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

    def _observe(self, client, disk=DiskSpace):
        """Check every part, on the probe's one thread and its own connection."""
        from django.db import connections

        try:
            failing = failing_parts(client, disk)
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
