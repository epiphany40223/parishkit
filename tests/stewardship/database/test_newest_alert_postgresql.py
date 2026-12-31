"""Of several alerts about one problem that waited for mail, each person gets the newest
(#4434, frozen 0307), and no alert is lost.

Real incidents, the real fan-out and the real mail process with its own login; only the
provider is a stand-in. An older email gives way to a later one that is about to go, and
is cancelled once that one was delivered. In every other case it goes itself.
"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, connections, transaction

from parishkit.stewardship.accounts.key_files import write_private
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import (
    family_mail_delivery_tasks,
    operational_dispatch,
    operational_fanout,
    operational_mail_tasks,
)
from parishkit.stewardship.jobs.delivery_reads import _cancel_reason
from parishkit.stewardship.jobs.delivery_states import DeliveryAction
from parishkit.stewardship.jobs.dispatch import claim_hint, execute_hint
from parishkit.stewardship.jobs.lifetime import maintain_execution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.operational_content import TITLES, IncidentKind
from parishkit.stewardship.jobs.operational_dispatch import (
    cancel_unsent,
    finish_submission,
)
from parishkit.stewardship.jobs.operational_models import OperationalRecipient
from parishkit.stewardship.jobs.operational_owner import OPERATIONAL
from parishkit.stewardship.jobs.outbox_dispatch import delivery_handler
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.outbox_storage import change_message
from parishkit.stewardship.jobs.outbox_validation import DeliveryEvidence
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import change_run
from parishkit.stewardship.jobs.waiting_mail import Turns, waiting

from .auth_builders import unguarded
from .clock_jumps import set_back
from .earlier_guards import OPS_DISPATCH, ops_dispatch_before_0307
from .task_logins import task_login
from .test_alert_words_postgresql import end, execute, fail, queue
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_dispatch_postgresql import begin, claim
from .test_operational_fanout_postgresql import schedule
from .test_operational_routing_postgresql import routing  # noqa: F401
from .test_send_alerts_postgresql import pass_time

pytestmark = pytest.mark.django_db(transaction=True)

LAG, WEB = IncidentKind.SCHEDULER_LAG, IncidentKind.WEB_UNHEALTHY
FIRST, SECOND = "admin@example.org", "second@example.org"
WAITING = ("pending", "retry_wait")


def dispatch():
    """The mail process's own login, for its new connections too."""
    return task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True)


class Mail:
    """One mail process, whose provider answers ``answer``."""

    def __init__(self, store, path):
        """Nothing was sent yet; the process's clock is the test's."""
        self.store, self.answer, self.sent = store, Status.ACCEPTED, []
        self.clock = 0.0
        self.handler = delivery_handler(store, credential_path=path)

    def submit(self, candidate, settings, mail, *, seconds, check):
        """Stand in for Gmail."""
        if self.answer is Status.ACCEPTED:
            self.sent.append(mail.semantic_key)
        return FamilyDeliveryResult(self.answer, 1)

    def options(self):
        """What the mail process gives its dispatch."""
        return dict(
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={"outbox_delivery": self.handler},
        )

    def take(self, message):
        """The process gets this email's hint; False when it may not take it."""
        newest = TaskRun.objects.filter(root_id=message.task_id).latest(
            "retry_sequence"
        )
        try:
            return execute_hint(newest.pk, **self.options())
        except PermissionError:
            return False

    def scan(self):
        """Take each email that is due once, the longest waiting first."""
        with dispatch():
            for message in list(
                OutboxMessage.objects.filter(state__in=WAITING).order_by(
                    "created_at", "pk"
                )
            ):
                self.take(message)

    def later(self, minutes):
        """The time passes, and with it the waits between two tries."""
        pass_time(minutes=minutes)
        self.clock += 60 * minutes
        with unguarded(), connection.cursor() as cursor:
            for table in ("outbox_message", "task_run"):
                cursor.execute(
                    f"UPDATE stewardship_{table} SET not_before=clock_timestamp() "
                    "WHERE state='retry_wait'"
                )

    def told(self):
        """What reached whom since the last look: address, kind and phase."""
        rows = OperationalRecipient.objects.in_bulk(self.sent)
        sent, self.sent = [rows[key] for key in self.sent], []
        return Counter(
            (row.address, notice.incident.kind, notice.phase)
            for row in sent
            for notice in [row.cohort.notice]
        )


