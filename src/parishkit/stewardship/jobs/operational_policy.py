"""Deterministic incident transitions; database ownership supplies the clock/lock.

Notification decisions mean durable occurrence allocation, not provider success.
An owning transaction must persist the returned state and occurrence together.
Do not use process-local state for deduplication or caller time for admission.
"""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from .operational_content import AlertPhase, IncidentKind, IncidentLevel

MAX_OCCURRENCES = 9_223_372_036_854_775_807
# The longest gap between repeated notices of one open episode (#2986): a day.
MAX_REPEAT_SECONDS = 86_400
# Nothing can prove that these are over, so six hours without a new failure end
# them, silently (#3766, decided 2026-12-27): the next failure alerts at once.
# The state and notice triggers hold the same list and the same six hours.
QUIET_KINDS = (
    IncidentKind.TASK_FAILED,
    IncidentKind.STORAGE_INTEGRITY,
    IncidentKind.SYSTEM_FAILURE,
    IncidentKind.RETRY_REFUSAL_UNRECORDED,
)
QUIET = timedelta(hours=6)
# The kinds nothing observes again by itself: each observation is one failure,
# taken in from its log entry. One that falls in the pause between repeats is
# told when the pause is over (``reminder_due``). The other kinds are observed
# again while they last, or have a rule of their own (mail_health).
TOLD_LATER_KINDS = (
    *QUIET_KINDS,
    IncidentKind.BACKUP_KEY_UNUSABLE,
    IncidentKind.PRODUCTION_CLEANUP_FAILED,
    IncidentKind.FAMILY_SUBMIT_FAILED,
)


def _utc(value):
    """Accept equivalent database UTC objects without inferring a missing zone."""
    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError("Incident transitions require a UTC instant.")
    return value.astimezone(UTC)


@dataclass(frozen=True)
class IncidentPolicy:
    """Bounded configuration defaults; active state never lives in this policy.

    Two kinds have rules of their own in the triggers alone, which this module
    does not model: ``backup_key_changed`` is told once (#2637), and so is
    ``families_lost``, as a WARNING, when it opens (#4052).
    """

    suppression_seconds: int = 900
    escalation_seconds: int = 900
    source_stale_seconds: int = 1800

    def __post_init__(self):
        """Prevent zero-delay notification storms and unbounded escalation delays."""
        if any(
            type(value) is not int or not 60 <= value <= 86400
            for value in (
                self.suppression_seconds,
                self.escalation_seconds,
                self.source_stale_seconds,
            )
        ):
            raise ValueError("Operational incident windows must be 60–86,400 seconds.")


@dataclass(frozen=True)
class IncidentState:
    """A non-personal episode snapshot, detached from any ORM instance or recipient."""

    level: IncidentLevel
    first_seen: datetime
    last_seen: datetime
    occurrences: int
    last_notice_at: datetime | None = None
    resolved_at: datetime | None = None

    def __post_init__(self):
        """Reject inconsistent restored/current state before deciding any new effect."""
        if (
            not isinstance(self.level, IncidentLevel)
            or type(self.occurrences) is not int
            or not 1 <= self.occurrences <= MAX_OCCURRENCES
        ):
            raise ValueError("Invalid operational incident state.")
        for name in ("first_seen", "last_seen", "last_notice_at", "resolved_at"):
            value = getattr(self, name)
            if value is not None or name in {"first_seen", "last_seen"}:
                object.__setattr__(self, name, _utc(value))
        # An open episode's last notice may follow its last observation: a
        # failure in the pause between repeats is told later (reminder_due).
        end = self.resolved_at
        if (
            self.first_seen > self.last_seen
            or (end is not None and self.last_seen > end)
            or (
                self.last_notice_at is not None
                and not self.first_seen
                <= self.last_notice_at
                <= (end or self.last_notice_at)
            )
            or (self.level is IncidentLevel.CRITICAL and self.last_notice_at is None)
            or (self.level is IncidentLevel.WARNING and self.last_notice_at is not None)
        ):
            raise ValueError("Invalid operational incident ordering.")


@dataclass(frozen=True)
class IncidentDecision:
    """The database owner must persist state and any notification as one effect."""

    state: IncidentState
    notification: AlertPhase | None


def repeat_gap(current, policy):
    """Return how long after its last notice an open CRITICAL episode repeats.

    Repeats back off (#2986): the gap is the episode's age at its last notice,
    never less than the suppression window nor more than a day. With the
    15-minute default, repeats go out 15 m, 30 m, 1 h, 2 h, 4 h, 8 h, 16 h and
    32 h after the episode opened, then once a day. The database's episode state
    trigger (``stewardship_ops_incident_state_v1``) makes the same decision.
    """
    return min(
        timedelta(seconds=MAX_REPEAT_SECONDS),
        max(
            timedelta(seconds=policy.suppression_seconds),
            current.last_notice_at - current.first_seen,
        ),
    )


