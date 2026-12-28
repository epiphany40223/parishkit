"""Recovery chooses one message without recalling or retrying terminal work."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import permutations
from uuid import UUID

import pytest

from parishkit.stewardship.campaigns.schedule_recovery import (
    RecoveryPlan,
    RecoverySlot,
    digest_recovery_kind,
    plan_recovery,
)

NOW = datetime(2026, 10, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    "kind,count,result",
    [
        ("report", 0, "empty"),
        ("report", 1, "latest"),
        ("report", 10001, "latest"),
    ],
)
def test_streamed_complete_digest_summary_matches_selection_policy(kind, count, result):
    """Large durable groups need no unbounded in-memory date tuple to choose work."""
    assert digest_recovery_kind(kind, count) == result


@pytest.mark.parametrize(
    "kind,count",
    [
        ([], 1),
        ("initial", 1),
        ("report", True),
        ("report", -1),
        # The retired digests (#1834) have no recovery left (#2107).
        ("daily_digest", 1),
        ("weekly_digest", 1),
    ],
)
def test_digest_summary_rejects_invalid_input(kind, count):
    """Counts and kinds cannot be silently coerced into a recovery decision."""
    with pytest.raises(ValueError):
        digest_recovery_kind(kind, count)


def slot(number, *, kind="reminder", **values):
    """Deterministic nonprivate metadata makes order/identity assertions readable."""
    return replace(
        RecoverySlot(
            occurrence_id=UUID(int=number),
            definition_id=UUID(int=number + 100),
            kind=kind,
            mode="production",
            target="family:1",
            slot="once",
            due_at=NOW - timedelta(days=10 - number),
            safely_cancellable=True,
        ),
        **values,
    )


def test_overdue_initial_wins_without_consuming_future_or_held_reminder():
    rows = (
        slot(1, kind="initial"),
        slot(2),
        slot(3),
        slot(4, due_at=NOW + timedelta(seconds=1)),
        slot(5, held=True),
    )
    expected = RecoveryPlan(
        selected=rows[0].occurrence_id,
        coalesced=(rows[1].occurrence_id, rows[2].occurrence_id),
        reason="missed_family_recovery",
    )
    for ordering in permutations(rows):
        assert plan_recovery(ordering, cutoff=NOW) == expected


def test_latest_overdue_reminder_wins_after_initial_fulfillment():
    rows = tuple(slot(number) for number in range(1, 4))
    plan = plan_recovery(rows, cutoff=NOW, initial_delivered=True)
    assert plan.selected == rows[-1].occurrence_id
    assert plan.coalesced == tuple(row.occurrence_id for row in rows[:-1])


@pytest.mark.parametrize("state", ["failed", "skipped", "coalesced"])
def test_unsuccessful_initial_holds_reminders_without_retrying_the_initial(state):
    """A pending reminder cannot stand in for an unresolved initial failure."""
    rows = (slot(1, kind="initial", state=state), slot(2), slot(3))
    assert plan_recovery(rows, cutoff=NOW) == RecoveryPlan(
        blocked=True, reason="initial_unfulfilled"
    )
    assert plan_recovery(rows, cutoff=NOW, initial_delivered=True).selected == (
        rows[-1].occurrence_id
    )
    closed = plan_recovery(rows, cutoff=NOW, closed=True)
    assert closed.skipped == tuple(row.occurrence_id for row in rows[1:])
    assert not closed.blocked


def test_equal_due_reminders_have_stable_definition_tiebreak():
    rows = (slot(1, due_at=NOW), slot(2, due_at=NOW))
    assert plan_recovery(rows, cutoff=NOW) == plan_recovery(
        tuple(reversed(rows)), cutoff=NOW
    )
    assert plan_recovery(rows, cutoff=NOW).selected == rows[1].occurrence_id


@pytest.mark.parametrize(
    "field,reason",
    [
        ("closed", "campaign_closed"),
        ("eligible", "family_ineligible"),
        ("responded", "family_responded"),
        ("deliverable", "no_deliverable_recipient"),
    ],
)
def test_inapplicable_family_work_has_reasoned_skips(field, reason):
    rows = (slot(1, kind="initial"), slot(2))
    plan = plan_recovery(rows, cutoff=NOW, **{field: field in {"closed", "responded"}})
    assert plan.skipped == tuple(row.occurrence_id for row in rows)
    assert plan.reason == reason and plan.selected is None and not plan.coalesced


def test_workgroup_reminders_are_skipped_with_their_own_reason():
    """A Reminder WorkGroup Family's due reminders are skipped (#861)."""
    rows = (slot(1), slot(2))
    plan = plan_recovery(rows, cutoff=NOW, initial_delivered=True, excluded=True)
    assert plan.skipped == tuple(row.occurrence_id for row in rows)
    assert plan.reason == "workgroup_excluded" and plan.selected is None
    # A response or a closed campaign is still the reason it gives first.
    responded = plan_recovery(rows, cutoff=NOW, responded=True, excluded=True)
    assert responded.reason == "family_responded"
    closed = plan_recovery(rows, cutoff=NOW, closed=True, excluded=True)
    assert closed.reason == "campaign_closed"
    # Not excluded, the same group selects the latest reminder as before.
    assert plan_recovery(rows, cutoff=NOW, initial_delivered=True).selected