@pytest.fixture
def mail(routing, monkeypatch, tmp_path):  # noqa: F811
    """The mail process, once it has sent the alert that the fixture opens."""
    path = tmp_path / "workspace"
    write_private(path, b"synthetic-workspace")
    process = Mail(routing[0], path)
    monkeypatch.setattr(family_mail_delivery_tasks, "monotonic", lambda: process.clock)
    monkeypatch.setattr(
        operational_mail_tasks, "submit_operational_mail", process.submit
    )
    queue(process.store)
    process.scan()
    assert len(process.sent) == 2
    process.sent.clear()
    return process


def alerts(kind=LAG, address=FIRST):
    """The emails to one person about ``kind``, in the order of their notices."""
    rows = OperationalRecipient.objects.filter(
        address=address, cohort__notice__incident__kind=kind
    ).order_by("cohort__notice__incident_version")
    return [row.outbox for row in rows.select_related("outbox")]


def again(kind=LAG):
    """The problem lasts, long enough for the next alert about it."""
    pass_time(minutes=16)
    fail(kind)


def opened_and_repeated(mail):
    """Both alerts wait for each Administrator; the first person's two emails."""
    fail(LAG)
    queue(mail.store)
    again()
    queue(mail.store)
    return alerts()


@pytest.fixture
def every_alert():
    """As before #4434: each alert that waited goes out."""
    rule = OPERATIONAL.gives_way, OPERATIONAL.overtaken

    def switch(pair):
        """The owner is frozen, as a compiled contract."""
        for name, value in zip(("gives_way", "overtaken"), pair, strict=True):
            object.__setattr__(OPERATIONAL, name, value)

    yield lambda: switch((None, None))
    switch(rule)


@pytest.mark.parametrize("newest_only", [True, False])
def test_after_ninety_minutes_without_mail_each_gets_one(
    mail, every_alert, newest_only
):
    """The replay of the outage that was found: opened, three repeats and the end
    waited, and each Administrator got all five."""
    if not newest_only:
        every_alert()
    mail.answer = Status.UNAVAILABLE
    for minutes in (0, 16, 17, 34):
        mail.later(minutes)
        fail(LAG)
        queue(mail.store)
        mail.scan()
    mail.later(23)
    end(LAG)
    queue(mail.store)
    phases = ["opened", "repeated", "repeated", "repeated", "resolved"]
    rows = OperationalRecipient.objects.filter(cohort__notice__incident__kind=LAG)
    assert rows.count() == 2 * len(phases)
    assert not mail.told()

    mail.answer = Status.ACCEPTED
    for _ in range(2):
        mail.later(10)
        mail.scan()

    told = mail.told()
    if newest_only:
        assert told == {(who, LAG, "resolved"): 1 for who in (FIRST, SECOND)}
    else:
        assert sum(told.values()) == 10
        return
    for who in (FIRST, SECOND):
        *older, last = alerts(address=who)
        assert {(row.state, row.reason) for row in older} == {
            ("cancelled", "later_alert")
        }
        # The end alone says what was wrong and since when.
        assert last.state == "delivered" and "RESOLVED" in last.render.subject
        assert TITLES[LAG] in last.render.subject
        assert "First observed: " in last.render.text
    assert not OutboxMessage.objects.filter(state__in=WAITING).exists()


def test_the_older_one_waits_unchanged_and_is_then_cancelled(mail):
    """It is refused without a try while the later one is about to go. Then it says
    why it was not sent, and the other Administrator's own stay as they were."""
    older, newer = opened_and_repeated(mail)
    before = TaskRun.objects.get(pk=older.task_id)
    with dispatch():
        assert not mail.take(older)
        assert TaskRun.objects.get(pk=older.task_id).version == before.version
        assert mail.take(newer)
        assert mail.take(older)
    older.refresh_from_db()
    assert (older.state, older.reason, older.attempt) == ("cancelled", "later_alert", 0)
    assert TaskRun.objects.get(pk=older.task_id).state == "cancelled"
    assert mail.told() == {(FIRST, LAG, "repeated"): 1}
    row = OutboxMessage.objects.values("id", "purpose", "state").get(pk=older.pk)
    assert _cancel_reason(row) == "later_alert"
    assert {row.state for row in alerts(address=SECOND)} == {"pending"}
    mail.scan()
    mail.scan()
    assert mail.told() == {(SECOND, LAG, "repeated"): 1}


def refuse(status):
    """The later one is tried, and the provider answers ``status``."""

    def settle(mail, later):
        mail.answer = status
        with dispatch():
            assert mail.take(later)
        mail.answer = Status.ACCEPTED

    return settle


def cancel(mail, later):
    """The later one is cancelled for another reason."""
    with work_transaction():
        change_message(
            message_id=later.pk,
            action=DeliveryAction.CANCEL_UNSENT,
            command_id=uuid4(),
            expected_version=later.version,
            actor_id=uuid4(),
            correlation_id=later.task_id,
            evidence=DeliveryEvidence(reason="recipient_revoked"),
            admit=lambda *_: True,
        )


