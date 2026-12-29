"""A Slack alert outlasts an outage, once, and in order (#4274).

The real tasks, tables and restricted logins. Only what goes out is a fake: the
post, and the look whether Slack answers. What the real helpers call "not sent"
is ``test_slack_in_outage.py``'s part.
"""

from datetime import timedelta

import pytest
from django.db import connection, transaction

from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.jobs import (
    operational_slack_storage,
    operational_slack_tasks,
)
from parishkit.stewardship.jobs.family_mail_delivery_tasks import preparation_attempts
from parishkit.stewardship.jobs.family_mail_dispatch import retry_delay
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.operational_content import IncidentKind, IncidentLevel
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_slack_models import (
    OperationalSlackAttempt,
    OperationalSlackResult,
)
from parishkit.stewardship.jobs.operational_storage import (
    record_observation,
    record_recovery,
)
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.readiness_delivery import DeliveryOutcome

from .test_operational_slack_postgresql import (
    consume,
    health_failure,
    schedule,
    slack_setup,  # noqa: F401
)

pytestmark = pytest.mark.django_db(transaction=True)
NOT_SENT, UNKNOWN = DeliveryOutcome.NOT_SENT, DeliveryOutcome.UNKNOWN
ACCEPTED = DeliveryOutcome.ACCEPTED
KIND = IncidentKind.LIMITER_UNAVAILABLE


class Slack:
    """What Slack got, and whether the server reaches it."""

    def __init__(self):
        self.up, self.down, self.posted, self.looks = True, NOT_SENT, [], 0
        self.pauses, self.look, self.waits, self.delay = [], None, [], 1

    def submit(self, value, notification, *, seconds, check):
        """Post, or end as a try without a connection does."""
        check()
        if not self.up:
            return self.down
        self.posted.append((notification.alert.kind, notification.alert.phase.value))
        return ACCEPTED

    def answers(self, *, seconds):
        """The look before another try: no transaction is open meanwhile.
        ``look`` is its answer where that differs from the post after it."""
        assert not connection.in_atomic_block
        self.looks += 1
        return self.up if self.look is None else self.look

    def pause(self, attempt):
        """Keep the pause that the task asked for, and wait a second."""
        self.pauses.append(retry_delay(attempt))
        return self.delay

    def queue(self, status):
        """The same for the pause behind an older alert."""
        pause = operational_slack_storage.queue_pause(status)
        if pause:
            self.waits.append(pause)
        return min(pause, 1)


@pytest.fixture
def slack(slack_setup, monkeypatch):  # noqa: F811
    """The fake in the place of the two helper calls."""
    value = Slack()
    monkeypatch.setattr(
        operational_slack_tasks, "submit_operational_slack", value.submit
    )
    monkeypatch.setattr(operational_slack_tasks, "slack_answers", value.answers)
    monkeypatch.setattr(operational_slack_tasks, "retry_delay", value.pause)
    monkeypatch.setattr(operational_slack_tasks, "queue_pause", value.queue)
    return value


def turn(identifier, setup):
    """Let the pause pass and the alert have its next turn; its state then."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_sleep(GREATEST(0, EXTRACT(EPOCH FROM "
            "(not_before-clock_timestamp())))+0.02) "
            "FROM stewardship_task_run WHERE id=%s",
            [identifier],
        )
    assert consume(identifier, setup)
    return TaskRun.objects.get(pk=identifier).state


def outcomes():
    """What became of every recorded try, oldest first."""
    return list(
        OperationalSlackResult.objects.order_by("created_at").values_list(
            "outcome", flat=True
        )
    )


def test_an_alert_outlasts_an_outage_and_is_posted_once(slack_setup, slack):  # noqa: F811
    """Seven turns without a connection, more than the five tries there are.
    Only the first records one, and SQL then admits the second."""
    (identifier,) = schedule()
    slack.up = False
    for _ in range(7):
        assert turn(identifier, slack_setup) == "retry_wait"
        assert health_failure() is None
        status = _status(TaskRun.objects.get(pk=identifier))
        assert preparation_attempts(status) == 1
    assert slack.pauses == [30, 60, 120, 240, 480, 600, 600]
    assert slack.looks == 6 and outcomes() == ["not_sent"]
    slack.up = True
    assert turn(identifier, slack_setup) == "succeeded"
    assert slack.posted == [("storage_integrity", "opened")]
    assert outcomes() == ["not_sent", "accepted"]
    assert not consume(identifier, slack_setup)


def test_a_connection_that_comes_and_goes_uses_the_five_tries(slack_setup, slack):  # noqa: F811
    """Each time Slack answers the look and the post then can't connect, that
    is a recorded try. The fifth is the last, as SQL has it too."""
    (identifier,) = schedule()
    slack.up, slack.look = False, True
    states = [turn(identifier, slack_setup) for _ in range(5)]
    assert states == ["retry_wait"] * 4 + ["failed"]
    assert outcomes() == ["not_sent"] * 5 and not slack.posted
    assert health_failure() == str(identifier)


def test_alerts_older_than_a_day_are_given_up(slack_setup, slack, monkeypatch):  # noqa: F811
    """Each by its own age, so a blocked Slack makes no queue of weeks: the
    second has one try, not another day. The limit is moved, not the time."""
    (first,) = schedule()
    slack.up = False
    assert turn(first, slack_setup) == "retry_wait"
    assert turn(first, slack_setup) == "retry_wait"
    record_observation(KIND, IncidentLevel.CRITICAL, policy=IncidentPolicy())
    (second,) = schedule()
    limit = operational_slack_storage.GIVE_UP
    assert limit == timedelta(days=1)
    monkeypatch.setattr(operational_slack_storage, "GIVE_UP", timedelta(0))
    assert turn(first, slack_setup) == "failed"
    assert health_failure() == str(first)
    assert turn(second, slack_setup) == "retry_wait"
    assert turn(second, slack_setup) == "failed"
    assert outcomes() == ["not_sent"] * 2 and not slack.posted
    assert health_failure() == str(second)
    assert not OperationalLog.objects.filter(level="CRITICAL").exists()


def test_a_try_that_may_have_arrived_is_never_made_again(slack_setup, slack):  # noqa: F811
    """Also when it came after one that surely didn't leave."""
    (identifier,) = schedule()
    slack.up = False
    assert turn(identifier, slack_setup) == "retry_wait"
    slack.down, slack.look = UNKNOWN, True
    assert turn(identifier, slack_setup) == "failed"
    slack.up = True
    assert not consume(identifier, slack_setup) and schedule() == ()
    assert outcomes() == ["not_sent", "delivery_unknown"] and not slack.posted


