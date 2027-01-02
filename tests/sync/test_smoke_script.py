"""Tests that run deploy/sync/smoke.sh, or functions copied from it, as a
program (#2838).

smoke.sh runs the real ``timeout`` with ``--kill-after``, so each test here
can reach a real kill: PS-R-017's isolated-only case. The module is marked
``container_only`` whole and listed in tests/conftest.py (#2743, #2890), so
these tests, and any added here later, run only on Linux with
``PARISHKIT_CONTAINER_TESTS=1``, as in a test container or CI; elsewhere the
file is not even imported. tests/test_container_only.py and
tests/sync/test_isolation_gates.py check the mark. No test here reaches
a container runtime: it is ``false`` or a stand-in script. smoke.sh's static
checks stay in test_image.py.
"""

# PS-R-018: this file may run only in a test container; outside one,
# tests/conftest.py leaves it out before import and this refuses the import.
# ruff: noqa: E402
import os
import sys

if sys.platform != "linux" or os.environ.get("PARISHKIT_CONTAINER_TESTS") != "1":
    raise RuntimeError(
        f"{__name__} runs only on Linux with PARISHKIT_CONTAINER_TESTS=1 "
        "(a test container or CI; PS-R-018, tests/conftest.py)"
    )

import re
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.container_only

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "sync"


def run_smoke(*args):
    """Run smoke.sh with arguments it must refuse before touching a runtime."""
    return subprocess.run(
        ["bash", str(DEPLOY / "smoke.sh"), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
        # No container runtime is reachable: a refusal must come first.
        env={"PATH": "/usr/bin:/bin", "SYNC_IMAGE_RUNTIME": "false"},
    )


def test_the_smoke_test_is_executable_strict_and_refuses_tags():
    """The smoke test runs an image only by digest or ID, never a tag."""
    script = DEPLOY / "smoke.sh"
    assert script.stat().st_mode & stat.S_IXUSR
    lines = script.read_text().splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    assert "set -euo pipefail" in lines
    refused = run_smoke("ghcr.io/epiphany40223/parishkit-sync:latest", "0.1.0")
    assert refused.returncode == 2
    assert "not a digest reference" in refused.stderr
    # Too few arguments is a usage error.
    usage = run_smoke("sha256:" + "0" * 64)
    assert usage.returncode == 2 and "usage:" in usage.stderr
    # A digest reference or an image ID gets past validation, to the first
    # runtime call (here a runtime that always fails).
    for image in ("ghcr.io/epiphany40223/parishkit-sync@sha256:" + "0" * 64,
                  "sha256:" + "0" * 64):  # fmt: skip
        accepted = run_smoke(image, "0.1.0")
        assert accepted.returncode == 1, accepted.stderr
        assert "--version exited with status 1" in accepted.stderr


def test_the_smoke_cleanup_removes_each_container_and_volume_alone(tmp_path):
    """A failed run still removes everything it may have created, one
    runtime call per object: Podman 4.9 refuses a whole ``rm`` when one name
    in it is missing, and then removes none (#2225 found the servers, their
    volumes and network left running). The stand-in runtime here behaves
    that way, refusing any rm of more than one name."""
    calls = tmp_path / "calls"
    runtime = tmp_path / "runtime"
    runtime.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {calls}\n'
        'case "$1 $2" in run\\ *) exit 1 ;; esac\n'
        '[ "$1" = rm ] && [ $# -gt 3 ] && exit 1\n'
        "exit 0\n"
    )
    runtime.chmod(0o755)
    done = subprocess.run(
        ["bash", str(DEPLOY / "smoke.sh"), "sha256:" + "0" * 64, "0.1.0"],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": "/usr/bin:/bin", "SYNC_IMAGE_RUNTIME": str(runtime)},
    )
    assert done.returncode == 1 and "--version exited" in done.stderr
    made = calls.read_text().splitlines()
    tag = re.search(r"--name (pk-sync-smoke-\d+)-version", made[0]).group(1)
    removed = [line for line in made if line.startswith(("rm ", "volume rm "))]
    containers = ["version", "create-key", "migrate", "collectstatic", "sync", "caddy"]
    containers += ["host-event", "bootstrap", "first-key", "first-key-host"]
    containers += ["backup", "restore", "restore-check", "maintenance", "schema"]
    containers += ["check-database"]
    volumes = ["data", "static", "keys", "caddy-data", "caddy-config"]
    assert removed == [f"rm -fv {tag}-{name}" for name in containers] + [
        f"volume rm {tag}-{name}" for name in volumes
    ]
    assert f"network rm {tag}-net" in made