def stop(mail, later):
    """The later one's task failed for good, and its email waits on."""
    with dispatch():
        claim(later, mail.store)
        with work_transaction():
            row = TaskRun.objects.get(pk=later.task_id)
            change_run(
                run_id=row.pk,
                expected_version=row.version,
                action="permanent_failure",
                actor_id=row.worker_id,
                correlation_id=row.correlation_id,
                fence=row.fence,
                admit=lambda *_: True,
            )


def put_off(mail, later, wait="1 hour"):
    """The later one waits, for an hour as at a sending limit."""
    with unguarded(), connection.cursor() as cursor:
        for table, key in (("outbox_message", later.pk), ("task_run", later.task_id)):
            cursor.execute(
                f"UPDATE stewardship_{table} SET "
                "not_before=clock_timestamp()+%s::interval WHERE id=%s",
                [wait, key],
            )


@pytest.mark.parametrize(
    ("settle", "state"),
    [
        (refuse(Status.PERMANENT), "permanent_failure"),
        (refuse(Status.UNKNOWN), "delivery_unknown"),
        (cancel, "cancelled"),
        (stop, "pending"),
        (put_off, "pending"),
    ],
    ids=["refused", "not sure", "cancelled", "stopped", "put off"],
)
def test_the_older_one_goes_when_the_later_one_does_not(mail, settle, state):
    """No alert is lost."""
    older, later = opened_and_repeated(mail)
    settle(mail, later)
    later.refresh_from_db()
    assert later.state == state
    mail.clock += 3600
    with dispatch():
        assert mail.take(older)
    older.refresh_from_db()
    assert older.state == "delivered"
    assert mail.told() == {(FIRST, LAG, "opened"): 1}


@pytest.mark.parametrize("part", [False, True])
def test_a_later_one_not_yet_prepared_holds_nothing_back(mail, monkeypatch, part):
    """Neither one that is only recorded nor one that is half prepared."""
    fail(LAG)
    queue(mail.store)
    again()
    if part:
        monkeypatch.setattr(operational_fanout, "BATCH_SIZE", 1)
        (identifier,) = schedule()
        with task_login(ServiceRole.WORKER, exact=True):
            execution = claim_hint(
                identifier,
                queue=WorkQueue.GENERAL,
                worker_id=uuid4(),
                handlers={
                    operational_fanout.TASK_TYPE: operational_fanout.fanout_handler(
                        mail.store
                    )
                },
            )
            with work_transaction():
                assert operational_fanout.prepare_page(execution.claim, mail.store) == (
                    1,
                    2,
                )
    assert len(alerts()) == 1 + part
    with dispatch():
        assert mail.take(alerts()[0])
    assert mail.told() == {(FIRST, LAG, "opened"): 1}


@pytest.mark.parametrize("answer", [Status.ACCEPTED, Status.UNKNOWN])
def test_one_that_is_being_sent_is_left_alone(mail, answer):
    """And so is one that is not sure to have arrived."""
    fail(LAG)
    queue(mail.store)
    (older,) = alerts()
    with dispatch():
        execution = claim(older, mail.store)
        begin(older, execution, mail.store)
    again()
    queue(mail.store)
    mail.scan()
    older.refresh_from_db()
    assert older.state == "submitting"
    with dispatch():
        finish_submission(older.pk, execution.claim, FamilyDeliveryResult(answer, 1))
    mail.scan()
    older.refresh_from_db()
    assert older.state == (
        "delivered" if answer is Status.ACCEPTED else "delivery_unknown"
    )
    assert mail.told()[(FIRST, LAG, "repeated")] == 1


def test_another_problem_is_told_too(mail):
    """Only an alert of the same incident replaces one: not one about another
    problem, nor one about the same kind of problem that came later."""
    fail(LAG)
    queue(mail.store)
    fail(WEB)
    end(LAG)
    fail(LAG)
    queue(mail.store)
    mail.scan()
    mail.scan()
    assert mail.told() == {
        (who, kind, phase): 1
        for who in (FIRST, SECOND)
        for kind, phase in ((LAG, "resolved"), (LAG, "opened"), (WEB, "opened"))
    }


