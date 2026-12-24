"""Family mail retry rules from the #298 review follow-ups (#382)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    ProviderHealth,
    _handshake,
    sending_limit,
)
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import family_mail_delivery_tasks as worker
from parishkit.stewardship.jobs import family_mail_dispatch as dispatch
from parishkit.stewardship.jobs.family_mail_dispatch import LimitHistory

NOW = datetime(2054, 10, 20, 12, tzinfo=UTC)
TROUBLE = (
    454,
    b"4.7.0 Cannot authenticate due to a temporary system problem. Try again later.",
)
LOGINS = (454, b"4.7.0 Too many login attempts, please try again later. - gsmtp")


def test_auth_temporary_system_problem_is_an_outage_not_a_rate_limit():
    """Only Gmail's login-rate wording is a healthy limit; its outage wording is not."""
    assert sending_limit(LOGINS, stage="auth") == "rate"
    assert sending_limit(TROUBLE, stage="auth") is None
    # The same wording never changes RCPT or DATA classification.
    assert sending_limit((421, TROUBLE[1]), stage="rcpt") == "rate"


def test_auth_temporary_system_problem_counts_toward_the_outage_pause(monkeypatch):
    """Through the real AUTH handshake: three such replies pause sending."""
    clock = [100.0]
    monkeypatch.setattr(worker, "monotonic", lambda: clock[0])
    circuit = worker.DeliveryCircuit()
    limited = _handshake("auth", LOGINS, 235, 1)
    assert limited.limit == "rate" and limited.health is ProviderHealth.HEALTHY
    for number in range(1, 4):
        result = _handshake("auth", TROUBLE, 235, 1)
        assert result.status is Status.UNAVAILABLE and result.limit is None
        assert result.health is ProviderHealth.UNAVAILABLE
        assert circuit.observe(result.health) is (number == 3)
        clock[0] += 60
    assert circuit.blocks_new_send()


def throttled(count, refused=None):
    """A TRANSIENT result whose ``refused`` positions (default all) were refused."""
    positions = tuple(range(count)) if refused is None else refused
    return FamilyDeliveryResult(Status.TRANSIENT, count, transient=positions)


@pytest.mark.parametrize(
    "counted,seconds", [(1, 900), (2, 3600), (3, 14400), (4, 43200), (5, 43200)]
)
def test_every_recipient_throttled_backs_off_for_hours(counted, seconds):
    """Five attempts then cover about 17 hours instead of about 8 minutes."""
    for count in (1, 2):
        result = throttled(count)
        assert dispatch.result_retry_seconds(result, 9, counted=counted) == seconds


def test_the_throttle_step_counts_only_budget_attempts(monkeypatch):
    """Attempts spared by limits or outages do not advance the throttle step."""
    monkeypatch.setattr(
        dispatch, "limit_history", lambda message: LimitHistory(3, None, None, None)
    )
    # Attempt 4 after three spared limit refusals is the first counted one.
    assert dispatch.family_retry_seconds("m", 4, throttled(1)) == 900
    assert dispatch.family_retry_seconds("m", 5, throttled(1)) == 3600


def walk(monkeypatch, *steps):
    """Drive the real count over ``steps``: each an outcome's kind, or "again".

    "other" is a refusal that counts, "limit" and "outage" are spared,
    "unknown" is an uncertain outcome, "resend" its duplicate-risk resend and
    "again" a failed email sent again by hand. Returns the message as it is
    while its next attempt is being settled.
    """
    events, limited, run, attempt = [], set(), 1, 0
    for number, step in enumerate(steps):
        at = NOW + timedelta(minutes=number)
        if step == "again":
            run += 1
            events.append(("retry_failed", "permanent_failure", None, None, at, False))
        elif step == "resend":
            run += 1
            events.append(
                ("authorize_resend", "delivery_unknown", None, None, at, False)
            )
        else:
            attempt += 1
            events.append(("submit", "pending", run, attempt, at, False))
            events.append((step, "submitting", run, attempt, at, step == "outage"))
            if step == "limit":
                limited.add((run, attempt))
    monkeypatch.setattr(
        dispatch, "limit_history", lambda message: dispatch.limit_run(events, limited)
    )
    monkeypatch.setattr(dispatch, "database_now", lambda: NOW)
    return SimpleNamespace(pk="m", attempt=attempt + 1)


FIVE = ("other",) * 5


@pytest.mark.parametrize(
    "steps,spent",
    [
        # Never sent again: the fifth attempt is the last, as before.
        (FIVE[:3], False),
        (FIVE[:4], True),
        # Sent again: the sixth attempt is the first of five new ones.
        ((*FIVE, "again"), False),
        ((*FIVE, "again", *FIVE[:3]), False),
        ((*FIVE, "again", *FIVE[:4]), True),
        # Sent again a second time: five more, counted from then only.
        ((*FIVE, "again", *FIVE, "again"), False),
        ((*FIVE, "again", *FIVE, "again", *FIVE[:3]), False),
        ((*FIVE, "again", *FIVE, "again", *FIVE[:4]), True),
        # Failed at its first attempt: that one does not count either.
        (("other", "again", *FIVE[:3]), False),
        (("other", "again", *FIVE[:4]), True),
        # A limit or outage is spared once, before or after it is sent again.
        (("limit", "outage", *FIVE, "again", *FIVE[:3]), False),
        (("limit", "outage", *FIVE, "again", *FIVE[:4]), True),
        ((*FIVE, "again", "limit", "outage", *FIVE[:3]), False),
        ((*FIVE, "again", "limit", "outage", *FIVE[:4]), True),
        # A duplicate-risk resend of an uncertain email restarts nothing.
        ((*FIVE[:3], "unknown", "resend"), True),
        (("unknown", "resend", *FIVE[:2]), False),
        (("unknown", "resend", *FIVE[:3]), True),
        # But an uncertain attempt recorded as not sent, then sent again, does.
        ((*FIVE[:4], "unknown", "again"), False),
    ],
)
def test_an_email_sent_again_gets_its_full_number_of_tries(monkeypatch, steps, spent):
    """Only the attempts since somebody last sent it again count (#3750)."""
    message = walk(monkeypatch, *steps)
    refused = FamilyDeliveryResult(Status.TRANSIENT, 1)
    assert dispatch.budget_spent(message, refused) is spent


