"""A send whose emails the mail service refuses one after another (#3744).

On the path that sends a campaign: three different Families refused in a
row, by either mail sender, halt sending and raise the alert; anything less
does not. Then System health says why, and after a changed text and the
clear every Family gets exactly one accepted email, and only Family mail
accepted after the halt ends its incident. The counting itself is in
``../test_refused_row.py``.
"""

from datetime import timedelta

import pytest
from django.db import connection

from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    ProviderHealth,
)
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import (
    family_mail_delivery_tasks,
    family_mail_dispatch,
    family_mail_results,
    mail_halt,
    refused_row,
)
from parishkit.stewardship.jobs.family_mail_bulk import BulkSettings
from parishkit.stewardship.jobs.mail_halt import HaltRefusal, halt_refusal
from parishkit.stewardship.jobs.mail_halt_models import (
    MailboxCheck,
    MailHalt,
    MailHaltClear,
)
from parishkit.stewardship.jobs.operational_content import (
    IncidentKind,
    IncidentLevel,
)
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_storage import record_observation
from parishkit.stewardship.jobs.outbox_models import (
    OutboxEvent,
    OutboxMessage,
    OutboxRender,
)
from parishkit.stewardship.jobs.recipient_models import RecipientRefusal

from .auth_builders import (  # noqa: F401
    auth_service,
    google,
    signed_in,
    unguarded,
)
from .campaign_builders import campaign_clock
from .task_logins import task_login
from .test_configuration_service_postgresql import (  # noqa: F401
    as_config_installer,
    config_role,
)
from .test_delivery_resolution_postgresql import resolve
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    EXTRA,
    Provider,
    _never,
    _one_batch,
    due,
    families,
    mail_owner,
    plan,
    prepare_all,
    send_all,
    single,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_family_send_rest_postgresql import emails_of, invitation, prepare_each
from .test_family_send_stop_carry_postgresql import CORRECTED, apply, email_change
from .test_family_send_stop_postgresql import production
from .test_mail_halt_clear_page_postgresql import (
    dispatch_settle,
    get,
    post,
    region,
    sender_status,
    token_of,
)
from .test_mail_health_postgresql import collect, observe  # noqa: F401
from .test_operational_dispatch_postgresql import begin as begin_alert
from .test_operational_dispatch_postgresql import claim as claim_alert
from .test_operational_dispatch_postgresql import finish_submission as finish_alert
from .test_operational_fanout_postgresql import consume as fanout
from .test_operational_fanout_postgresql import schedule as schedule_fanout
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)
CODE = "550 5.7.1"


@pytest.fixture(autouse=True)
def fresh_statistics(monkeypatch):
    """A refusal's code is stored with the send statistics, which a process
    stops storing for five minutes once a database refused them: an earlier
    test of an older database must not decide what these see."""
    monkeypatch.setattr(
        family_mail_results,
        "_admitted",
        {"value": None, "checked": 0.0, "refused": False},
    )


def at_data(count):
    """The email itself refused, in answer to the data."""
    return FamilyDeliveryResult(Status.PERMANENT, count, refused=CODE)


def for_now(count):
    """Every address refused by a policy, so refused for now (#3747)."""
    return FamilyDeliveryResult(
        Status.TRANSIENT,
        count,
        transient=tuple(range(count)),
        by_policy=True,
        refused=CODE,
    )


class Script(Provider):
    """A provider that answers from a list of builders, the last for ever."""

    def __init__(self, *answers):
        """``answers`` each build a result for a number of recipients."""
        super().__init__()
        self.answers = answers
        self.accepted = []

    def __call__(self, value, settings, mail, **options):
        """Record the email as ``Provider`` does, then give the next answer."""
        count = super().__call__(value, settings, mail, **options).recipient_count
        result = self.answers[min(len(self.calls), len(self.answers)) - 1](count)
        if result.status is Status.ACCEPTED:
            self.accepted.append(mail.semantic_key)
        return result


def limited(count):
    """The email held at a limit of its own, as by "550 5.7.1 This email has
    been rate limited" (#4093; test_smtp_replies.py reads the reply)."""
    return FamilyDeliveryResult(Status.TRANSIENT, count, limit="message")


def busy(count):
    """The recipient's own mailbox gets too much mail just now."""
    return FamilyDeliveryResult(Status.TRANSIENT, count, limit="recipient")


def accept(count):
    """An accepted email."""
    return FamilyDeliveryResult(Status.ACCEPTED, count)


