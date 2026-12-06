"""The in-image test run's deadline retains bounded diagnostics and cleanup."""

import json
import re
import subprocess
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from . import test_compose as compose_tests

# What the image's run of exactly IMAGE_TESTS reports.
MANIFEST = (
    "PARISHKIT_TEST_NODEIDS=" + json.dumps(list(compose_tests.IMAGE_TESTS)) + "\n"
)


def test_success_summary_omits_oversized_progress_but_preserves_collection_evidence():
    """A large synthetic parameter cannot flood CI or weaken exact parity checks."""
    parameter = "synthetic" * 700_000
    output = (
        'PARISHKIT_TEST_NODEIDS=["test[synthetic]"]\n'
        f"CI_PROGRESS timestamp START test[{parameter}]\n"
        f".CI_PROGRESS timestamp END test[{parameter}] elapsed=0.001s\n"
        "1 passed in 0.01s\n"
    )
    assert compose_tests.run_summary(output) == "1 passed in 0.01s"
    assert compose_tests.collection_manifest(output) == {"test[synthetic]": 1}


def test_image_tests_failure_bounds_output_and_traceback_before_disposable_cleanup(
    tmp_path, monkeypatch
):
    """A failing container retains useful diagnostics without replaying huge IDs."""
    checkout = tmp_path / "checkout"
    (checkout / "src").mkdir(parents=True)
    monkeypatch.setattr(compose_tests, "ROOT", checkout)
    monkeypatch.delenv("PARISHKIT_COMPOSE_NATIVE_POSTGRES", raising=False)

    def run(command, **kwargs):
        """Fail only the image tests; synthetic diagnostics and cleanup still run."""
        code, output, error = 0, "", ""
        if "--collection-manifest" in command:
            code = 1
            output = (
                "CI_PROGRESS START test["
                + "oversized" * 700_000
                + "]\n"
                + "traceback-value" * 1000
                + "\nFAILED synthetic-image-test\n"
            )
            error = "synthetic-stderr\n"
        elif "logs" in command:
            output = "synthetic-service-log\n"
        return subprocess.CompletedProcess(command, code, stdout=output, stderr=error)

    runner = Mock(side_effect=run)
    monkeypatch.setattr(compose_tests.subprocess, "run", runner)
    with pytest.raises(pytest.fail.Exception, match="image tests exited 1") as failure:
        compose_tests.test_development_container_lifecycle(tmp_path)
    text = str(failure.value)
    assert len(text) < 8100
    assert "oversized" not in text
    assert "FAILED synthetic-image-test" in text
    assert "synthetic-stderr" in text and "synthetic-service-log" in text
    assert "down" in runner.call_args.args[0]


@pytest.mark.parametrize(
    "ran",
    [
        compose_tests.IMAGE_TESTS[:1],
        (*compose_tests.IMAGE_TESTS, "tests/other.py::test_other"),
        (*compose_tests.IMAGE_TESTS, compose_tests.IMAGE_TESTS[0]),
    ],
)
def test_image_tests_must_run_exactly_the_chosen_tests(tmp_path, monkeypatch, ran):
    """A missing, extra or repeated test fails before any service starts."""
    checkout = tmp_path / "checkout"
    (checkout / "src").mkdir(parents=True)
    monkeypatch.setattr(compose_tests, "ROOT", checkout)
    monkeypatch.delenv("PARISHKIT_COMPOSE_NATIVE_POSTGRES", raising=False)

    def run(command, **kwargs):
        """The image reports a different selection; nothing else may start."""
        assert "up" not in command
        output = ""
        if "--collection-manifest" in command:
            output = "PARISHKIT_TEST_NODEIDS=" + json.dumps(list(ran)) + "\n"
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")

    runner = Mock(side_effect=run)
    monkeypatch.setattr(compose_tests.subprocess, "run", runner)
    with pytest.raises(AssertionError, match="Image ran other than IMAGE_TESTS"):
        compose_tests.test_development_container_lifecycle(tmp_path)
    # The image tests, then cleanup.
    assert runner.call_count == 2
    command = runner.call_args_list[0].args[0]
    assert [part for part in command if part.startswith("tests/")] == list(
        compose_tests.IMAGE_TESTS
    )
    assert "--require-no-skips" in command
    assert "down" in runner.call_args.args[0]


