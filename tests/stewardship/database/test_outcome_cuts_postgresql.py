"""An answer of the mail service survives a database that drops out (#4097).

Each test ends the sender's own session while an answer is being stored. The
email was accepted, so it must end as delivered, handed over once.
"""

# ruff: noqa: F811 -- imported fixture dependencies are injected by pytest name.

from contextlib import contextmanager
from threading import Timer
from uuid import uuid4

import psycopg
import pytest
from django.db import OperationalError, connection

from parishkit.stewardship.accounts import campaign_mail_tasks, setup_mail_tasks
from parishkit.stewardship.accounts.key_files import write_private
from parishkit.stewardship.accounts.setup_delivery_models import SetupMailDelivery
from parishkit.stewardship.accounts.setup_mail_handoff import WorkspaceCandidate
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
)
from parishkit.stewardship.jobs import (
    address_retry,
    family_mail_bulk,
    family_mail_delivery_tasks,
    family_mail_dispatch,
    leader_email_bulk,
    operational_mail_tasks,
    operational_slack_tasks,
    outcome_storage,
)
from parishkit.stewardship.jobs.address_retry_models import AddressRetry
from parishkit.stewardship.jobs.dispatch import execute_hint, recover_hint
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.operational_slack_models import OperationalSlackResult
from parishkit.stewardship.jobs.outbox_dispatch import (
    delivery_handler as composite_handler,
)
from parishkit.stewardship.jobs.outbox_models import OutboxEvent, OutboxMessage
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.readiness_delivery import DeliveryOutcome

from . import test_address_retry_postgresql as follow_ups
from . import test_campaign_mail_postgresql as campaign_tests
from . import test_family_mail_bulk_postgresql as bulk
from . import test_leader_email_bulk_postgresql as leader_tests
from . import test_operational_dispatch_postgresql as alerts
from . import test_operational_slack_postgresql as slack
from . import test_setup_mail_tasks_postgresql as setup_tests
from .campaign_builders import campaign_clock
from .connection_cuts import cut_at, elsewhere
from .task_logins import task_login
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_campaign_mail_postgresql import campaign_test  # noqa: F401
from .test_family_mail_bulk_postgresql import families  # noqa: F401
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_leader_email_bulk_postgresql import leaders, mail_ready  # noqa: F401
from .test_operational_routing_postgresql import routing  # noqa: F401
from .test_operational_slack_postgresql import slack_setup  # noqa: F401
from .test_setup_staging_postgresql import setup_service  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def answers():
    """How many provider outcomes each email has."""
    return [
        OutboxEvent.objects.filter(message=row, previous_state="submitting").count()
        for row in OutboxMessage.objects.all()
    ]


def all_delivered(provider, caplog=None):
    """Every email was handed over once, and is delivered with its statistics."""
    rows = list(OutboxMessage.objects.all())
    assert rows and {row.state for row in rows} == {"delivered"}
    assert len(provider.keys) == len(set(provider.keys)) == len(rows)
    assert answers() == [1] * len(rows)
    notes = OutboxEvent.objects.filter(previous_state="submitting").values_list(
        "evidence_note", flat=True
    )
    assert all('"stats":' in note for note in notes)
    if caplog is not None:
        assert not [row for row in caplog.records if row.levelname == "ERROR"]


def sent_in_bulk(families, monkeypatch, cut, status=FamilyDeliveryStatus.ACCEPTED):
    """Plan, prepare and send every Family's invitation; ``cut()`` just before."""
    harness, path = families
    bulk._one_batch(monkeypatch)
    provider = bulk.Provider(status)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(bulk.due()):
        bulk.plan()
        bulk.prepare_all(harness)
        cut()
        bulk.send_all(harness, path)
    return provider


@pytest.mark.parametrize("n", [1, 3, 6])
def test_a_batch_keeps_every_answer(families, monkeypatch, caplog, n):
    """A cut at the first, a middle and the last answer of one transaction.

    The lost answers are stored first, in their order, then the rest.
    """
    calls = []
    provider = sent_in_bulk(
        families,
        monkeypatch,
        lambda: calls.append(
            cut_at(monkeypatch, family_mail_dispatch, "finish_submission", n)
        ),
    )
    all_delivered(provider, caplog)
    order = [args[0] for args in calls[0]]
    lost = len(order) - (bulk.EXTRA + 1)
    assert lost >= 1 and order[n : n + lost] == order[n - lost : n]