def alerts():
    """The CRITICAL entries whose trigger alerts every Administrator."""
    return OperationalLog.objects.filter(event="mail_provider_failed", level="CRITICAL")


def invitations(state):
    """How many invitations are in ``state``."""
    return OutboxMessage.objects.filter(purpose="initial", state=state).count()


def waits_over():
    """End every wait of emails and their tasks, real time on the database
    clock, as only the owner could."""
    with unguarded(), connection.cursor() as cursor:
        for table in ("outbox_message", "task_run"):
            cursor.execute(
                f"UPDATE stewardship_{table} SET not_before=clock_timestamp() "
                "WHERE state='retry_wait'"
            )


def alert_email(harness, kind, result):
    """Send the one Administrator's alert about ``kind``, answered ``result``."""
    store = harness.service.store
    for identifier in schedule_fanout():
        assert fanout(identifier, store)
    outbox = (
        OperationalRecipient.objects.select_related("outbox")
        .get(cohort__notice__incident__kind=kind)
        .outbox
    )
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim_alert(outbox, store)
        begin_alert(outbox, execution, store)
        finish_alert(outbox.pk, execution.claim, result)


@pytest.mark.parametrize("refusal", [at_data, for_now])
@pytest.mark.parametrize("live", [False, True], ids=["testing", "production"])
def test_a_wall_halts_the_send_at_the_third_family(
    families,  # noqa: F811
    monkeypatch,
    refusal,
    live,
):
    """Three emails go out and no more; the third is Failed and raises the
    alert, the rest wait unsent, no address is set aside, and only the code
    is stored."""
    harness, path = families
    if live:
        harness = production(harness)
    _one_batch(monkeypatch)
    provider = Script(refusal)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        owner = send_all(harness, path)
        circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
        assert circuit.stopped
        assert halt_refusal(circuit.current_halt()[0]) == HaltRefusal(3, CODE)
        # Another hint sends nothing more.
        send_all(harness, path, owner)
    assert len(provider.calls) == len(set(provider.keys)) == 3
    failed = 3 if refusal is at_data else 1
    assert invitations("permanent_failure") == failed
    assert invitations("retry_wait") == EXTRA + 1 - failed
    [entry] = alerts()
    assert entry.context["failure"] == "smtp_systemic"
    assert not RecipientRefusal.objects.exists()
    notes = OutboxEvent.objects.filter(evidence_note__contains='"refused_reply":550')
    assert notes.count() == 3
    assert all('"refused_status":5007001' in event.evidence_note for event in notes)


@pytest.mark.parametrize(
    "answers",
    [
        # Refused, refused, accepted, and again: never three in a row.
        (at_data, at_data, accept, for_now, at_data, accept),
        # A refusal with no code to count, as for a bad address.
        (lambda count: FamilyDeliveryResult(Status.PERMANENT, count),),
    ],
    ids=["accepted between", "not of the email"],
)
def test_a_healthy_send_goes_on(families, monkeypatch, answers):  # noqa: F811
    """Every email of the send is tried, nothing halts and nobody is alerted."""
    harness, path = families
    _one_batch(monkeypatch)
    provider = Script(*answers)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    assert len(provider.calls) == EXTRA + 1
    assert not family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped
    assert not alerts().exists()


def told(caplog):
    """The CRITICAL lines that say that all sending waits at a rate limit."""
    return [
        record
        for record in caplog.records
        if record.levelname == "CRITICAL" and "its rate" in record.getMessage()
    ]