@pytest.mark.parametrize("arrived", [True, False])
def test_a_later_one_comes_after_the_claim(mail, arrived):
    """One mail process has taken the older one when the next is recorded and taken
    by the other process. Delivered meanwhile, it cancels the older one just before
    that is sent. While it is only being sent, both go."""
    fail(LAG)
    queue(mail.store)
    (older,) = alerts()
    with dispatch():
        execution = claim_hint(older.task_id, **mail.options())
    again()
    queue(mail.store)
    later = alerts()[1]
    with dispatch():
        if arrived:
            assert mail.take(later)
        else:
            begin(later, claim(later, mail.store), mail.store)
        with maintain_execution(execution):
            execution.handler.execute(execution)
    older.refresh_from_db()
    assert older.state == ("cancelled" if arrived else "delivered")
    assert mail.told() == {(FIRST, LAG, "repeated" if arrived else "opened"): 1}


@pytest.mark.parametrize("put", [False, True])
def test_during_a_send_the_newest_gets_the_first_turn(mail, put):
    """Batches of 30 seconds, with 20 older alerts that wait for the newest. A turn
    looks at ten emails, and leaves a refused one alone for a minute: the older ones
    once took every turn. Neither do they keep another problem's alert from its turn
    while their own newest waits for its next try (``put``)."""
    fail(LAG)
    queue(mail.store)
    fail(WEB)
    for _ in range(10):
        pass_time(hours=25)
        fail(LAG)
        queue(mail.store)
    newest = [alerts(address=who)[-1] for who in (FIRST, SECOND)]
    assert len(alerts()) == 11
    if put:
        for email in newest:
            put_off(mail, email, "8 minutes")
    tasks = dict(OutboxMessage.objects.values_list("task_id", "pk"))
    clock, errors = [0.0], []

    def run(run_id):
        """Run one email as its own hint would."""
        return mail.take(OutboxMessage.objects.get(pk=tasks[run_id]))

    def batch(tried):
        """One batch of the send, with a slow provider."""
        clock[0] += 30
        return 1, ()

    turns = Turns(waiting, run, errors.append, clock=lambda: clock[0])
    step = turns.beside(batch, ("initial", "reminder"))
    problems = {(who, WEB, "opened"): 1 for who in (FIRST, SECOND)}
    lasting = {(who, LAG, "repeated"): 1 for who in (FIRST, SECOND)}
    with dispatch():
        step(())
        assert not errors
        assert mail.told() == (problems if put else problems | lasting)
        for _ in range(4):
            step(())
    assert not errors and not mail.told()
    if not put:
        assert not OutboxMessage.objects.filter(state__in=WAITING).exists()


def test_two_mail_processes_at_once(mail):
    """Each person gets the newest once, no email twice, and none is left over."""
    fail(LAG)
    queue(mail.store)
    for hours in (9, 10):
        pass_time(hours=hours)
        fail(LAG)
        queue(mail.store)
    end(LAG)
    queue(mail.store)
    emails = [email for who in (FIRST, SECOND) for email in alerts(address=who)]
    assert len(emails) == 8

    def work(order):
        """One process gets every hint a few times."""
        try:
            for _ in range(4):
                for email in order:
                    mail.take(email)
        finally:
            connections.close_all()

    with dispatch(), ThreadPoolExecutor(2) as pool:
        list(pool.map(work, (emails, emails[::-1])))
    told = mail.told()
    assert set(told.values()) == {1}
    for who in (FIRST, SECOND):
        assert told[(who, LAG, "resolved")] == 1
        assert {row.state for row in alerts(address=who)} <= {"delivered", "cancelled"}


def test_the_clock_was_set_back(mail):
    """What was recorded before the step is due an hour later; what comes after it is
    the newer one all the same, by its number."""
    opened_and_repeated(mail)
    set_back()
    end(LAG)
    queue(mail.store)
    mail.scan()
    told = {(who, LAG, "resolved"): 1 for who in (FIRST, SECOND)}
    assert mail.told() == told
    with unguarded(), connection.cursor() as cursor:
        for table in ("outbox_message", "task_run"):
            cursor.execute(
                f"UPDATE stewardship_{table} SET not_before=clock_timestamp() "
                "WHERE state IN ('pending','queued')"
            )
    mail.scan()
    assert not mail.told()
    states = Counter(row.state for row in alerts())
    assert states == {"cancelled": 2, "delivered": 1}


def deliver(mail, email, answer=Status.ACCEPTED):
    """Hand this email over, whatever else waits; the provider answers ``answer``."""
    with dispatch():
        execution = claim(email, mail.store)
        begin(email, execution, mail.store)
        finish_submission(email.pk, execution.claim, FamilyDeliveryResult(answer, 1))


