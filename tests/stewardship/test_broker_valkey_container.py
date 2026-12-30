"""Real pinned Valkey ACL and Kombu transport, using only disposable synthetic data."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError, NoPermissionError, ResponseError
from redis.retry import Retry

from parishkit.stewardship.deployment import ServiceRole, ValkeyConfiguration
from parishkit.stewardship.jobs.broker import build_broker, publish_hint
from parishkit.stewardship.jobs.queues import BROKER_PREFIX, WorkQueue
from parishkit.stewardship.jobs.scanning import ExecutionHint
from parishkit.stewardship.runtime_topology import VALKEY_IMAGE
from parishkit.stewardship.runtime_valkey import server_acl

pytestmark = pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_RUNTIME_TESTS") != "1",
    reason="Requires explicitly opted-in disposable Docker runtime validation",
)
PASSWORDS = {
    role: f"synthetic-{role.value}-password".encode()
    for role in (
        ServiceRole.WEB,
        ServiceRole.SCHEDULER,
        ServiceRole.WORKER,
    )
}


@pytest.fixture(scope="module")
def valkey_endpoint(tmp_path_factory):
    """Launch one fresh named server; never modify an existing deployment or ACL."""
    directory = tmp_path_factory.mktemp("broker-valkey")
    acl = directory / "server.acl"
    acl.write_bytes(server_acl(PASSWORDS))
    acl.chmod(0o600)
    result = subprocess.run(
        [
            "docker",
            "run",
            "--detach",
            "--pull=never",
            "--name",
            "parishkit-broker-test-" + uuid4().hex,
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--tmpfs",
            "/data:rw,nosuid,nodev,noexec,mode=1777",
            "--publish",
            "127.0.0.1::6379",
            "--mount",
            f"type=bind,source={acl},target=/fixture.acl,readonly",
            VALKEY_IMAGE,
            "valkey-server",
            "--aclfile",
            "/fixture.acl",
            "--save",
            "",
            "--appendonly",
            "no",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (
        "The disposable pinned Valkey container could not start."
    )
    identifier = result.stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{64}", identifier)
    try:
        result = subprocess.run(
            ["docker", "port", identifier, "6379/tcp"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        port = int(result.stdout.strip().rsplit(":", 1)[1])
        endpoint = ValkeyConfiguration("127.0.0.1", port, 0, None)
        client = connection(endpoint, ServiceRole.WORKER)
        deadline = time.monotonic() + 10
        try:
            while True:
                try:
                    assert client.ping()
                    break
                except ConnectionError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
        finally:
            client.close()
        yield endpoint
    finally:
        # The exact successful docker-run ID belongs solely to this fixture.
        subprocess.run(
            ["docker", "rm", "--force", identifier],
            capture_output=True,
            timeout=30,
            check=True,
        )


def connection(endpoint, role):
    """A finite, per-service host client with no credential-bearing URL."""
    return Redis(
        host=endpoint.host,
        port=endpoint.port,
        username=role.value,
        password=PASSWORDS[role],
        socket_connect_timeout=1,
        socket_timeout=1,
        retry=Retry(NoBackoff(), 0),
    )


def test_real_web_acl_allows_read_only_recovery_counts(valkey_endpoint):
    """The deployed web command vocabulary must admit the actual recovery script."""
    from parishkit.stewardship.accounts.limiter_recovery import sample_counts

    client = connection(valkey_endpoint, ServiceRole.WEB)
    namespace = "stewardship:auth:v1:recovery-test:" + uuid4().hex
    try:
        marker = b"synthetic-canary"
        client.set(namespace + ":health:marker", marker)
        seconds, micros = client.time()
        client.zadd(
            namespace + ":aggregate:family:attempts",
            {"synthetic-attempt": seconds + micros / 1_000_000},
        )
        counts, coherent = sample_counts(client, namespace, marker)
        assert coherent
        assert counts == {"admin": [0, 0, 0, 0], "family": [1, 0, 0, 0]}
    finally:
        client.close()


def test_real_web_acl_allows_the_family_forms_speed(valkey_endpoint):
    """#3802: the script adds to both keys and ends the slot, the read needs no
    MULTI, and a process of the version before writes beside it unharmed."""
    from parishkit.stewardship.runtime_health import (
        FAMILY_EXPIRE_SECONDS,
        FAMILY_SLOT_SECONDS,
        HTTP_KEY,
        StepSpeed,
        family_key,
        family_speed,
        record_http,
    )

    # The script as it was before #3802.
    before = """