@pytest.mark.parametrize(
    "kind,cleanup_timeout",
    [("bytes", False), ("text", False), ("empty", False), ("bytes", True)],
)
def test_image_tests_timeout_preserves_progress_and_disposable_cleanup(
    tmp_path, monkeypatch, kind, cleanup_timeout
):
    """Inject a timeout without invoking Docker, providers or retained storage."""
    checkout = tmp_path / "checkout"
    (checkout / "src").mkdir(parents=True)
    monkeypatch.setattr(compose_tests, "ROOT", checkout)
    monkeypatch.delenv("PARISHKIT_COMPOSE_NATIVE_POSTGRES", raising=False)
    output = "discarded-old-line\n" * 100 + "last-running-test\n"
    if kind == "bytes":
        output = output.encode() + b"invalid-utf8-\xff"
    elif kind == "empty":
        output = None

    def run(command, **kwargs):
        """Time out only the image tests and allow the existing cleanup command."""
        if "down" in command:
            assert kwargs["timeout"] == 60
            if cleanup_timeout:
                raise subprocess.TimeoutExpired(command, 60, output=b"cleanup")
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
        assert command[0:2] == ["docker", "compose"]
        assert "--collection-manifest" in command
        assert kwargs["timeout"] == compose_tests.IMAGE_TESTS_TIMEOUT == 300
        raise subprocess.TimeoutExpired(command, 300, output=output)

    runner = Mock(side_effect=run)
    monkeypatch.setattr(compose_tests.subprocess, "run", runner)
    warning = (
        pytest.warns(UserWarning, match="Disposable Compose fixture cleanup failed")
        if cleanup_timeout
        else nullcontext()
    )
    with (
        warning,
        pytest.raises(
            pytest.fail.Exception, match=r"exceeded 300s limit after \d+s"
        ) as failure,
    ):
        compose_tests.test_development_container_lifecycle(tmp_path)
    assert len(str(failure.value)) < 8500
    if kind != "empty":
        assert "last-running-test" in str(failure.value)
        assert str(failure.value).count("discarded-old-line") < 40
    if kind == "bytes":
        assert "invalid-utf8-\ufffd" in str(failure.value)
    # The image tests, then cleanup, both in the one disposable project.
    assert runner.call_count == 2
    commands = [call.args[0] for call in runner.call_args_list]
    assert "--collection-manifest" in commands[0]
    assert "down" in commands[-1]
    project = commands[0][commands[0].index("-p") + 1]
    assert project.startswith("pk-stewardship-smoke-")
    assert {command[command.index("-p") + 1] for command in commands} == {project}


def test_liveness_timeout_still_retries_through_actual_compose_helper(
    tmp_path, monkeypatch, capsys
):
    """Do not translate the probe's native timeout into an immediate pytest failure."""
    checkout = tmp_path / "checkout"
    (checkout / "src").mkdir(parents=True)
    monkeypatch.setattr(compose_tests, "ROOT", checkout)
    monkeypatch.delenv("PARISHKIT_COMPOSE_NATIVE_POSTGRES", raising=False)
    monkeypatch.setattr(compose_tests.time, "sleep", lambda _: None)
    probes = []

    class StopAfterLiveness(Exception):
        """Stop before any HTTP or persistence work in this isolated unit test."""

    monkeypatch.setattr(compose_tests, "wait_http", Mock(side_effect=StopAfterLiveness))

    def run(command, **kwargs):
        """Exercise the real nested helper and live-probe retry loop with fake I/O."""
        output = ""
        if "--collection-manifest" in command:
            output = MANIFEST
        elif "id" in command:
            output = "10001\n"
        elif "port" in command:
            output = "127.0.0.1:1234\n"
        elif "-c" in command:
            probes.append(command)
            assert kwargs["timeout"] == 5
            if len(probes) == 1:
                raise subprocess.TimeoutExpired(command, 5)
            output = "ok\n"
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr="")

    runner = Mock(side_effect=run)
    monkeypatch.setattr(compose_tests.subprocess, "run", runner)
    with pytest.raises(StopAfterLiveness):
        compose_tests.test_development_container_lifecycle(tmp_path)
    assert len(probes) == 2
    assert "down" in runner.call_args.args[0]
    # Passing image tests still report their elapsed time against the limit.
    assert re.search(
        r"In-image tests took \d+s of its 300s limit", capsys.readouterr().out
    )
