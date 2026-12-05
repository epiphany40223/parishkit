"""The readiness adapter checks only the configured origin and fails closed."""

import io
import json
import socket
import subprocess
from types import SimpleNamespace

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import origin_check, origin_check_worker
from parishkit.stewardship.deployment import DeploymentProfile


class FakeHelper:
    """A ``Popen`` stand-in: no process is started and nothing is signalled.

    ``communicate`` answers with ``reply`` or raises ``error``; ``kill`` only
    counts, and ``wait`` raises ``wait_error`` when one is given (a helper
    the operating system would not reap).
    """

    def __init__(self, reply=b"ready\n", returncode=0, error=None, wait_error=None):
        """Remember the scripted outcome; the helper starts out running."""
        self.reply, self.returncode, self.error = reply, returncode, error
        self.wait_error = wait_error
        self.finished = error is None
        self.kills, self.inputs, self.timeouts = 0, [], []
        self.stdin, self.stdout = io.BytesIO(), io.BytesIO()

    def communicate(self, payload, timeout):
        """Record the input and its limit, then answer or time out."""
        self.inputs.append(payload)
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        return self.reply, None

    def poll(self):
        """None while running, as Popen.poll reports."""
        return self.returncode if self.finished else None

    def kill(self):
        """Count the KILL instead of sending one."""
        self.kills += 1

    def wait(self, timeout=None):
        """Reap at once, or fail as a helper that cannot be reaped would."""
        if self.wait_error is not None:
            raise self.wait_error
        self.finished = True
        return self.returncode


def start(monkeypatch, helper):
    """Make ``subprocess.Popen`` return ``helper``; return the recorded calls."""
    calls = []

    def popen(arguments, **options):
        """Record the command and its options without starting anything."""
        calls.append((arguments, options))
        return helper

    monkeypatch.setattr(origin_check.subprocess, "Popen", popen)
    return calls


def recorded_timeouts(monkeypatch):
    """Capture durable timeout records instead of writing them."""
    from parishkit.stewardship.audit import timeouts

    records = []

    def record(event, **facts):
        """Keep the entry the helper's recorder would write."""
        records.append((event, facts))

    monkeypatch.setattr(timeouts, "record_timeout", record)
    return records


def check(origin="https://parish.example.org"):
    """The production verdict for one origin."""
    return origin_check.check_public_origin(origin, DeploymentProfile.PRODUCTION)


def test_fixed_helper_uses_bounded_noncredential_transport(monkeypatch):
    """Verify ParishKit's invocation contract, not subprocess's implementation."""
    helper = FakeHelper()
    calls = start(monkeypatch, helper)
    assert check()
    [(arguments, options)] = calls
    assert arguments[1:] == ["-I", "-m", "parishkit.stewardship.origin_check_worker"]
    assert options["env"] == {} and options["close_fds"] is True
    assert options["stderr"] == subprocess.DEVNULL
    assert helper.timeouts == [5]
    assert json.loads(helper.inputs[0]) == {
        "origin": "https://parish.example.org",
        "profile": "production",
    }
    assert helper.kills == 0


@pytest.mark.parametrize(
    ("reply", "returncode"),
    [(b"unknown\n", 0), (b"ready\nextra", 0), (b"", 0), (b"ready\n", 1)],
)
def test_unrecognized_resolution_is_not_readiness(monkeypatch, reply, returncode):
    """Unexpected helper output or a failed exit cannot grant permission."""
    start(monkeypatch, FakeHelper(reply=reply, returncode=returncode))
    assert not check()


def test_a_helper_that_cannot_start_is_not_readiness(monkeypatch):
    """A start failure is a closed verdict, not an exception or a record."""
    records = recorded_timeouts(monkeypatch)

    def popen(*args, **kwargs):
        """Fail as a missing interpreter would."""
        raise OSError("no interpreter")

    monkeypatch.setattr(origin_check.subprocess, "Popen", popen)
    assert not check()
    assert records == []


def test_a_killed_helper_is_recorded_durably(monkeypatch):
    """PS-R-014: a kill at the deadline leaves one helper_timed_out record.

    The helper is killed once (KILL first, as the short-lived helpers are,
    PS-R-013) and reaped, and the record names the reviewed limit and helper
    with the limit and the elapsed time.
    """
    from parishkit.stewardship.audit.schemas import TIMEOUT_HELPERS, TIMEOUT_KINDS
    from parishkit.stewardship.observability import TIMEOUT_LIMITS, Event

    records = recorded_timeouts(monkeypatch)
    helper = FakeHelper(error=subprocess.TimeoutExpired("origin_check_worker", 5))
    start(monkeypatch, helper)
    assert not check()
    assert helper.kills == 1 and helper.finished
    [(event, facts)] = records
    assert event is Event.HELPER_TIMED_OUT
    assert facts["what"] == "origin_check" and facts["helper"] == "origin_check_worker"
    assert facts["limit_seconds"] == 5 and facts["elapsed_seconds"] >= 0
    assert "origin_check" in TIMEOUT_KINDS and "origin_check" in TIMEOUT_LIMITS
    assert "origin_check_worker" in TIMEOUT_HELPERS


