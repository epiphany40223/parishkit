"""Turns of the other emails beside a send (#4104): time shares and wiring."""

import logging
from collections import Counter
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.stewardship.deployment import ServiceRole, ValkeyConfiguration
from parishkit.stewardship.jobs import broker, family_mail_bulk, waiting_mail
from parishkit.stewardship.jobs.dispatch import Handler
from parishkit.stewardship.jobs.queues import ROLE_QUEUES, SOURCE_QUEUES, WorkQueue

# What the worker's main process takes while the other takes ParishSoft's jobs.
GENERAL_QUEUES = ROLE_QUEUES[ServiceRole.WORKER] - SOURCE_QUEUES


@pytest.fixture
def beside():
    """A process's Turns on a hand-set clock, with a queue of due emails.

    ``due`` holds the waiting ids, oldest first, and ``seconds`` what each
    email takes; one in ``refused`` stays due. ``kinds`` names an id's kind.
    """
    state = SimpleNamespace(
        now=0.0, due=[], refused=set(), seconds=1.0, sent=[], beats=0, kinds={}
    )

    def send(run_id):
        """Take an email's time, then send or refuse it."""
        state.now += state.seconds
        if run_id in state.refused:
            return False
        state.due.remove(run_id)
        state.sent.append(run_id)
        return True

    def waiting(drained, left):
        """The rows of WAITING_SQL, in its order."""
        rows, places = [], Counter()
        for age, run_id in enumerate(state.due):
            if run_id not in left:
                kind = state.kinds.get(run_id, "receipt")
                places[kind] += 1
                rows.append((places[kind], age, run_id, kind))
        rows.sort()
        return [
            (run_id, kind, place)
            for place, _, run_id, kind in rows[: waiting_mail.TURN_EMAILS]
        ]

    state.failed = []
    state.mail = waiting_mail.Turns(
        waiting, send, state.failed.append, clock=lambda: state.now
    )

    def beat():
        """Count the process's heartbeats."""
        state.beats += 1

    def batch(seconds, *, finished=1, stop=None):
        """One batch of ``seconds``, with the others' turn before it."""

        def step(tried):
            state.now += seconds
            return finished, ()

        return state.mail.beside(step, ("initial",), stop=stop, pulse=beat)(set())

    state.batch = batch
    return state


@pytest.mark.parametrize("email,batch", [(0.5, 10), (2, 6), (5, 60), (20, 60)])
def test_the_batches_keep_about_half_of_the_time(beside, email, batch):
    """However many others wait, and however slow Gmail is."""
    beside.due = list(range(10_000))
    beside.seconds = email
    batches = 0
    while beside.now < 3600:
        beside.batch(batch)
        batches += 1
    share = batches * batch / beside.now
    # An email that uses the credit up is finished, and paid for later.
    assert share > 0.45
    # The others go on as well.
    assert len(beside.sent) * email / beside.now > 0.25


def test_a_turn_ends_soon_and_keeps_the_process_alive(beside):
    """One turn takes 30 s and the last email's own time, with a beat each."""
    beside.due, beside.seconds = list(range(100)), 20.0
    beside.mail.turn(())
    assert beside.now == 40
    beside.mail.turn(())
    assert beside.now == 40, "The credit is used up."
    beside.batch(60)
    beside.batch(60)
    assert beside.beats == len(beside.sent) - 2 > 0


def test_a_batch_without_work_leaves_the_time_to_the_others(beside):
    """Nothing to send, or sending is halted: the others needn't wait."""
    beside.due, beside.seconds = list(range(100)), 5.0
    beside.mail.credit = -30
    beside.batch(0.1, finished=0)
    beside.batch(0.1, finished=0)
    assert beside.mail.credit == waiting_mail.TURN_SECONDS
    assert len(beside.sent) == 0
    beside.batch(0.1, finished=0)
    assert len(beside.sent) == 6


