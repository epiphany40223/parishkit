"""Turns of the other jobs beside a preparation (#4114): kinds, style, time.

The rules of the turns themselves are in test_waiting_mail.py.
"""

from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

import parishkit.stewardship as package
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import broker, waiting_jobs, waiting_mail
from parishkit.stewardship.jobs.dispatch import Handler
from parishkit.stewardship.jobs.lifetime import ExecutionInterrupted
from parishkit.stewardship.jobs.queues import ROLE_QUEUES, WorkQueue
from parishkit.stewardship.web import dates, design_tokens


def owner(queue):
    """A complete handler of one queue that does nothing."""
    return Handler(queue, lambda *args: True, lambda execution: None)


def test_only_the_general_queue_s_own_jobs_take_part(monkeypatch):
    """Also where one process takes the ParishSoft queue too."""
    asked = []
    monkeypatch.setattr(
        waiting_jobs, "waiting", lambda kinds, *rest: asked.append((kinds, *rest)) or []
    )
    handlers = {
        "report_export": owner(WorkQueue.GENERAL),
        "family_mail_prepare": owner(WorkQueue.GENERAL),
        "source_refresh": owner(WorkQueue.SOURCE),
        "restored": owner(WorkQueue.RESTORE_GENERAL),
    }
    turns = broker.turns_beside(ROLE_QUEUES[ServiceRole.WORKER], handlers, None)
    turns.turn(("family_mail_prepare",))
    kinds = ["report_export", "family_mail_prepare"]
    assert asked == [(kinds, ("family_mail_prepare",), {})]
    assert broker.turns_beside(frozenset(), handlers, None) is None


def test_a_job_has_its_own_style_and_leaves_no_session_behind(monkeypatch):
    """As after a hint; an email keeps the style its process read before."""
    seen, released = [], []

    def run(*args, **options):
        """Note which style the Task would use."""
        seen.append((dates._resolver.get(), design_tokens._lent.get()))
        return True

    monkeypatch.setattr(broker, "execute_hint", run)
    monkeypatch.setattr(
        "parishkit.stewardship.jobs.connection_reuse.release",
        lambda: released.append(True),
    )
    with broker.parish_style():
        drain = (dates._resolver.get(), design_tokens._lent.get())
        assert broker.run_waiting(WorkQueue.MAIL, {}, None, uuid4())
        assert seen == [drain] and released == []
        assert broker.run_waiting(WorkQueue.GENERAL, {}, None, uuid4())
        assert seen[1][0] is not drain[0] and seen[1][1] is not drain[1]
        assert released == [True]
        assert (dates._resolver.get(), design_tokens._lent.get()) == drain


@pytest.mark.parametrize("queue", [WorkQueue.MAIL, WorkQueue.GENERAL])
def test_a_task_that_did_not_run_is_recovered(monkeypatch, queue):
    """Only then, and not once the process is told to stop (#4121)."""
    stop, recovered = Event(), []
    monkeypatch.setattr(broker, "execute_hint", lambda *args, **options: ran)
    monkeypatch.setattr(
        broker,
        "recover_hint",
        lambda run_id, **options: recovered.append(run_id) or found,
    )
    monkeypatch.setattr(
        "parishkit.stewardship.jobs.connection_reuse.release", lambda: None
    )
    ran, found, task = True, True, uuid4()
    assert broker.run_waiting(queue, {}, stop, task) and recovered == []
    ran = False
    assert broker.run_waiting(queue, {}, stop, task) and recovered == [task]
    found = False
    assert not broker.run_waiting(queue, {}, stop, task)
    stop.set()
    assert not broker.run_waiting(queue, {}, stop, task)
    assert recovered == [task] * 2


@pytest.mark.parametrize("job", [60, 300])
def test_a_long_job_is_paid_back_before_the_next_one(job):
    """The preparation keeps about half of the time, and no job is cut off."""
    state = SimpleNamespace(now=0.0, begun=[], beats=0)

    def run(run_id):
        """An export that takes its time."""
        state.begun.append(state.now)
        state.now += job
        return True

    def step(tried):
        """A batch of one second."""
        state.now += 1
        return 1, ()

    def beat():
        """Count the process's heartbeats."""
        state.beats += 1

    turns = waiting_mail.Turns(
        lambda drained, left: [(len(state.begun), "report_export", 1)],
        run,
        pytest.fail,
        clock=lambda: state.now,
    )
    batches = 0
    while len(state.begun) < 5:
        turns.beside(step, (), pulse=beat)(set())
        batches += 1
    # Between two jobs the batches ran as long as the job had taken.
    assert batches >= 4 * job - waiting_mail.TURN_SECONDS
    assert state.beats == 5