@pytest.fixture
def ended(slack_setup, slack):  # noqa: F811
    """An incident that opened and ended during the outage: its two alerts."""
    for identifier in schedule():
        assert turn(identifier, slack_setup) == "succeeded"
    slack.posted.clear()
    slack.pauses.clear()
    slack.up = False
    record_observation(KIND, IncidentLevel.CRITICAL, policy=IncidentPolicy())
    record_recovery(KIND)
    opened, resolved = schedule()
    return opened, resolved


def test_alerts_arrive_in_the_order_they_were_raised(slack_setup, slack, ended):  # noqa: F811
    """The problem came back, so its last word must be the newest alert. Slack
    answers again just as a later one has its turn: not yet."""
    opened, resolved = ended
    record_observation(KIND, IncidentLevel.CRITICAL, policy=IncidentPolicy())
    (again,) = schedule()
    assert turn(opened, slack_setup) == "retry_wait"
    slack.up = True
    for identifier in (again, resolved):
        assert turn(identifier, slack_setup) == "retry_wait"
        status = _status(TaskRun.objects.get(pk=identifier))
        assert preparation_attempts(status) == 0
    assert not slack.posted and slack.waits == [30, 30]
    assert turn(opened, slack_setup) == "succeeded"
    assert turn(again, slack_setup) == "retry_wait"
    assert turn(resolved, slack_setup) == "succeeded"
    assert turn(again, slack_setup) == "succeeded"
    assert slack.posted == [(KIND, "opened"), (KIND, "resolved"), (KIND, "opened")]


def test_a_clock_set_back_keeps_an_incident_in_order(slack_setup, slack, ended):  # noqa: F811
    """The alert has a later time than its RESOLVED, which still comes second
    and isn't cancelled while the alert waits."""
    opened, resolved = ended
    assert turn(opened, slack_setup) == "retry_wait"
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            "UPDATE stewardship_ops_notice SET created_at=created_at+interval "
            "'40 minutes' WHERE id=(SELECT domain_request_id "
            "FROM stewardship_task_run WHERE id=%s)",
            [opened],
        )
        assert cursor.rowcount == 1
    slack.up = True
    assert turn(resolved, slack_setup) == "retry_wait"
    assert turn(opened, slack_setup) == "succeeded"
    assert turn(resolved, slack_setup) == "succeeded"
    assert slack.posted == [(KIND, "opened"), (KIND, "resolved")]


def test_only_the_oldest_alert_looks_for_slack(slack_setup, slack, ended):  # noqa: F811
    """The others sleep until just after its next turn."""
    opened, resolved = ended
    assert turn(opened, slack_setup) == "retry_wait"
    slack.delay = 600
    assert turn(opened, slack_setup) == "retry_wait"
    assert turn(resolved, slack_setup) == "retry_wait"
    assert slack.looks == 1 and 570 < slack.waits[0] <= 605
    assert not OperationalSlackAttempt.objects.filter(run_id=resolved).exists()


@pytest.mark.parametrize("outcome", [NOT_SENT, UNKNOWN])
def test_a_resolved_without_its_alert(
    slack_setup,  # noqa: F811
    slack,
    ended,
    monkeypatch,
    outcome,
):
    """An alert that surely never arrived takes its RESOLVED along; one that
    may have arrived gets it. System health goes on telling of the alert."""
    opened, resolved = ended
    slack.down = outcome
    if outcome is NOT_SENT:
        assert turn(opened, slack_setup) == "retry_wait"
        monkeypatch.setattr(operational_slack_storage, "GIVE_UP", timedelta(0))
    assert turn(opened, slack_setup) == "failed"
    slack.up = True
    unsent = outcome is NOT_SENT
    assert turn(resolved, slack_setup) == ("cancelled" if unsent else "succeeded")
    assert slack.posted == ([] if unsent else [(KIND, "resolved")])
    assert health_failure() == (str(opened) if unsent else None)
    assert OperationalSlackAttempt.objects.filter(run_id=resolved).count() == (
        0 if unsent else 1
    )
