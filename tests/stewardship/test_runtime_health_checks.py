"""Container test polling requires actual evidence, never presumed readiness."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from . import runtime_health_checks as checks
from . import runtime_ingress_checks as ingress


@pytest.mark.parametrize("initially_ready", [False, True])
def test_cohort_wait_returns_only_a_successful_whole_worker_observation(
    monkeypatch, initially_ready
):
    """No fixed startup delay or first responding worker stands in for the cohort."""
    ready = SimpleNamespace(returncode=0, stdout="whole-cohort", stderr="")
    pending = SimpleNamespace(returncode=1, stdout="", stderr="partial-cohort")
    run = Mock(side_effect=[ready] if initially_ready else [pending, ready])
    monkeypatch.setattr(checks.time, "monotonic", Mock(side_effect=[0, 1]))
    sleep = Mock()
    monkeypatch.setattr(checks.time, "sleep", sleep)
    configuration = Path("/opt/synthetic/web.yaml")
    assert (
        checks.wait_for_consumer_cohort(
            "compose", "project", "probe", configuration, run
        )
        is ready
    )
    assert run.call_count == (1 if initially_ready else 2)
    assert sleep.call_count == (0 if initially_ready else 1)
    for call in run.call_args_list:
        assert call.kwargs == {"check": False, "timeout": 10}
        assert call.args[-2:] == ("probe", str(configuration))


def test_cohort_wait_fails_when_complete_evidence_never_arrives(monkeypatch):
    """Persistent disagreement remains a failed integration test at its deadline."""
    run = Mock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="partial"))
    monkeypatch.setattr(checks.time, "monotonic", Mock(side_effect=[0, 1, 45]))
    monkeypatch.setattr(checks.time, "sleep", Mock())
    with pytest.raises(AssertionError, match="cohort did not become ready: partial"):
        checks.wait_for_consumer_cohort("compose", "project", "probe", "config", run)
    assert run.call_count == 2


@pytest.fixture
def clock(monkeypatch):
    """A clock that only sleeping moves; both check modules share it."""
    now = [0.0]
    monkeypatch.setattr(checks.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        checks.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds)
    )
    return now


@pytest.fixture
def restarts(monkeypatch):
    """How often Docker restarted each service, as its inspection would say."""
    counts = {"worker": 5, "scheduler": 0, "mail-dispatch": 4}
    monkeypatch.setattr(
        checks,
        "inspect_service",
        lambda file, project, service, run: {"RestartCount": counts[service]},
    )
    return counts


def test_the_background_wait_asks_each_service_until_it_works(clock, restarts):
    """One that Docker is still starting again gives an error, and is asked again."""
    asked, failures = [], {"worker": 3}

    def run(file, project, *arguments, check=True):
        """Every service works at once but the worker."""
        assert arguments[:2] == ("exec", "-T") and check is False
        assert arguments[3:] == ("pk-stewardship", "installer-healthcheck")
        asked.append(arguments[2])
        left = failures.get(arguments[2], 0)
        failures[arguments[2]] = left - 1
        return SimpleNamespace(returncode=int(left > 0))

    assert checks.wait_for_background("compose", "project", run) == restarts
    assert asked == [*["worker"] * 4, "scheduler", "mail-dispatch"]


def without_mail_dispatch(file, project, *arguments, check=True):
    """Compose where only mail dispatch does not work."""
    if arguments[0] == "logs":
        return SimpleNamespace(stdout=f"log of {arguments[-1]}", stderr="")
    return SimpleNamespace(returncode=int(arguments[2] == "mail-dispatch"))


def test_the_background_wait_fails_with_the_log_of_the_one_that_stays_away(clock):
    """The 90 seconds are for all three together."""
    with pytest.raises(AssertionError, match="recover: log of mail-dispatch"):
        checks.wait_for_background("compose", "project", without_mail_dispatch)
    assert clock[0] == 90


def test_a_service_that_ends_again_after_its_recovery_fails(clock, restarts):
    """By its restarts, though it works at that moment; and nothing is waited for."""

    def run(file, project, *arguments, check=True):
        """Every service works."""
        return SimpleNamespace(
            returncode=0, stdout=f"log of {arguments[-1]}", stderr=""
        )

    before = checks.wait_for_background("compose", "project", run)
    checks.check_background_stayed("compose", "project", run, before)
    restarts["worker"] += 1
    with pytest.raises(AssertionError, match="worker restarted again: log of worker"):
        checks.check_background_stayed("compose", "project", run, before)
    with pytest.raises(AssertionError, match="mail-dispatch failed later: log of"):
        checks.check_background_stayed(
            "compose", "project", without_mail_dispatch, restarts
        )
    assert clock[0] == 0


OK = {"status": 200, "body": "ok\n"}
NOT_OK = {"status": 503, "body": "not ok\n"}


@pytest.mark.parametrize(
    ("background", "answers", "passes"),
    [
        (True, [OK], True),
        (True, [NOT_OK, NOT_OK, OK], True),
        (True, [NOT_OK] * 61, False),
        (False, [NOT_OK], True),
        # A stack without its services must not be called healthy.
        (False, [OK], False),
        # Nothing but the two answers, however early.
        (True, [{"status": 502, "body": ""}], False),
    ],
)
def test_the_status_check_waits_only_for_a_stack_with_its_services(
    clock, background, answers, passes
):
    """Caddy is started and answers first; then /status is judged."""
    configuration = SimpleNamespace(runtime_network=SimpleNamespace(caddy="192.0.2.1"))
    left, paths = list(answers), []

    def run(file, project, *arguments, check=True):
        """Caddy refuses its first connection."""
        if arguments == ("up", "--detach", "caddy"):
            paths.append("up")
            return None
        if arguments[0] == "logs":
            return SimpleNamespace(stdout=f"log of {arguments[-1]}", stderr="")
        paths.append(arguments[-1])
        if arguments[-1] == "/health/live":
            return SimpleNamespace(returncode=int(paths.count("/health/live") == 1))
        return SimpleNamespace(stdout=json.dumps(left.pop(0)))

    def start():
        """The check as the scenario calls it."""
        ingress.start_ingress(
            "compose", "project", configuration, run, background=background
        )

    if passes:
        start()
    else:
        # A wrong but known answer comes with web's log, which names the part.
        known = answers[-1] in (OK, NOT_OK)
        with pytest.raises(AssertionError, match="log of web" if known else "502"):
            start()
    assert paths == ["up", "/health/live", "/health/live", *["/status"] * len(answers)]
    assert left == []
