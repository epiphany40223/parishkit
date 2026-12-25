"""A halt of Family mail while the alert about an earlier one is open (#3866).

In the real order of events: halt, alert, Clear the halt, and the next email
halts again, by a send or by a follow-up to one address. Halted senders send
nothing, so nothing is observed any more; the collector alone must tell of the
second halt, once, when the gap between notices is over. Beside that, what ends
the alert after a restart, after an email that crossed the halt, and in an
outage long after a halt.
"""

from datetime import timedelta

import pytest
from django.db import connection

from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import address_retry, family_mail_delivery_tasks
from parishkit.stewardship.jobs.address_retry_models import HALTED, AddressRetry
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalNotice,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.outbox_models import OutboxEvent, OutboxMessage

from . import response_builders
from .auth_builders import unguarded
from .campaign_builders import campaign_clock
from .test_address_retry_postgresql import run_follow_up
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    due,
    families,
    mail_owner,
    plan,
    prepare_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_stop_postgresql import production
from .test_mail_halt_clear_postgresql import sender_status
from .test_mail_health_postgresql import collect, observe  # noqa: F401
from .test_operational_fanout_postgresql import consume as fanout
from .test_operational_fanout_postgresql import schedule as schedule_fanout
from .test_refused_row_postgresql import Script, accept, lasting_fault

pytestmark = pytest.mark.django_db(transaction=True)
KIND = "mail_provider_unavailable"
# Every stored time that the alert's rules compare, by table.
TIMES = {
    "ops_incident": ("first_seen", "last_seen", "last_notice_at"),
    "ops_notice": ("first_seen", "observed_at"),
    "outbox_event": ("submitted_at", "created_at"),
    "outbox_address_retry": ("submitted_at", "finished_at"),
    "service_status": ("started_at", "reported_at", "sender_since"),
}


def minutes_pass(count):
    """Let ``count`` minutes pass: move what is stored that far back, with the
    order and the distances kept, as only the owner could."""
    with unguarded(), connection.cursor() as cursor:
        for table, columns in TIMES.items():
            moved = ", ".join(
                f"{name}={name}-make_interval(mins=>{count})" for name in columns
            )
            cursor.execute(f"UPDATE stewardship_{table} SET {moved}")


def report(state):
    """The mail sender's status record says ``state`` now."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM stewardship_service_status")
    sender_status(state)


def incident():
    """The one incident about mail there has been."""
    return OperationalIncident.objects.get(kind=KIND)


def phases():
    """Every notice about mail, oldest first."""
    return list(
        OperationalNotice.objects.filter(incident__kind=KIND)
        .order_by("incident__first_seen", "incident_version")
        .values_list("phase", flat=True)
    )


def clear(circuit):
    """What an Administrator's Clear the halt does in the mail sender."""
    assert circuit.lift(circuit.current_halt()[0]) is True
    report("running")


@pytest.fixture
def two_addresses(monkeypatch):
    """The first Family has two addresses. Named before ``families``."""
    original = response_builders.response_source

    def source():
        """The corpus with a second address for that Family's head."""
        data = original()
        data.members[3]["emailAddress"] = "valid@example.org; zother@example.org"
        return data

    monkeypatch.setattr(response_builders, "response_source", source)


@pytest.mark.parametrize("by", ["a send", "a follow-up"])
def test_a_second_halt_is_told_of_once_the_gap_is_over(
    two_addresses,
    families,  # noqa: F811
    collect,  # noqa: F811
    monkeypatch,
    by,
):
    """Halted a minute after the clear, within the gap: counted at once, and
    told of by itself when the gap is over, once, though nothing is sent."""
    harness, path = families
    harness = production(harness)
    monkeypatch.setattr(address_retry, "RECIPIENT_RETRY_SECONDS", (1, 1, 1, 1))

    def partly(count):
        """Accepted, but for now refused for the second address."""
        assert count == 2
        return FamilyDeliveryResult(Status.ACCEPTED, 2, transient=(1,))

    provider = Script(partly, lasting_fault)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    monkeypatch.setattr(
        address_retry, "submit_family", lambda *a, **k: lasting_fault(1)
    )
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        messages = list(OutboxMessage.objects.filter(purpose="initial"))
        messages.sort(key=lambda row: row.family.family_duid >= 10000)
        two, first, second, third, *_ = messages
        owner = mail_owner(harness, path, bulk=None)
        circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
        single(harness, path, two.task_id, owner)
        retry = AddressRetry.objects.get()

        # 10:00, halted, and the alert.
        single(harness, path, first.task_id, owner)
        assert circuit.stopped
        report("halted")
        collect()
        assert phases() == ["opened"]

        # 10:10, cleared. The next email a minute later halts again.
        minutes_pass(10)
        clear(circuit)
        collect()
        minutes_pass(1)
        if by == "a send":
            single(harness, path, second.task_id, owner)
        else:
            handler = address_retry.retry_handler(
                harness.service.store,
                private=harness.rings.private,
                public_origin="http://localhost:8000",
                credential_path=path,
                circuit=circuit,
            )
            assert run_follow_up(handler, retry).reason == HALTED
        assert circuit.stopped
        sent = OutboxEvent.objects.filter(submitted_at__isnull=False).count()
        report("halted")
        collect()
        assert incident().occurrences == 2 and phases() == ["opened"]

        # 10:14, within the gap still; 10:16, after it.
        minutes_pass(3)
        report("halted")
        collect()
        assert incident().occurrences == 2 and phases() == ["opened"]
        minutes_pass(2)
        report("halted")
        collect()
        assert incident().occurrences == 3 and phases() == ["opened", "repeated"]
        for identifier in schedule_fanout():
            assert fanout(identifier, harness.service.store)
        assert OperationalRecipient.objects.filter(
            cohort__notice__incident__kind=KIND, cohort__notice__phase="repeated"
        ).exists()

        # The same halt is never told of again, however long it lasts.
        for minutes in (1, 20, 600):
            minutes_pass(minutes)
            report("halted")
            collect()
        assert incident().occurrences == 3 and phases() == ["opened", "repeated"]
        assert OutboxEvent.objects.filter(submitted_at__isnull=False).count() == sent

        # Cleared, and a Family email accepted, it ends.
        clear(circuit)
        provider.answers = (accept,)
        single(harness, path, third.task_id, owner)
        report("running")
        collect()
    assert phases() == ["opened", "repeated", "resolved"]