redis.call('HINCRBY', KEYS[1], ARGV[1], 1)
redis.call('HINCRBY', KEYS[1], 'count', 1)
redis.call('HINCRBY', KEYS[1], 'milliseconds', ARGV[2])
for i=3,#ARGV do redis.call('HINCRBY', KEYS[1], ARGV[i], 1) end
return 1
"""
    client = connection(valkey_endpoint, ServiceRole.WEB)
    now = 1_900_000_000
    slot = family_key(now // FAMILY_SLOT_SECONDS)
    try:
        start = int(client.hgetall(HTTP_KEY).get(b"count", b"0"))
        assert family_speed(client, now) == (
            StepSpeed("form", 0, 0, 0),
            StepSpeed("submit", 0, 0, 0),
        )
        record_http(client, 200, 2, step="form", now=now - FAMILY_SLOT_SECONDS)
        record_http(client, 503, 6, step="form", now=now)
        record_http(client, 200, 0.2)
        client.register_script(before)(keys=[HTTP_KEY], args=["status_2", 40, "le_50"])
        assert family_speed(client, now) == (
            StepSpeed("form", 2, 8000, 1),
            StepSpeed("submit", 0, 0, 0),
        )
        assert int(client.hgetall(HTTP_KEY)[b"count"]) == start + 4
        assert set(client.hgetall(slot)) == {
            b"form_count",
            b"form_milliseconds",
            b"form_slow",
        }
        # Web may not read a key's end (TTL). NX sets one only where there is
        # none, so 0 says that the slot has its end already.
        script = "return redis.call('EXPIRE', KEYS[1], ARGV[1], 'NX')"
        assert client.eval(script, 1, slot, FAMILY_EXPIRE_SECONDS) == 0
        # A slot that holds something else reads as not known, and costs the
        # counters behind /metrics nothing.
        client.set(slot, b"not a hash")
        assert family_speed(client, now) is None
        with pytest.raises(ResponseError):
            record_http(client, 200, 1, step="form", now=now)
        assert int(client.hgetall(HTTP_KEY)[b"count"]) == start + 5
        client.delete(slot)
        assert family_speed(client, now)[0].count == 1
    finally:
        client.close()


@pytest.mark.parametrize("recovery", ["reject", "visibility"])
def test_real_transport_can_publish_consume_and_ack_one_uuid(valkey_endpoint, recovery):
    """The narrowed ACL supports actual Kombu operations, not just a guessed list."""
    producer = build_broker(
        endpoint=valkey_endpoint,
        password=PASSWORDS[ServiceRole.SCHEDULER].decode(),
        service=ServiceRole.SCHEDULER,
        handlers={},
    )
    consumer = build_broker(
        endpoint=valkey_endpoint,
        password=PASSWORDS[ServiceRole.WORKER].decode(),
        service=ServiceRole.WORKER,
        handlers={},
    )
    hint = ExecutionHint(uuid4(), WorkQueue.GENERAL)
    try:
        publish_hint(producer, hint)
        with consumer.app.connection_for_read() as channel_connection:
            queue = consumer.app.amqp.queues[WorkQueue.GENERAL.value](
                channel_connection
            )
            message = queue.get(no_ack=False)
            assert message is not None and message.payload[0] == [str(hint.run_id)]
            assert message.payload[1] == {}
            # Exercise the mutex/Lua and watch/transaction restoration paths as
            # well as ordinary ACK; both must remain within the worker's keys.
            if recovery == "visibility":
                qos = message.channel.qos
                # Expire this disposable message's actual transport record,
                # rather than waiting or merely exercising an empty scan.
                message.channel.client.zadd(
                    qos.unacked_index_key,
                    {message.delivery_tag: time.time() - qos.visibility_timeout - 1},
                )
                qos.restore_visible(interval=1)
            else:
                message.reject(requeue=True)
            repeated = queue.get(no_ack=False)
            assert repeated.payload[0] == [str(hint.run_id)]
            repeated.ack()
    finally:
        producer.app.close()
        consumer.app.close()


@pytest.mark.parametrize(
    "role,command",
    [
        (ServiceRole.WORKER, ("GET", "stewardship:auth:v1:synthetic")),
        (ServiceRole.WORKER, ("RPOP", BROKER_PREFIX + "mail-dispatch")),
        (ServiceRole.WORKER, ("FLUSHDB",)),
        (ServiceRole.SCHEDULER, ("RPOP", BROKER_PREFIX + "general")),
        (ServiceRole.SCHEDULER, ("DEL", BROKER_PREFIX + "general")),
        (
            ServiceRole.SCHEDULER,
            ("LPUSH", BROKER_PREFIX + "qos:mail-dispatch:unacked_mutex", "x"),
        ),
        (
            ServiceRole.SCHEDULER,
            ("SADD", BROKER_PREFIX + "qos:mail-dispatch:unacked_index", "x"),
        ),
        (
            ServiceRole.SCHEDULER,
            ("LPUSH", BROKER_PREFIX + "qos:backup-worker:unacked", "x"),
        ),
        (ServiceRole.WEB, ("GET", BROKER_PREFIX + "general")),
    ],
)
def test_real_acl_denies_cross_service_commands(valkey_endpoint, role, command):
    """Server authorization remains effective even when client routing is bypassed."""
    client = connection(valkey_endpoint, role)
    try:
        with pytest.raises(NoPermissionError):
            client.execute_command(*command)
    finally:
        client.close()


@pytest.mark.parametrize("mode", ["consume", "idle"])
def test_actual_worker_uses_closed_queues_and_drains_after_work_or_sigterm(
    valkey_endpoint, mode
):
    """Exercise Celery startup/consumption/shutdown against the real narrowed ACL."""
    identifier = uuid4()
    if mode == "consume":
        producer = build_broker(
            endpoint=valkey_endpoint,
            password=PASSWORDS[ServiceRole.SCHEDULER].decode(),
            service=ServiceRole.SCHEDULER,
            handlers={},
        )
        try:
            publish_hint(producer, ExecutionHint(identifier, WorkQueue.GENERAL))
        finally:
            producer.app.close()
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("runtime_broker_probe.py"))],
            input=json.dumps(
                {
                    "port": valkey_endpoint.port,
                    "expected": str(identifier),
                    "mode": mode,
                }
            ),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired as hung:
        # Say how far the worker came: its output is bytes here, or None.
        pytest.fail(
            f"The worker did not end within {hung.timeout} s.\n"
            f"stdout: {(hung.stdout or b'').decode(errors='replace')}\n"
            f"stderr: {(hung.stderr or b'').decode(errors='replace')}"
        )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "status": 0,
        "ready": True,
        "seen": [str(identifier)] if mode == "consume" else [],
    }


def test_source_hints_reach_only_the_source_queue_under_the_existing_acl(
    valkey_endpoint,
):
    """The source queue works with the ACL provisioned before it existed (#336).

    The ACL has no source-specific key: the queue shares the general exchange
    and extends its name. The general process never receives source work.
    """
    from parishkit.stewardship.jobs.queues import ROLE_QUEUES, SOURCE_QUEUES

    assert b"general-source" not in server_acl(PASSWORDS)
    producer = build_broker(
        endpoint=valkey_endpoint,
        password=PASSWORDS[ServiceRole.SCHEDULER].decode(),
        service=ServiceRole.SCHEDULER,
        handlers={},
    )
    consumers = {
        name: build_broker(
            endpoint=valkey_endpoint,
            password=PASSWORDS[ServiceRole.WORKER].decode(),
            service=ServiceRole.WORKER,
            handlers={},
            queues=queues,
        )
        for name, queues in (
            ("source", SOURCE_QUEUES),
            ("general", ROLE_QUEUES[ServiceRole.WORKER] - SOURCE_QUEUES),
        )
    }
    source_hint = ExecutionHint(uuid4(), WorkQueue.SOURCE)
    general_hint = ExecutionHint(uuid4(), WorkQueue.GENERAL)
    try:
        # Both processes declare their queues at startup, as Celery does.
        for runtime in consumers.values():
            with runtime.app.connection_for_read() as channel_connection:
                for queue in runtime.consumed:
                    runtime.app.amqp.queues[queue.value](channel_connection).declare()
        publish_hint(producer, source_hint)
        publish_hint(producer, general_hint)
        received = {}
        for name, runtime in consumers.items():
            with runtime.app.connection_for_read() as channel_connection:
                for queue in sorted(runtime.consumed):
                    bound = runtime.app.amqp.queues[queue.value](channel_connection)
                    while (message := bound.get(no_ack=False)) is not None:
                        received.setdefault(name, []).append(message.payload[0][0])
                        message.ack()
        assert received == {
            "source": [str(source_hint.run_id)],
            "general": [str(general_hint.run_id)],
        }
    finally:
        producer.app.close()
        for runtime in consumers.values():
            runtime.app.close()
