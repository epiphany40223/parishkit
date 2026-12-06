"""Closed process options and cleanup, without real services or deployment files."""

from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.broker import BrokerRuntime
from parishkit.stewardship.jobs.processes import serve_consumer, worker_options


@pytest.mark.parametrize(
    "role,queues",
    [
        (ServiceRole.WORKER, ["general", "general-source", "restore-general"]),
        (ServiceRole.MAIL_DISPATCH, ["mail-dispatch", "restore-mail"]),
        (ServiceRole.BACKUP_WORKER, ["backup-worker", "restore-backup"]),
    ],
)
def test_worker_options_cannot_add_queues_or_network_control(role, queues):
    """The process receives the same closed queue set as its broker identity."""
    options = worker_options(BrokerRuntime(Mock(), role))
    assert options["queues"] == queues
    assert options["pool"] == "solo" and options["concurrency"] == 1
    assert options["without_gossip"] and options["without_mingle"]
    assert options["without_heartbeat"] and not options["beat"]
    assert options["statedb"] is None and options["pidfile"] is None


@pytest.mark.parametrize(
    "runtime", [None, BrokerRuntime(Mock(), ServiceRole.SCHEDULER)]
)
def test_nonconsumer_cannot_start_worker(runtime):
    """Producer authority never also authorizes executing provider tasks."""
    with pytest.raises(ConfigError):
        worker_options(runtime)


def test_consumer_and_dispatch_must_share_the_same_stop_event():
    """An unconnected signal event could allow a draining worker to start more I/O."""
    with pytest.raises(ConfigError):
        serve_consumer(
            BrokerRuntime(Mock(), ServiceRole.WORKER, Event()),
            lease=Mock(),
            stop=Event(),
            heartbeat=Mock(),
        )


def test_pre_stopped_consumer_does_not_construct_worker_and_closes_app(monkeypatch):
    """Shutdown during admission does not open consumer sockets afterward."""
    from celery.worker import worker

    constructor, stop = Mock(), Event()
    monkeypatch.setattr(worker, "WorkController", constructor)
    stop.set()
    runtime = BrokerRuntime(Mock(), ServiceRole.WORKER, stop)
    assert serve_consumer(runtime, lease=Mock(), stop=stop, heartbeat=Mock()) == 0
    constructor.assert_not_called()
    runtime.app.close.assert_called_once()


def test_controller_start_failure_restores_app_and_signal_state(monkeypatch):
    """A failed initialization cannot leave process-global Celery state changed."""
    import signal

    from celery import _state
    from celery.worker import worker

    from .test_broker import broker

    stop, runtime = Event(), broker(ServiceRole.WORKER)
    runtime = BrokerRuntime(runtime.app, runtime.service, stop)
    previous_current = getattr(_state._tls, "current_app", None)
    previous_default = _state.default_app
    drains = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    handlers = {sig: signal.getsignal(sig) for sig in drains}
    seen = {}

    def controller(**options):
        """Note the handlers in force while the consumer runs, then fail."""
        seen.update({sig: signal.getsignal(sig) for sig in drains})
        raise RuntimeError

    monkeypatch.setattr(worker, "WorkController", Mock(side_effect=controller))
    with pytest.raises(RuntimeError):
        serve_consumer(runtime, lease=Mock(), stop=stop, heartbeat=Mock())
    assert getattr(_state._tls, "current_app", None) is previous_current
    assert _state.default_app is previous_default
    # PS-R-016: HUP asks for the same drain as TERM and INT, and all three
    # are put back afterwards.
    assert len(set(seen.values())) == 1
    assert seen[signal.SIGHUP] is not handlers[signal.SIGHUP]
    assert {sig: signal.getsignal(sig) for sig in drains} == handlers
    assert stop.is_set()


def test_idle_callback_runs_on_timer_and_its_failure_keeps_consuming(monkeypatch):
    """A failed acknowledgement pass is logged, not a reason to stop the worker."""
    from celery.worker import worker

    from parishkit.stewardship.jobs import processes

    from .test_broker import broker

    stop, runtime = Event(), broker(ServiceRole.WORKER)
    runtime = BrokerRuntime(runtime.app, runtime.service, stop)
    scheduled, failures = {}, Mock()
    idle = Mock(side_effect=[RuntimeError("synthetic"), None])

    def controller(*, app, ready_callback, **options):
        """Drive the ready callback with a timer that records its schedule."""
        consumer = SimpleNamespace(
            timer=SimpleNamespace(
                call_repeatedly=lambda seconds, function: scheduled.setdefault(
                    seconds, function
                )
            )
        )
        ready_callback(consumer)
        return SimpleNamespace(start=Mock(), exitcode=0)

    monkeypatch.setattr(worker, "WorkController", controller)
    monkeypatch.setattr(processes, "emit_failure", failures)
    closes = Mock()
    monkeypatch.setattr(processes.connections, "close_all", closes)
    assert (
        serve_consumer(runtime, lease=Mock(), stop=stop, heartbeat=Mock(), idle=idle)
        == 0
    )
    maintain = scheduled[processes.IDLE_SECONDS]
    maintain()
    maintain()
    assert idle.call_count == 2
    failures.assert_called_once()
    assert closes.call_count >= 2


@pytest.mark.parametrize("answer", [None, False, True])
def test_an_idle_pass_that_returns_true_asks_for_a_warm_drain(monkeypatch, answer):
    """#2228: setup's re-admission drains the consumer and its sibling the way
    a SIGTERM does, and the consumer still returns 0; any other answer keeps
    consuming."""
    from celery.worker import state, worker

    from parishkit.stewardship.jobs import processes

    from .test_broker import broker

    stop, runtime = Event(), broker(ServiceRole.WORKER)
    runtime = BrokerRuntime(runtime.app, runtime.service, stop)
    companion, seen = Mock(), {}

    def controller(*, app, ready_callback, **options):
        """Run one idle pass while the consumer is live."""
        scheduled = {}
        consumer = SimpleNamespace(
            timer=SimpleNamespace(
                call_repeatedly=lambda seconds, function: scheduled.setdefault(
                    seconds, function
                )
            )
        )

        def start():
            """The pass runs between messages, on the timer."""
            ready_callback(consumer)
            scheduled[processes.IDLE_SECONDS]()
            seen.update(stopped=stop.is_set(), should_stop=state.should_stop)

        return SimpleNamespace(start=start, exitcode=0)

    monkeypatch.setattr(worker, "WorkController", controller)
    monkeypatch.setattr(processes.connections, "close_all", Mock())
    companion.check = Mock()
    assert (
        serve_consumer(
            runtime,
            lease=Mock(),
            stop=stop,
            heartbeat=Mock(),
            idle=lambda: answer,
            companion=companion,
        )
        == 0
    )
    drained = answer is True
    assert seen == {"stopped": drained, "should_stop": 0 if drained else None}
    assert companion.terminate.called is drained
