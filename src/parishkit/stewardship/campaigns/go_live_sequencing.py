"""Go-live sequencing: attempts and the refresh hold (#462, #205).

Between Start go-live and Confirm Production the system runs the steps the
Administrator used to time by hand against the quarter-hour ParishSoft
refreshes (see docs/specs/stewardship/background-processing/spec.md, "Go-live
sequencing" and "Refreshes wait for go-live").

**Attempts.** Start go-live, and each later Refresh and check again, begin
an *attempt*, numbered from 1 within the transition request. An attempt is
nothing but its full refresh: an ordinary manual refresh command whose id is
``uuid5(request id, "refresh:<n>")``. So attempts need no table of their own:
attempt ``n`` exists exactly when that command row does, and it began when the
command was recorded. The caller names the number it expects to begin
(``begin_attempt``), so a second click after the first committed is a replay,
never attempt ``n + 1``.

**Hold end.** From an attempt's start, scheduled refreshes wait until its
hold end (``hold_end``): ``REFRESH_HOLD`` after the later of the attempt's
refresh promoting and cleanup completing, but never later than
``ATTEMPT_CAP`` after the attempt began. The attempt's refresh is the first
full refresh that started at or after the attempt began; a later full
refresh (a manual one, say) does not restart the clock. Activation or
cancellation of the request ends the hold at once.

**Family links.** Go-live prepares, replaces and discards no link (#205):
the Testing draft's links are made by the population run itself
(``family_identity.reconcile_families``), so a go-live started before the
draft has links gets them from its own attempt's refresh. The Go live
page's Check Family links stage only checks that every Family has one, and
the scheduler runs no go-live producer.

Nothing here does anything without an open go-live request with at least one
attempt in Testing mode; a deployment whose campaign is live in Production
has no open request, so the refresh hold is idle there.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid5

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.storage import StaleRecordError

from .production_models import ProductionTransitionEvent, ProductionTransitionRequest
from .production_states import GATE_OWNING_PRODUCTION_STATES

# Scheduled refreshes wait this long after the attempt's refresh promoted
# (or cleanup completed, whichever is later) ...
REFRESH_HOLD = timedelta(minutes=60)
# ... and never longer than this after the attempt began.
ATTEMPT_CAP = timedelta(hours=3)
# The request states that own the go-live gate.
OPEN_STATES = frozenset(state.value for state in GATE_OWNING_PRODUCTION_STATES)
# Whether a go-live might hold refreshes, as one column for a page's own
# statement (#3793): the current Testing campaign has an open request. Only
# ``current_hold`` decides that they are held; while this is false it would
# say no, so the page need not ask and pays for no query.
MAY_HOLD_SQL = (
    "SELECT EXISTS(SELECT 1 FROM stewardship_system_configuration c "
    "JOIN stewardship_production_request p ON p.campaign_id=c.current_campaign_id "
    "WHERE c.mode='testing' AND p.state IN ("
    + ",".join(f"'{state}'" for state in sorted(OPEN_STATES))
    + "))"
)


def refresh_command_id(request_id, number):
    """The refresh command id of attempt ``number`` of ``request_id``."""
    return uuid5(request_id, f"refresh:{number}")


def hold_end(started_at, *, promoted_at=None, cleanup_at=None, ended_at=None):
    """When scheduled refreshes resume for an attempt begun at ``started_at``.

    ``REFRESH_HOLD`` after the later of the refresh's promotion and cleanup's
    completion, once both have happened; never later than ``ATTEMPT_CAP``
    after the start; and at once when the request ended (``ended_at``).
    Never before the start.
    """
    end = started_at + ATTEMPT_CAP
    if promoted_at is not None and cleanup_at is not None:
        end = min(end, max(promoted_at, cleanup_at) + REFRESH_HOLD)
    if ended_at is not None:
        end = min(end, ended_at)
    return max(end, started_at)


def shift(overdue, holds):
    """Move ``overdue`` past every hold window it falls in, to a fixed point.

    ``holds`` are ``(start, end)`` windows. A slot due inside one counts from
    its end; if that end lies inside another (overlapping attempts), from
    that one's end, and so on, so the alarm never sounds while refreshes are
    still held. Each move is strictly later, so this ends.
    """
    if overdue is None:
        return None
    moved = True
    while moved:
        moved = False
        for start, end in holds:
            if start <= overdue < end:
                overdue, moved = end, True
    return overdue


@dataclass(frozen=True)
class Attempt:
    """One go-live attempt: its number, start, refresh promotion and hold end.

    ``promoted_at`` is when the attempt's refresh (the first full refresh
    that started at or after ``started_at``) promoted, None while it has not;
    ``hold_end`` is when scheduled refreshes resume.
    """

    number: int
    started_at: datetime
    promoted_at: datetime | None
    hold_end: datetime

    def holds(self, instant):
        """Whether scheduled refreshes wait at ``instant``."""
        return self.started_at <= instant < self.hold_end


def _promoted_after(started_at):
    """When the first full refresh that started at or after ``started_at`` promoted."""
    from parishkit.stewardship.source.snapshot_models import SourceSnapshot

    return (
        SourceSnapshot.objects.filter(
            kind="full", started_at__gte=started_at, promoted_at__isnull=False
        )
        .order_by("started_at", "promoted_at")
        .values_list("promoted_at", flat=True)
        .first()
    )


def attempts(request):
    """Every attempt of ``request``, oldest first.

    Attempt ``n`` exists while its refresh command does; numbering has no
    gaps, because ``begin_attempt`` begins only the next number.
    """
    from parishkit.stewardship.source.refresh_models import SourceRefreshCommand

    cleanup_at = (
        ProductionTransitionEvent.objects.filter(request=request, action="complete")
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    ended_at = request.updated_at if request.state not in OPEN_STATES else None
    found, number = [], 1
    while True:
        started = (
            SourceRefreshCommand.objects.filter(
                pk=refresh_command_id(request.pk, number)
            )
            .values_list("created_at", flat=True)
            .first()
        )
        if started is None:
            return tuple(found)
        promoted = _promoted_after(started)
        end = hold_end(
            started, promoted_at=promoted, cleanup_at=cleanup_at, ended_at=ended_at
        )
        found.append(Attempt(number, started, promoted, end))
        number += 1


def latest_request():
    """The newest go-live request of the current campaign, or None.

    Its state may be terminal: the data-age alarm still measures from an
    activated or cancelled request's hold ends.
    """
    current = SystemConfiguration.objects.values_list(
        "current_campaign_id", flat=True
    ).first()
    if current is None:
        return None
    return (
        ProductionTransitionRequest.objects.filter(campaign_id=current)
        .order_by("-created_at", "-id")
        .first()
    )


def open_request():
    """The current campaign's go-live request while it owns the gate, or None.

    Only in Testing mode: a deployment in Production has no go-live in
    progress, whatever its request history.
    """
    if SystemConfiguration.objects.values_list("mode", flat=True).first() != "testing":
        return None
    request = latest_request()
    return request if request is not None and request.state in OPEN_STATES else None


def current_attempt(request):
    """The latest attempt of ``request``, or None before Start queued one."""
    found = attempts(request) if request is not None else ()
    return found[-1] if found else None


def current_hold(instant):
    """The hold on scheduled refreshes at ``instant``: ``(since, until)``, or None.

    On only while the current Testing campaign's request owns the go-live
    gate and the current attempt's hold end has not passed. ``until`` is that
    hold end: before both the refresh and cleanup finished it is the
    attempt's cap, so it can only move earlier. ``since`` is when refreshes
    began to be held without a break: an attempt begun before the last one's
    hold ended carries that hold on.
    """
    request = open_request()
    found = attempts(request) if request is not None else ()
    if not found or not found[-1].holds(instant):
        return None
    since = found[-1].started_at
    for earlier in reversed(found[:-1]):
        if earlier.hold_end < since:
            break
        since = earlier.started_at
    return since, found[-1].hold_end


def refreshes_held(instant):
    """Whether a go-live holds scheduled refreshes at ``instant``.

    Read with no lock, before the refresh producer joins the work order.
    """
    return current_hold(instant) is not None


def held_until(overdue):
    """Where go-live holds move the data-age alarm's overdue point.

    A scheduled full slot that fell due while an attempt held refreshes
    counts again only from that hold's end (chained through overlapping
    attempts, ``shift``), with the usual lateness margin measured from
    there. Only the latest request's attempts count: an earlier go-live's
    holds have long ended, and newer full refreshes have moved the overdue
    point past them.
    """
    if overdue is None:
        return None
    request = latest_request()
    holds = [
        (attempt.started_at, attempt.hold_end)
        for attempt in (attempts(request) if request is not None else ())
    ]
    return shift(overdue, holds)


def last_hold_end(instant):
    """The latest go-live hold end at or before ``instant``, or None.

    The connection line measures its "not checked" gap from here as well as
    from the last success, so it does not flash after a hold ends before the
    first refresh after it has run.
    """
    request = latest_request()
    ends = [
        attempt.hold_end
        for attempt in (attempts(request) if request is not None else ())
        if attempt.hold_end <= instant
    ]
    return max(ends, default=None)


def begin_attempt(request, *, number, actor_id, correlation_id, authorize):
    """Queue attempt ``number``'s full refresh as ``actor_id``; return the number.

    For the web's Start go-live and Refresh and check again, which hold
    their own admission (``authorize``, as ``request_refresh`` takes it) and
    pass the number the page offered. A replay of the attempt already begun
    returns it; any other number than the next is refused, so a second
    click after the first committed never begins another attempt. A replay
    returns without calling ``authorize`` and changes nothing; the caller's
    own admission still ran for the click. The
    refresh is an ordinary manual request, so it coalesces with a full load
    already waiting, as any manual refresh does.
    """
    from parishkit.stewardship.source.requests import request_refresh

    if type(number) is not int or number < 1:
        raise ValueError("An attempt number starts at 1.")
    begun = len(attempts(request))
    if begun == number:
        return number
    if begun != number - 1:
        raise StaleRecordError("This go-live attempt was already begun or moved on.")
    request_refresh(
        command_id=refresh_command_id(request.pk, number),
        cause="manual",
        actor_id=actor_id,
        correlation_id=correlation_id,
        authorize=authorize,
    )
    return number