def test_a_batch_waits_for_a_database_that_stays_away(families, monkeypatch):
    """For three seconds nobody can connect, as while PostgreSQL restarts.

    No session, and so no lock, is held while the sender waits.
    """
    settings = connection.settings_dict
    name = connection.ops.quote_name(settings["NAME"])
    pauses, timers = [], []
    real_sleep = outcome_storage.sleep

    def admin(allowed):
        """Open or close the database to everyone, from beside it."""
        with psycopg.connect(
            host=settings["HOST"],
            port=settings["PORT"],
            user=settings["USER"],
            password=settings["PASSWORD"],
            dbname="postgres",
            autocommit=True,
        ) as beside:
            beside.execute(f"ALTER DATABASE {name} ALLOW_CONNECTIONS {allowed}")
            if not allowed:
                beside.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname=%s",
                    [settings["NAME"]],
                )

    def sleep(seconds):
        """Pause as the product does, and look at what it holds."""
        assert connection.connection is None
        pauses.append(seconds)
        real_sleep(seconds)

    real_finish = family_mail_dispatch.finish_submission

    def finish(*args, **kwargs):
        """The database goes away at the second answer."""
        value = real_finish(*args, **kwargs)
        if not timers:
            admin(False)
            timers.append(Timer(3, admin, [True]))
            timers[0].start()
        return value

    monkeypatch.setattr(outcome_storage, "sleep", sleep)
    try:
        provider = sent_in_bulk(
            families,
            monkeypatch,
            lambda: monkeypatch.setattr(
                family_mail_dispatch, "finish_submission", finish
            ),
        )
    finally:
        for timer in timers:
            timer.join()
        admin(True)
    assert 2 <= len(pauses) <= 6
    all_delivered(provider)


@pytest.mark.parametrize(
    "status,state",
    [
        (FamilyDeliveryStatus.ACCEPTED, "delivered"),
        (FamilyDeliveryStatus.TRANSIENT, "retry_wait"),
    ],
)
def test_a_lost_confirmation_is_no_lost_answer(
    families, monkeypatch, caplog, status, state
):
    """The commit worked and the connection ended: nothing is stored twice.

    An email that waits for its next attempt could be claimed again by then.
    """
    real, cuts = family_mail_bulk.work_transaction, []

    @contextmanager
    def unconfirmed(**options):
        """Commit the first outcome transaction, then report a lost connection."""
        with real(**options):
            yield
        if calls and not cuts:
            cuts.append(True)
            connection.close()
            raise OperationalError("server closed the connection unexpectedly")

    calls = []
    real_finish = family_mail_dispatch.finish_submission

    def finish(*args, **kwargs):
        """Note that outcomes are being stored now."""
        calls.append(True)
        return real_finish(*args, **kwargs)

    monkeypatch.setattr(family_mail_bulk, "work_transaction", unconfirmed)
    monkeypatch.setattr(family_mail_dispatch, "finish_submission", finish)
    provider = sent_in_bulk(families, monkeypatch, lambda: None, status)
    rows = list(OutboxMessage.objects.all())
    assert cuts and {row.state for row in rows} == {state}
    assert answers() == [1] * len(rows) and len(provider.keys) == len(rows)
    assert not [row for row in caplog.records if row.levelname == "ERROR"]


def test_a_claim_that_ran_out_meanwhile_wins(families, monkeypatch):
    """The other process recovered the emails while this one waited.

    They stay "Not sure it arrived": the late answer is refused by the claim,
    and nobody sends them again.
    """
    harness, path = families

    def recover():
        """A lease later, the other mail process looks after each Task."""
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
        bulk._expire_leases()
        runs = list(
            TaskRun.objects.filter(
                task_type=family_mail_dispatch.TASK_TYPE, state="running"
            ).values_list("pk", flat=True)
        )
        owner = bulk.mail_owner(harness, path, bulk=None)
        with connection.cursor() as cursor:
            cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_mail_dispatch")
        for run_id in runs:
            assert recover_hint(
                run_id,
                queue=WorkQueue.MAIL,
                worker_id=uuid4(),
                handlers={family_mail_dispatch.TASK_TYPE: owner},
            )

    monkeypatch.setattr(outcome_storage, "sleep", lambda seconds: elsewhere(recover))
    provider = sent_in_bulk(
        families,
        monkeypatch,
        lambda: cut_at(monkeypatch, family_mail_dispatch, "finish_submission", 3),
    )
    with campaign_clock(bulk.due()):
        bulk.send_all(harness, path)
    states = set(OutboxMessage.objects.values_list("state", flat=True))
    assert states == {"delivery_unknown"}
    assert len(provider.keys) == len(set(provider.keys)) == bulk.EXTRA + 1
    assert answers() == [1] * (bulk.EXTRA + 1)


def test_one_email_alone_keeps_its_answer(families, monkeypatch):
    """The per-task path: receipts, test emails, report emails, leftovers."""
    harness, path = families
    provider = bulk.Provider()
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(bulk.due()):
        bulk.plan()
        bulk.prepare_all(harness)
        cut_at(monkeypatch, family_mail_delivery_tasks, "finish_submission")
        run_id = bulk.family_hint()
        bulk.single(harness, path, run_id)
    message = OutboxMessage.objects.get(task_id=run_id)
    assert message.state == "delivered" and len(provider.calls) == 1
    assert TaskRun.objects.get(pk=run_id).state == "succeeded"