@pytest.mark.parametrize("bulk", [True, False], ids=["bulk", "per task"])
def test_a_limit_of_the_sender_holds_the_send_and_then_goes_on(
    families,  # noqa: F811
    monkeypatch,
    caplog,
    bulk,
):
    """Google answers every email with a rate limit (#4093). After three
    Families all mail waits 15 minutes, and that is said, in the log and as
    the sender's state. Nothing halts or fails, and no address is set aside.
    After the wait one Family more is enough to wait again; once Google takes
    the emails, each Family gets exactly one, with nothing to clear."""
    harness, path = families
    _one_batch(monkeypatch)
    # No try is spent: more limits than tries still fail nothing.
    monkeypatch.setattr(family_mail_dispatch, "MAX_ATTEMPTS", 1)
    provider = Script(limited)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        owner = mail_owner(harness, path, *([] if bulk else [None]))
        circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT

        def send():
            """Offer every waiting email once, by the path under test."""
            if bulk:
                return send_all(harness, path, owner)
            waiting = OutboxMessage.objects.filter(purpose="initial")
            for task in list(
                waiting.exclude(state="delivered").values_list("task_id", flat=True)
            ):
                single(harness, path, task, owner)

        def wait():
            """The hold and every email's own wait are over."""
            circuit.limit_until = 0.0
            waits_over()

        send()
        assert len(provider.calls) == len(set(provider.keys)) == 3
        assert 0 < circuit.limit_remaining() <= 900
        assert circuit.sender_state()[0] == "gmail_held"
        assert len(told(caplog)) == 1
        wait()
        send()
        # The three again at most, and one Family that wasn't refused before.
        assert 4 <= len(provider.calls) <= 7 and len(set(provider.keys)) == 4
        assert circuit.limit_remaining() > 0 and len(told(caplog)) == 2
        assert not circuit.stopped
        assert not invitations("permanent_failure")
        provider.answers = (accept,)
        for _ in range(2):
            wait()
            send()
    assert circuit.limit_remaining() == 0 and len(told(caplog)) == 2
    assert invitations("delivered") == EXTRA + 1
    assert len(provider.accepted) == len(set(provider.accepted)) == EXTRA + 1
    assert not alerts().exists() and not RecipientRefusal.objects.exists()


@pytest.mark.parametrize("bulk", [True, False], ids=["bulk", "per task"])
def test_full_mailboxes_of_recipients_never_hold_the_others(
    families,  # noqa: F811
    monkeypatch,
    caplog,
    bulk,
):
    """Recipients whose own mailboxes get too much mail just now, however many
    in a row, wait alone: every other email is still offered (#4093)."""
    harness, path = families
    _one_batch(monkeypatch)
    provider = Script(*[busy] * EXTRA, accept)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        owner = mail_owner(harness, path, *([] if bulk else [None]))
        if bulk:
            send_all(harness, path, owner)
        else:
            for message in list(OutboxMessage.objects.filter(purpose="initial")):
                single(harness, path, message.task_id, owner)
    assert len(provider.calls) == len(set(provider.keys)) == EXTRA + 1
    circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
    assert circuit.limit_remaining() == 0 and not circuit.stopped
    assert not told(caplog)
    assert invitations("delivered") == 1 and invitations("retry_wait") == EXTRA
    assert not RecipientRefusal.objects.exists()


def test_limits_between_refusals_do_not_hide_a_wall(families, monkeypatch):  # noqa: F811
    """A limit is no acceptance: three Families refused still halt sending,
    with rate-limited ones in between, and only those three count."""
    harness, path = families
    _one_batch(monkeypatch)
    provider = Script(at_data, limited, at_data, limited, at_data)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
    circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
    assert circuit.stopped and len(provider.calls) == 5
    assert halt_refusal(circuit.current_halt()[0]) == HaltRefusal(3, CODE)
    assert invitations("permanent_failure") == 3


def test_the_row_is_counted_across_batches_and_senders(
    families,  # noqa: F811
    monkeypatch,
):
    """One email a batch, by two senders in turn: the stored outcomes of both
    make the row, and the third refusal halts the sender that got it."""
    harness, path = families
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", Script(at_data))
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        tasks = [
            message.task_id
            for message in OutboxMessage.objects.filter(purpose="initial")[:3]
        ]
        halted = []
        for task in tasks:
            # A new owner each time: nothing is remembered in the process.
            single(harness, path, task)
            halted.append(family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped)
    assert halted == [False, False, True]
    assert alerts().count() == 1


def test_one_family_refused_three_times_is_one_family(
    families,  # noqa: F811
    monkeypatch,
):
    """The same email, refused for now at each try, never halts a send."""
    harness, path = families
    provider = Script(for_now)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        message = OutboxMessage.objects.filter(purpose="initial").first()
        for _ in range(3):
            single(harness, path, message.task_id)
            waits_over()
    assert len(provider.calls) == 3 and len(set(provider.keys)) == 1
    assert not family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped
    assert not alerts().exists()