def test_the_throttle_waits_start_again_when_it_is_sent_again(monkeypatch):
    """The new tries span about 17 hours too, from 15 minutes on (#3750)."""
    waits = []
    for count in range(4):
        message = walk(monkeypatch, *FIVE, "again", *FIVE[:count])
        waits.append(
            dispatch.family_retry_seconds(message.pk, message.attempt, throttled(1))
        )
    assert tuple(waits) == dispatch.RECIPIENT_RETRY_SECONDS


def test_only_a_test_that_a_policy_refused_everywhere_fails_at_once():
    """A test's sender sees a policy refusal at once (#3747); a real email, a
    4xx, and a refusal that left DATA to answer are tried again."""

    def fails(purpose, count=1, **refused):
        """Whether an email of ``purpose`` so refused fails at once."""
        return dispatch.policy_refused_test(
            SimpleNamespace(purpose=purpose),
            FamilyDeliveryResult(Status.TRANSIENT, count, **refused),
        )

    policy = dict(transient=(0,), by_policy=True)
    for purpose in ("family_test", "admin_report_test"):
        assert fails(purpose, **policy)
        assert fails(purpose, 2, permanent=(1,), **policy)
        assert not fails(purpose, 2, **policy)
        assert not fails(purpose, transient=(0,))
        assert not fails(purpose, limit="daily")
    for purpose in ("initial", "reminder", "receipt", "admin_report"):
        assert not fails(purpose, **policy)


def test_other_retries_keep_the_ordinary_schedule():
    """A partial or mixed refusal, or an outage, backs off as before."""
    partial = throttled(2, refused=(1,))
    mixed = FamilyDeliveryResult(Status.TRANSIENT, 2, permanent=(0,), transient=(1,))
    outage = FamilyDeliveryResult(
        Status.UNAVAILABLE, 2, health=ProviderHealth.UNAVAILABLE
    )
    for result in (partial, mixed, outage):
        assert [
            dispatch.result_retry_seconds(result, n, counted=n) for n in (1, 2, 5)
        ] == [30, 60, 480]


def test_alerts_never_get_the_throttle_schedule():
    """Administrator alerts pass a real Family result but no ``counted``."""
    import inspect

    from parishkit.stewardship.jobs import operational_dispatch

    assert dispatch.result_retry_seconds(throttled(1), 1) == 30
    source = inspect.getsource(operational_dispatch)
    assert "family_retry_seconds" not in source
    assert "result_retry_seconds(result, message.attempt)" in source


def limited():
    """A healthy Gmail rate-limit refusal."""
    return FamilyDeliveryResult(
        Status.TRANSIENT, 1, health=ProviderHealth.HEALTHY, limit="rate"
    )


@pytest.fixture
def history(monkeypatch):
    """Drive budget_spent with a chosen limit history, clock and acceptances."""
    logged = []
    state = SimpleNamespace(history=LimitHistory(0, None, None, None), accepted=True)
    monkeypatch.setattr(dispatch, "limit_history", lambda message: state.history)
    monkeypatch.setattr(dispatch, "database_now", lambda: NOW)
    monkeypatch.setattr(dispatch, "accepted_since", lambda instant: state.accepted)
    monkeypatch.setattr(
        dispatch, "_log_give_up", lambda message, waited, why: logged.append(waited)
    )
    state.logged = logged
    return state


def days(number):
    """``number`` days before NOW."""
    return NOW - timedelta(days=number)


def test_the_absolute_cap_counts_from_the_first_hold_across_outages(history):
    """An outage that restarted the limit run cannot stretch the wait past 7 days."""
    message = SimpleNamespace(attempt=3)
    # The current limit run began a day ago, the first limit or outage 8 days ago.
    history.history = LimitHistory(2, days(1), days(9), days(8))
    assert dispatch.budget_spent(message, limited())
    assert history.logged == [timedelta(days=8)]


def test_an_old_ordinary_outcome_does_not_fail_a_new_hold(history):
    """The cap counts from the first limit or outage outcome, not from any outcome."""
    message = SimpleNamespace(attempt=3)
    history.history = LimitHistory(1, days(1), days(20), days(1))
    assert not dispatch.budget_spent(message, limited())
    assert history.logged == []


def test_outcome_map_never_produces_retry_idempotent():
    """Every provider observation maps to a non-idempotent action (#2371)."""
    from parishkit.stewardship.jobs.delivery_states import DeliveryAction

    assert set(dispatch.OUTCOME_ACTIONS) == set(Status)
    assert DeliveryAction.RETRY_IDEMPOTENT not in dispatch.OUTCOME_ACTIONS.values()