def test_a_fault_that_keeps_coming_back_sends_one_notice_a_gap(
    families,  # noqa: F811
    collect,  # noqa: F811
    monkeypatch,
):
    """Three more halts, each after a clear: one notice for the two within the
    first gap, and one for the next, only after the longer second gap."""
    harness, path = families
    monkeypatch.setattr(
        family_mail_delivery_tasks, "submit_family", Script(lasting_fault)
    )
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        owner = mail_owner(harness, path, bulk=None)
        circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
        tasks = [row.task_id for row in OutboxMessage.objects.filter(purpose="initial")]

        def halt():
            """The next email meets the fault, and a minute passes."""
            single(harness, path, tasks.pop(), owner)
            assert circuit.stopped
            report("halted")
            collect()
            minutes_pass(1)

        def wait(minutes):
            """That long halted, looked at once a minute."""
            for _ in range(minutes):
                minutes_pass(1)
                report("halted")
                collect()

        halt()
        for _ in range(2):
            clear(circuit)
            halt()
        assert phases() == ["opened"]
        wait(20)
        assert phases() == ["opened", "repeated"]
        # The second gap is as long as the incident was old at that notice.
        told = incident()
        assert told.last_notice_at - told.first_seen < timedelta(minutes=17)
        clear(circuit)
        halt()
        assert phases() == ["opened", "repeated"]
        wait(20)
    assert phases() == ["opened", "repeated", "repeated"]


def test_a_second_halt_that_was_cleared_is_not_told_of(
    families,  # noqa: F811
    collect,  # noqa: F811
    monkeypatch,
):
    """Cleared before the gap was over, with no email due since: the alert
    stays open and says nothing, also once the sender's report is old."""
    harness, path = families
    monkeypatch.setattr(
        family_mail_delivery_tasks, "submit_family", Script(lasting_fault)
    )
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        owner = mail_owner(harness, path, bulk=None)
        circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
        for message in OutboxMessage.objects.filter(purpose="initial")[:2]:
            single(harness, path, message.task_id, owner)
            assert circuit.stopped
            report("halted")
            collect()
            minutes_pass(1)
            clear(circuit)
        minutes_pass(20)
        collect()
        report("running")
        collect()
    assert incident().resolved_at is None
    assert incident().occurrences == 2 and phases() == ["opened"]


def test_an_email_that_crossed_the_halt_and_a_restart_end_nothing(
    families,  # noqa: F811
    collect,  # noqa: F811
    monkeypatch,
):
    """The other sender's email, handed over before the halt and accepted after
    it, proves nothing, nor does the halted process's last report once it is
    old. One handed over since does."""
    harness, path = families
    monkeypatch.setattr(
        family_mail_delivery_tasks, "submit_family", Script(lasting_fault, accept)
    )
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        first, second, third, *_ = OutboxMessage.objects.filter(purpose="initial")
        single(harness, path, first.task_id)
        report("halted")
        collect()
        # Each new owner's circuit is not halted: the other sender, a restart.
        single(harness, path, second.task_id)
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_outbox_event SET submitted_at="
                "(SELECT submitted_at FROM stewardship_outbox_event "
                "WHERE reason='smtp_systemic') WHERE reason='smtp_accepted'"
            )
            assert cursor.rowcount == 1
        minutes_pass(4)
        observe()
        assert incident().resolved_at is None
        single(harness, path, third.task_id)
        observe()
    assert incident().resolved_at is not None


def test_an_old_halt_that_is_over_holds_no_later_outage_open(
    families,  # noqa: F811
    collect,  # noqa: F811
    monkeypatch,
):
    """After a halt that an accepted email ended, an outage's incident ends on
    any healthy result: here a refusal of one address."""
    harness, path = families

    def outage(count):
        """No connection."""
        return FamilyDeliveryResult(Status.UNAVAILABLE, count)

    def bad_address(count):
        """The service works, and refuses the address."""
        return FamilyDeliveryResult(
            Status.PERMANENT, count, permanent=tuple(range(count))
        )

    script = Script(lasting_fault, accept, outage, outage, outage, bad_address)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", script)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        tasks = [row.task_id for row in OutboxMessage.objects.filter(purpose="initial")]
        for task in tasks[:2]:
            single(harness, path, task)
            collect()
        assert phases() == ["opened", "resolved"]
        minutes_pass(600)
        for task in tasks[2:5]:
            single(harness, path, task)
        collect()
        assert phases() == ["opened", "resolved", "opened"]
        single(harness, path, tasks[5])
        collect()
    assert phases() == ["opened", "resolved", "opened", "resolved"]