def test_a_helper_that_cannot_be_reaped_is_still_recorded(monkeypatch):
    """A drain failure is not signalled again, still recorded, and not verified."""
    records = recorded_timeouts(monkeypatch)
    helper = FakeHelper(
        error=subprocess.TimeoutExpired("origin_check_worker", 5),
        wait_error=subprocess.TimeoutExpired("origin_check_worker", 5),
    )
    start(monkeypatch, helper)
    assert not check()
    assert helper.kills == 1
    assert [facts["what"] for _, facts in records] == ["origin_check"]


def test_a_failed_record_keeps_the_verdict(monkeypatch):
    """Recording never replaces the outcome: the check is still not verified."""
    from parishkit.stewardship.audit import timeouts

    def fail(*args, **kwargs):
        """Fail as an unreachable database would."""
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(timeouts, "record_timeout", fail)
    start(monkeypatch, FakeHelper(error=subprocess.TimeoutExpired("helper", 5)))
    assert not check()


@pytest.mark.parametrize("error", [KeyboardInterrupt(), SystemExit(1), ValueError()])
def test_an_interrupted_exchange_still_stops_the_helper(monkeypatch, error):
    """Any exception mid-communicate kills and reaps the helper, then propagates.

    A Gunicorn worker timeout (SystemExit) or a Ctrl-C during the go-live
    preview must not leave the DNS helper running or unreaped, as
    ``subprocess.run`` never did. Only the deadline and OSError are verdicts;
    anything else still reaches the caller, and nothing is recorded.
    """
    records = recorded_timeouts(monkeypatch)
    helper = FakeHelper(error=error)
    start(monkeypatch, helper)
    with pytest.raises(type(error)):
        check()
    assert helper.kills == 1 and helper.finished
    assert helper.stdin.closed and helper.stdout.closed
    assert records == []


def test_a_pipe_failure_stops_the_helper_and_is_not_readiness(monkeypatch):
    """An OSError from communicate is "not verified", after one KILL and a reap."""
    records = recorded_timeouts(monkeypatch)
    helper = FakeHelper(error=BrokenPipeError())
    start(monkeypatch, helper)
    assert not check()
    assert helper.kills == 1 and helper.finished
    assert records == []


def test_the_recorded_elapsed_time_excludes_the_reap(monkeypatch):
    """The elapsed time is taken at the deadline, before the kill and reap."""
    from parishkit.stewardship import provider_checks

    records = recorded_timeouts(monkeypatch)
    now = [100.0]
    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(origin_check, "time", clock)
    monkeypatch.setattr(provider_checks, "time", clock)

    class SlowReap(FakeHelper):
        """Reaches the deadline, then takes four seconds to reap."""

        def communicate(self, payload, timeout):
            """Run to the deadline, then time out."""
            now[0] += 5
            return super().communicate(payload, timeout)

        def wait(self, timeout=None):
            """Reap, taking most of stop_helper's five seconds."""
            now[0] += 4
            return super().wait(timeout)

    start(monkeypatch, SlowReap(error=subprocess.TimeoutExpired("helper", 5)))
    assert not check()
    [(_, facts)] = records
    assert facts["elapsed_seconds"] == 5


def test_dns_helper_resolves_only_validated_host_and_port(monkeypatch):
    """No HTTP request or arbitrary path is sent to the resolver."""

    def lookup(host, port, **options):
        """Record public DNS input without needing live external services."""
        assert (host, port, options) == (
            "parish.example.org",
            443,
            {"type": socket.SOCK_STREAM},
        )
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 443))]

    monkeypatch.setattr(origin_check_worker.socket, "getaddrinfo", lookup)
    assert origin_check_worker.resolve(
        {"origin": "https://parish.example.org", "profile": "production"}
    )
    with pytest.raises(ConfigError):
        origin_check_worker.resolve(
            {"origin": "https://parish.example.org/private", "profile": "production"}
        )


def test_helper_scrubs_private_resolver_errors(monkeypatch):
    """Even an exception containing local resolver detail emits only the verdict."""

    def fail(*args, **kwargs):
        """Supply the failure text that must not cross this process protocol."""
        raise OSError("private resolver diagnostic")

    payload = json.dumps({"origin": "http://localhost", "profile": "test"}).encode()
    output = io.BytesIO()
    monkeypatch.setattr(origin_check_worker.socket, "getaddrinfo", fail)
    monkeypatch.setattr(
        origin_check_worker.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(payload))
    )
    monkeypatch.setattr(
        origin_check_worker.sys, "stdout", SimpleNamespace(buffer=output)
    )
    origin_check_worker.main()
    assert output.getvalue() == b"unavailable\n"
