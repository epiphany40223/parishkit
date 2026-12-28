"""Closed broker settings and producer contracts without a real Valkey server."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from kombu.exceptions import OperationalError

from parishkit.config import ConfigError
from parishkit.stewardship.deployment import ServiceRole, ValkeyConfiguration
from parishkit.stewardship.jobs import broker as broker_module
from parishkit.stewardship.jobs.broker import HINT_TASK, build_broker, publish_hint
from parishkit.stewardship.jobs.dispatch import WorkQueue
from parishkit.stewardship.jobs.scanning import ExecutionHint
from parishkit.stewardship.jobs.scheduler import HintPublicationUnavailable


def broker(service=ServiceRole.SCHEDULER):
    """Construct a lazy client with a synthetic password and no network operations."""
    return build_broker(
        endpoint=ValkeyConfiguration("valkey", 6379, 0, None),
        password="synthetic-private-password",
        service=service,
        handlers={},
    )


def test_factory_closes_task_and_serializer_vocabulary_and_keeps_password_out_of_url():
    """The application contains only the one reviewed hint task and JSON serializer."""
    runtime = broker()
    assert set(runtime.app.tasks) == {HINT_TASK}
    assert runtime.app.conf.accept_content == ["json"]
    assert not runtime.app.conf.worker_enable_remote_control
    assert not runtime.app.conf.task_create_missing_queues
    assert runtime.app.conf.result_backend is None
    assert "synthetic-private-password" not in repr(runtime)
    assert "synthetic-private-password" not in runtime.app.conf.broker_url
    connection = runtime.app.connection_for_write()
    assert (
        connection.userid == "scheduler"
        and connection.password == "synthetic-private-password"
    )
    assert connection.transport_options["socket_timeout"] == 3


def test_ambient_broker_override_fails_closed(monkeypatch):
    """Environment-selected endpoints cannot override isolated deployment metadata."""
    monkeypatch.setenv("CELERY_BROKER_URL", "redis://untrusted.invalid")
    with pytest.raises(ConfigError, match="Ambient"):
        broker()


def test_only_scheduler_publishes_uuid_without_provider_arguments():
    """General workers cannot use this API as an out-of-band provider queue."""
    runtime, hint = broker(), ExecutionHint(uuid4(), WorkQueue.GENERAL)
    runtime.app.send_task = Mock()
    publish_hint(runtime, hint)
    arguments, options = runtime.app.send_task.call_args
    assert arguments == (HINT_TASK,) and options["args"] == (str(hint.run_id),)
    assert options["retry"] is False and options["expires"] == 60
    with pytest.raises(PermissionError):
        publish_hint(broker(ServiceRole.WORKER), hint)


def test_transport_error_has_no_private_values_and_preserves_unknown_acceptance():
    """Known producer exceptions become a safe retryable hint-not-business outcome."""
    runtime = broker()
    runtime.app.send_task = Mock(
        side_effect=OperationalError("private connection details")
    )
    with pytest.raises(HintPublicationUnavailable) as error:
        publish_hint(runtime, ExecutionHint(uuid4(), WorkQueue.GENERAL))
    assert "private connection" not in str(error.value)


def test_web_profile_never_obtains_a_background_transport():
    """The existing web-only limiter identity remains separate from queue access."""
    with pytest.raises(ConfigError, match="cannot access"):
        broker(ServiceRole.WEB)


def test_application_instances_never_share_another_services_handler_closure(
    monkeypatch,
):
    """Celery shared-task defaults must not bind future apps to a prior service."""
    calls = []

    def consume(args, kwargs, *, service, handlers, stop, queues, waiting):
        """Capture the service and whether its app-local closure has turns."""
        calls.append((service, waiting is not None))

    monkeypatch.setattr(broker_module, "consume_hint", consume)
    producer, consumer = broker(), broker(ServiceRole.WORKER)
    producer.app.tasks[HINT_TASK].run(str(uuid4()))
    consumer.app.tasks[HINT_TASK].run(str(uuid4()))
    assert calls == [(ServiceRole.SCHEDULER, False), (ServiceRole.WORKER, True)]


def test_a_consumer_busy_with_short_tasks_keeps_its_record_current(monkeypatch):
    """Ten minutes of 2-second tasks, never idle and none renewing (#3764): the
    record is written on each task's thread, before its connection is given
    up, and still only once a minute."""
    from parishkit.stewardship import service_status
    from parishkit.stewardship.accounts import branding_context
    from parishkit.stewardship.jobs import connection_reuse

    clock, order, written = [1000.0], [], []
    monkeypatch.setattr(service_status, "monotonic", lambda: clock[0])
    monkeypatch.setattr(service_status.debug_switch, "refresh", lambda _: None)
    held = Mock(in_atomic_block=False, connection=object())
    monkeypatch.setattr("django.db.connection", held)
    reporter = service_status.ServiceStatusReporter("mail-dispatch")
    monkeypatch.setattr(reporter, "_write", lambda _: written.append(clock[0]))

    def consume(args, kwargs, **options):
        order.append("task")
        clock[0] += 2

    def heartbeat():
        order.append("beat")
        reporter.report()

    monkeypatch.setattr(broker_module, "consume_hint", consume)
    monkeypatch.setattr(branding_context, "active_palette", lambda: None)
    monkeypatch.setattr(connection_reuse, "refresh", lambda: None)
    monkeypatch.setattr(connection_reuse, "release", lambda: order.append("release"))
    runtime = build_broker(
        endpoint=ValkeyConfiguration("valkey", 6379, 0, None),
        password="synthetic-private-password",
        service=ServiceRole.MAIL_DISPATCH,
        handlers={},
        heartbeat=heartbeat,
    )
    for _ in range(300):
        runtime.app.tasks[HINT_TASK].run(str(uuid4()))
    assert order == ["task", "beat", "release"] * 300
    gaps = [after - before for before, after in zip(written, written[1:], strict=False)]
    assert len(written) == 10 and max(gaps) <= service_status.REPORT_SECONDS + 2


@pytest.mark.parametrize(
    "service,expected",
    [
        (ServiceRole.WORKER, {"general", "general-source", "restore-general"}),
        (ServiceRole.MAIL_DISPATCH, {"mail-dispatch", "restore-mail"}),
        (ServiceRole.BACKUP_WORKER, {"backup-worker", "restore-backup"}),
    ],
)
def test_worker_default_queues_and_unacked_keys_are_service_isolated(service, expected):
    """Default startup cannot steal another service's hints or retry inventory."""
    runtime = broker(service)
    assert {queue.name for queue in runtime.app.conf.task_queues} == expected
    assert runtime.app.conf.task_default_queue in expected
    options = runtime.app.conf.broker_transport_options
    for name in ("unacked_key", "unacked_index_key", "unacked_mutex_key"):
        assert options[name].startswith("qos:" + service.value + ":")