def reminder_due(incident, instant):
    """Whether an open episode has a failure to tell that no notice told yet.

    Such a failure came in the pause after a notice. It is told once the pause
    (``repeat_gap``) is over or, for a kind that ends by quiet, just before it
    ends, whichever comes first. That is one notice for the pause, however many
    failures it held. The pause is a day at most, so a failure two days old was
    missed in a long stop, or is from before this rule: it is not told as news.

    ``incident`` is a stored episode of a kind in ``TOLD_LATER_KINDS``. The
    state trigger refuses a reminder that is not due by the same two times.
    """
    told, seen = incident.last_notice_at, incident.last_seen
    if told is None or not told < seen <= instant:
        return False
    if instant - seen > 2 * timedelta(seconds=MAX_REPEAT_SECONDS):
        return False
    # The episode pins its own suppression window, all the gap reads of a policy.
    return instant - told >= repeat_gap(incident, incident) or (
        incident.kind in QUIET_KINDS and instant - seen >= QUIET
    )


def _repeat_due(current, instant, policy, holding_notice_at):
    """Whether a CRITICAL episode's repeat is due and not held.

    It is due once its gap has passed since its last notice, and held while
    ``holding_notice_at`` (see ``observe_incident``) falls within that gap.
    """
    gap = repeat_gap(current, policy)
    held = holding_notice_at is not None and _utc(holding_notice_at) > instant - gap
    return instant - current.last_notice_at >= gap and not held


def observe_incident(current, level, instant, policy, *, holding_notice_at=None):
    """Count a new observation and decide initial, escalated or suppressed notice.

    Escalation bypasses repeat suppression; continued WARNING observations may
    not downgrade an already critical episode. Repeats back off (``repeat_gap``).
    ``holding_notice_at`` is the last notice time of an open episode whose own
    notices stand in for this one's repeats, or None. A due repeat, never an
    opening or escalation, is withheld while that notice falls within the
    repeat gap before this observation, so each gap still carries a reminder
    from one of the two. The
    database applies the equivalent hold in SQL to overdue parish data
    (``source_stale``), given the last notice of an open
    ``source_refresh_failed`` episode, so one cause sends one stream of
    reminders (#2986). A recovered condition gets a new episode rather than
    reopening resolved history. The storage owner supplies None only after
    proving no active episode exists under its deduplication lock.
    """
    instant = _utc(instant)
    if not isinstance(level, IncidentLevel) or not isinstance(policy, IncidentPolicy):
        raise TypeError("Typed incident severity and policy are required.")
    if current is None:
        critical = level is IncidentLevel.CRITICAL
        return IncidentDecision(
            IncidentState(level, instant, instant, 1, instant if critical else None),
            AlertPhase.OPENED if critical else None,
        )
    if not isinstance(current, IncidentState):
        raise TypeError("Typed incident state is required.")
    if current.resolved_at is not None:
        raise ValueError("Incident observations require a current ordered episode.")
    # A clock that was put back holds the episode still (the state trigger too).
    instant = max(instant, current.last_seen)
    critical = (
        current.level is IncidentLevel.CRITICAL
        or level is IncidentLevel.CRITICAL
        or instant - current.first_seen >= timedelta(seconds=policy.escalation_seconds)
    )
    notification = None
    if critical:
        if current.level is IncidentLevel.WARNING:
            notification = AlertPhase.ESCALATED
        elif _repeat_due(current, instant, policy, holding_notice_at):
            notification = AlertPhase.REPEATED
    state = replace(
        current,
        level=IncidentLevel.CRITICAL if critical else IncidentLevel.WARNING,
        last_seen=instant,
        occurrences=min(MAX_OCCURRENCES, current.occurrences + 1),
        last_notice_at=instant if notification is not None else current.last_notice_at,
    )
    return IncidentDecision(state, notification)


def resolve_incident(current, instant):
    """Emit one recovery only for a previously notified episode; repeats do nothing."""
    instant = _utc(instant)
    if not isinstance(current, IncidentState):
        raise TypeError("Typed incident state is required.")
    if current.resolved_at is not None:
        return IncidentDecision(current, None)
    instant = max(instant, current.last_seen)
    notified = current.last_notice_at is not None
    return IncidentDecision(
        replace(
            current,
            resolved_at=instant,
            last_notice_at=instant if notified else None,
        ),
        AlertPhase.RESOLVED if notified else None,
    )