@pytest.mark.parametrize(
    ("sent", "taken"),
    [
        (None, False),
        ((LAG, SECOND, 1, Status.ACCEPTED), False),
        ((WEB, FIRST, 1, Status.ACCEPTED), False),
        ((LAG, FIRST, 1, Status.UNKNOWN), False),
        ((LAG, FIRST, 1, Status.ACCEPTED), True),
    ],
    ids=[
        "later waits",
        "another person's",
        "another problem's",
        "not sure",
        "delivered",
    ],
)
def test_the_outbox_itself_takes_the_cancel_only_then(mail, monkeypatch, sent, taken):
    """Even if the code asked for it too soon."""
    monkeypatch.setitem(
        operational_dispatch.CANCELS, "later_alert", lambda message, owner: True
    )
    fail(LAG)
    queue(mail.store)
    (older,) = alerts()
    with dispatch():
        execution = claim(older, mail.store)
    # The other problem's second alert has a higher number than this one, too.
    fail(WEB)
    again(WEB)
    again()
    queue(mail.store)
    if sent is not None:
        kind, who, index, answer = sent
        deliver(mail, alerts(kind, who)[index], answer)

    def attempt():
        """The mail process cancels the older one."""
        with work_transaction():
            older.refresh_from_db()
            cancel_unsent(older, execution.claim, reason="later_alert")

    with dispatch():
        if taken:
            attempt()
        else:
            with pytest.raises(DatabaseError, match="exact current owner"):
                attempt()
    older.refresh_from_db()
    assert older.state == ("cancelled" if taken else "pending")


def test_an_earlier_alert_replaces_nothing(mail, monkeypatch):
    """The outbox goes by the notices' order: the later one still goes."""
    older, later = opened_and_repeated(mail)
    monkeypatch.setitem(
        operational_dispatch.CANCELS, "later_alert", lambda message, owner: True
    )
    with unguarded(), connection.cursor() as cursor:
        # As if the later one had not been due when the older one went.
        cursor.execute(
            "UPDATE stewardship_task_run SET not_before="
            "clock_timestamp()+interval '1 hour' WHERE id=%s",
            [later.task_id],
        )
    deliver(mail, older)
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_task_run SET not_before=clock_timestamp() WHERE id=%s",
            [later.task_id],
        )
    with dispatch():
        execution = claim(later, mail.store)
        with (
            pytest.raises(DatabaseError, match="exact current owner"),
            work_transaction(),
        ):
            cancel_unsent(later, execution.claim, reason="later_alert")


# The migration.
FROZEN = (SCHEMA_FILES / "migrations/0307_newest_alert.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0307_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
SIGNATURE = f"public.{OPS_DISPATCH}(text,jsonb,jsonb)"
OTHER = f"other_{uuid4().hex[:8]}"


def test_an_email_that_waited_during_the_upgrade_is_cancelled_after_it(mail):
    """The guard of the release before refuses that; the upgrade makes it possible."""
    execute(ops_dispatch_before_0307())
    try:
        older, newer = opened_and_repeated(mail)
        with dispatch():
            assert mail.take(newer)
            execution = claim(older, mail.store)
            with (
                pytest.raises(DatabaseError, match="exact current owner"),
                work_transaction(),
            ):
                cancel_unsent(older, execution.claim, reason="later_alert")
    finally:
        execute(FROZEN)
    with dispatch(), work_transaction():
        cancel_unsent(older, execution.claim, reason="later_alert")
    older.refresh_from_db()
    assert older.reason == "later_alert"


def installed(cursor):
    """The guard, whole, with its owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname = %s",
        [OPS_DISPATCH],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the guard before it, the whole file installs what an empty database's
    migrations did."""
    with transaction.atomic(), connection.cursor() as cursor:
        fresh = installed(cursor)
        cursor.execute(ops_dispatch_before_0307())
        assert installed(cursor) != fresh
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh and len(fresh) == 1
        transaction.set_rollback(True)


OUTBOX = "public.stewardship_outbox_message"
WRITTEN = "not installed as written"
REFUSED = {
    "older": (ops_dispatch_before_0307(), WRITTEN),
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", WRITTEN),
    "stable": (f"ALTER FUNCTION {SIGNATURE} STABLE", WRITTEN),
    "path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", WRITTEN),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO other", WRITTEN),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO {OTHER}", "grants, owner"),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO {OTHER}", "another owner"),
    "off": (
        f"ALTER TABLE {OUTBOX} DISABLE TRIGGER family_dispatch_outbox",
        "not attached",
    ),
    "dropped": (f"DROP TRIGGER family_dispatch_outbox ON {OUTBOX}", "not attached"),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """It passes on the file's own guard, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {OTHER}")
        cursor.execute(FROZEN)
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0307.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
