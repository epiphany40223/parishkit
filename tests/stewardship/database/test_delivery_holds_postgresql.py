"""Sent mail's sending limit note under the real web login (#382 M3a).

The note reads the mail consumers' service status records and the Family
emails waiting on a longer retry backoff, through columns the web login
already reads; it never reads a refused address.
"""

from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.db import connection, transaction

from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.delivery_reads import read_sending_holds
from parishkit.stewardship.outside_status import failing_parts
from parishkit.stewardship.service_status import ServiceStatusReporter

from .campaign_builders import campaign_clock
from .role_grants import web_login
from .task_logins import task_login
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_mail_daily_limit_postgresql import submit

pytestmark = pytest.mark.django_db(transaction=True)


def holds(now=None):
    """Read the note's facts as the Sent mail page does (at ``now``)."""
    with web_login():
        return read_sending_holds(now or database_now())


def report(process, sender):
    """One mail consumer reports ``sender`` (state, seconds until) for itself."""
    reporter = ServiceStatusReporter(
        "mail-dispatch", process=process, sender=lambda: sender
    )
    with task_login(ServiceRole.MAIL_DISPATCH):
        assert reporter.report(connect=True)


@pytest.mark.parametrize(
    "result,throttled",
    [
        # Every address refused temporarily: the 15-minute throttle step.
        (FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,)), True),
        # A policy refused them (#3747): stored, and so read, the same.
        (
            FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,), by_policy=True),
            True,
        ),
        # A Gmail rate limit answering this one message waits 15 minutes too.
        (FamilyDeliveryResult(Status.TRANSIENT, 1, limit="rate"), True),
        # An ordinary temporary refusal retries within the usual schedule.
        (FamilyDeliveryResult(Status.TRANSIENT, 1), False),
    ],
)
def test_only_a_longer_backoff_is_named(family_mail, result, throttled):  # noqa: F811
    """A throttled email is counted with its due time; a usual retry is not."""
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        assert holds() is None
        assert submit(message, family_mail, result).state.value == "retry_wait"
    message.refresh_from_db()
    found = holds()
    if not throttled:
        assert found is None
        return
    assert found["throttled"] == 1 and found["throttled_due"] == message.not_before
    assert not found["daily_limit"] and not found["gmail_held"]
    # Once the retry time has passed, the email is still counted but no
    # past time is named.
    late = holds(message.not_before + timedelta(seconds=1))
    assert late["throttled"] == 1 and late["throttled_due"] is None


def test_a_stopped_sender_is_named_while_a_family_email_waits(
    family_mail,  # noqa: F811
):
    """A halt or an outage's pause holds nothing until an email waits (#3734)."""
    report("main", ("halted", None))
    report("mail", ("outage_paused", 300.0))
    assert holds() is None
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        prepare(family_mail)
    found = holds()
    assert found["halted"] and found["outage"]
    assert timedelta(minutes=4) < found["outage_until"] - database_now()
    assert not found["daily_limit"] and not found["gmail_held"]
    assert found["throttled"] == 0


def test_only_the_current_campaign_and_mode_are_counted(family_mail):  # noqa: F811
    """A throttled email of another mode or campaign is not the page's concern."""
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        result = FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,))
        assert submit(message, family_mail, result).state.value == "retry_wait"
    assert holds()["throttled"] == 1
    configuration = SystemConfiguration.objects.get()
    assert configuration.mode == message.mode == "testing"
    for change in (dict(mode="production"), dict(current_campaign=None)):
        # The runtime row's own guard admits only real mode and campaign
        # transitions; this test only needs another value to read.
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "ALTER TABLE stewardship_system_configuration DISABLE TRIGGER USER"
            )
            SystemConfiguration.objects.update(**change)
            assert holds() is None
            transaction.set_rollback(True)
    assert holds()["throttled"] == 1


def test_status_counts_a_halt_only_while_families_emails_are_due(
    family_mail,  # noqa: F811
):
    """/status (#3764), by web's own login: a halted sender is "not ok" in
    Production with a campaign that is scheduled or open, and nowhere else."""
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.campaigns.models import Campaign

    def halted():
        """Whether /status counts the halt; its SQL limits end here."""
        with web_login():
            failing = failing_parts(Mock(ping=Mock(return_value=True)))
            with connection.cursor() as cursor:
                cursor.execute("RESET statement_timeout")
                cursor.execute("RESET lock_timeout")
        assert "database" not in failing
        return "mail-halted" in failing

    report("main", ("halted", None))
    assert not halted()
    for state, expected in (
        ("draft", False),
        ("scheduled", True),
        ("active", True),
        ("closed", False),
    ):
        # As above: the guards admit only real transitions, and this test
        # only needs the values to read.
        with transaction.atomic(), connection.cursor() as cursor:
            for table in ("stewardship_system_configuration", "stewardship_campaign"):
                cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
            SystemConfiguration.objects.update(mode="production")
            Campaign.objects.update(state=state)
            assert halted() is expected, state
            transaction.set_rollback(True)