def test_a_cut_in_a_best_effort_step_loses_nothing(dispatch_worker, monkeypatch):
    """Opening the follow-up catches its own error, and its cut loses all."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        cuts = cut_at(monkeypatch, address_retry, "follows_up")
        _, _, message, _ = follow_ups.partly_accepted(dispatch_worker, monkeypatch)
    # Asked once before the cut, and again when all is stored anew.
    assert len(cuts) == 2 and message.state == "delivered"
    assert AddressRetry.objects.get().message_id == message.pk


def test_an_address_follow_up_keeps_its_answer(dispatch_worker, monkeypatch):
    """The follow-up's email was accepted, whatever happened to the database."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        harness, path, _, _ = follow_ups.partly_accepted(dispatch_worker, monkeypatch)
        sent = []

        def provider(value, settings, mail, **kwargs):
            """Accept the one address."""
            sent.append(mail)
            return FamilyDeliveryResult(
                FamilyDeliveryStatus.ACCEPTED, len(mail.recipients)
            )

        monkeypatch.setattr(address_retry, "submit_family", provider)
        owner = follow_ups.follow_up_owner(harness, path)
        cut_at(monkeypatch, address_retry, "settled")
        retry = follow_ups.run_follow_up(owner, AddressRetry.objects.get())
    assert retry.state == "finished" and len(sent) == 1


def test_a_batch_of_leader_emails_keeps_every_answer(leaders, monkeypatch):
    """Ministry leaders' emails are stored by the same function."""
    store, path = leaders
    provider = leader_tests.Provider()
    monkeypatch.setattr(
        "parishkit.stewardship.family_delivery_process.submit_weekly", provider
    )
    leader_tests.prepared(store, [leader_tests.address(n) for n in range(5)])
    cut_at(monkeypatch, leader_email_bulk, "finish_submission", 3)
    owner = leader_tests.handler(store, path)
    leader_tests.drain(owner, leader_tests.emails()[0])
    states = [message.state for message in leader_tests.emails()]
    assert states == ["delivered"] * 5
    assert len(provider.calls) == 5 and answers() == [1] * 5


def test_an_alert_email_keeps_its_answer(routing, tmp_path, monkeypatch):
    """Alerts and notices to Administrators."""
    recipient, path = alerts.allocated(routing)[0], tmp_path / "workspace"
    write_private(path, b"synthetic-workspace")
    calls = []

    def submit(*args, **kwargs):
        """Accept it."""
        calls.append(True)
        return FamilyDeliveryResult(FamilyDeliveryStatus.ACCEPTED, 1)

    monkeypatch.setattr(operational_mail_tasks, "submit_operational_mail", submit)
    cut_at(monkeypatch, operational_mail_tasks, "finish_submission")
    owner = composite_handler(routing[0], credential_path=path)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        assert execute_hint(
            recipient.outbox.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={"outbox_delivery": owner},
        )
    assert OutboxMessage.objects.get(pk=recipient.outbox_id).state == "delivered"
    assert calls == [True]


def test_a_slack_alert_keeps_its_answer(slack_setup, monkeypatch):
    """The Slack alert has a claim and a second try of its own."""
    (identifier,) = slack.schedule()
    calls = []

    def submit(*args, **kwargs):
        """Accept it."""
        calls.append(True)
        return DeliveryOutcome.ACCEPTED

    monkeypatch.setattr(operational_slack_tasks, "submit_operational_slack", submit)
    cut_at(monkeypatch, operational_slack_tasks, "finish_submission")
    assert slack.consume(identifier, slack_setup)
    assert OperationalSlackResult.objects.get().outcome == "accepted"
    assert calls == [True]


def test_a_campaign_test_email_keeps_its_answer(campaign_test, monkeypatch):
    """The test email an Administrator sends from an email's page."""
    campaign_tests.queue(campaign_test)
    calls = []

    def submit(*args, **kwargs):
        """Accept it."""
        calls.append(True)
        return DeliveryOutcome.ACCEPTED

    monkeypatch.setattr(campaign_mail_tasks, "submit_sample", submit)
    cut_at(monkeypatch, campaign_mail_tasks, "finish_submission")
    assert campaign_tests.deliver(campaign_test).state == "accepted"
    assert calls == [True]


def test_a_setup_test_email_keeps_its_answer(setup_service, monkeypatch, tmp_path):
    """The test email of the setup wizard."""
    *_, delivery = setup_tests.prepared(setup_service, monkeypatch, tmp_path)
    monkeypatch.setattr(
        setup_mail_tasks,
        "_receive",
        lambda *args: WorkspaceCandidate(b"synthetic-private-workspace"),
    )
    calls = []

    def submit(*args, **kwargs):
        """Accept it."""
        calls.append(True)
        return DeliveryOutcome.ACCEPTED

    monkeypatch.setattr(setup_mail_tasks, "submit_sample", submit)
    cut_at(monkeypatch, setup_mail_tasks, "finish_submission")
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        assert setup_tests.execute(delivery)
    assert SetupMailDelivery.objects.get().state == "accepted"
    assert calls == [True]