@pytest.fixture
def hinted(monkeypatch):
    """The general worker takes hints of a job, with its Turns at hand."""
    state = SimpleNamespace(now=0.0, preparing=True, ran=[], recovered=[])
    handler = owner(WorkQueue.GENERAL)
    rows = SimpleNamespace(
        filter=lambda **_: SimpleNamespace(
            values_list=lambda *_, **__: SimpleNamespace(first=lambda: "report_export")
        )
    )

    def execute(run_id, **options):
        """The job takes 60 seconds."""
        state.ran.append(state.now)
        state.now += 60
        return True

    def recover(run_id, **options):
        """Note that an abandoned job would be recovered as ever."""
        state.recovered.append(state.now)
        return False

    monkeypatch.setattr(broker, "TaskRun", SimpleNamespace(objects=rows))
    monkeypatch.setattr(broker, "execute_hint", execute)
    monkeypatch.setattr(broker, "recover_hint", recover)
    monkeypatch.setattr(waiting_jobs, "preparing", lambda: state.preparing)
    state.turns = waiting_mail.Turns(
        lambda *_: [], pytest.fail, pytest.fail, clock=lambda: state.now
    )
    state.take = lambda: broker.consume_hint(
        [str(uuid4())],
        {},
        service=ServiceRole.WORKER,
        handlers={"report_export": handler},
        waiting=state.turns,
    )
    return state


def test_a_job_s_own_hint_waits_until_the_batches_are_paid(hinted):
    """So long jobs one after another can't stop a preparation."""
    assert hinted.take() is True
    assert hinted.take() is False
    assert hinted.ran == [0] and hinted.recovered == [60]

    def step(tried):
        """A batch of 31 seconds pays for the job."""
        hinted.now += 31
        return 1, ()

    hinted.turns.beside(step, ())(set())
    assert hinted.take() is True and len(hinted.ran) == 2
    # The preparation is over: the job that was left runs by its next hint.
    assert hinted.take() is False
    hinted.preparing = False
    assert hinted.take() is True


def test_a_held_preparation_holds_up_no_job_for_long(hinted):
    """Email is paused: its Tasks stay due, but no batch will ever come."""
    assert hinted.take() is True
    hinted.now += waiting_mail.UNPAID_SECONDS - 1
    assert hinted.take() is False
    hinted.now += 1
    assert all(hinted.take() for _ in range(50))
    # The next preparation starts with an ordinary turn again.
    hinted.turns.turn(())
    assert hinted.turns.credit == waiting_mail.TURN_SECONDS


def test_without_a_preparation_a_job_costs_nothing(hinted):
    """A day of exports leaves no debt behind."""
    hinted.preparing = False
    assert all(hinted.take() for _ in range(50))
    assert hinted.turns.credit == waiting_mail.TURN_SECONDS


def test_a_stop_during_a_job_ends_the_turn(monkeypatch):
    """The interrupted job is logged with its id, and no batch starts."""
    stop, job, reported = Event(), uuid4(), []

    def execute(*args, **options):
        """The container is told to stop; the job stops at its next check."""
        stop.set()
        raise ExecutionInterrupted("synthetic")

    monkeypatch.setattr(broker, "execute_hint", execute)
    monkeypatch.setattr(
        broker,
        "emit_failure",
        lambda error, *, level, task_id: reported.append(task_id),
    )
    monkeypatch.setattr("django.db.connections.close_all", lambda: None)
    rows = [(job, "report_export", 1), (uuid4(), "report_facts", 1)]
    monkeypatch.setattr(waiting_jobs, "waiting", lambda *_: rows)
    handlers = {"report_export": owner(WorkQueue.GENERAL)}
    turns = broker.turns_beside(ROLE_QUEUES[ServiceRole.WORKER], handlers, stop)
    assert turns.beside(pytest.fail, (), stop=stop)(set()) == (0, ())
    assert reported == [job]


# Every kind of the general queue runs beside a preparation: see the text of
# jobs/waiting_jobs.py before adding one that shouldn't.
BESIDE = {
    "accounts/automation_maintenance.py",  # hourly; its pruning ends after 60 s
    "accounts/branding_cleanup.py",  # at most four files
    "campaigns/activation_tasks.py",  # the links before the start of a campaign
    "campaigns/boundary_tasks.py",  # start and close: due at their minute
    "campaigns/catchup_tasks.py",  # invitations and reminders wait for it
    "campaigns/cleanup_tasks.py",  # an Administrator waits for it
    "jobs/family_mail_test_tasks.py",
    "jobs/operational_collection.py",
    "jobs/operational_fanout.py",  # alerts, security notices, leaders' emails
    "jobs/operational_slack_tasks.py",
    "reports/export_cleanup.py",
    "reports/export_tasks.py",
    "reports/fact_tasks.py",
    "reports/report_email_finalization.py",
    "reports/report_email_tasks.py",
    "reports/report_email_test.py",
    "reports/verification_tasks.py",  # daily; its reads end after 5 minutes
}
OTHER = {
    "jobs/family_mail_tasks.py",  # the preparation itself
    "jobs/queue_wait.py",  # these only name queues
    "jobs/queues.py",
    "jobs/broker.py",
}


def test_every_kind_of_general_job_is_decided():
    """A new job of this queue also runs beside a preparation: is that right?"""
    root = Path(package.__file__).parent
    owners = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if "WorkQueue.GENERAL" in path.read_text(encoding="utf-8")
    }
    assert owners == BESIDE | OTHER
    # One turn can look at one job of each kind at least.
    assert len(BESIDE) + 3 < waiting_jobs.TURN_JOBS
