"""Failure injection exercises operator diagnostics without touching real services."""

import json
import subprocess
import time

from .runtime_ingress_checks import inspect_service

BACKGROUND = ("worker", "scheduler", "mail-dispatch")


def wait_for_consumer_cohort(file, project, probe, configuration, run):
    """A detached restart is not evidence that every new worker has finished booting."""
    deadline = time.monotonic() + 45
    while True:
        result = run(
            file,
            project,
            "exec",
            "-T",
            "web",
            "python",
            "-c",
            probe,
            str(configuration),
            check=False,
            timeout=10,
        )
        if result.returncode == 0:
            return result
        if time.monotonic() >= deadline:
            raise AssertionError(
                "Synthetic worker cohort did not become ready: "
                + result.stdout
                + result.stderr
            )
        time.sleep(0.5)


def wait_for_live_web(file, project, run):
    """Web's own process answers, whatever it depends on."""
    deadline = time.monotonic() + 45
    while run(
        file,
        project,
        "exec",
        "-T",
        "web",
        "pk-stewardship",
        "healthcheck",
        check=False,
    ).returncode:
        if time.monotonic() >= deadline:
            raise AssertionError("Synthetic web did not start without its broker")
        time.sleep(0.5)


def check_background(file, project, run, service):
    """Whether SERVICE's own health check passes; a stopped container's does not."""
    return not run(
        file,
        project,
        "exec",
        "-T",
        service,
        "pk-stewardship",
        "installer-healthcheck",
        check=False,
    ).returncode


def background_failure(file, project, run, service, problem):
    """An error that names SERVICE and its PROBLEM, with the end of its log."""
    # Unchecked: when Docker itself is unwell, the problem must still be told.
    logs = run(file, project, "logs", "--tail", "50", service, check=False)
    return AssertionError(
        f"Synthetic {service} {problem}: " + logs.stdout + logs.stderr
    )


def restart_counts(file, project, run):
    """How often Docker has started each background service again."""
    return {
        service: inspect_service(file, project, service, run)["RestartCount"]
        for service in BACKGROUND
    }


def wait_for_background(file, project, run):
    """Wait for the background services after Valkey was away; return their restarts.

    The worker and mail dispatch end when they lose Valkey, and Docker starts
    them again, later each time, so their health check shows that they are
    connected again. The scheduler keeps running without Valkey, so its check
    shows only that it still runs. ``/status`` says "not ok" for three minutes
    after several restarts, by design: that rule is tested in
    ``test_outside_status.py`` (#4231).
    """
    deadline = time.monotonic() + 90
    for service in BACKGROUND:
        while not check_background(file, project, run, service):
            if time.monotonic() >= deadline:
                raise background_failure(file, project, run, service, "did not recover")
            time.sleep(1)
    return restart_counts(file, project, run)


def check_background_stayed(file, project, run, restarts):
    """No background service ended again since ``wait_for_background``.

    RESTARTS is what that returned. This asks once and waits for nothing.
    """
    for service in BACKGROUND:
        if not check_background(file, project, run, service):
            raise background_failure(file, project, run, service, "failed later")
    for service, count in restart_counts(file, project, run).items():
        if count != restarts[service]:
            raise background_failure(file, project, run, service, "restarted again")


def check_dependency_failure(file, project, web_config, run):
    """A stopped broker changes readiness, not process liveness or public detail."""
    run(file, project, "stop", "--timeout", "10", "valkey")
    try:
        result = run(
            file,
            project,
            "exec",
            "-T",
            "web",
            "pk-stewardship",
            "health",
            "--config",
            str(web_config),
            check=False,
        )
        assert result.returncode == 1
        value = json.loads(result.stdout)
        assert value["ready"] is False
        assert value["checks"]["valkey"] is False
        assert all(type(item) is bool for item in value["checks"].values())
        # The worker remains alive so that useful unavailable/denial pages can
        # still be served; a business outage is not a reason to kill the process.
        run(file, project, "exec", "-T", "web", "pk-stewardship", "healthcheck")
        assert "Traceback" not in result.stderr
        # Web also starts now (#3758), but an upgrade's last check still fails.
        run(file, project, "restart", "web")
        wait_for_live_web(file, project, run)
        # A web still busy with its cold start may give no answer in time (3).
        deadline = time.monotonic() + 30
        while True:
            result = run(
                file,
                project,
                "exec",
                "-T",
                "web",
                "pk-stewardship",
                "health",
                "--config",
                str(web_config),
                check=False,
            )
            if result.returncode != 3 or time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        assert result.returncode == 1
        assert json.loads(result.stdout)["checks"]["valkey"] is False
    finally:
        run(file, project, "up", "--detach", "valkey")
    deadline = time.monotonic() + 30
    while True:
        result = run(
            file,
            project,
            "exec",
            "-T",
            "web",
            "pk-stewardship",
            "health",
            "--config",
            str(web_config),
            check=False,
        )
        if result.returncode == 0:
            assert json.loads(result.stdout)["ready"] is True
            return
        if time.monotonic() >= deadline:
            raise AssertionError("Synthetic broker recovery did not restore readiness")
        time.sleep(0.5)


def check_web_crash_recovery(file, project, run):
    """Kill only the synthetic web supervisor and prove Docker restarts the service."""
    container = run(file, project, "ps", "--quiet", "web").stdout.strip()
    assert container and len(container.splitlines()) == 1

    def restart_count():
        """Inspect only the exact container resolved from this UUID Compose project."""
        result = subprocess.run(
            ["docker", "inspect", "--format", "{{.RestartCount}}", container],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        return int(result.stdout)

    before = restart_count()
    run(
        file,
        project,
        "exec",
        "-T",
        "web",
        "python",
        "-c",
        "import os, signal; "
        "from parishkit.stewardship.consumer_runtime import PIDFILE; "
        "os.kill(int(PIDFILE.read_text()), signal.SIGKILL)",
        check=False,
    )
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        health = run(
            file,
            project,
            "exec",
            "-T",
            "web",
            "pk-stewardship",
            "healthcheck",
            check=False,
        )
        if restart_count() > before and health.returncode == 0:
            return
        time.sleep(0.5)
    raise AssertionError(
        "Production restart policy did not recover the synthetic web service"
    )