def smoke_function(name):
    """A shell function's definition from smoke.sh, as text."""
    text = (DEPLOY / "smoke.sh").read_text()
    (body,) = re.findall(rf"^{name}\(\) {{\n.*?^}}\n", text, re.M | re.S)
    return body


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("sleep 30", "smoke: FAIL: reading it timed out (limit 1s, elapsed"),
        ("false", "smoke: FAIL: reading it exited with status 1"),
    ],
)
def test_a_redirected_call_still_reports_its_failure(tmp_path, command, expected):
    """A bounded call whose output goes to a file (the log read) still says
    what failed, or what timed out with its limit and the time spent, on
    the script's stderr: fail writes to fd 3, saved at the start, not into
    the file that cleanup deletes."""
    assert "\nexec 3>&2\n" in (DEPLOY / "smoke.sh").read_text()
    script = "\n".join(
        [
            "set -euo pipefail",
            "exec 3>&2",
            "KILL_GRACE=1",
            smoke_function("fail"),
            smoke_function("timed_out"),
            smoke_function("limited"),
            f'limited "reading it" 1 {command} >"{tmp_path}/out" 2>&1',
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 1
    assert expected in done.stderr


@pytest.mark.parametrize(
    ("command", "ending"), [("restore-check", ":ro"), ("restore", "")]
)
def test_only_the_look_at_a_backup_has_syncs_data_read_only(command, ending):
    script = "\n".join(
        [
            "set -euo pipefail",
            "TAG=t STEP_LIMIT=1 RT=podman IMAGE=image WORK=/w HARDENED=(--hard)",
            'SYNC_MOUNTS=(-v "$TAG-data:/parishkit/sync"',
            '    -v "$TAG-static:/parishkit/sync/static" -v "$WORK/y:/parishkit/y:ro")',
            'asked() { WORDS=("$1"); }',
            "limited() { printf '%s\\n' \"$@\"; }",
            smoke_function("one_off"),
            f"one_off {command} -v /backup:/parishkit/restore:ro",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, check=True
    )
    lines = done.stdout.splitlines()
    assert lines[lines.index("--hard") + 1 :] == [
        *("-v", f"t-data:/parishkit/sync{ending}"),
        *("-v", "t-static:/parishkit/sync/static", "-v", "/w/y:/parishkit/y:ro"),
        *("-v", "/backup:/parishkit/restore:ro", "image", command.replace("-", " ")),
    ]


@pytest.mark.parametrize(("busy", "status", "asked"), [(2, 0, 3), (9, 1, 5)])
def test_sync_is_asked_again_whether_it_is_idle(tmp_path, busy, status, asked):
    """Each pass of its scheduler counts a step for a moment, so one "no" means
    nothing. Five in a row fail the run."""
    asks = tmp_path / "asks"
    runtime = tmp_path / "runtime"
    runtime.write_text(
        f'#!/bin/sh\necho "$*" >> {asks}\n[ "$(wc -l < {asks})" -gt {busy} ]\n'
    )
    runtime.chmod(0o755)
    script = "\n".join(
        [
            "set -euo pipefail",
            "exec 3>&2",
            f"KILL_GRACE=1 CALL_LIMIT=10 TAG=smoke RT={runtime}",
            "asked() { WORDS=(ask it); }",
            *map(smoke_function, ("fail", "timed_out", "quietly", "idle")),
            "idle",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == status, done.stderr
    assert asks.read_text().splitlines() == ["exec smoke-sync ask it"] * asked
    assert ("not idle 5 times" in done.stderr) is bool(status)


@pytest.mark.parametrize(
    ("exec_status", "expected"),
    [
        ("exit 1", None),
        # Podman's non-fatal warning, as it prints it on a terminal and to a
        # file or pipe (a real rootless Podman 4.9 warning).
        (
            "echo 'WARN[0000] The cgroupv2 manager is set to systemd but there is"
            " no systemd user session available' >&2; exit 1",
            None,
        ),
        (
            'echo \'time="2026-12-01T16:00:00Z" level=warning msg="The cgroupv2'
            " manager is set to systemd but there is no systemd user session"
            " available\"' >&2; exit 1",
            None,
        ),
        # A warning cannot hide a real error after it.
        (
            "echo 'WARN[0000] cgroup notice' >&2;"
            " echo 'Error response from daemon: x' >&2; exit 1",
            "did not run: WARN[0000] cgroup notice",
        ),
        (
            "echo 'Error response from daemon: x' >&2; exit 1",
            "did not run: Error response from daemon: x",
        ),
        ("exit 0", "smoke: FAIL: Caddy's health check passed with Caddy stopped"),
        ("exit 125", "exited with status 125, not the check's own failure (1)"),
        ("exec sleep 30", "exited with status 124, not the check's own failure"),
    ],
)
def test_caddys_check_must_fail_on_its_own_against_a_stopped_caddy(
    tmp_path, exec_status, expected
):
    """smoke.sh's stopped-Caddy step passes only when the check itself fails
    (status 1, nothing on stderr): a check that passes, a runtime that
    cannot run it (125, or docker's status 1 with an error) or a check that
    outlasts the unit's HealthTimeout (124, reported with its limit) fails
    the run. Caddy is resumed in every case."""
    (tmp_path / "host").mkdir()
    (tmp_path / "work").mkdir()
    unit = "host/parishkit-sync-caddy.container"
    (tmp_path / unit).write_text(
        re.sub(
            r"^HealthTimeout=.*$",
            "HealthTimeout=1s",
            (DEPLOY / unit).read_text(),
            flags=re.M,
        )
    )
    calls = tmp_path / "calls"
    runtime = tmp_path / "runtime"
    runtime.write_text(
        "#!/bin/sh\n"
        f'echo "$1 $2 $3 $4" >> {calls}\n'
        f'[ "$1" = exec ] && {{ {exec_status}; }}\n'
        "exit 0\n"
    )
    runtime.chmod(0o755)
    script = "\n".join(
        [
            "set -euo pipefail",
            "exec 3>&2",
            f"KILL_GRACE=1 CALL_LIMIT=10 RT={runtime} TAG=t HERE={tmp_path}"
            f" WORK={tmp_path}/work",
            *(
                smoke_function(name)
                for name in (
                    "fail",
                    "timed_out",
                    "limited",
                    "quietly",
                    "unit_value",
                    "caddy_check_fails_when_stopped",
                )
            ),
            "caddy_check_fails_when_stopped",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60
    )
    made = calls.read_text().splitlines()
    assert made[0] == "kill --signal STOP t-caddy"
    assert made[1].startswith("exec t-caddy sh -c")
    assert made[2] == "kill --signal CONT t-caddy"
    if expected is None:
        assert done.returncode == 0, done.stderr
    else:
        assert done.returncode == 1
        assert expected in done.stderr
    if "sleep" in exec_status:
        assert "against a stopped Caddy timed out (limit 1s, elapsed" in done.stderr