@pytest.mark.parametrize("by_hand", [False, True], ids=["by itself", "by hand"])
def test_an_email_refused_before_never_counts_again(
    families,  # noqa: F811
    monkeypatch,
    by_hand,
):
    """The later try of an email refused in a good send, by its own schedule
    or by Send again, is no third Family; the next new refusal is."""
    harness, path = families
    refusal = at_data if by_hand else for_now
    provider = Script(refusal, accept, refusal)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    admin = user("admin@example.org")
    halted = []

    def send(task):
        """One email by a new owner, and whether that halted sending."""
        single(harness, path, task)
        halted.append(family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped)

    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        first, *others = OutboxMessage.objects.filter(purpose="initial")
        # The first is refused, the second accepted, two more refused.
        for message in (first, *others[:3]):
            send(message.task_id)
        if by_hand:
            first.refresh_from_db()
            receipt = resolve(harness, admin, first, "retry_failed")
            send(receipt.retry_task_id)
        else:
            waits_over()
            send(first.task_id)
        assert halted == [False] * 5 and not alerts().exists()
        send(others[3].task_id)
    assert provider.keys[4] == provider.keys[0]
    assert len(provider.calls) == 6 and len(set(provider.keys)) == 5
    assert halted[-1] is True and alerts().count() == 1


def test_a_row_lapses_after_an_hour(families, monkeypatch):  # noqa: F811
    """Two Families refused two hours ago and two now, with nothing accepted
    since, are no row; the third within the hour is."""
    harness, path = families
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", Script(at_data))
    halted = []
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        tasks = [
            message.task_id
            for message in OutboxMessage.objects.filter(purpose="initial")[:5]
        ]
        for index, task in enumerate(tasks):
            if index == 2:
                with unguarded(), connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE stewardship_outbox_event SET "
                        "submitted_at=submitted_at-interval '2 hours', "
                        "created_at=created_at-interval '2 hours' "
                        "WHERE reason='smtp_permanent'"
                    )
                    assert cursor.rowcount == 2
            single(harness, path, task)
            halted.append(family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped)
    assert halted == [False, False, False, False, True]
    assert alerts().count() == 1


def test_an_accepted_alert_does_not_end_a_row(families, monkeypatch):  # noqa: F811
    """An alert email has another text and sender: accepted between the second
    and the third refusal, it doesn't keep the send going."""
    harness, path = families
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", Script(at_data))
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        *tasks, last = [
            message.task_id
            for message in OutboxMessage.objects.filter(purpose="initial")[:3]
        ]
        for task in tasks:
            single(harness, path, task)
        with task_login(ServiceRole.WORKER, exact=True), work_transaction():
            record_observation(
                IncidentKind.SOURCE_STALE,
                IncidentLevel.CRITICAL,
                policy=IncidentPolicy(),
            )
        alert_email(harness, "source_stale", accept(1))
        assert not family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped
        single(harness, path, last)
    assert family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped
    assert alerts().count() == 1


def test_an_error_in_the_judging_stores_the_refusals(
    families,  # noqa: F811
    monkeypatch,
):
    """The count's query fails in PostgreSQL, in a batch and in a single send:
    each refusal is still stored as one, nothing is left open and nothing
    halts."""
    harness, path = families
    _one_batch(monkeypatch)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", Script(at_data))

    def broken(message):
        """A statement that fails, which spoils an unguarded transaction."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    monkeypatch.setattr(refused_row, "_stored", broken)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        send_all(harness, path)
        # The batch still stops at its own third refusal.
        assert invitations("permanent_failure") == 3
        assert invitations("retry_wait") == EXTRA + 1 - 3
        waits_over()
        waiting = OutboxMessage.objects.filter(state="retry_wait").first()
        single(harness, path, waiting.task_id)
    assert invitations("permanent_failure") == 4
    assert invitations("submitting") == invitations("delivery_unknown") == 0
    refused = OutboxEvent.objects.filter(evidence_note__contains='"refused_reply":550')
    assert [event.reason for event in refused] == ["smtp_permanent"] * 4
    assert not family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped
    assert not alerts().exists()


@pytest.mark.parametrize(
    "result",
    [accept(1), FamilyDeliveryResult(Status.PERMANENT, 1, permanent=(0,))],
    ids=["accepted", "refused"],
)
def test_only_family_mail_ends_the_incident(
    families,  # noqa: F811
    collect,  # noqa: F811
    monkeypatch,
    result,
):
    """The alert about the halt goes out, and says nothing about Family mail:
    the incident stays open until an invitation is accepted after the halt."""
    harness, path = families
    _one_batch(monkeypatch)
    provider = Script(at_data)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    kind = "mail_provider_unavailable"
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        owner = send_all(harness, path)
        circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
        assert circuit.stopped
        collect()
        incident = OperationalIncident.objects.get(kind=kind)
        alert_email(harness, kind, result)
        observe()
        incident.refresh_from_db()
        assert incident.resolved_at is None
        assert circuit.lift(circuit.current_halt()[0]) is True
        provider.answers = (accept,)
        for _ in range(2):
            waits_over()
            send_all(harness, path, owner)
        assert invitations("delivered") == EXTRA + 1 - 3
        observe()
    incident.refresh_from_db()
    assert incident.resolved_at is not None


def lasting_fault(count):
    """A fault that waiting won't fix, met before the data was sent."""
    return FamilyDeliveryResult(Status.SYSTEMIC, count)