def test_workgroup_exclusion_must_be_a_boolean():
    with pytest.raises(ValueError):
        plan_recovery((slot(1),), cutoff=NOW, excluded=1)


@pytest.mark.parametrize("state", ["pending", "running", "delivery_unknown"])
def test_uncertain_work_holds_whole_group_even_when_other_rows_are_cancellable(state):
    rows = (slot(1, state=state, safely_cancellable=False), slot(2))
    expected = RecoveryPlan(blocked=True, reason="delivery_unresolved")
    assert plan_recovery(rows, cutoff=NOW) == expected
    assert plan_recovery(rows, cutoff=NOW, closed=True) == expected


@pytest.mark.parametrize("state", ["succeeded", "failed", "skipped", "coalesced"])
def test_terminal_work_is_never_automatically_retried_or_rewritten(state):
    rows = (slot(1, state=state, safely_cancellable=False), slot(2))
    assert plan_recovery(rows, cutoff=NOW) == RecoveryPlan(
        selected=rows[1].occurrence_id
    )


def test_missing_cancellation_proof_defaults_to_held_not_permission():
    row = RecoverySlot(
        UUID(int=1), UUID(int=2), "initial", "testing", "family:1", "once", NOW
    )
    assert plan_recovery((row,), cutoff=NOW).blocked


def test_the_latest_reminder_by_its_own_time_goes():
    """One sent to the rest after a newer one's time merges into the newer one
    that still waits (#4145); an own time must be in UTC."""
    resent = replace(slot(1), due_at=NOW, own_at=NOW - timedelta(days=9))
    newer = replace(slot(2), due_at=NOW - timedelta(hours=1))
    for rows in ((resent, newer), (newer, resent)):
        plan = plan_recovery(rows, cutoff=NOW)
        assert plan.selected == newer.occurrence_id
        assert plan.coalesced == (resent.occurrence_id,)
    with pytest.raises(ValueError):
        replace(resent, own_at=NOW.replace(tzinfo=None))


def test_report_backlog_uses_its_latest_send():
    """A report's overdue sends coalesce into the latest (#1786)."""
    rows = tuple(
        slot(
            number,
            kind="report",
            definition_id=UUID(int=100),
            slot=f"2026-10-{number:02}",
            target="admins",
        )
        for number in range(1, 4)
    )
    plan = plan_recovery(
        rows, cutoff=NOW, closed=True, eligible=False, responded=True, deliverable=False
    )
    assert plan.selected == rows[-1].occurrence_id
    assert plan.coalesced == tuple(row.occurrence_id for row in rows[:-1])
    assert plan.reason == "missed_report_recovery"
    assert plan_recovery(rows[:1], cutoff=NOW) == RecoveryPlan(
        selected=rows[0].occurrence_id
    )


def test_empty_future_and_held_groups_have_no_mutations():
    assert plan_recovery((), cutoff=NOW) == RecoveryPlan()
    assert (
        plan_recovery((slot(1, due_at=NOW + timedelta(seconds=1)),), cutoff=NOW)
        == RecoveryPlan()
    )
    assert (
        plan_recovery((slot(1, held=True, state="delivery_unknown"),), cutoff=NOW)
        == RecoveryPlan()
    )


@pytest.mark.parametrize(
    "values",
    [
        {"mode": "testing"},
        {"target": "family:another"},
        {"kind": "report"},
        {"occurrence_id": UUID(int=1)},
        {"definition_id": UUID(int=101)},
    ],
)
def test_group_rejects_mixed_identity_and_duplicate_obligations(values):
    with pytest.raises(ValueError, match="semantic group"):
        plan_recovery((slot(1), slot(2, **values)), cutoff=NOW)


def test_two_initials_and_fulfilled_initial_are_not_recovery_candidates():
    with pytest.raises(ValueError):
        plan_recovery((slot(1, kind="initial"), slot(2, kind="initial")), cutoff=NOW)
    with pytest.raises(ValueError, match="Fulfilled initial"):
        plan_recovery((slot(1, kind="initial"),), cutoff=NOW, initial_delivered=True)


