"""Fast application-policy cases complement, not replace, durable ownership tests."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from parishkit.stewardship.jobs.operational_content import (
    AlertPhase,
    IncidentKind,
    IncidentLevel,
)
from parishkit.stewardship.jobs.operational_policy import (
    MAX_OCCURRENCES,
    QUIET_KINDS,
    TOLD_LATER_KINDS,
    IncidentPolicy,
    IncidentState,
    observe_incident,
    reminder_due,
    repeat_gap,
    resolve_incident,
)

START = datetime(2026, 9, 17, 12, tzinfo=UTC)
POLICY = IncidentPolicy()


def observation(current=None, level=IncidentLevel.CRITICAL, seconds=0):
    """Supply a deterministic clock at the boundary normally owned by PostgreSQL."""
    return observe_incident(current, level, START + timedelta(seconds=seconds), POLICY)


def test_critical_open_repeat_suppression_and_one_recovery():
    """Count suppressed observations while allocating only the permitted notices."""
    opened = observation()
    assert opened.notification is AlertPhase.OPENED
    assert opened.state.occurrences == 1
    suppressed = observation(opened.state, seconds=899)
    assert suppressed.notification is None
    assert suppressed.state.occurrences == 2
    repeated = observation(suppressed.state, seconds=900)
    assert repeated.notification is AlertPhase.REPEATED
    assert repeated.state.last_notice_at == START + timedelta(seconds=900)
    recovered = resolve_incident(repeated.state, START + timedelta(seconds=901))
    assert recovered.notification is AlertPhase.RESOLVED
    assert recovered.state.occurrences == 3
    again = resolve_incident(recovered.state, START + timedelta(seconds=902))
    assert again.state is recovered.state
    assert again.notification is None


def repeats(policy, *, hours, every=60):
    """Observe an open CRITICAL episode every ``every`` seconds; list repeat times.

    Each repeat is given as its offset from the opening, in minutes.
    """
    state = observe_incident(None, IncidentLevel.CRITICAL, START, policy).state
    sent = []
    for seconds in range(every, hours * 3600 + 1, every):
        result = observe_incident(
            state, IncidentLevel.CRITICAL, START + timedelta(seconds=seconds), policy
        )
        if result.notification is AlertPhase.REPEATED:
            sent.append(seconds // 60)
        state = result.state
    return sent


def test_repeats_back_off_to_once_a_day():
    """Repeats go out 15 m, 30 m, 1 h, 2 h, 4 h, 8 h, 16 h and 32 h after the
    opening, then once a day (#2986), not every 15 minutes."""
    assert repeats(POLICY, hours=90) == [
        15,
        30,
        60,
        120,
        240,
        480,
        960,
        1920,
        1920 + 1440,
        1920 + 2 * 1440,
    ]
    # Observed every minute, as the source health collector does: 5 repeats
    # in the first 4 hours (not 16) and 7 in 18 hours (not 72).
    assert len(repeats(POLICY, hours=4)) == 5
    assert len(repeats(POLICY, hours=18)) == 7


def test_the_first_repeat_gap_is_the_configured_suppression():
    """``suppression_seconds`` is the first gap and the least gap after it."""
    assert repeats(IncidentPolicy(suppression_seconds=3600), hours=18) == [
        60,
        120,
        240,
        480,
        960,
    ]
    assert repeats(IncidentPolicy(suppression_seconds=86400), hours=72) == [
        1440,
        2880,
        4320,
    ]


@pytest.mark.parametrize(
    "age,since,expected",
    [
        # (episode age at its last notice, time since it, notice due?)
        (0, 899, None),
        (0, 900, AlertPhase.REPEATED),
        (900, 899, None),
        (900, 900, AlertPhase.REPEATED),
        (7200, 7199, None),
        (7200, 7200, AlertPhase.REPEATED),
        (57600, 57599, None),
        (57600, 57600, AlertPhase.REPEATED),
        # The cap: an episode notified 3 days after it opened repeats a day
        # later, not 3 days later.
        (259200, 86399, None),
        (259200, 86400, AlertPhase.REPEATED),
    ],
)
def test_repeat_gap_boundaries_and_cap(age, since, expected):
    """A repeat is due exactly when the gap since the last notice has passed."""
    notified = START + timedelta(seconds=age)
    state = IncidentState(IncidentLevel.CRITICAL, START, notified, 2, notified)
    assert repeat_gap(state, POLICY) == timedelta(seconds=min(86400, max(900, age)))
    instant = notified + timedelta(seconds=since)
    result = observe_incident(state, IncidentLevel.CRITICAL, instant, POLICY)
    assert result.notification is expected


def test_a_held_repeat_still_counts_opens_escalates_and_resolves():
    """A hold withholds only repeats (``source_stale`` behind a notifying
    ``source_refresh_failed``, #2986), never other notices."""
    holding = START + timedelta(hours=4, minutes=55)  # within the 15 m gap
    opened = observe_incident(
        None, IncidentLevel.CRITICAL, START, POLICY, holding_notice_at=holding
    )
    assert opened.notification is AlertPhase.OPENED
    held = observe_incident(
        opened.state,
        IncidentLevel.CRITICAL,
        START + timedelta(hours=5),
        POLICY,
        holding_notice_at=holding,
    )
    assert held.notification is None
    assert held.state.occurrences == 2
    assert held.state.last_notice_at == START
    # Once the hold ends, the overdue repeat goes out at the next observation.
    released = observation(held.state, seconds=5 * 3600 + 60)
    assert released.notification is AlertPhase.REPEATED
    warning = observation(level=IncidentLevel.WARNING)
    escalated = observe_incident(
        warning.state, IncidentLevel.CRITICAL, START, POLICY, holding_notice_at=START
    )
    assert escalated.notification is AlertPhase.ESCALATED
    resolved = resolve_incident(held.state, START + timedelta(hours=6))
    assert resolved.notification is AlertPhase.RESOLVED


@pytest.mark.parametrize(
    "holding_ago,expected",
    [
        # (the holding episode's last notice before the observation; notice)
        (None, AlertPhase.REPEATED),
        (timedelta(seconds=7199), None),  # within the 2 h gap: held
        (timedelta(seconds=7200), AlertPhase.REPEATED),  # a full gap ago
        (timedelta(hours=10), AlertPhase.REPEATED),  # notified once, long ago
    ],
)
def test_a_hold_lasts_only_while_the_holding_episode_notified_within_the_gap(
    holding_ago, expected
):
    """A holding episode that stopped notifying cannot silence this one: a
    gap with no notice from it carries this episode's own repeat."""
    notified = START + timedelta(hours=2)
    state = IncidentState(IncidentLevel.CRITICAL, START, notified, 2, notified)
    instant = notified + timedelta(hours=2)
    holding = None if holding_ago is None else instant - holding_ago
    result = observe_incident(
        state, IncidentLevel.CRITICAL, instant, POLICY, holding_notice_at=holding
    )
    assert result.notification is expected


@pytest.mark.parametrize("seconds,expected", [(899, None), (900, AlertPhase.ESCALATED)])
def test_warning_escalates_at_exact_sustained_boundary(seconds, expected):
    """Warning evidence alone is durable but silent until sustained or made critical."""
    first = observation(level=IncidentLevel.WARNING)
    assert first.notification is None
    result = observation(first.state, IncidentLevel.WARNING, seconds)
    assert result.notification is expected
    assert result.state.level is (
        IncidentLevel.CRITICAL if expected else IncidentLevel.WARNING
    )


def test_explicit_critical_escalation_is_immediate_and_cannot_be_downgraded():
    """An important severity change need not wait for a warning or repeat window."""
    warning = observation(level=IncidentLevel.WARNING)
    critical = observation(warning.state, seconds=1)
    assert critical.notification is AlertPhase.ESCALATED
    later = observation(critical.state, IncidentLevel.WARNING, seconds=2)
    assert later.state.level is IncidentLevel.CRITICAL
    assert later.notification is None


def test_silent_warning_recovery_does_not_create_an_unprompted_notice():
    """An episode that never needed Admin notification may resolve without email."""
    warning = observation(level=IncidentLevel.WARNING)
    result = resolve_incident(warning.state, START + timedelta(seconds=1))
    assert result.notification is None
    assert result.state.resolved_at is not None


def test_resolved_history_is_not_reopened_or_counted_again():
    """Recurrence is a fresh durable episode, not mutation of the old resolution."""
    resolved = resolve_incident(observation().state, START).state
    with pytest.raises(ValueError, match="current ordered"):
        observation(resolved, seconds=1)
    new = observation(seconds=1)
    assert new.notification is AlertPhase.OPENED
    assert new.state.first_seen > resolved.first_seen
    assert new.state.occurrences == 1


def test_counter_saturates_without_losing_critical_notification_work():
    """An exhausted counter cannot break the ongoing incident's delivery decision."""
    full = replace(observation().state, occurrences=MAX_OCCURRENCES)
    result = observation(full, seconds=900)
    assert result.state.occurrences == MAX_OCCURRENCES
    assert result.notification is AlertPhase.REPEATED


@pytest.mark.parametrize(
    "name", ["suppression_seconds", "escalation_seconds", "source_stale_seconds"]
)
@pytest.mark.parametrize("value", [True, None, "900", 0, 59, 86401])
def test_policy_windows_are_bounded_configuration_values(name, value):
    """Reject untyped or storm-prone operational window settings."""
    with pytest.raises(ValueError):
        IncidentPolicy(**{name: value})


@pytest.mark.parametrize("value", [60, 86400])
def test_policy_window_limits_are_inclusive(value):
    """Both documented finite configuration endpoints remain usable."""
    assert IncidentPolicy(value, value).suppression_seconds == value


@pytest.mark.parametrize(
    "changes",
    [
        {"level": "CRITICAL"},
        {"occurrences": True},
        {"occurrences": 0},
        {"occurrences": MAX_OCCURRENCES + 1},
        {"first_seen": START.replace(tzinfo=None)},
        {"last_seen": START - timedelta(seconds=1)},
        {"last_notice_at": START - timedelta(seconds=1)},
        {"last_notice_at": None},
        {"level": IncidentLevel.WARNING},
        {"resolved_at": START - timedelta(seconds=1)},
    ],
)
def test_invalid_stored_state_never_allocates_a_notice(changes):
    """An impossible snapshot must fail before owning code creates external work."""
    with pytest.raises(ValueError):
        replace(observation().state, **changes)


def test_a_clock_that_was_put_back_holds_the_episode_still():
    """It counts, sends nothing, and never moves a stored time back (#3766)."""
    state = observation().state
    later = observe_incident(
        state, IncidentLevel.CRITICAL, START - timedelta(hours=1), IncidentPolicy()
    )
    assert later.notification is None
    assert later.state == replace(state, occurrences=2)
    ended = resolve_incident(state, START - timedelta(hours=1))
    assert ended.state.resolved_at == START


def test_untyped_calls_fail_without_mutating_state():
    """Wrong inputs cannot silently reset suppression."""
    state = observation().state
    with pytest.raises(TypeError):
        observe_incident(state, "CRITICAL", START, POLICY)
    with pytest.raises(TypeError):
        observe_incident(state, IncidentLevel.CRITICAL, START, {})
    with pytest.raises(TypeError):
        observation({})
    with pytest.raises(TypeError):
        resolve_incident({}, START)
    assert state == IncidentState(IncidentLevel.CRITICAL, START, START, 1, START)


QUIET, PROVEN = IncidentKind.TASK_FAILED, IncidentKind.BACKUP_KEY_UNUSABLE


@pytest.mark.parametrize(
    "kind, opened, told, seen, due",
    [
        # Minutes before now: the opening, the last notice and the last failure.
        (QUIET, 15, 15, 10, True),  # the first pause is over
        (QUIET, 14, 14, 10, False),
        (QUIET, 15, 15, 15, False),  # nothing came after the notice
        (QUIET, 60, 30, 29, True),  # told after 30 minutes: a 30 minute pause
        (QUIET, 60, 29, 28, False),
        (QUIET, 60, 5, 10, False),  # told already
        (QUIET, 1500, 361, 360, True),  # a 19 hour pause, but about to end
        (QUIET, 1500, 361, 359, False),
        (PROVEN, 1500, 361, 360, False),  # only the pause counts
        (PROVEN, 1500, 750, 700, True),
        (PROVEN, 9000, 1442, 1441, True),  # a day's pause, just over
        (PROVEN, 9000, 8000, 2881, False),  # no news any more
        (QUIET, 60, 30, -1, False),  # a clock that was put back
    ],
)
def test_a_failure_in_a_pause_is_told_once_the_pause_is_over(
    kind, opened, told, seen, due
):
    """One notice for the pause, or just before a quiet end (#3766)."""

    def ago(minutes):
        return START - timedelta(minutes=minutes)

    row = SimpleNamespace(
        kind=kind.value,
        first_seen=ago(opened),
        last_notice_at=ago(told),
        last_seen=ago(seen),
        suppression_seconds=900,
    )
    assert reminder_due(row, START) is due


def test_a_warning_that_told_nobody_has_nothing_left_to_tell():
    """It escalates by its own rule."""
    row = SimpleNamespace(last_notice_at=None, last_seen=START)
    assert reminder_due(row, START + timedelta(days=1)) is False


def test_the_pause_of_a_longer_window_is_kept():
    """The episode pins the parish's own suppression window."""
    row = SimpleNamespace(
        kind=QUIET.value,
        first_seen=START,
        last_notice_at=START,
        last_seen=START + timedelta(minutes=1),
        suppression_seconds=3600,
    )
    assert not reminder_due(row, START + timedelta(minutes=59))
    assert reminder_due(row, START + timedelta(minutes=60))


def test_an_open_episode_may_be_told_after_its_last_failure():
    """Not one that has ended, and never before it was first seen."""
    state = IncidentState(
        IncidentLevel.CRITICAL, START, START, 1, START + timedelta(hours=1)
    )
    for change in (
        {"resolved_at": START + timedelta(minutes=30)},
        {"last_notice_at": START - timedelta(seconds=1)},
    ):
        with pytest.raises(ValueError):
            replace(state, **change)


def test_every_quiet_kind_is_told_later_and_none_is_observed_all_the_time():
    """What a check observes each minute must not be told by a reminder too."""
    assert set(QUIET_KINDS) < set(TOLD_LATER_KINDS)
    assert set(TOLD_LATER_KINDS) - set(QUIET_KINDS) == {
        IncidentKind.BACKUP_KEY_UNUSABLE,
        IncidentKind.PRODUCTION_CLEANUP_FAILED,
        IncidentKind.FAMILY_SUBMIT_FAILED,
    }