def test_a_refused_email_is_left_alone_for_a_minute(beside):
    """So more refused emails than one turn holds don't stop the others."""
    beside.refused = set(range(waiting_mail.TURN_EMAILS))
    beside.due = [*beside.refused, "receipt"]
    beside.seconds = 0.1
    beside.batch(10)
    assert beside.sent == []
    beside.batch(10)
    assert beside.sent == ["receipt"]
    assert set(beside.mail.left) == beside.refused
    beside.refused = set()
    beside.now += waiting_mail.REFUSED_SECONDS
    beside.batch(10)
    assert len(beside.sent) == 1 + waiting_mail.TURN_EMAILS


@pytest.mark.parametrize("batch,email", [(1, 4), (3, 4), (6, 4), (60, 20)])
def test_a_long_backlog_of_other_kinds_holds_up_no_receipt(beside, batch, email):
    """Also when a turn has room for one email only, turn after turn."""
    beside.due = list(range(400))
    beside.kinds = {n: "leader_email" if n % 2 else "admin_report" for n in range(400)}
    beside.seconds = email
    while beside.now < 200:
        beside.batch(batch)
    asked, before = beside.now, len(beside.sent)
    beside.due.append("receipt")
    while "receipt" not in beside.sent:
        beside.batch(batch)
    assert len(beside.sent) - before <= 3
    # One email of each other kind at most, and the batches that pay for them.
    assert beside.now - asked <= 3 * (2 * email + batch)


def test_a_lookup_that_fails_costs_no_batch(beside):
    """It is reported once a minute, and the send goes on."""
    error = RuntimeError("synthetic")

    def fail(*args):
        """The query alone fails."""
        raise error

    waiting, beside.mail.lookup = beside.mail.lookup, fail
    beside.due = [1]
    for _ in range(3):
        assert beside.batch(10) == (1, ())
    assert beside.failed == [error] and beside.sent == []
    beside.mail.lookup = waiting
    beside.now += waiting_mail.REFUSED_SECONDS
    beside.batch(10)
    assert beside.sent == [1]


def test_a_stop_ends_the_turn_and_starts_no_batch(beside):
    """The email under way is finished, nothing new begins."""
    stop = Event()
    beside.due = [1, 2]
    send = beside.mail.run

    def stopping(run_id):
        """The container is told to stop during the first email."""
        stop.set()
        return send(run_id)

    beside.mail.run = stopping
    assert beside.batch(10, stop=stop) == (0, ())
    assert beside.sent == [1] and beside.now == 1


@pytest.mark.parametrize(
    "seconds,expected", [(0.5, 20), (1.5, 20), (3, 20), (5, 12), (20, 3), (90, 1)]
)
def test_a_slow_gmail_makes_the_next_batch_smaller(seconds, expected):
    """A batch should end within a minute; a quick one brings the size back."""
    size = family_mail_bulk._Size(20)
    assert size.limit() == 20
    size.sent([SimpleNamespace(held=None)] * 4, 4 * seconds)
    assert size.limit() == expected
    # Emails that were not launched say nothing about the speed.
    size.sent([SimpleNamespace(held="paused")] * 4, 1)
    assert size.limit() == expected
    size.sent([SimpleNamespace(held=None)], 1)
    assert size.limit() == 20


def test_a_batch_ends_soon_enough_for_the_emails_behind_it():
    """The longest batch: the cutoff and the last email's 30 s."""
    assert family_mail_bulk.SEND_CUTOFF_SECONDS + 30 <= 90
    assert family_mail_bulk.MAX_DEADLINE_SECONDS <= 90


