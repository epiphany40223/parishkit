"""Tell the Administrators that the server's clock was set back (#4141).

The clock was ahead and is right now, or it was right and is wrong now. Either
way the Family form goes on (#4106), but work and email queued before the step
wait until the clock has caught up. While it is wrong, Google also refuses every
sign-in and can refuse email (#4066). Nothing here can tell the two apart, so the
words ask for a look at the server's time first.

The operational collector compares the clock, once a minute, with the time at which
the newest finished task ended. The collector itself ends a task every minute, so
that time is seldom more than a minute old, and it is in the database: a reboot,
which is when a wrong clock often shows, loses nothing. All times are UTC, so
summer time changes nothing.

One incident, ``clock_set_back``, opens when the clock is more than ``LIMIT`` behind,
and ends when it has caught up. In between it is not observed again, so one step
sends one alert. It has a kind of its own because an incident that was open before
the step stands still until the clock has caught up, and would hold this alert back.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from parishkit.logging import log_extra
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.observability import FailureKind

from .models import TaskRun
from .operational_content import IncidentKind, IncidentLevel
from .operational_models import OperationalIncident
from .operational_policy import IncidentPolicy
from .operational_storage import record_observation, record_recovery
from .ownership import database_now

LOG = logging.getLogger(__name__)

# Time synchronization corrects a clock by seconds at most, and after a shorter step
# the work goes on before anybody has read the alert.
LIMIT = timedelta(minutes=5)


@dataclass(frozen=True)
class ClockSetBack:
    """A step in view: when it was seen, by the clock as set, and ``until`` when
    the clock has caught up with the time from before it."""

    seen: datetime
    until: datetime

    @property
    def long(self):
        """Whether the wait is too long to be left alone."""
        return self.until - self.seen > timedelta(days=1)

    @property
    def minutes(self):
        """By about how many minutes the clock went back; up to two too few, by
        the time since the last task and until the check."""
        return round((self.until - self.seen).total_seconds() / 60)

    @property
    def amount(self):
        """The same as ``(number, unit)`` for a person: minutes below two hours,
        hours below two days, else days."""
        if self.minutes < 120:
            return self.minutes, "minutes"
        hours = round(self.minutes / 60)
        return (hours, "hours") if hours < 48 else (round(hours / 24), "days")


def _finished():
    """The finished tasks, as a query for the index ``task_terminal_updated``."""
    return TaskRun.objects.filter(state__in=("succeeded", "failed", "cancelled"))


def latest_time():
    """When the newest finished task ended, or None on a new site."""
    return (
        _finished().order_by("-updated_at").values_list("updated_at", flat=True).first()
    )


def finished_after(instant):
    """How many tasks ended at ``instant`` or later: none unless the clock went back."""
    return _finished().filter(updated_at__gte=instant).count()


def _behind():
    """How far the clock is behind the newest finished task; zero or less when not."""
    latest = latest_time()
    return timedelta(0) if latest is None else latest - database_now()


def _open():
    """The open episode, as a query."""
    return OperationalIncident.objects.filter(
        kind=IncidentKind.CLOCK_SET_BACK, resolved_at__isnull=True
    )


def needs_clock_observation():
    """Whether the clock was set back, or an open episode may need resolving."""
    return _behind() > LIMIT or _open().exists()


def observe_clock():
    """Open or end the ``clock_set_back`` incident.

    An open one is left alone until the clock has caught up. So a further step in
    that time sends no alert of its own; System health shows the new end.
    """
    require_work_order()
    behind = _behind()
    if _open().exists():
        if behind <= timedelta(0):
            record_recovery(IncidentKind.CLOCK_SET_BACK)
    elif behind > LIMIT:
        # The windows are never used: it opens CRITICAL and is observed once.
        record_observation(
            IncidentKind.CLOCK_SET_BACK,
            IncidentLevel.CRITICAL,
            policy=IncidentPolicy(),
        )
        LOG.warning(
            "The server's clock was set back.",
            extra=log_extra(
                {
                    "failure_kind": FailureKind.CLOCK_SET_BACK,
                    "elapsed_seconds": int(behind.total_seconds()),
                }
            ),
        )


def shown_step(first_seen, now):
    """The step to show for an incident open since ``first_seen``, else None.

    None in the minute until the collector ends an incident whose clock has caught
    up. After a further step ``first_seen`` can be still to come: then it is ``now``,
    so the amount shrinks until the clock has passed it. ``until`` stays right.
    """
    until = latest_time()
    if until is None or until <= now:
        return None
    return ClockSetBack(min(first_seen, now), until)