def lasting_fault_at_data(count):
    """The same once the data was sent: the email may have arrived."""
    return FamilyDeliveryResult(Status.UNKNOWN, count, health=ProviderHealth.SYSTEMIC)


def mail_incident():
    """The one incident about mail there has been."""
    return OperationalIncident.objects.get(kind="mail_provider_unavailable")


@pytest.mark.parametrize("fault", [lasting_fault, lasting_fault_at_data])
def test_a_lasting_fault_keeps_the_alert_open_while_mail_is_halted(
    families,  # noqa: F811
    collect,  # noqa: F811
    monkeypatch,
    fault,
):
    """One email meets the fault and halts sending. The alert's own email is
    accepted, but resolves nothing; a Family email accepted since does, once
    no mail sender says that it is halted (#3866)."""
    harness, path = families
    monkeypatch.setattr(
        family_mail_delivery_tasks, "submit_family", Script(fault, accept)
    )
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        first, second, *_ = OutboxMessage.objects.filter(purpose="initial")
        single(harness, path, first.task_id)
        assert family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped
        collect()
        alert_email(harness, "mail_provider_unavailable", accept(1))
        observe()
        assert mail_incident().resolved_at is None
        # A new owner starts with a circuit that isn't halted, as a restart.
        single(harness, path, second.task_id)
        second.refresh_from_db()
        assert second.state == "delivered"
        # One sender runs again; the other said so only before the halt, then
        # says that it is halted.
        sender_status("running")
        sender_status("running", age=timedelta(minutes=2))
        observe()
        assert mail_incident().resolved_at is None
        sender_status("halted")
        observe()
        assert mail_incident().resolved_at is None
        with unguarded(), connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_service_status SET sender_state='running', "
                "reported_at=clock_timestamp()"
            )
        observe()
    assert mail_incident().resolved_at is not None


@pytest.mark.parametrize("cleared", [False, True], ids=["row", "after a clear"])
def test_an_open_email_of_the_other_sender_holds_the_halt_back(
    families,  # noqa: F811
    monkeypatch,
    cleared,
):
    """While the other sender still waits for an answer that may be an
    acceptance, a third refusal does not halt; nor does the first one after a
    halt was cleared, whatever led to that halt."""
    harness, path = families

    class Killed(BaseException):
        """Stands in for the other sender, still waiting for its answer."""

    def waiting(*args, **kwargs):
        """Hand the email over and never come back with an outcome."""
        raise Killed

    finish = family_mail_dispatch.finish_submission
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", waiting)
    monkeypatch.setattr(family_mail_dispatch, "finish_submission", _never)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        if cleared:
            # A halt; the owners below start with a circuit that has none.
            monkeypatch.setattr(
                family_mail_delivery_tasks, "submit_family", Script(at_data)
            )
            monkeypatch.setattr(family_mail_dispatch, "finish_submission", finish)
            for message in OutboxMessage.objects.filter(purpose="initial")[:3]:
                single(harness, path, message.task_id)
            assert family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped
            monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", waiting)
            monkeypatch.setattr(family_mail_dispatch, "finish_submission", _never)
        with pytest.raises(Killed):
            send_all(harness, path, mail_owner(harness, path, BulkSettings(1)))
        assert invitations("submitting") == 1
        monkeypatch.setattr(
            family_mail_delivery_tasks, "submit_family", Script(at_data)
        )
        monkeypatch.setattr(family_mail_dispatch, "finish_submission", finish)
        for message in OutboxMessage.objects.filter(state="pending")[
            : 1 if cleared else 3
        ]:
            single(harness, path, message.task_id)
    assert invitations("permanent_failure") == (4 if cleared else 3)
    assert not family_mail_delivery_tasks.FAMILY_CIRCUIT.stopped
    assert alerts().count() == int(cleared)