def test_status_counts_an_outage_of_an_hour_while_its_emails_are_due(
    family_mail,  # noqa: F811
):
    """/status (#4280), by web's own login and rights: tries that didn't reach
    the mail service, stored by the real sender, over an hour, of two emails and
    with nothing accepted. What the senders report of themselves decides nothing."""
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.campaigns.models import Campaign
    from parishkit.stewardship.jobs.outbox_models import OutboxEvent, OutboxMessage

    def outage():
        """Whether /status counts an outage; its SQL limits end here."""
        with web_login():
            failing = failing_parts(Mock(ping=Mock(return_value=True)))
            with connection.cursor() as cursor:
                cursor.execute("RESET statement_timeout")
                cursor.execute("RESET lock_timeout")
        assert "database" not in failing
        return "mail-outage" in failing

    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(family_mail)
        result = FamilyDeliveryResult(Status.UNAVAILABLE, 1)
        assert submit(message, family_mail, result).state.value == "retry_wait"
    tried = OutboxEvent.objects.get(message=message, reason="smtp_unavailable")
    report("main", ("outage_paused", 300.0))
    report("mail", ("running", None))
    # As above: the guards admit only real transitions and times, and this
    # test only needs the values to read.
    with transaction.atomic(), connection.cursor() as cursor:
        for table in (
            "stewardship_system_configuration",
            "stewardship_campaign",
            "stewardship_outbox_message",
            "stewardship_outbox_event",
        ):
            cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
        SystemConfiguration.objects.update(mode="production")
        Campaign.objects.update(state="active")
        OutboxMessage.objects.update(
            mode="production", routing="production", rehearsal_epoch_id=None
        )
        now = database_now()

        # A second email of the campaign, and one of no campaign. Nothing here
        # is committed, so the rows that they would name are never missed.
        second = OutboxMessage.objects.get(pk=message.pk)
        epoch = message.rehearsal_epoch_id
        second.pk = second.id = uuid4()
        second.semantic_key, second.command_id = uuid4(), uuid4()
        second.task_id = uuid4()
        OutboxMessage.objects.bulk_create([second])

        def store(minutes, reason="smtp_unavailable", email=message.pk):
            """One more outcome of an email, so many minutes ago."""
            tried.message_id = email
            tried.pk = tried.id = uuid4()
            tried.command_id = uuid4()
            tried.version += 1
            tried.reason = reason
            tried.created_at = now - timedelta(minutes=minutes)
            OutboxEvent.objects.bulk_create([tried])

        assert not outage()
        for minutes in (50, 40, 30, 20, 10):
            store(minutes)
        assert not outage()
        store(61)
        # One email that always fails is no outage.
        assert not outage()
        store(15, email=second.pk)
        assert outage()
        for state in ("pending", "submitting", "retry_wait"):
            OutboxMessage.objects.update(state=state)
            assert outage(), state
        with transaction.atomic():
            # Nothing is due any more, though nothing was accepted either.
            OutboxMessage.objects.update(
                state="cancelled",
                finished_at=now,
                sealed_substitutions=None,
                sealed_key_id=None,
            )
            assert not outage()
            transaction.set_rollback(True)
        for state, expected in (("scheduled", True), ("closed", False)):
            Campaign.objects.update(state=state)
            assert outage() is expected, state
        Campaign.objects.update(state="active")
        SystemConfiguration.objects.update(mode="testing")
        assert not outage()
        SystemConfiguration.objects.update(mode="production")
        assert outage()
        with transaction.atomic():
            # Emails left from Testing are not the campaign's.
            OutboxMessage.objects.update(
                mode="testing", routing="testing_override", rehearsal_epoch_id=epoch
            )
            assert not outage()
            transaction.set_rollback(True)
        assert outage()
        # Any email that went out proves the mail service, whatever it was.
        store(5, "smtp_accepted", email=uuid4())
        assert not outage()
        transaction.set_rollback(True)


def test_running_senders_report_the_daily_and_gmail_limits():
    """The sender states come from the consumers' own status records."""
    report("main", ("running", None))
    assert holds() is None
    report("main", ("daily_limit", None))
    found = holds()
    assert found["daily_limit"] and not found["gmail_held"]
    assert found["gmail_until"] is None and found["throttled"] == 0
    report("mail", ("gmail_held", 900.0))
    found = holds()
    assert found["daily_limit"] and found["gmail_held"]
    now = database_now()
    assert (
        timedelta(minutes=14)
        < found["gmail_until"] - now
        <= timedelta(minutes=15, seconds=5)
    )