def drained(monkeypatch, service, queue, **options):
    """Take one hint of a batching handler twice; what its drain was given."""
    given = []
    handler = Handler(
        queue,
        lambda *args: True,
        lambda execution: None,
        bulk=lambda run_id, **options: given.append(options.get("waiting")),
    )
    runtime = broker.build_broker(
        endpoint=ValkeyConfiguration("valkey", 6379, 0, None),
        password="synthetic-password",
        service=service,
        handlers={"probe": handler},
        **options,
    )
    rows = SimpleNamespace(
        filter=lambda **_: SimpleNamespace(
            values_list=lambda *_, **__: SimpleNamespace(first=lambda: "probe")
        )
    )
    monkeypatch.setattr(broker, "TaskRun", SimpleNamespace(objects=rows))
    monkeypatch.setattr(broker, "execute_hint", lambda *_, **__: True)
    monkeypatch.setattr(
        "parishkit.stewardship.accounts.branding_context.active_palette", lambda: None
    )
    for _ in range(2):
        runtime.app.tasks[broker.HINT_TASK].run(str(uuid4()))
    return given


@pytest.mark.parametrize(
    "service,queue,queues",
    [
        (ServiceRole.MAIL_DISPATCH, WorkQueue.MAIL, None),
        (ServiceRole.WORKER, WorkQueue.GENERAL, None),
        (ServiceRole.WORKER, WorkQueue.GENERAL, GENERAL_QUEUES),
    ],
)
def test_one_process_keeps_its_turns_from_hint_to_hint(
    monkeypatch, service, queue, queues
):
    """What the others may still take outlasts one drain."""
    first, second = drained(monkeypatch, service, queue, queues=queues)
    assert first is second and isinstance(first, waiting_mail.Turns)
    # Each process runs only the Tasks of the queue its drain belongs to.
    assert first.run.args[0] is queue


def test_the_parishsoft_process_gives_no_turns(monkeypatch):
    """Its queue has no drain, and the general jobs are not its own."""
    options = {"queues": SOURCE_QUEUES}
    given = drained(monkeypatch, ServiceRole.WORKER, WorkQueue.SOURCE, **options)
    assert given == [None, None]


@pytest.mark.parametrize("queue", [WorkQueue.MAIL, WorkQueue.GENERAL])
def test_a_failing_task_is_reported_and_ends_no_drain(monkeypatch, queue):
    """The next Task and the batch go on; a fatal failure still stops all.

    Either line names this email or job, not the one that was hinted.
    """
    reported, email = [], uuid4()
    monkeypatch.setattr(
        broker,
        "emit_failure",
        lambda error, *, level, task_id, **_: reported.append((error, level, task_id)),
    )
    monkeypatch.setattr("django.db.connections.close_all", lambda: None)
    error = RuntimeError("synthetic")

    def fail(*args, **kwargs):
        """The email's own path raises."""
        raise error

    monkeypatch.setattr(broker, "execute_hint", fail)
    assert broker.run_waiting(queue, {}, None, email) is False
    assert reported == [(error, logging.ERROR, email)]
    error = broker.RenewalDrainFailure("synthetic")
    with pytest.raises(broker.RenewalDrainFailure):
        broker.run_waiting(queue, {}, None, email)
    assert reported[1:] == [(error, logging.CRITICAL, email)]


def test_every_kind_of_mail_task_is_decided():
    """A new Task type of the mail queue must be sent beside a send, or not."""
    from pathlib import Path

    import parishkit.stewardship as package

    root = Path(package.__file__).parent
    owners = {
        path.name
        for path in root.rglob("*.py")
        if "WorkQueue.MAIL," in path.read_text(encoding="utf-8")
        or "queue=WorkQueue.MAIL" in path.read_text(encoding="utf-8")
    }
    assert owners == {
        "address_retry.py",  # family_address_retry: waits with the invitations
        "campaign_mail_tasks.py",  # campaign_mail_test
        "family_mail_delivery_tasks.py",  # outbox_delivery, with the next two
        "operational_mail_tasks.py",
        "outbox_dispatch.py",
        "setup_mail_tasks.py",  # setup_mail_test: before any campaign
        "queue_wait.py",  # this one and the next only name queues
        "queues.py",
        "broker.py",  # the default queue, and turns_beside itself
    }, "Decide in waiting_mail.WAITING_SQL whether it goes beside a send."
    for name in ("campaign_mail_test", "outbox_delivery"):
        assert name in waiting_mail.WAITING_SQL