def test_a_changed_text_reaches_every_family_once_after_the_clear(
    families,  # noqa: F811
    auth_service,  # noqa: F811
    google,  # noqa: F811
    monkeypatch,
):
    """The whole way back. The first Family got the email; then the service
    refuses it, sending halts, and System health says why and what will
    happen. The text is changed and the halt cleared: every other Family,
    those whose email failed included, gets one email with the new text by
    itself, and the first Family gets nothing more."""
    harness, path = families
    admin, _ = signed_in()
    # One email a batch, so the acceptance is stored before the refusals.
    provider = Script(accept, at_data)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    start = due()
    old = invitation()
    with campaign_clock(start):
        plan()
        prepare_all(harness)
        owner = mail_owner(harness, path, BulkSettings(1))
        circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
        send_all(harness, path, owner)
        assert circuit.stopped and len(provider.calls) == 4
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
            assert mail_halt.sync(circuit) is False
        halt = MailHalt.objects.get()
        assert (halt.kind, halt_refusal(halt.pk)) == ("before_data", (3, CODE))
        sender_status("halted")
        # The page says why, before the preview and in it.
        page = get(admin)
        assert "data-halt-refusal" in region(page)
        preview = post(admin, action="clear_preview").content.decode()
        for text in (region(page), region(preview)):
            assert f"to 3 Families in a row, with the code {CODE}," in text
            assert "gets it with the new text by itself" in text
    with campaign_clock(start + timedelta(minutes=1)):
        # The text is changed while sending is halted: nothing goes out.
        apply(harness, email_change(harness))
        plan()
        prepare_all(harness)
        prepare_each(harness)
        send_all(harness, path, owner)
        assert len(provider.calls) == 4
        # The halt is cleared, and the mail service takes the new text.
        dispatch_settle(MailboxCheck.objects.get(), "passed")
        preview = post(admin, action="clear_preview").content.decode()
        done = post(admin, action="clear_confirm", token=token_of(preview))
        assert done.status_code == 200 and MailHaltClear.objects.count() == 1
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
            assert mail_halt.sync(circuit) is True
        provider.answers = (accept,)
    with campaign_clock(start + timedelta(minutes=2)):
        # The second pass has nothing left to send.
        for _ in range(2):
            waits_over()
            send_all(harness, path, owner)
    renewed = invitation()
    assert renewed.current_revision_id != old.current_revision_id
    again = emails_of(renewed)
    assert again.count() == EXTRA
    assert {message.state for message in again} == {"delivered"}
    renders = OutboxRender.objects.filter(message__in=again)
    assert all(CORRECTED in render.subject for render in renders)
    # Of the old emails one was delivered, three failed, the rest cancelled.
    before = list(emails_of(old))
    states = sorted(message.state for message in before)
    assert states == (
        ["cancelled"] * (EXTRA - 3) + ["delivered"] + ["permanent_failure"] * 3
    )
    # Exactly one accepted email for each Family.
    assert len(provider.accepted) == len(set(provider.accepted)) == EXTRA + 1
    delivered = OutboxMessage.objects.filter(purpose="initial", state="delivered")
    assert len({message.family_id for message in delivered}) == EXTRA + 1
    assert delivered.count() == EXTRA + 1


def test_a_wall_still_there_after_the_clear_halts_after_three_more(
    families,  # noqa: F811
    monkeypatch,
):
    """Nothing was changed: the first row is used up, so three more Families
    are refused before sending halts again, under a new identity."""
    harness, path = families
    _one_batch(monkeypatch)
    provider = Script(at_data)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        owner = send_all(harness, path)
        circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
        halt_id = circuit.current_halt()[0]
        assert circuit.lift(halt_id) is True
        waits_over()
        send_all(harness, path, owner)
    assert len(provider.calls) == len(set(provider.keys)) == 6 and circuit.stopped
    again = circuit.current_halt()[0]
    assert again != halt_id and halt_refusal(again) == HaltRefusal(3, CODE)


def test_the_unchanged_waiting_emails_go_by_themselves(
    families,  # noqa: F811
    monkeypatch,
):
    """The sender's settings were at fault, not the text: after the clear the
    emails that waited go, and the failed ones wait for Send again."""
    harness, path = families
    _one_batch(monkeypatch)
    provider = Script(at_data)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", provider)
    with campaign_clock(due()):
        plan()
        prepare_all(harness)
        owner = send_all(harness, path)
        circuit = family_mail_delivery_tasks.FAMILY_CIRCUIT
        assert circuit.lift(circuit.current_halt()[0]) is True
        provider.answers = (accept,)
        for _ in range(2):
            waits_over()
            send_all(harness, path, owner)
    assert invitations("delivered") == EXTRA + 1 - 3
    assert invitations("permanent_failure") == 3
    assert len(provider.accepted) == len(set(provider.accepted)) == EXTRA + 1 - 3