@pytest.mark.parametrize(
    "values",
    [
        {"occurrence_id": "id"},
        {"definition_id": None},
        {"kind": []},
        {"mode": {}},
        {"state": "retry_wait"},
        {"due_at": NOW.replace(tzinfo=None)},
        {"target": ""},
        {"slot": "x" * 129},
        {"held": 1},
        {"safely_cancellable": "yes"},
    ],
)
def test_slot_rejects_invalid_metadata(values):
    with pytest.raises(ValueError):
        slot(1, **values)


@pytest.mark.parametrize(
    "rows,options",
    [
        ([], {}),
        ((None,), {}),
        ((slot(1),) * 1001, {}),
        ((), {"cutoff": NOW.replace(tzinfo=None)}),
        ((), {"eligible": 1}),
    ],
)
def test_plan_requires_bounded_typed_complete_group(rows, options):
    with pytest.raises(ValueError):
        plan_recovery(rows, **({"cutoff": NOW} | options))


def test_a_stopped_sends_rows_are_skipped_with_their_own_reason():
    """The rows of a send an Administrator stopped are skipped (#531), even
    for a Family that responded or a closed campaign: the stop is why."""
    rows = (slot(1, kind="initial"), slot(2))
    for values in ({}, {"responded": True}, {"closed": True}):
        plan = plan_recovery(rows, cutoff=NOW, stopped=True, **values)
        assert plan.skipped == tuple(row.occurrence_id for row in rows)
        assert plan.reason == "send_stopped" and plan.selected is None
    # Uncertain work still holds the group: a stop never settles it.
    held = (slot(1, state="delivery_unknown", safely_cancellable=False), slot(2))
    assert plan_recovery(held, cutoff=NOW, stopped=True) == RecoveryPlan(
        blocked=True, reason="delivery_unresolved"
    )


def test_a_late_reminders_rows_are_skipped_with_their_own_reason():
    """A stopped reminder's resend for a Family whose invitation came later
    is skipped (#2563), whatever else would skip it; a stop comes first."""
    rows = (slot(1), slot(2))
    for values in ({}, {"responded": True}, {"closed": True}):
        plan = plan_recovery(rows, cutoff=NOW, late=True, **values)
        assert plan.skipped == tuple(row.occurrence_id for row in rows)
        assert plan.reason == "invitation_after_reminder" and plan.selected is None
        assert plan.coalesced == ()
    assert plan_recovery(rows, cutoff=NOW, late=True, stopped=True).reason == (
        "send_stopped"
    )
    # Uncertain work still holds the group.
    held = (slot(1, state="delivery_unknown", safely_cancellable=False), slot(2))
    assert plan_recovery(held, cutoff=NOW, late=True) == RecoveryPlan(
        blocked=True, reason="delivery_unresolved"
    )
    with pytest.raises(ValueError):
        plan_recovery(rows, cutoff=NOW, late=1)


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({}, "later_reminder"),
        ({"deliverable": False}, "later_reminder"),
        ({"excluded": True}, "workgroup_excluded"),
        ({"responded": True}, "family_responded"),
        ({"closed": True}, "campaign_closed"),
    ],
)
def test_an_overtaken_reminders_rows_are_skipped_with_their_own_reason(values, reason):
    """A reminder that a later one overtook is skipped (#4145), after a reason
    that ends the Family's reminders altogether."""
    rows = (slot(1), slot(2))
    plan = plan_recovery(rows, cutoff=NOW, overtaken=True, **values)
    assert plan.skipped == tuple(row.occurrence_id for row in rows)
    assert (plan.reason, plan.selected, plan.coalesced) == (reason, None, ())
    with pytest.raises(ValueError):
        plan_recovery(rows, cutoff=NOW, overtaken=1)


def test_a_stopped_invitation_holds_the_reminders_as_an_unfulfilled_one():
    """An undelivered invitation whose send was stopped: no reminder stands
    in for it until a schedule edit or the invitation is delivered."""
    rows = (slot(2), slot(3))
    assert plan_recovery(rows, cutoff=NOW, initial_stopped=True) == RecoveryPlan(
        blocked=True, reason="initial_unfulfilled"
    )
    assert plan_recovery(
        rows, cutoff=NOW, initial_stopped=True, initial_delivered=True
    ).selected == (rows[-1].occurrence_id)
    with pytest.raises(ValueError):
        plan_recovery(rows, cutoff=NOW, stopped=1)
