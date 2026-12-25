"""When mail that waits for a person alerts, repeats and ends (#3724, #3734).

The incident is kept in memory, by the policy's own rules, and a clock is moved
by hand. What the queries find, and the database's own episode, are in
``database/test_send_alerts_postgresql.py``.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.stewardship.jobs import (
    failed_send_health,
    family_mail_bulk,
    family_mail_tasks,
    lifetime,
)
from parishkit.stewardship.jobs import family_mail_delivery_tasks as delivery_tasks
from parishkit.stewardship.jobs.operational_content import IncidentKind
from parishkit.stewardship.jobs.operational_policy import (
    observe_incident,
    resolve_incident,
)
from parishkit.stewardship.reports import report_email_tasks

MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)


class Site:
    """What is stored: the preparation, a failed email, a mode change, one
    incident."""

    def __init__(self):
        """A Production site with nothing wrong."""
        self.now = datetime(2027, 1, 5, 15, tzinfo=UTC)
        self.preparation = None
        self.failed = False
        self.moved = datetime(2027, 1, 1, tzinfo=UTC)
        self.row = None
        self.policy = None
        self.notices = []

    def judged(self, kind):
        """The scope and the open incident."""
        return (uuid4(), "production"), self.row

    def observe(self, kind, level, *, policy):
        """Observe as the database's episode trigger does."""
        self.policy = self.policy if self.row else policy
        decision = observe_incident(self.row, level, self.now, self.policy)
        self.row = decision.state
        if decision.notification:
            self.notices.append(decision.notification.value)

    def recover(self, kind):
        """End the episode."""
        assert self.row is not None
        resolve_incident(self.row, self.now)
        self.row = None
        self.notices.append("resolved")

    def check(self, observe, span=MINUTE):
        """The check each minute for ``span``, and the notices it sent."""
        self.notices, end = [], self.now + span
        while self.now < end:
            self.now += MINUTE
            observe()
        return self.notices


@pytest.fixture
def site(monkeypatch):
    """A site whose stored facts are kept in memory."""
    site = Site()
    for name, double in {
        "_judged": site.judged,
        "_mode_changed_since": lambda instant: site.moved > instant,
        "database_now": lambda: site.now,
        "any_failed": lambda campaign, mode: site.failed,
        "mail_preparation": lambda campaign, mode: site.preparation,
        "record_observation": site.observe,
        "record_recovery": site.recover,
    }.items():
        monkeypatch.setattr(failed_send_health, name, double)
    return site


def test_a_failed_preparation_repeats_daily_and_ends_once_done(site):
    """Between Retry and its end it is neither told again nor over."""
    look = failed_send_health.observe_mail_preparation
    assert site.check(look) == []
    site.preparation = "preparing"
    assert site.check(look, HOUR) == []
    site.preparation = "failed"
    assert site.check(look, HOUR) == ["opened"]
    assert site.check(look, 2 * DAY) == ["repeated"] * 2
    site.preparation = "preparing"
    assert site.check(look, 2 * DAY) == []
    site.preparation = None
    assert site.check(look, HOUR) == ["resolved"]


def test_a_failed_email_is_told_at_once_and_then_daily(site):
    """The minute's observations between cost no notice."""
    look = failed_send_health.observe_failed_sends
    assert site.check(look, HOUR) == []
    site.failed = True
    assert site.check(look, HOUR) == ["opened"]
    assert site.check(look, 3 * DAY) == ["repeated"] * 3


def test_it_ends_thirty_minutes_after_the_last_one(site):
    """Not sooner, so emails that are tried again and fail again keep it open."""
    look = failed_send_health.observe_failed_sends
    site.failed = True
    site.check(look)
    for _ in range(6):
        site.failed = False
        assert site.check(look, 29 * MINUTE) == []
        site.failed = True
        assert site.check(look) == []
    site.failed = False
    assert site.check(look, 29 * MINUTE) == []
    assert site.check(look) == ["resolved"]
    assert site.check(look, DAY) == []
    site.failed = True
    assert site.check(look) == ["opened"]


def test_the_slowest_automatic_tries_end_before_the_alert_does(monkeypatch):
    """Every worker of a tried again email is lost, and each lease runs out."""

    def chain(module, recover, lease):
        """How long five lost tries take, by the task's own recovery plan."""
        for name in ("bound_preparation", "owned_preparation", "bound_dispatch"):
            row = SimpleNamespace(phase="dates", state="pending", purpose="initial")
            monkeypatch.setattr(module, name, lambda status, row=row: row, False)
        monkeypatch.setattr(module, "disposition", lambda row, **kwargs: None)
        monkeypatch.setattr(
            module, "preparation_attempts", lambda status: status.attempt, False
        )
        seconds = 0
        for attempt in range(1, 6):
            plan = recover(SimpleNamespace(state="abandoned", attempt=attempt))
            seconds += lease + (plan.retry_seconds or 0)
        assert plan.action == "recovery_fail"
        return timedelta(seconds=seconds)

    lease, batch = lifetime.LEASE_SECONDS, family_mail_bulk.SEND_LEASE_SECONDS
    chains = [
        chain(report_email_tasks, report_email_tasks.recover_report, lease),
        chain(family_mail_tasks, family_mail_tasks.recover_preparation, lease),
        chain(delivery_tasks, delivery_tasks.recovery_plan, batch),
    ]
    assert chains == [20 * MINUTE, 12.5 * MINUTE, 22 * MINUTE]
    assert max(chains) + 5 * MINUTE < failed_send_health.SETTLED


def test_a_change_of_mode_ends_it_at_once(site):
    """A failure of the new mode then opens its own, also within minutes."""
    look = failed_send_health.observe_failed_sends
    site.failed = True
    assert site.check(look, HOUR) == ["opened"]
    site.moved = site.now + timedelta(seconds=30)
    assert site.check(look) == ["resolved"]
    assert site.check(look, HOUR) == ["opened"]
    site.moved, site.failed = site.now + timedelta(seconds=30), False
    assert site.check(look, HOUR) == ["resolved"]


@pytest.mark.parametrize("review", [True, False])
def test_nothing_is_judged_during_a_restore_review(monkeypatch, review):
    """Nor after a clock that ran ahead was put right."""
    now = datetime(2027, 1, 5, tzinfo=UTC)
    row = SimpleNamespace(last_seen=now if review else now + HOUR)
    scope = (uuid4(), "production", review)

    def stored(*args, **kwargs):
        """The runtime row, or the open incident."""
        return SimpleNamespace(first=lambda: row if kwargs else scope)

    for name in ("SystemConfiguration", "OperationalIncident"):
        double = SimpleNamespace(
            objects=SimpleNamespace(values_list=stored, filter=stored)
        )
        monkeypatch.setattr(failed_send_health, name, double)
    monkeypatch.setattr(failed_send_health, "require_work_order", lambda: None)
    monkeypatch.setattr(failed_send_health, "database_now", lambda: now)
    kind = IncidentKind.SEND_EMAILS_FAILED
    assert failed_send_health._judged(kind) == (None, None)
    row.last_seen, scope = now, (*scope[:2], False)
    assert failed_send_health._judged(kind) == (scope[:2], row)


def test_the_policy_is_a_day():
    """Whatever the parish's own policy says."""
    policy = failed_send_health.POLICY
    assert (policy.suppression_seconds, policy.escalation_seconds) == (86400, 86400)
