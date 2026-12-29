"""The scripted release-digest upgrade and rollback (#460).

`tools/stewardship-upgrade.sh` has no harness that could run it against a
host, so these tests run its two halves with stand-ins: the local half with
a recording `ssh`, to show that a bad digest or option never reaches a host,
and the host half (`tools/stewardship-upgrade-host.sh`, which the local half
uploads) with a `docker` that answers as a healthy, set-up deployment would,
to pin the order of the runbook's steps, the abandon paths and the
rollback's refusals. The host half's `local` mode, which the local laptop
environment's `deploy` runs (#476, OPS-10.10), is pinned here too, together
with the proof that a Production invocation is unchanged by it.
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

import hashlib
import json
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from parishkit.parishsoft import DEFAULT_API_BASE_URL

from .host_stubs import install_gnu_tools, install_gnutimeout
from .test_ops_ssh_kex import (
    NO_PQ,
    SSH_OPTIONS,
    SSH_OPTIONS_OLD,
    SSH_Q,
    SSH_Q_NONE,
    SSH_Q_OLD,
)

# This module runs the upgrade scripts for real, kill paths included, so all of
# it, its static checks and any test added later too, runs only isolated
# (tests/conftest.py, #2743).
pytestmark = pytest.mark.container_only

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tools" / "stewardship-upgrade.sh"
HOST = ROOT / "tools" / "stewardship-upgrade-host.sh"
PRUNE = ROOT / "tools" / "stewardship-prune-images.sh"
REPO = "ghcr.io/example/stewardship"
OFFICIAL_REPO = "ghcr.io/epiphany40223/parishkit/stewardship"
UUID = "00000000-0000-4000-8000-000000000000"
CURRENT = f"{REPO}@sha256:" + "a" * 64
# How a scripted upgrade asks for the Admin sign-in page.
PAGE_PROBE = (
    "curl -fsS -o /dev/null -w %{http_code} --max-time 20 "
    "https://stewardship.example.test/admin/login"
)
TARGET = f"{REPO}@sha256:" + "b" * 64
# The local laptop environment's images: LOCAL tags built inside its VM.
LOCAL_CURRENT = "parishkit-stewardship-local:" + "c" * 40 + "-1700000000"
LOCAL_TARGET = "parishkit-stewardship-local:" + "d" * 40 + "-dirty-1700000600"
DERIVED_PREFIX = "parishkit-stewardship-local-faketime-stewardship:"
DERIVED_TARGET = DERIVED_PREFIX + "d" * 40 + "-dirty-1700000600"
# The images the target release pins for the data services (#3126), which the
# stand-in's containers run too unless a test says otherwise.
PINS = {
    "postgres": "postgres:18.7-trixie@sha256:" + "1" * 64,
    "valkey": "valkey/valkey:9.2.2@sha256:" + "2" * 64,
    "caddy": "caddy:2.11.9-alpine@sha256:" + "3" * 64,
}
# The images a host still runs when a release moves one: the same PostgreSQL
# major version and the same Valkey line, then those that may not move.
OLD_POSTGRES = "postgres:18.6-trixie@sha256:" + "4" * 64
OLD_VALKEY = "valkey/valkey:9.2.1@sha256:" + "5" * 64
OLD_CADDY = "caddy:2.11.4-alpine@sha256:" + "6" * 64
OLD_IMAGES = {"postgres": OLD_POSTGRES, "valkey": OLD_VALKEY, "caddy": OLD_CADDY}


def host_script():
    """The host half, as the local half uploads it: the file itself."""
    return HOST.read_text()


def executable_stub(bin_dir, name, body, shell="bash"):
    """Write a stand-in into a directory that can run it.

    Its first line names the shell by path: `env` would be one more program
    to start for each call. A stand-in that one case calls a hundred times
    (#3139) runs in `sh`, which starts in half of bash's time; its echo may
    expand backslashes, so such a body prints an argument with printf.
    """
    bin_dir.mkdir(parents=True, exist_ok=True)
    probe = bin_dir / "probe"
    if not probe.exists():
        probe.write_text("#!/usr/bin/env bash\nexit 0\n")
        probe.chmod(0o755)
        # The Compose test container mounts /tmp noexec, so the stand-ins
        # could not run there; the other CI jobs still run these tests.
        try:
            subprocess.run([str(probe)])
        except PermissionError:
            pytest.skip("the temporary directory cannot run the stand-in programs")
    path = bin_dir / name
    path.write_text(f"#!{shutil.which(shell)}\n{body}\n")
    path.chmod(0o755)


def test_both_halves_parse():
    """`bash -n` accepts the local script and the uploaded host scripts."""
    for script in (SCRIPT, HOST, PRUNE):
        assert subprocess.run(["bash", "-n", str(script)]).returncode == 0, script
        assert os.access(script, os.X_OK), script
        assert script.read_text().startswith("#!/usr/bin/env bash\n"), script
    # The local half uploads the file; it carries no heredoc of its own.
    assert "<<'REMOTE'" not in SCRIPT.read_text()


def test_shellcheck_is_clean():
    """Both halves pass shellcheck at its default severity, as the local scripts do."""
    if shutil.which("shellcheck") is None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("the CI runner lacks shellcheck")
        pytest.skip("shellcheck is not installed")
    result = subprocess.run(
        ["shellcheck", "-s", "bash", str(SCRIPT), str(HOST), str(PRUNE)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


# ---------------------------------------------------------------------------
# The local half: validation before ssh.


def run_local(tmp_path, *args, env=None, unset=(), ssh_q=SSH_Q):
    """Run the local half with a recording ssh; return (result, calls, stdin)."""
    bin_dir = tmp_path / "bin"
    calls = tmp_path / "ssh.calls"
    stdin = tmp_path / "ssh.stdin"
    executable_stub(
        bin_dir, "ssh", f'{ssh_q}echo "ssh $*" >>"{calls}"; cat >>"{stdin}"; exit 0'
    )
    base = {k: v for k, v in os.environ.items() if not k.startswith("STEWARDSHIP_")}
    full = {
        **base,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STEWARDSHIP_HOST": "host.invalid",
        "STEWARDSHIP_UUID": UUID,
        "STEWARDSHIP_IMAGE": f"{OFFICIAL_REPO}@sha256:" + "d" * 64,
        **(env or {}),
    }
    for name in unset:
        full.pop(name, None)
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=full,
        text=True,
        capture_output=True,
        timeout=30,
    )
    recorded = calls.read_text().splitlines() if calls.exists() else []
    return result, recorded, (stdin.read_text() if stdin.exists() else "")


@pytest.mark.parametrize("args", [(), ("--rollback",)])
def test_a_bad_digest_is_refused_before_ssh(tmp_path, args):
    """Anything but repo@sha256:<64 lowercase hex> never reaches the host."""
    for n, bad in enumerate(
        (
            "ghcr.io/other/stewardship@sha256:" + "d" * 64,
            f"{OFFICIAL_REPO}:v1.1.0",
            f"{OFFICIAL_REPO}@sha256:" + "D" * 64,
            f"{OFFICIAL_REPO}@sha256:" + "d" * 63,
            f"{OFFICIAL_REPO}@sha256:" + "d" * 65,
            "sha256:" + "d" * 64,
        )
    ):
        result, calls, _ = run_local(
            tmp_path / str(n), *args, env={"STEWARDSHIP_IMAGE": bad}
        )
        assert result.returncode == 1, bad
        assert "STEWARDSHIP_IMAGE must be" in result.stderr, bad
        assert calls == [], bad


@pytest.mark.parametrize(
    "missing", ["STEWARDSHIP_HOST", "STEWARDSHIP_UUID", "STEWARDSHIP_IMAGE"]
)
def test_a_missing_variable_is_refused_before_ssh(tmp_path, missing):
    """Each required variable is named when it is unset or empty."""
    for n, env in enumerate(({}, {missing: ""})):
        result, calls, _ = run_local(
            tmp_path / str(n), env=env, unset=(missing,) if not env else ()
        )
        assert result.returncode == 1
        assert missing in result.stderr
        assert calls == []


def test_an_unknown_option_is_refused_before_ssh(tmp_path):
    """Only --rollback is an option; anything else prints the usage line."""
    for n, args in enumerate((("--upgrade",), ("--rollback", "x"), ("extra",))):
        result, calls, _ = run_local(tmp_path / str(n), *args)
        assert result.returncode == 2, args
        assert "usage:" in result.stderr and "[--rollback]" in result.stderr
        assert calls == []


def test_the_post_quantum_exchange_this_ssh_knows_is_required(tmp_path):
    """An older ssh offers the name it knows (an upgrade or a rollback); one
    that knows none is refused before any connection (#2594)."""
    result, calls, _ = run_local(
        tmp_path / "old",
        "--rollback",
        env={"STEWARDSHIP_PRUNE": "off"},
        ssh_q=SSH_Q_OLD,
    )
    assert result.returncode == 0, result.stderr
    assert len(calls) == 1
    assert calls[0].startswith(
        f"ssh {SSH_OPTIONS_OLD} -o ServerAliveInterval=60 "
        "-o ServerAliveCountMax=60 -- host.invalid "
    )
    result, calls, _ = run_local(tmp_path / "none", ssh_q=SSH_Q_NONE)
    assert result.returncode == 1
    assert NO_PQ in result.stderr and "refusing" in result.stderr
    assert calls == []


def test_a_rollback_refuses_the_schema_change_override(tmp_path):
    """A rollback never migrates, so the override is refused, not ignored."""
    result, calls, _ = run_local(
        tmp_path, "--rollback", env={"STEWARDSHIP_SCHEMA_CHANGE": "1"}
    )
    assert result.returncode == 1
    assert "never migrates" in result.stderr
    assert "database-restore" in result.stderr
    assert calls == []
    # Only the explicit default is accepted.
    result, calls, _ = run_local(
        tmp_path / "zero", "--rollback", env={"STEWARDSHIP_SCHEMA_CHANGE": "0"}
    )
    # Only the host half: this stand-in reports no replaced release, so the
    # image pruning (#1661) is skipped.
    assert result.returncode == 0 and len(calls) == 1


def test_a_valid_digest_uploads_the_host_script_once(tmp_path):
    """One host-half ssh call, the arguments in order, the host half on its stdin.

    This stand-in reports no replaced release, so the image pruning
    (#1661), which test_prune_images_script.py pins, is skipped.
    """
    image = f"{OFFICIAL_REPO}@sha256:" + "d" * 64
    result, calls, stdin = run_local(tmp_path)
    assert result.returncode == 0, result.stderr
    # The complete Production invocation, pinned: eight %q-quoted arguments
    # (repo image root project yaml uuid schema_change mode) and no profile,
    # so the host half runs in production mode exactly as before the local
    # mode existed (#476: Production output byte-identical).
    # Every ssh requires a post-quantum key exchange and its own connection
    # (#2594). The keepalive options end a session whose network has gone
    # (#2671).
    assert calls == [
        f"ssh {SSH_OPTIONS} -o ServerAliveInterval=60 -o ServerAliveCountMax=60 -- "
        'host.invalid f=$(mktemp) && cat > "$f" && bash "$f" '
        f"{OFFICIAL_REPO} {image} /opt/parishkit stewardship "
        f"/etc/parishkit/stewardship-deployment.yaml {UUID} 0 upgrade ; "
        'rc=$?; rm -f "$f"; exit $rc'
    ]
    assert stdin == host_script()
    # The uploaded half is itself valid bash.
    assert subprocess.run(["bash", "-n"], input=stdin, text=True).returncode == 0
    result, calls, _ = run_local(tmp_path / "rollback", "--rollback")
    assert result.returncode == 0, result.stderr
    assert f" {UUID} 0 rollback ; rc=" in calls[0]


def test_the_optional_variables_reach_the_host(tmp_path):
    """Root, project, YAML path and repository override the defaults."""
    repo = "ghcr.io/example/other"
    image = f"{repo}@sha256:" + "e" * 64
    result, calls, _ = run_local(
        tmp_path,
        env={
            "STEWARDSHIP_IMAGE": image,
            "STEWARDSHIP_IMAGE_REPO": repo,
            "STEWARDSHIP_ROOT": "/srv/pk",
            "STEWARDSHIP_PROJECT": "proj",
            "STEWARDSHIP_YAML": "/etc/pk/d.yaml",
            "STEWARDSHIP_SCHEMA_CHANGE": "1",
        },
    )
    assert result.returncode == 0, result.stderr
    expected = f"{repo} {image} /srv/pk proj /etc/pk/d.yaml {UUID} 1 upgrade ; rc="
    assert expected in calls[0]


def test_the_host_sudo_option_runs_the_host_half_under_sudo(tmp_path):
    """STEWARDSHIP_HOST_SUDO=1 puts `sudo -n` before the env prefix; 0 is default.

    The users upgrade's variables travel through `env` after `sudo`, whose
    environment reset would otherwise drop them; any other value refuses
    before ssh.
    """
    result, calls, _ = run_local(tmp_path, env={"STEWARDSHIP_HOST_SUDO": "1"})
    assert result.returncode == 0, result.stderr
    assert 'cat > "$f" && sudo -n bash "$f" ' in calls[0]
    users = {
        "STEWARDSHIP_HOST_SUDO": "1",
        "STEWARDSHIP_SCHEMA_CHANGE": "1",
        "STEWARDSHIP_USERS_OPERATION": "11111111-2222-4333-8444-555555555555",
        "STEWARDSHIP_USERS_OPERATOR": "Op",
        "STEWARDSHIP_USERS_REASON": "Why",
        "STEWARDSHIP_USERS_ADMINISTRATORS": "a@example.test",
    }
    result, calls, _ = run_local(tmp_path / "users", env=users)
    assert result.returncode == 0, result.stderr
    assert (
        'cat > "$f" && sudo -n env '
        "STEWARDSHIP_USERS_OPERATION=11111111-2222-4333-8444-555555555555 "
        "STEWARDSHIP_USERS_OPERATOR=Op STEWARDSHIP_USERS_REASON=Why "
        'STEWARDSHIP_USERS_ADMINISTRATORS=a@example.test bash "$f" '
    ) in calls[0]
    unset, _, _ = run_local(tmp_path / "unset")
    zero, _, _ = run_local(tmp_path / "zero", env={"STEWARDSHIP_HOST_SUDO": "0"})
    unset_calls = (tmp_path / "unset" / "ssh.calls").read_text()
    assert (tmp_path / "zero" / "ssh.calls").read_text() == unset_calls
    assert "sudo" not in unset_calls
    result, calls, _ = run_local(tmp_path / "bad", env={"STEWARDSHIP_HOST_SUDO": "yes"})
    assert result.returncode == 1 and calls == []
    assert "STEWARDSHIP_HOST_SUDO must be 0 or 1" in result.stderr


def recording_timeout(tmp_path):
    """A `timeout` ahead of the host's own that records its arguments.

    Returns the directory to put first on PATH and the record's path.
    """
    real = shutil.which("timeout")
    if real is None:
        pytest.skip("needs a timeout command (the Linux test container has it)")
    shim = tmp_path / "shim"
    record = tmp_path / "timeout.calls"
    executable_stub(shim, "timeout", f'echo "$*" >>"{record}"; exec {real} "$@"')
    return shim, record


def test_the_host_half_ssh_runs_under_an_outer_limit(tmp_path):
    """E1 (#2671): one limit for the whole host half, Ctrl-C still reaching ssh.

    --foreground keeps ssh in the terminal's process group; the limit (two
    days by default) is above the host half's own worst case; KILL follows
    TERM 30 s later.
    """
    shim, record = recording_timeout(tmp_path)
    path = f"{shim}:{tmp_path / 'bin'}:{os.environ['PATH']}"
    result, calls, _ = run_local(tmp_path, env={"PATH": path})
    assert result.returncode == 0, result.stderr
    (limited,) = record.read_text().splitlines()
    assert limited.startswith(
        f"--foreground --kill-after=30 172800 ssh {SSH_OPTIONS} "
        "-o ServerAliveInterval=60 -o ServerAliveCountMax=60 -- host.invalid "
    )
    result, calls, _ = run_local(
        tmp_path / "set", env={"PATH": path, "STEWARDSHIP_UPGRADE_TIMEOUT": "7200"}
    )
    assert result.returncode == 0, result.stderr
    assert (
        record.read_text()
        .splitlines()[-1]
        .startswith("--foreground --kill-after=30 7200 ssh ")
    )


def test_a_hung_host_half_ssh_is_killed_and_recorded_locally(tmp_path):
    """E1, E2 (#2671): the kill is printed and kept in the operator log.

    The run exits 124 and nothing is pruned; the host half may still be
    running, which the line says.
    """
    if shutil.which("timeout") is None:
        pytest.skip("needs a timeout command (the Linux test container has it)")
    bin_dir = tmp_path / "bin"
    # The stand-in answers `ssh -Q kex` (SSH_Q) before it hangs.
    executable_stub(
        bin_dir,
        "ssh",
        f'{SSH_Q}echo "ssh $*" >>"{tmp_path}/ssh.calls"; exec sleep 60',
    )
    log = tmp_path / "state" / "ops.log"
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("STEWARDSHIP_")},
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STEWARDSHIP_HOST": "host.invalid",
        "STEWARDSHIP_UUID": UUID,
        "STEWARDSHIP_IMAGE": f"{OFFICIAL_REPO}@sha256:" + "d" * 64,
        "STEWARDSHIP_UPGRADE_TIMEOUT": "1",
        "STEWARDSHIP_OPS_LOG": str(log),
    }
    started = time.monotonic()
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env=env,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=40,
    )
    assert time.monotonic() - started < 20
    assert result.returncode == 124, result.stderr
    line = re.search(
        r"TIMEOUT: the upgrade's ssh to host\.invalid killed after \d+s "
        r"\(limit 1s\); the host half may still be running",
        result.stderr,
    )
    assert line
    assert f"Recorded in {log}" in result.stderr
    assert "it may still go on, on the host. Before you repeat it, see" in result.stderr
    recorded = log.read_text()
    assert line.group(0) in recorded and "stewardship-upgrade.sh: " in recorded
    assert len((tmp_path / "ssh.calls").read_text().splitlines()) == 1


@pytest.mark.parametrize("value", ["0", "soon", "604801", "-5"])
def test_a_bad_upgrade_timeout_is_refused_before_ssh(tmp_path, value):
    """PS-R-012: the setting is a whole number of seconds, 1-604800."""
    result, calls, _ = run_local(tmp_path, env={"STEWARDSHIP_UPGRADE_TIMEOUT": value})
    assert result.returncode == 1
    assert "STEWARDSHIP_UPGRADE_TIMEOUT must be 1-604800 seconds" in result.stderr
    assert calls == []


def test_without_a_timeout_command_nothing_reaches_the_host(tmp_path):
    """E2 (#2671): no unbounded ssh, the pruning's included; refused first.

    PATH holds only the recording ssh and dirname (which the script's
    ssh-kex.sh source needs), so neither timeout nor gtimeout is found; the
    refusal comes before anything else runs.
    """
    bin_dir = tmp_path / "bin"
    calls = tmp_path / "ssh.calls"
    executable_stub(bin_dir, "ssh", f'echo "ssh $*" >>"{calls}"')
    (bin_dir / "dirname").symlink_to(shutil.which("dirname"))
    env = {
        "PATH": str(bin_dir),
        "HOME": str(tmp_path),
        "STEWARDSHIP_HOST": "host.invalid",
        "STEWARDSHIP_UUID": UUID,
        "STEWARDSHIP_IMAGE": f"{OFFICIAL_REPO}@sha256:" + "d" * 64,
    }
    result = subprocess.run(
        [shutil.which("bash"), str(SCRIPT)],
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert "Neither timeout nor gtimeout is installed" in result.stderr
    assert "brew install coreutils" in result.stderr
    assert not calls.exists()


# ---------------------------------------------------------------------------
# The host half: a stand-in docker that behaves like a set-up deployment.

# The stand-in records every call and keeps the set of stopped services in
# FAKE_STATE so `ps --services --status running` answers truthfully after a
# `stop` or an `up`. Switches: FAKE_NOOP is what the upgrade check answers
# (FAKE_NOOP_LATER, when set, is what every run after the first answers);
# FAKE_RENDER_FAIL makes rendering it fail, saying that; FAKE_BACKUP_FAIL makes the
# backup report no off-host copy; FAKE_STOP_FAIL makes `stop web` fail;
# FAKE_WEB_FAIL makes web never turn healthy; FAKE_DEBUG_ON gives one
# container debug logging; FAKE_DIGESTS is what a RepoDigests inspect
# answers; FAKE_RETARGET_FAIL makes `retarget-image` fail with nothing
# written; FAKE_RESTART_WORKER brings the worker back the moment web stops
# (the runbook's "restarted meanwhile" case); FAKE_SERVICES_AFTER is the
# service list the re-rendered Compose file has after a retarget;
# FAKE_MIGRATE_FAIL makes the full migration fail (as the users swap does on
# an unconverted configuration) and FAKE_USERS_FAIL the users conversion.
# FAKE_MIGRATE_PARTWAY makes it stop partway through a release's chain
# (#3191), kept in FAKE_STATE/chain_pending until a full migration succeeds;
# every `up` is refused meanwhile, as for the swap below.
# The digest retirement guard (#1834): FAKE_RETIREMENT is what the image's
# `test -f` of the retirement file exits with (default 0, the file is
# there), and FAKE_CONVERTED what the conversion query answers (default t).
# The draft links guard (#205) likewise: FAKE_DRAFT_LINKS for the image's
# `test -f` of 0212, FAKE_NO_GO_LIVE for the query.
# The Testing credentials guard (#205): FAKE_TESTING_CREDENTIALS for the
# image's `test -f` of 0215; its query answers FAKE_TESTING_MAIL until the
# background services stop, FAKE_TESTING_MAIL_LATER until web stops, and
# FAKE_TESTING_MAIL_OFFLINE afterwards.
# The users swap's pending state is kept in FAKE_STATE/swap_pending: the base
# migration, or a full one that fails, leaves it; a full one that succeeds
# clears it; and while it lasts every `up` is refused (recorded in
# FAKE_STATE/refused), as every online service refuses that schema.
# `retarget-image` rewrites compose.json and the three role documents as
# the real command would, so the final checks read what the run itself
# wrote. For the local mode: FAKE_OFFSITE is the off-site state the backup
# reports (default uploaded); FAKE_BACKUP_UNRECORDED makes it report no
# backup at all; FAKE_BACKUP_GARBAGE makes its last line a refusal that is
# not JSON; FAKE_DEBUG_VALUE is what every container's debug variable
# says (default 0); FAKE_COMPOSE_FILES is the project's ConfigFiles answer
# (default the one Compose file); FAKE_OVERRIDE names the faketime override
# `retarget-image` re-renders with derived image names; `image inspect`
# finds every image but the derived fake-clock application image, so a
# fake-clock run has exactly one derived image to build. Limits: the
# upgrade check's SQL is never executed (the stand-in answers FAKE_NOOP),
# `install -o` ownership is not exercised, and no container runs, so the
# images' own refusals are out of scope.
# The data services' images (#3126): PIN_<SERVICE> (PINS) is what the target
# release pins and the retarget renders, and what each container runs, unless
# FAKE_PIN_<SERVICE> or FAKE_RUN_<SERVICE> says otherwise (an empty one is an
# unreadable reference); an `up` that names a service moves its container to
# the rendered image, unless FAKE_IMAGE_STUCK names it. `image inspect` finds
# an image a container runs, a pull fetched or FAKE_ON_HOST names;
# FAKE_BACKUP_DIGEST is the backup's manifest digest; FAKE_PULL_FAIL fails the pull
# of a reference containing it, and FAKE_IMAGES_FAIL the release's own answer.
# FAKE_NO_VERSION (container or image) leaves that side's version variable
# out; FAKE_DOWN names a service that has a container but does not run until
# an `up`, FAKE_GONE one that has no container until then, and FAKE_TWICE one
# that has two. FAKE_UP_FAIL fails an `up` whose arguments end with it: as
# with real Docker and `restart: unless-stopped`, its first service is then
# left on its new image, running AND restarting, until it is recreated.
# FAKE_STATE_OF ("SERVICE STATE") gives a service that state from the start
# (restarting, starting, unhealthy, or none for no health check), and a
# restarting postgres answers no `exec`. FAKE_LOOPING is a service that, unless
# it is stopped, Docker calls restarting, not running, until an `up` gives the
# services their new release. FAKE_DEBIAN is the Debian release
# the containers' PostgreSQL is built on (the images' is 13; an empty one
# names none).
#
# A case makes 60 to 200 of these calls, so what every call runs is written
# with bash's own commands where that reads as well: a `cat`, `tr` or `touch`
# here is a process per call (#3139).
FAKE_DOCKER = r"""
echo "$*" >>"$FAKE_LOG"
# PS-R-012: a call the stand-in `timeout` did not start has no time limit.
[ -n "${FAKE_UNDER_TIMEOUT-}" ] || echo "$*" >>"$FAKE_STATE/unlimited"
# FAKE_HANG: a call containing it hangs, as a stuck one-off's client does;
# with FAKE_HANG_DEAF set it also ignores TERM.
if [ -n "$FAKE_HANG" ] && [[ "$*" == *"$FAKE_HANG"* ]]; then
    [ -z "$FAKE_HANG_DEAF" ] || trap '' TERM
    exec /bin/sleep 60
fi
stopped="$FAKE_STATE/stopped"
: >>"$stopped"
# FAKE_WEB_DOWN: web is down when the run begins, as after one that failed.
[ -z "${FAKE_WEB_DOWN-}" ] || grep -qxF web "$stopped" || echo web >>"$stopped"
all=(postgres valkey web worker scheduler mail-dispatch caddy)
if [ -e "$FAKE_STATE/retargeted" ] && [ -n "$FAKE_SERVICES_AFTER" ]; then
    read -r -a all <<<"$FAKE_SERVICES_AFTER"
fi
last=${*: -1}
recall() {
    # recall NAME [DEFAULT]: the line kept in FAKE_STATE/NAME, or DEFAULT.
    local line=${2-}
    [ ! -e "$FAKE_STATE/$1" ] || read -r line <"$FAKE_STATE/$1"
    echo "$line"
}
json() {
    recorded=true
    [ -z "$FAKE_BACKUP_UNRECORDED" ] || recorded=false
    digest=${FAKE_BACKUP_DIGEST:-$(printf 'f%.0s' {1..64})}
    echo '{"backup_recorded": '"$recorded"', "manifest_digest": "'"$digest"'",' \
        '"offsite": {"state": "'"$1"'"}}'
}
# The database network layout (#2111), when FAKE_LAYOUT_RUNNING names the
# layout Docker runs (old or new): FAKE_NETWORKS_<layout> is what `network
# inspect` answers and FAKE_POSTGRES_<layout> the networks postgres is on.
# The retarget renders FAKE_COMPOSE_<FAKE_RENDER_LAYOUT>; starting postgres
# and valkey moves Docker to the rendered layout (unless FAKE_LAYOUT_STUCK).
# FAKE_ONEOFF adds a one-off backup-worker container that never ends, in
# FAKE_ONEOFF_STATE (default running). On the fake clock, which only `sleep`
# and FAKE_SLOW move, FAKE_ONEOFF_ENDS is the second at which one ends, and
# FAKE_ONEOFF_MID ("TIMES SECONDS") starts one that lasts SECONDS at each of
# the first TIMES stops of the stores (#3129). FAKE_RACE ("TIMES CALL") fails
# the first TIMES calls that begin with CALL, as Docker does when a one-off
# is gone or on a network: a `rm` still removes the containers it finds.
# FAKE_SLOW ("SECONDS CALL") makes each such call take that long.
# FAKE_ONEOFF_NEW ("SECONDS CALL") is a one-off that cron creates just before
# the full stop's first look, which lists it as created (#3132): it starts
# just before the first later call that contains CALL, and lasts SECONDS.
seconds() { recall clock 0; }
oneoff() {
    [ ! -e "$FAKE_STATE/oneoff_removed" ] || return 1
    [ -n "${FAKE_ONEOFF-}" ] || [ "$(seconds)" -lt "$(
        recall oneoff_ends "${FAKE_ONEOFF_ENDS:-0}")" ]
}
times() {
    # times NAME MOST: count a use of NAME; whether there were at most MOST.
    echo x >>"$FAKE_STATE/times-$1"
    [ "$(wc -l <"$FAKE_STATE/times-$1")" -le "$2" ]
}
if [ -n "${FAKE_SLOW-}" ] && [[ "$*" == "${FAKE_SLOW#* }"* ]]; then
    echo $(($(seconds) + ${FAKE_SLOW%% *})) >"$FAKE_STATE/clock.new"
    mv "$FAKE_STATE/clock.new" "$FAKE_STATE/clock"
fi
if [ -n "${FAKE_RACE-}" ] && [[ "$*" == "${FAKE_RACE#* }"* ]] &&
    times race "${FAKE_RACE%% *}"; then
    case "$*" in
        "rm id-"*) touch "$FAKE_STATE/postgres_removed" "$FAKE_STATE/web_removed" ;;
        "network rm "*)
            echo "Error response from daemon: network $last has active endpoints" >&2
            exit 1 ;;
    esac
    echo "Error response from daemon: No such container: id-backup" >&2
    exit 1
fi
if [ -n "${FAKE_ONEOFF_MID-}" ] && [[ "$*" == *" stop postgres valkey" ]] &&
    times mid "${FAKE_ONEOFF_MID% *}"; then
    echo $(($(seconds) + ${FAKE_ONEOFF_MID#* })) >"$FAKE_STATE/oneoff_ends"
fi
if [ -n "${FAKE_ONEOFF_NEW-}" ]; then
    new=$FAKE_STATE/oneoff_new
    if [ ! -e "$new" ]; then
        [[ "$*" != "ps --all --filter "*"{{.ID}} {{.State}}"* ]] || {
            echo created >"$new"
            echo 99999 >"$FAKE_STATE/oneoff_ends"
        }
    elif [ "$(cat "$new")" = created ] && [[ "$*" == *"${FAKE_ONEOFF_NEW#* }"* ]]; then
        echo running >"$new"
        echo $(($(seconds) + ${FAKE_ONEOFF_NEW%% *})) >"$FAKE_STATE/oneoff_ends"
    fi
    FAKE_ONEOFF_STATE=$(cat "$new" 2>/dev/null)
fi
layout=$(recall layout "${FAKE_LAYOUT_RUNNING-}")
# run_host upper-cases the FAKE_* names it is given.
networks_var=FAKE_NETWORKS_${layout^^}
postgres_var=FAKE_POSTGRES_${layout^^}
pinned() {
    local fake=FAKE_PIN_${1^^} pin=PIN_${1^^}
    echo "${!fake-${!pin}}"
}
derived() {
    # The reference a container of SERVICE is created from: in fake-clock
    # mode the stores run the derived image, tagged with the base's digest.
    if [ -n "$FAKE_OVERRIDE" ] && [ "$1" != caddy ]; then
        echo "parishkit-stewardship-local-faketime-$1:${2##*:}"
    else echo "$2"; fi
}
runs() {
    local fake=FAKE_RUN_${1^^} pin=PIN_${1^^}
    recall "image-$1" "${!fake-$(derived "$1" "${!pin}")}"
}
moved() {
    # An `up` recreated SERVICE from the Compose file's image.
    local image
    image=$(jq -r --arg s "$1" '.services[$s].image' "$FAKE_COMPOSE")
    [ "${FAKE_IMAGE_STUCK-}" = "$1" ] || derived "$1" "$image" >"$FAKE_STATE/image-$1"
    touch "$FAKE_STATE/up-$1"
    rm -f "$FAKE_STATE/crashing-$1"
}
declares() {
    # declares SIDE REFERENCE: the version the official image's environment
    # names, as a JSON list; a derived image has its base's (the pins').
    local version=${2%%@*} debian=13
    version=${version#*:}
    [ "$1" = image ] || debian=${FAKE_DEBIAN-13}
    [ -z "$debian" ] || debian=', "PG_VERSION=18.7-1.pgdg'$debian'+5"'
    [ "${FAKE_NO_VERSION-}" != "$1" ] || { echo '["PATH=/bin"]'; return; }
    case "$2" in
        *faketime-postgres:*) echo '["PATH=/bin", "PG_MAJOR=18"'"$debian"']' ;;
        *faketime-valkey:*) echo '["PATH=/bin", "VALKEY_VERSION=9.2.2"]' ;;
        postgres:*) echo '["PATH=/bin", "PG_MAJOR='"${version%%.*}"'"'"$debian"']' ;;
        valkey/*) echo '["PATH=/bin", "VALKEY_VERSION='"$version"'"]' ;;
        *) echo '["PATH=/bin"]' ;;
    esac
}
running() { [ "${FAKE_DOWN-}" != "$1" ] || [ -e "$FAKE_STATE/up-$1" ]; }
state_of() {
    # What Docker says of SERVICE's container beyond running or not.
    if [ -e "$FAKE_STATE/crashing-$1" ]; then echo restarting
    elif [ "${FAKE_STATE_OF% *}" != "$1" ] || [ -e "$FAKE_STATE/up-$1" ]; then
        echo healthy
    else echo "${FAKE_STATE_OF#* }"; fi
}
container() {
    # container SERVICE [MEMBERS]: its `docker inspect` object.
    local up=true restarting=false health image
    image=$(runs "$1")
    running "$1" || up=false
    health=$(state_of "$1")
    [ "$health" != restarting ] || { restarting=true; health=unhealthy; }
    health=', "Health": {"Status": "'$health'"}'
    [[ $health != *none* ]] || health=""
    echo '{"State": {"Running": '"$up"', "Restarting": '"$restarting$health"'},' \
        '"Config": {"Image": "'"$image"'",' \
        '"Env": '"$(declares container "$image")${2-}"'}'"${3-}"'}'
}
if [[ "$*" == *" exec -T "*" postgres psql "* ]] &&
    [ "$(state_of postgres)" = restarting ]; then
    echo "Error response from daemon: Container id-postgres is restarting," \
        "wait until the container is running" >&2
    exit 1
fi
case "$*" in
    *" --entrypoint python "*" import runtime_topology "*)
        [ -z "${FAKE_IMAGES_FAIL-}" ] || exit 1
        jq -nc --arg p "$(pinned postgres)" --arg v "$(pinned valkey)" \
            --arg c "$(pinned caddy)" '{postgres: $p, valkey: $v, caddy: $c}' ;;
    "pull --quiet "*)
        [ -z "${FAKE_PULL_FAIL-}" ] || [[ "$last" != *"$FAKE_PULL_FAIL"* ]] || {
            echo "registry unreachable" >&2
            exit 1
        }
        echo "$last" >>"$FAKE_STATE/pulled" ;;
    "image inspect "*"@sha256:"*)
        { for s in postgres valkey caddy; do runs "$s"; done
            echo "${FAKE_ON_HOST-}"; } |
            cat - "$FAKE_STATE/pulled" 2>/dev/null | grep -qxF "$last" ||
            { echo "Error: No such image: $last" >&2; exit 1; }
        [[ "$*" != *RepoDigests* ]] || { echo "${FAKE_DIGESTS:-$last}"; exit 0; }
        echo '[{"Config": {"Env": '"$(declares image "$last")"'}}]' ;;
    "ps --all --quiet --filter "*"service=valkey"* | \
        "ps --all --quiet --filter "*"service=caddy"*)
        s=valkey
        [[ "$*" != *"service=caddy"* ]] || s=caddy
        [ "${FAKE_GONE-}" != "$s" ] || [ -e "$FAKE_STATE/up-$s" ] || exit 0
        [ "$s" = caddy ] || [ ! -e "$FAKE_STATE/postgres_removed" ] || exit 0
        echo "id-$s"
        [ "${FAKE_TWICE-}" != "$s" ] || [ -e "$FAKE_STATE/up-$s" ] ||
            echo "id-$s-old" ;;
    "inspect id-valkey") echo "[$(container valkey)]" ;;
    "inspect id-valkey id-valkey-old")
        echo "[$(container valkey),$(container valkey)]" ;;
    "inspect id-caddy") echo "[$(container caddy)]" ;;
    # The command-list probe (#235): FAKE_HELP is every image's list, and
    # FAKE_HELP_RUNNING the running image's (CURRENT) when set;
    # FAKE_HELP_FAIL names an image that does not answer.
    *" --help")
        img=${*: -2:1}
        [ "$img" != "${FAKE_HELP_FAIL-}" ] || exit 1
        listed="usage: pk-stewardship {config-check,retarget-image,smoke}"
        if [ -n "${FAKE_HELP_RUNNING-}" ] && [ "$img" = "${FAKE_RUNNING_IMAGE-}" ]; then
            echo "$FAKE_HELP_RUNNING"
        else
            echo "${FAKE_HELP:-$listed}"
        fi ;;
    # The contract's route-out preflight (#235): FAKE_ENGINE is the Engine
    # version (FAKE_ENGINE_FAIL: no answer), and FAKE_COMPOSE_VERSION and
    # FAKE_COMPOSE_VERSION_FAIL the same for Compose; FAKE_PROBE_INTERNAL and
    # FAKE_PROBE_GATEWAY what the backup worker's network answers; the
    # probe records its arguments and prints FAKE_PROBE (default closed),
    # and FAKE_PROBE_ERR on its error output, exiting FAKE_PROBE_RC.
    "version --format {{.Server.Version}}")
        [ -z "${FAKE_ENGINE_FAIL-}" ] || exit 1
        echo "${FAKE_ENGINE:-27.3.1}" ;;
    "compose version --short")
        [ -z "${FAKE_COMPOSE_VERSION_FAIL-}" ] || exit 1
        echo "${FAKE_COMPOSE_VERSION:-2.35.1}" ;;
    "network inspect --format {{.Internal}} "*"_offline-backup-worker")
        echo "${FAKE_PROBE_INTERNAL:-true}" ;;
    "network inspect --format {{range .IPAM.Config}}{{.Gateway}}{{end}} "*"-worker")
        echo "${FAKE_PROBE_GATEWAY-172.29.242.65}" ;;
    *" egress-probe --gateway "*)
        echo "$*" >"$FAKE_STATE/probe"
        [ -z "${FAKE_PROBE_ERR-}" ] || echo "$FAKE_PROBE_ERR" >&2
        closed='{"closed": true, "engine_version": "27.3.1", "reached": []}'
        echo "${FAKE_PROBE:-$closed}"
        exit "${FAKE_PROBE_RC:-0}" ;;
    # The off-site uploader's step-1 copy (#235): FAKE_UPLOAD is its last
    # line (default: the digest's copy recorded); the arguments are logged.
    *" -T backup-uploader upload --config "*)
        copied='{"required_copy": "uploaded", "sets": 1, "state": "uploaded"}'
        echo '{"level":"DEBUG"}'
        echo "${FAKE_UPLOAD:-$copied}"
        [ -z "${FAKE_UPLOAD_FAIL-}" ] || exit 2 ;;
    # The uploader's password preflight: FAKE_UPLOADER_LOGINS is the count,
    # FAKE_UPLOADER_QUERY_FAIL fails it, FAKE_UPLOADER_ANSWER is the check's.
    *"count(*) FROM pg_authid"*)
        [ -z "$FAKE_UPLOADER_QUERY_FAIL" ] || exit 1
        echo "${FAKE_UPLOADER_LOGINS-0}" ;;
    *"coalesce(rolpassword"*) echo 'SCRAM-SHA-256$4096:c2FsdA==$x:y' ;;
    *" uploader-password-check --config "*)
        cat >"$FAKE_STATE/verifier_seen"
        [ -z "$FAKE_UPLOADER_CHECK_FAIL" ] || exit 2
        echo "${FAKE_UPLOADER_ANSWER:-match}" ;;
    # The subnet-overlap preflight: FAKE_UPLOADER_NETWORK is the subnet of the
    # project's own uploader network when Docker has it; FAKE_SUBNETS the
    # other networks, one "name subnet..." line each.
    *"{{range .IPAM.Config}}{{.Subnet}} {{end}} "*"_offline-backup-uploader")
        [ -n "${FAKE_UPLOADER_NETWORK-}" ] || exit 1
        echo "$FAKE_UPLOADER_NETWORK " ;;
    "network ls --quiet --no-trunc")
        [ -z "${FAKE_SUBNETS-}" ] || awk '{print "id-" $1}' <<<"$FAKE_SUBNETS" ;;
    "network inspect --format {{.Name}}{{range .IPAM.Config}} {{.Subnet}}{{end}} "*)
        echo "$FAKE_SUBNETS" ;;
    "network ls --quiet --filter "*)
        [ -z "$layout" ] || jq -r '.[].Id' <<<"${!networks_var}" ;;
    "network inspect --format "*)
        jq -r --arg id "$last" '.[] | select(.Id == $id) | .Name' \
            <<<"${!networks_var}" ;;
    "inspect --format "*"NetworkSettings.Networks"*" id-caddy")
        echo "stewardship_proxy " ;;
    "network inspect "*) echo "${!networks_var}" ;;
    "network rm "*) echo "$last" >>"$FAKE_STATE/networks_removed" ;;
    "ps --all --quiet --filter "*"service=postgres"*)
        [ -e "$FAKE_STATE/postgres_removed" ] || echo id-postgres ;;
    "inspect id-postgres")
        # Without a layout, postgres runs on the networks the file renders.
        # FAKE_POSTGRES_CMD: the command postgres runs until starting
        # postgres and valkey recreates it; then the rendered one (#2625).
        { read -r on; read -r cmd; } < <(jq -c '.services.postgres
            | (.networks // {} | with_entries(.key |= "stewardship_" + .)),
            (.command // null)' "$FAKE_COMPOSE")
        on=${!postgres_var:-$on}
        [ -z "${FAKE_POSTGRES_CMD:-}" ] || [ -e "$FAKE_STATE/postgres_recreated" ] ||
            cmd=$FAKE_POSTGRES_CMD
        echo "[$(container postgres ', "Cmd": '"$cmd" \
            ', "NetworkSettings": {"Networks": '"$on"'}')]" ;;
    "ps --all --filter "*" --filter "*"oneoff=True --format "*)
        ! oneoff || echo "${FAKE_ONEOFF_STATE:-running} backup-worker" ;;
    "ps --all --filter "*" --format "*)
        # `rm` empties the list but for caddy; `up` brings the stores back.
        stores=running
        running postgres || stores=exited
        [ -e "$FAKE_STATE/postgres_removed" ] ||
            printf '%s\n' "id-postgres $stores postgres False" \
                "id-valkey $stores valkey False"
        echo "id-caddy running caddy False"
        [ -e "$FAKE_STATE/web_removed" ] || echo "id-web exited web False"
        ! oneoff || echo "id-backup ${FAKE_ONEOFF_STATE:-running} backup-worker True" ;;
    "stop --time 60")
        echo "docker: 'docker stop' requires at least 1 argument" >&2
        exit 1 ;;
    "rm id-"*)
        # As Docker does: it removes the others, and refuses one that runs.
        touch "$FAKE_STATE/postgres_removed" "$FAKE_STATE/web_removed"
        if [[ " $* " == *" id-backup "* ]] && oneoff; then
            [ "${FAKE_ONEOFF_STATE:-running}" != running ] || {
                echo "Error response from daemon: cannot remove container" \
                    '"id-backup": container is running: stop the container' \
                    "before removing or force remove" >&2
                exit 1
            }
            touch "$FAKE_STATE/oneoff_removed"
        fi ;;
    *" up --detach --wait postgres valkey")
        rm -f "$FAKE_STATE/postgres_removed"
        moved postgres
        moved valkey
        touch "$FAKE_STATE/postgres_recreated"
        [ -n "$FAKE_LAYOUT_STUCK" ] || cp "$FAKE_STATE/rendered" "$FAKE_STATE/layout"
        [ "${FAKE_UP_FAIL-}" != "postgres valkey" ] || {
            touch "$FAKE_STATE/crashing-postgres"
            exit 1
        } ;;
    *" --entrypoint test "*0171_retire_digests.sql) exit "${FAKE_RETIREMENT:-0}" ;;
    *"0041_report_conversion"*) echo "${FAKE_CONVERTED:-t}" ;;
    *" --entrypoint test "*0212_draft_links.sql) exit "${FAKE_DRAFT_LINKS:-0}" ;;
    *"stewardship_draft_links_v1"*) echo "${FAKE_NO_GO_LIVE:-t}" ;;
    *" --entrypoint test "*0215_testing_credentials.sql)
        exit "${FAKE_TESTING_CREDENTIALS:-0}" ;;
    *"stewardship_rehearsal_credential"*)
        if grep -qxF web "$stopped" 2>/dev/null; then
            # A repeated run begins with web down: FAKE_RUN_TAG names that
            # run, which answers "settled" until its own `stop web`.
            if [ -n "$FAKE_RUN_TAG" ] &&
                [ ! -e "$FAKE_STATE/webstop-$FAKE_RUN_TAG" ]; then
                echo t
            else
                echo "${FAKE_TESTING_MAIL_OFFLINE:-t}"
            fi
        elif grep -qxF worker "$stopped" 2>/dev/null; then
            echo "${FAKE_TESTING_MAIL_LATER:-t}"
        else
            echo "${FAKE_TESTING_MAIL:-t}"
        fi ;;
    "image inspect "*faketime-stewardship*) exit 1 ;;
    "image inspect "*) ;;
    *" stop "*)
        if [ -n "$FAKE_STOP_FAIL" ] && [[ "$*" == *" stop web"* ]]; then
            echo "stop refused by the stand-in" >&2
            exit 1
        fi
        [[ "$*" != *" stop web"* ]] || : >"$FAKE_STATE/webstop-${FAKE_RUN_TAG:-}"
        names=$*
        for s in ${names##* stop }; do
            [[ "$s" = -* ]] || echo "$s" >>"$stopped"
        done
        if [ -n "$FAKE_RESTART_WORKER" ] && [ "$last" = web ]; then
            grep -vxF worker "$stopped" >"$stopped.new" || true
            mv "$stopped.new" "$stopped"
        fi ;;
    *" up --detach "*)
        if [ -e "$FAKE_STATE/swap_pending" ] || [ -e "$FAKE_STATE/chain_pending" ]; then
            echo "$*" >>"$FAKE_STATE/refused"
            exit 1
        fi
        if [ -n "$FAKE_WEB_FAIL" ] && [[ " $* " == *" web "* ]]; then exit 1; fi
        if [ -n "${FAKE_UP_FAIL-}" ] && [ "$last" = "$FAKE_UP_FAIL" ]; then
            moved "$last"
            touch "$FAKE_STATE/crashing-$last"
            exit 1
        fi
        case "$last" in valkey | caddy) moved "$last" ;; esac
        touch "$FAKE_STATE/renewed"
        printf '%s\n' "$@" | grep -vxF -f - "$stopped" >"$stopped.new" || true
        mv "$stopped.new" "$stopped" ;;
    *" ps --services --status running")
        # FAKE_ONEOFF_OF: a service whose one-off runs, which this lists too.
        looping=${FAKE_LOOPING:-none}
        [ ! -e "$FAKE_STATE/renewed" ] || looping=none
        printf '%s\n' "${all[@]}" | grep -vxF -f "$stopped" |
            grep -vxF "$looping" || true
        [ -z "${FAKE_ONEOFF_OF-}" ] || echo "$FAKE_ONEOFF_OF" ;;
    *" ps --services --status restarting --status running")
        printf '%s\n' "${all[@]}" | grep -vxF -f "$stopped" || true
        [ -z "${FAKE_ONEOFF_OF-}" ] || echo "$FAKE_ONEOFF_OF" ;;
    *" start ${FAKE_LOOPING:-none}")
        [ -z "${FAKE_START_FAIL-}" ] || exit 1
        grep -vxF "$last" "$stopped" >"$stopped.new" || true
        mv "$stopped.new" "$stopped" ;;
    *" config --services") printf '%s\n' "${all[@]}" ;;
    # Step 6 removes what the release defines only under a profile (#3901).
    *" rm --force "*)
        [ -z "${FAKE_RM_FAIL-}" ] || { echo "$FAKE_RM_FAIL" >&2; exit 1; } ;;
    # FAKE_RUNNING_ENV: mail-dispatch, worker and scheduler (or only
    # FAKE_RUNNING_ROLES) have a container, whose environment carries these
    # lines (a runtime fallback). A stopped one is named only with --all.
    # FAKE_ROLE_TWICE is a service that has two.
    "ps "*"--quiet --filter "*"service="*)
        role=$*
        role=${role#*service=}
        role=${role%% *}
        [ -n "$FAKE_RUNNING_ENV" ] || exit 0
        case " ${FAKE_RUNNING_ROLES:-mail-dispatch worker scheduler} " in
            *" $role "*) ;;
            *) exit 0 ;;
        esac
        [[ "$*" == *" --all "* ]] || ! grep -qxF "$role" "$stopped" || exit 0
        echo "id-$role"
        [ "${FAKE_ROLE_TWICE-}" != "$role" ] || echo "id-$role-old" ;;
    *" ps --quiet") printf '%s\n' id-web id-worker ;;
    "compose ls"*)
        files=${FAKE_COMPOSE_FILES:-$FAKE_COMPOSE}
        echo '[{"Name":"'"$FAKE_PROJECT"'","ConfigFiles":"'"$files"'"}]' ;;
    *"RepoDigests"*) echo "${FAKE_DIGESTS:-$last}" ;;
    *"{{.Name}}"*) echo "/stewardship-$last" ;;
    *"Config.Env"*)
        on=${FAKE_DEBUG_VALUE:-0}
        [ -z "$FAKE_DEBUG_ON" ] || [ "$last" != id-worker ] || on=1
        echo "PARISHKIT_DEBUG_LOGGING=$on"
        case "$last" in
            id-mail-dispatch|id-worker|id-scheduler|id-scheduler-old)
                [ -z "$FAKE_RUNNING_ENV" ] || printf '%s\n' "$FAKE_RUNNING_ENV" ;;
        esac ;;
    *" collect-static --destination "*)
        [ -z "${FAKE_COLLECT_FAIL-}" ] || exit "$FAKE_COLLECT_FAIL"
        echo "collected" >"$last/new.js"
        echo "collected 1 file" ;;
    *" upgrade-check "*)
        [ -z "$FAKE_RENDER_FAIL" ] || { echo "$FAKE_RENDER_FAIL" >&2; exit 2; }
        echo "SELECT true;" ;;
    *" hba-check --config "*)
        [ -z "$FAKE_HBA_RENDER_FAIL" ] || exit 2
        echo "SELECT 'hba_reload_pending';" ;;
    *"SELECT pg_reload_conf()"*) printf '%s\n' "2026-10-25 04:00:00.000001+00" t ;;
    *" -v since=infinity"*)
        # The check before the reload, of the file alone: FAKE_HBA_FILE, or
        # the pending answer every good file gives against infinity.
        cat >/dev/null
        echo "${FAKE_HBA_FILE:-hba_reload_pending}" ;;
    *" -v since="*)
        # FAKE_HBA: the hba check's answers after the reload, one per call,
        # the last repeated. The query arrives on stdin, as psql reads it.
        cat >/dev/null
        read -r -a answers <<<"${FAKE_HBA:-t}"
        echo x >>"$FAKE_STATE/hba"
        n=$(wc -l <"$FAKE_STATE/hba")
        [ "$n" -le "${#answers[@]}" ] || n=${#answers[@]}
        echo "${answers[$((n - 1))]}" ;;
    *" database-sources --config "*)
        # Read stdin as a real `compose exec` does, so a caller that forgets
        # </dev/null inside a read loop loses the rest of its list.
        cat >/dev/null
        # FAKE_SOURCES_FAIL: the one service whose check finds a difference.
        if [ -n "$FAKE_SOURCES_FAIL" ] && [[ " $* " == *" $FAKE_SOURCES_FAIL "* ]]; then
            echo "MISMATCH: pk_stewardship_operator is allowed from" \
                "172.29.240.13 ($FAKE_SOURCES_FAIL): the rendered rules refuse" \
                "it (security failure)" >&2
            exit 1
        fi
        echo "database sources match the rendered rules" ;;
    *"PGOPTIONS"*)
        cat >/dev/null
        echo x >>"$FAKE_STATE/checks"
        if [ -n "$FAKE_NOOP_LATER" ] && [ "$(wc -l <"$FAKE_STATE/checks")" -gt 1 ]
        then echo "$FAKE_NOOP_LATER"; else echo "$FAKE_NOOP"; fi ;;
    # Step 1's backup, a named one-off (#2548), whose call ends the same way.
    *" --rm -T backup-worker"|*" --rm -T backup-worker backup --config "*)
        echo '{"level":"DEBUG"}'
        if [ -n "$FAKE_BACKUP_GARBAGE" ]; then echo "ERROR: backup refused; no JSON"
        elif [ -n "$FAKE_BACKUP_FAIL" ]; then json failed
        elif [ -e "$FAKE_STATE/base_partial" ]; then
            # Migrations outside the swap pending: only the resume reuses
            # the earlier run's backup; a plain backup refuses.
            if [ "$last" = --users-upgrade-resume ]; then
                digest=${FAKE_BACKUP_DIGEST:-$(printf 'e%.0s' {1..64})}
                echo '{"backup_recorded": false, "backup_reused": true,' \
                    '"reused_backup": {"completed_at": "2026-10-10T04:00:00+00:00",' \
                    '"manifest_digest": "'"$digest"'"},' \
                    '"offsite": {"state": "'"${FAKE_OFFSITE:-uploaded}"'"}}'
            else echo "ERROR: backup refused or incomplete"; fi
        else json "${FAKE_OFFSITE:-uploaded}"; fi ;;
    *" retarget-image --config "*)
        [ -z "$FAKE_RETARGET_FAIL" ] || { echo "retarget refused" >&2; exit 1; }
        batch="" latency="" window="" minutes="" publication=false
        for arg in "$@"; do
            case "$arg" in
                PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES=*)
                    minutes=${arg#*=}
                    window=', "export_download_window_minutes": '"$minutes" ;;
                # Rendered only when given, as the default 20 renders no
                # bulk key at all (#2520).
                PARISHKIT_STEWARDSHIP_BULK_SEND_BATCH=*)
                    batch=', "bulk_send_batch": '"${arg#*=}" ;;
                PARISHKIT_STEWARDSHIP_LOCAL_SMTP_LATENCY_MS=*)
                    latency=', "local_smtp_latency_ms": '"${arg#*=}" ;;
                PARISHKIT_STEWARDSHIP_PARISHSOFT_BASE_URL=*)
                    # FAKE_RETARGET_NO_PARISHSOFT: a retarget that lost it.
                    [ -n "$FAKE_RETARGET_NO_PARISHSOFT" ] ||
                        latency="$latency"', "parishsoft_base_url": "'"${arg#*=}"'"' ;;
                PARISHKIT_STEWARDSHIP_PARISHSOFT_PUBLICATION=1)
                    # FAKE_RETARGET_NO_PUBLICATION: a retarget that lost it.
                    [ -n "$FAKE_RETARGET_NO_PUBLICATION" ] || {
                        publication=true
                        latency="$latency"', "parishsoft_publication": true'
                    } ;;
                PARISHKIT_STEWARDSHIP_MAIL_REDIRECT=*)
                    # FAKE_RETARGET_NO_REDIRECT: a retarget that lost it.
                    [ -n "$FAKE_RETARGET_NO_REDIRECT" ] ||
                        latency="$latency"', "mail_redirect": "'"${arg#*=}"'"' ;;
            esac
        done
        if [ -n "$FAKE_HBA_RULES" ]; then
            # The source rules (#2111): PostgreSQL's command names the
            # mounted file, and the application services name their documents.
            jq -n --arg i "$last" --arg c "${FAKE_COMPOSE%/*}" '{services: {
                web: {image: $i, command: ["runtime", "--config", "\($c)/web.yaml"]},
                worker: {command: ["runtime", "--config", "\($c)/worker.yaml"]},
                migration: {profiles: ["migration"],
                    command: ["migrate", "--config", "\($c)/migration.yaml"]},
                caddy: {command: ["exec caddy run"]},
                postgres: {command: ["postgres", "-c",
                    "hba_file=/etc/postgresql/hba/pg_hba.conf"]}}}' >"$FAKE_COMPOSE"
        else
            echo '{"services": {"web": {"image": "'"$last"'"}}}' >"$FAKE_COMPOSE"
        fi
        if [ -n "$FAKE_OVERRIDE" ]; then
            derived="parishkit-stewardship-local-faketime-stewardship:${last##*:}"
            echo '{"services": {"web": {"image": "'"$derived"'"},' \
                '"postgres": {"image": "faketime-postgres:x"},' \
                '"valkey": {"image": "faketime-valkey:x"}}}' >"$FAKE_OVERRIDE"
        fi
        # FAKE_RETARGET_BATCH: a retarget that rendered another batch.
        [ -z "$FAKE_RETARGET_BATCH" ] ||
            batch=', "bulk_send_batch": '"$FAKE_RETARGET_BATCH"
        # FAKE_RETARGET_WINDOW: the operator YAML's window, rendered when none
        # is passed.
        [ -z "${FAKE_RETARGET_WINDOW-}" ] || [ -n "$minutes" ] || {
            minutes=$FAKE_RETARGET_WINDOW
            window=', "export_download_window_minutes": '"$minutes"
        }
        fields=$batch$latency$window
        for role in worker mail-dispatch scheduler; do
            # FAKE_RETARGET_MAIL_BATCH: mail-dispatch alone rendered another.
            role_fields=$fields
            mail=$FAKE_RETARGET_MAIL_BATCH
            [ "$role" != mail-dispatch ] || [ -z "$mail" ] ||
                role_fields=', "bulk_send_batch": '"$mail$latency$window"
            echo '{"deployment": {'"${role_fields#, }"'}}' \
                >"${FAKE_COMPOSE%/*}/$role.yaml"
        done
        # web.yaml keeps its other inputs; only the window and the
        # publication switch are re-rendered.
        web="${FAKE_COMPOSE%/*}/web.yaml"
        key=.deployment.export_download_window_minutes
        # FAKE_RETARGET_WEB_WINDOW: web alone rendered another.
        web_minutes=${FAKE_RETARGET_WEB_WINDOW:-$minutes}
        if [ -n "$web_minutes" ]; then
            jq "$key = $web_minutes" "$web" >"$web.new"
        else
            jq "del($key)" "$web" >"$web.new"
        fi
        key=.deployment.parishsoft_publication
        if [ "$publication" = true ]; then
            jq "$key = true" "$web.new" >"$web"
        else
            jq "del($key)" "$web.new" >"$web"
        fi
        rm -f "$web.new"
        if [ -n "$FAKE_RENDER_LAYOUT" ]; then
            rendered_var=FAKE_COMPOSE_${FAKE_RENDER_LAYOUT^^}
            jq --arg image "$last" '.services.web.image = $image' \
                <<<"${!rendered_var}" >"$FAKE_COMPOSE"
            echo "$FAKE_RENDER_LAYOUT" >"$FAKE_STATE/rendered"
        fi
        # Every rendering names the images the release pins (#3126).
        jq --arg p "$(pinned postgres)" --arg v "$(pinned valkey)" \
            --arg c "$(pinned caddy)" '.services.postgres.image = $p
            | .services.valkey.image = $v | .services.caddy.image = $c' \
            "$FAKE_COMPOSE" >"$FAKE_COMPOSE.new"
        mv "$FAKE_COMPOSE.new" "$FAKE_COMPOSE"
        touch "$FAKE_STATE/retargeted" ;;
    *" --rm -T migration migrate --config "*" --users-upgrade-base")
        if [ -n "$FAKE_BASE_FAIL" ]; then
            # Stopped partway: migrations outside the swap still pending.
            touch "$FAKE_STATE/base_partial"
            echo "Migration refused partway" >&2
            exit 1
        fi
        rm -f "$FAKE_STATE/base_partial"
        touch "$FAKE_STATE/swap_pending"
        echo "migrated to the base" ;;
    *" --rm -T migration")
        if [ -n "${FAKE_MIGRATE_PARTWAY-}" ]; then
            touch "$FAKE_STATE/chain_pending"
            echo "Migration 0235 refused" >&2
            exit 1
        fi
        if [ -n "$FAKE_MIGRATE_FAIL" ]; then
            touch "$FAKE_STATE/swap_pending"
            echo "Migration 0052 refused" >&2
            if [ -n "$FAKE_MIGRATE_TRACEBACK" ]; then
                above="The above exception was the direct cause"
                above+=" of the following exception:"
                # An uncaught psycopg error, chained as Django raises it,
                # whose frames, message and DETAIL carry a row's values.
                printf '%s\n' "Traceback (most recent call last):" \
                    '  File "/app/x.py", line 1, in <module>' \
                    "    cursor.execute(sql, ['secret-param@example.org'])" \
                    'psycopg.errors.UniqueViolation: duplicate key value' \
                    'DETAIL:  Key (email)=(secret-detail@example.org) exists.' \
                    "" "$above" \
                    "" "Traceback (most recent call last):" \
                    '  File "/app/y.py", line 2, in <module>' \
                    'django.db.utils.IntegrityError: duplicate key value' \
                    'DETAIL:  Key (email)=(secret-chained@example.org) exists.' \
                    "ERROR: IntegrityError (SQLSTATE 23505)" \
                    "  DETAIL:  secret-loose@example.org" >&2
            fi
            exit 1
        fi
        rm -f "$FAKE_STATE/swap_pending" "$FAKE_STATE/chain_pending"
        echo "migrated" ;;
    *" upgrade-users "*"--operation-id "*)
        [ -z "$FAKE_USERS_FAIL" ] || { echo "upgrade refused" >&2; exit 1; }
        echo '{"users_upgrade_applied": true}' ;;
    *"CREATE EXTENSION IF NOT EXISTS pg_trgm"*)
        if [ -n "$FAKE_EXTENSION_FAIL" ]; then
            echo 'ERROR:  permission denied to create extension "pg_trgm"' >&2
            exit 1
        fi
        echo "CREATE EXTENSION" ;;
    *"database-grants --limits-only"*)
        # The connection limits before the migration (#2333).
        [ -z "$FAKE_LIMITS_FAIL" ] || { echo "limits refused" >&2; exit 1; }
        echo '{"connection_limits_changed": 7}' ;;
    *"database-grants"*)
        if [ -n "$FAKE_GRANTS_FAIL" ]; then
            # The cause, then an empty last line, as a real traceback ends.
            printf '%s\n' "grants refused" "UndefinedFunction: no such function" "" >&2
            exit 1
        fi
        echo "granted" ;;
    # FAKE_CADDY_LOADED: the Caddyfile caddy runs with, if not the rendered
    # one; a path with nothing there is a caddy that does not run.
    *"exec -T caddy sha256sum"*)
        sha256sum "${FAKE_CADDY_LOADED:-$FAKE_CADDYFILE}" || exit 1 ;;
    *"pk-stewardship health"*) [ -z "$FAKE_WEB_FAIL" ] || exit 1 ;;
    *"ps --all --format json")
        for s in $(printf '%s\n' "${all[@]}" | grep -vxE 'postgres|valkey'); do
            health=healthy
            [ -z "$FAKE_WEB_FAIL" ] || [ "$s" != web ] || health=unhealthy
            echo '{"Service":"'$s'","State":"running","Health":"'$health'"}'
        done ;;
    *"exec -T web pk-stewardship --version"*) echo "pk-stewardship 1.1.0" ;;
    *" top "*) printf '%s\n' "runtime --queue a" "runtime --queue b" ;;
esac
exit 0
"""


# What `ss -Htlnu` answers by default: listeners at the wildcard addresses
# (IPv4, IPv6 and "*"), at the backup worker's gateway, and on loopback
# only, which the probe skips.
SS_LISTENERS = "\n".join(
    [
        "tcp   LISTEN 0      4096         0.0.0.0:22         0.0.0.0:*",
        "tcp   LISTEN 0      4096               *:443              *:*",
        "tcp   LISTEN 0      4096       127.0.0.1:5000       0.0.0.0:*",
        "udp   UNCONN 0      0      127.0.0.53%lo:53         0.0.0.0:*",
        "udp   UNCONN 0      0            0.0.0.0:68         0.0.0.0:*",
        "tcp   LISTEN 0      4096            [::]:22            [::]:*",
        "tcp   LISTEN 0      4096   172.29.242.65:9999       0.0.0.0:*",
    ]
)


# The host's INPUT chain by default: the one-shot networks' drop first,
# ahead of ufw's jumps, as the backup runbook's unit leaves it.
INPUT_CHAIN = "\n".join(
    [
        "-P INPUT DROP",
        "-A INPUT -s 172.29.242.0/24 -j DROP",
        "-A INPUT -j ufw-before-logging-input",
        "-A INPUT -j ufw-before-input",
    ]
)


def runbook_unit(block="172.29.242.0/24"):
    """The backup runbook's INPUT-drop unit, for BLOCK, as `systemctl cat` shows it.

    The unit the Administrator installs is the runbook's text itself, so the
    check and the runbook cannot drift apart.
    """
    text = (ROOT / "docs" / "guides" / "stewardship-backup-runbook.md").read_text(
        encoding="utf-8"
    )
    start = text.index("[Unit]\nDescription=Stewardship: drop traffic")
    unit = text[start : text.index("\nEOF\n", start)]
    return unit.replace("OFFLINE_BLOCK", block)


def lay_out(tmp_path, local, current, target, clock, bulk, batch, kept, prepare):
    """Lay the runtime root out as a set-up deployment, before the first run."""
    root = tmp_path / "root"
    services = root / "config" / "services"
    services.mkdir(parents=True)
    (services / "Caddyfile").write_text("caddy\n")
    (services / "compose.json").write_text(
        json.dumps(
            {
                "services": {
                    "web": {"image": current},
                    **{service: {"image": pin} for service, pin in PINS.items()},
                }
            }
        )
    )
    origin = "https://localhost:8443" if local else "https://stewardship.example.test"
    web = {
        "deployment": {
            "postgres": {"name": "stewardship"},
            "public_origin": origin,
            "paths": {
                "backups": str(root / "backups"),
                # The upgrade lock's directory and the startup interlock's
                # (#3622); the interlock is a plain file, as provisioned.
                "config": str(root / "config"),
                "run": str(root / "run"),
            },
        }
    }
    (root / "backups").mkdir(mode=0o700)
    (root / "run").mkdir()
    (root / "run" / "startup.lock").write_text("parishkit-stewardship-startup-v1\n")
    (services / "web.yaml").write_text(json.dumps(web))
    yaml = tmp_path / "deployment.yaml"
    build = tmp_path / "build"
    (build / "deploy" / "stewardship").mkdir(parents=True)
    (build / "deploy" / "stewardship" / "Dockerfile.faketime").write_text("ARG BASE\n")
    if local:
        (root / ".parishkit-local").write_text("parishkit-local deployment x\n")
        yaml.write_text(
            "deployment:\n  profile: local\n  public_origin: https://localhost:8443\n"
        )
        (root / "run" / "local" / "clock").mkdir(parents=True)
        (root / "run" / "local" / "clock" / "mode").write_text(clock + "\n")
        if clock == "fake":
            (services / "compose.faketime.json").write_text(
                json.dumps(
                    {
                        "services": {
                            "web": {"image": DERIVED_PREFIX + current.split(":")[1]},
                            "postgres": {"image": "faketime-postgres:x"},
                            "valkey": {"image": "faketime-valkey:x"},
                        }
                    }
                )
            )
    # A v1.33.0 deployment's documents: the bulk switch (#2520 retired it;
    # None renders no key, as a later release does) and the batch (None:
    # no key, the default 20).
    deployment = {}
    if bulk is not None:
        deployment["bulk_family_send"] = bulk
    if batch is not None:
        deployment["bulk_send_batch"] = batch
    for role in ("worker", "mail-dispatch", "scheduler"):
        (services / f"{role}.yaml").write_text(json.dumps({"deployment": deployment}))
    (root / "cache" / "static").mkdir(parents=True)
    (root / "cache" / "static" / "old.js").write_text("old")
    if kept is not None:
        hex_ = target.rsplit(":", 1)[1]
        (root / "cache" / f"static.{hex_}").mkdir()
        (root / "cache" / f"static.{hex_}" / "kept.js").write_text(kept)
    if prepare is not None:
        prepare(root)
    (tmp_path / "state").mkdir()
    (tmp_path / "logs").mkdir()
    (tmp_path / "docker.log").touch()


def run_host(
    tmp_path,
    mode,
    *,
    noop="t",
    status=0,
    kept=None,
    bulk=True,
    batch=25,
    prepare=None,
    profile=None,
    clock="normal",
    image=None,
    env=None,
    again=False,
    interrupt=None,
    ignored=(),
    drop_output=False,
    real_timeout=False,
    **fake,
):
    """Run the host half against the stand-ins.

    Returns the recorded docker calls, the combined output and the runtime
    root. `noop` is the upgrade check's answer; `status` the exit status
    the script must end with; `kept` is the content of a kept static tree
    for the target digest, when there is one; `bulk` and `batch` set the
    v1.33.0 bulk Family send switch and the bulk send batch the services'
    documents render (None renders no key); `prepare(root)` may alter the runtime root
    before the run; `fake` sets the stand-in's FAKE_* switches. `profile`
    None runs the eight-argument Production invocation; "local" appends
    `local BUILD` and lays the root out as the local environment's `up`
    leaves it (marker, LOCAL deployment YAML, clock-mode marker saying
    `clock`, the override file in fake mode) with `image` (default a LOCAL
    tag) as the target; any other value is passed through as the profile.
    `env` adds to the script's environment. `again` repeats a run in the
    same `tmp_path`, keeping the runtime root and the stand-in's state as
    the earlier run left them (the other layout arguments are then unused).
    `interrupt` is `(fragment, signal)`: once a docker call containing the
    fragment is recorded, the script is sent the signal. `ignored` lists
    signals the script starts with ignored, as under nohup. `drop_output`
    closes the script's output pipes just before the interrupt's signal
    (the returned output is then empty). `real_timeout` leaves out the
    `timeout` stand-in, so the host's GNU `timeout` runs (Linux only),
    with a call containing FAKE_SHORTEN (`shorten=`) cut to a 2 s limit.

    The returned calls leave out the `--wait-timeout N` every `up --wait`
    carries (#2671), so the order tests read as the runbook does;
    test_every_up_wait_has_a_wait_timeout checks it in the raw record.
    """
    if shutil.which("jq") is None or shutil.which("sha256sum") is None:
        # The runner has both; only a run off CI (such as in the image,
        # which does not see this variable) may skip, as the dev deploy
        # tests do.
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail(
                "the CI runner lacks jq or sha256sum; host-half tests cannot run"
            )
        pytest.skip("the host-side script needs jq and sha256sum")
    root = tmp_path / "root"
    services = root / "config" / "services"
    local = profile == "local"
    current = LOCAL_CURRENT if local else CURRENT
    target = image or (LOCAL_TARGET if local else TARGET)
    yaml = tmp_path / "deployment.yaml"
    build = tmp_path / "build"
    if not again:
        lay_out(tmp_path, local, current, target, clock, bulk, batch, kept, prepare)
    bin_dir = tmp_path / "bin"
    executable_stub(bin_dir, "docker", FAKE_DOCKER)
    # Root-only `install -o`, real waiting and the public-origin probe are
    # replaced; FAKE_ORIGIN_FAIL makes the origin unreachable.
    # The updater's directories (#3553, #3214), outside the test's root, are
    # only recorded, in `install`; FAKE_INSTALL_FAIL fails a call for a path
    # that it is a part of.
    executable_stub(
        bin_dir,
        "install",
        'case "${@: -1}" in /var/lib/* | /etc/*) '
        'echo "$*" >>"$FAKE_STATE/install"; [ -z "$FAKE_INSTALL_FAIL" ] || '
        '[[ "${@: -1}" != *"$FAKE_INSTALL_FAIL"* ]]; exit ;; esac; '
        'mkdir -p "${@: -1}"',
    )
    # A whole-second `sleep` only moves the fake clock. `date -u +%s` answers
    # its first answer plus that clock, so a wait passes its limit without
    # taking any time, and a slow machine changes nothing. With the real
    # `timeout`, which measures real time, `date` is the real one as well.
    # A fraction of a second is a real but shorter wait: the script sleeps
    # one only between its looks, 50 at most, at a process that is ending,
    # and that takes real time.
    read_clock = (
        'clock=0; [ ! -e "$FAKE_STATE/clock" ] || read -r clock <"$FAKE_STATE/clock"; '
    )
    executable_stub(
        bin_dir,
        "sleep",
        f'case $* in "" | *[!0-9]*) exec {shutil.which("sleep")} 0.002 ;; esac; '
        f'{read_clock}echo $((clock + $1)) >"$FAKE_STATE/clock.new"; '
        'mv "$FAKE_STATE/clock.new" "$FAKE_STATE/clock"',
        shell="sh",
    )
    if not real_timeout:
        executable_stub(
            bin_dir,
            "date",
            f'real={shutil.which("date")}; began="$FAKE_STATE/began"; '
            '[ "$*" = "-u +%s" ] || exec "$real" "$@"; '
            '[ -s "$began" ] || "$real" -u +%s >"$began"; '
            f'read -r start <"$began"; {read_clock}echo $((start + clock))',
            shell="sh",
        )
    # The off-site copy lock, the upgrade lock, the startup interlock's test
    # and crontabs (#235, #3622): util-linux flock is not on every test
    # host, so the stand-in records each call and exits with FAKE_FLOCK_FAIL
    # when set (75 is `flock -E 75 -w`'s expired wait and `-n`'s held lock),
    # only for a call ending in FAKE_FLOCK_FAIL_ON when that is set too;
    # crontab answers FAKE_CRONTAB, and the system crontab and cron.d are
    # the test's own (below). The lock needs GNU stat and ln.
    executable_stub(
        bin_dir,
        "flock",
        'echo "$*" >>"$FAKE_STATE/flock"; '
        '[ -z "$FAKE_FLOCK_FAIL" ] || [ -e "$FAKE_STATE/unlocked" ] || '
        '[[ -n "${FAKE_FLOCK_FAIL_ON-}" && "$*" != *"$FAKE_FLOCK_FAIL_ON" ]] || '
        'exit "$FAKE_FLOCK_FAIL"',
    )
    install_gnu_tools(bin_dir)
    executable_stub(bin_dir, "crontab", 'echo "${FAKE_CRONTAB:-}"')
    executable_stub(bin_dir, "chown", 'echo "$*" >>"$FAKE_STATE/chown"')
    # The contract's route-out preflight (#235): the INPUT chain (FAKE_INPUT,
    # default INPUT_CHAIN; FAKE_IPTABLES_FAIL fails it), the drop's unit
    # (FAKE_UNIT, default the runbook's; FAKE_UNIT_DISABLED), the host's
    # resolution of the Google API name (FAKE_NO_GOOGLE) and its listening
    # sockets (FAKE_SS, or FAKE_SS_FAIL).
    executable_stub(
        bin_dir,
        "iptables",
        'echo "iptables $*" >>"$FAKE_LOG"; [ -z "$FAKE_IPTABLES_FAIL" ] || exit 1; '
        'printf "%s\\n" "${FAKE_INPUT-$INPUT_DEFAULT}"',
    )
    executable_stub(
        bin_dir,
        "systemctl",
        'echo "systemctl $*" >>"$FAKE_LOG"; case "$1" in '
        'is-enabled) [ -z "$FAKE_UNIT_DISABLED" ] ;; '
        'cat) printf "%s\\n" "${FAKE_UNIT-$UNIT_DEFAULT}" ;; *) exit 1 ;; esac',
    )
    executable_stub(
        bin_dir,
        "getent",
        '[ -z "$FAKE_NO_GOOGLE" ] || exit 2; '
        'echo "142.250.1.95    STREAM www.googleapis.com"',
    )
    executable_stub(
        bin_dir,
        "ss",
        '[ -z "$FAKE_SS_FAIL" ] || exit 1; printf "%s\\n" "${FAKE_SS:-$SS_DEFAULT}"',
    )
    # The host's routes for the uploader's subnet-overlap preflight (#235).
    executable_stub(bin_dir, "ip", 'echo "ip $*" >>"$FAKE_LOG"; echo "$FAKE_ROUTES"')
    # The stand-in answers as the application does through caddy. The local
    # mode reads the Server header; Production curl's status and the HTTP
    # code. There FAKE_PAGE has a line "STATUS CODE WORDS" for each try, the
    # last for every later one too, and FAKE_ORIGIN_FAIL is a refused port.
    executable_stub(
        bin_dir,
        "curl",
        'echo "curl $*" >>"$FAKE_LOG"; '
        'if [[ "$*" == *"%{http_code}"* ]]; then '
        'answers=${FAKE_PAGE:-0 200}; [ -z "$FAKE_ORIGIN_FAIL" ] || '
        'answers="7 000 curl: (7) Failed to connect"; '
        'echo >>"$FAKE_STATE/page"; tries=$(wc -l <"$FAKE_STATE/page"); '
        "read -r status code said "
        '<<<"$(head -n "$tries" <<<"$answers" | tail -n 1)"; '
        '[ -z "$said" ] || printf "%s\\n" "$said" "" "More details here:" >&2; '
        'printf "%s" "$code"; exit "$status"; fi; '
        '[ -z "$FAKE_ORIGIN_FAIL" ] || exit 7; '
        'printf "HTTP/2 200\\r\\nserver: %s\\r\\n" "${FAKE_ORIGIN_SERVER:-gunicorn}"; '
        '[ -z "$FAKE_ORIGIN_CUT" ] || exit 28',
    )
    # coreutils timeout is Linux-only here; the stand-in records each call in
    # `limited` and skips its options and runs the command, marked as
    # limited (FAKE_UNDER_TIMEOUT), unless the command contains
    # FAKE_TIMEOUT: then it answers as an expired limit does (with
    # FAKE_TIMEOUT_STATUS, default 124), without running it. A one-off
    # `docker compose run` that inherited the copy
    # lock's descriptors 8 or 9 is recorded in held-fds (#235).
    if not real_timeout:
        executable_stub(
            bin_dir,
            "timeout",
            'echo "$*" >>"$FAKE_STATE/limited"; '
            'if [[ "$*" == *" run --name "* ]] && '
            "{ [ -e /dev/fd/8 ] || [ -e /dev/fd/9 ]; }; "
            'then echo "$*" >>"$FAKE_STATE/held-fds"; fi; '
            'if [ -n "$FAKE_TIMEOUT" ] && [[ "$*" == *"$FAKE_TIMEOUT"* ]]; then '
            'echo "timeout $*" >>"$FAKE_LOG"; '
            'exit "${FAKE_TIMEOUT_STATUS:-124}"; fi; '
            "export FAKE_UNDER_TIMEOUT=1; "
            'while [[ $1 == -* ]]; do shift; done; shift; exec "$@"',
        )
    else:
        # The host's GNU timeout, through a shim that shortens a call
        # containing FAKE_SHORTEN to a 2 s limit and a 1 s --kill-after, so
        # a test sees the real TERM, KILL and process group at its limit
        # without waiting for it; every other call is passed on unchanged.
        real = shutil.which("gnutimeout") or shutil.which("timeout")
        executable_stub(
            bin_dir,
            "timeout",
            'if [ -n "$FAKE_SHORTEN" ] && [[ "$*" == *"$FAKE_SHORTEN"* ]]; then '
            "options=(); while [[ $1 == -* ]]; do "
            "case $1 in --kill-after=*) options+=(--kill-after=1) ;; "
            '*) options+=("$1") ;; esac; shift; done; shift; '
            f'exec {real} "${{options[@]}}" 2 "$@"; fi; '
            f'exec {real} "$@"',
        )
    state = tmp_path / "state"
    logs = tmp_path / "logs"
    log = tmp_path / "docker.log"
    project = "parishkit-local" if local else "stewardship"
    trailing = [] if profile is None else [profile, str(build)]
    override = str(services / "compose.faketime.json") if clock == "fake" else ""
    calls_before = len(log.read_text().splitlines())
    process = subprocess.Popen(
        [
            "bash",
            str(HOST),
            REPO,
            target,
            str(root),
            project,
            str(yaml),
            UUID,
            fake.pop("schema_change", "0"),
            mode,
            *trailing,
        ],
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FAKE_LOG": str(log),
            "FAKE_STATE": str(state),
            "FAKE_NOOP": noop,
            "FAKE_PROJECT": project,
            "FAKE_COMPOSE": str(services / "compose.json"),
            "FAKE_OVERRIDE": override,
            "FAKE_CADDYFILE": str(services / "Caddyfile"),
            "STEWARDSHIP_LOG_DIR": str(logs),
            "PK_RESTORE_CRONTAB": str(tmp_path / "crontab"),
            "PK_RESTORE_CRON_DIR": str(tmp_path / "cron.d"),
            "SS_DEFAULT": SS_LISTENERS,
            "INPUT_DEFAULT": INPUT_CHAIN,
            "UNIT_DEFAULT": runbook_unit(),
            **{"PIN_" + name.upper(): pin for name, pin in PINS.items()},
            **{"FAKE_" + name.upper(): str(value) for name, value in fake.items()},
            **(env or {}),
        },
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        # Only in the child, between fork and exec: an ignored signal is
        # inherited across exec.
        preexec_fn=(
            (lambda: [signal.signal(s, signal.SIG_IGN) for s in ignored])
            if ignored
            else None
        ),
    )
    try:
        if interrupt is not None:
            fragment, signum = interrupt
            deadline = time.monotonic() + 30
            while not any(
                fragment in call for call in log.read_text().splitlines()[calls_before:]
            ):
                assert process.poll() is None, "the run ended before the fragment"
                assert time.monotonic() < deadline, "the fragment was never called"
                time.sleep(0.05)
            if drop_output:
                # As a dropped ssh session does: nothing reads the output
                # any more, so the log's tee dies at its next write.
                process.stdout.close()
                process.stderr.close()
                process.stdout = process.stderr = None
            process.send_signal(signum)
        if drop_output:
            process.wait(timeout=60)
            stdout = stderr = ""
        else:
            stdout, stderr = process.communicate(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    output = stdout + stderr
    assert process.returncode == status, output
    # A stand-in that misread an argument as an option says so here.
    assert "Try 'grep --help'" not in output, output
    # The whole log is also kept on the host, named after the mode (a usage
    # error ends before the log opens; `check`, an upgrade's last checks
    # alone, logs as an upgrade). A repeated run in the same second
    # appends to the earlier run's file.
    named = "upgrade" if mode == "check" else mode
    kept_logs = list(logs.glob(f"stewardship-{named}-*.log"))
    if status != 2:
        assert kept_logs and all("Log: " in path.read_text() for path in kept_logs)
        assert again or len(kept_logs) == 1
    # Only this run's docker calls.
    calls = log.read_text().splitlines()[calls_before:]
    return [re.sub(r" --wait-timeout \d+", "", call) for call in calls], output, root


def first(calls, fragment):
    """Index of the first recorded call containing the fragment."""
    return next(i for i, call in enumerate(calls) if fragment in call)


def upgrade_checks(calls):
    """Indexes of the upgrade check's own read-only queries.

    Not step 1's release-order queries (0171's, 0212's and 0215's), nor the
    hba check's polls, which are read-only sessions too.
    """
    others = (
        "0041_report_conversion",
        "stewardship_draft_links_v1",
        "stewardship_rehearsal_credential",
        " -v since=",
    )
    return [
        i
        for i, call in enumerate(calls)
        if "PGOPTIONS" in call and not any(other in call for other in others)
    ]


MADE_DIRECTORIES = [
    "-d -o 0 -g 0 -m 0700 /var/lib/parishkit-stewardship",
    "-d -o 0 -g 10001 -m 0750 /var/lib/parishkit-stewardship/status",
    "-d -o 0 -g 0 -m 00700 /etc/parishkit-stewardship",
    "-d -o 10001 -g 10001 -m 00755 /etc/parishkit-stewardship/policy",
]


@pytest.mark.parametrize(
    ("mode", "profile"),
    [("upgrade", None), ("rollback", None), ("upgrade", "local")],
)
def test_every_run_makes_the_updaters_two_directories(tmp_path, mode, profile):
    """The directories web mounts, of the updater's status (#3553) and of its
    policy (#3214), with their owners, groups and modes, and no word about
    them: most servers have no updater."""
    _, output, _ = run_host(tmp_path, mode, profile=profile)
    made = (tmp_path / "state" / "install").read_text().splitlines()
    assert made == MADE_DIRECTORIES
    assert "/var/lib/parishkit-stewardship" not in output
    assert "/etc/parishkit-stewardship" not in output


@pytest.mark.parametrize("name", ["status", "policy"])
def test_a_directory_that_cannot_be_made_refuses_before_a_stop(tmp_path, name):
    """They are made while the site is up, so a failure changes nothing."""
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, install_fail=name)
    assert "Failed before anything stopped; nothing changed" in output
    assert not any(" stop " in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)


POLICY_DIR = "/etc/parishkit-stewardship/policy"


@pytest.fixture
def policy_dir(tmp_path, monkeypatch):
    """Where the script finds the update policy's directory: in the test's own
    place, not made yet, through a copy of the script that names it there."""
    text = HOST.read_text()
    assert text.count(f"\npolicy_dir={POLICY_DIR}\n") == 1
    made = tmp_path / "etc" / "parishkit-stewardship" / "policy"
    copy = tmp_path / "copy.sh"
    copy.write_text(text.replace(f"policy_dir={POLICY_DIR}", f"policy_dir={made}"))
    monkeypatch.setattr(sys.modules[__name__], "HOST", copy)
    made.parent.parent.mkdir()
    return made


def link_to(target):
    """Something of the server's elsewhere, and a link to it."""

    def plant(path):
        elsewhere = path.parents[1] / "elsewhere"
        if target == "a directory":
            elsewhere.mkdir()
        path.symlink_to(elsewhere)

    return plant


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
@pytest.mark.parametrize(
    "plant",
    [link_to("a directory"), link_to("nothing"), lambda path: path.write_text("x")],
    ids=["a link", "a broken link", "a file"],
)
@pytest.mark.parametrize("whole", [True, False], ids=["the directory", "its parent"])
def test_a_link_for_the_policys_directory_is_never_followed(
    tmp_path, policy_dir, mode, plant, whole
):
    """Root would give what it leads to, to the account web runs as. The run
    refuses while the site is up, and says what to do."""
    place = policy_dir if whole else policy_dir.parent
    place.parent.mkdir(exist_ok=True)
    plant(place)
    before = sorted(policy_dir.parents[1].rglob("*"))
    calls, output, _ = run_host(tmp_path, mode, status=1)
    assert f"{place} is a link or a file, but Stewardship needs a folder" in output
    assert "Failed before anything stopped; nothing changed" in output
    assert not any(" stop " in call for call in calls)
    assert sorted(policy_dir.parents[1].rglob("*")) == before


def test_an_upgrade_follows_the_runbook_order(tmp_path):
    """Image-only work first, backup before web stops, web starts first."""
    calls, output, root = run_host(tmp_path, "upgrade")
    stop_background = first(calls, " stop worker scheduler mail-dispatch")
    stop_web = first(calls, " stop web")
    early = (
        f"pull --quiet {TARGET}",
        " collect-static ",
        " upgrade-check ",
        "PGOPTIONS",
    )
    for fragment in early:
        assert first(calls, fragment) < stop_background, fragment
    backup = first(calls, "backup-worker")
    retarget = first(calls, " retarget-image ")
    assert stop_background < backup < stop_web < retarget
    # caddy keeps serving its maintenance page; it is never stopped.
    assert not any(" stop " in call and "caddy" in call for call in calls)
    # Step 4's decisive check runs after the retarget, and t skips both commands.
    assert retarget < upgrade_checks(calls)[1]
    assert not any(" migration" in call for call in calls)
    assert not any("database-grants" in call for call in calls)
    start_web = first(calls, "up --detach --wait web")
    start_rest = first(calls, "up --detach --wait worker scheduler mail-dispatch")
    assert retarget < start_web < first(calls, "up --detach --wait caddy") < start_rest
    assert "skipped: the upgrade check answered t" in output
    assert "web was down for" in output
    assert "    application version: 1.1.0\n" in output
    # The v1.33.0 deployment's batch of 25 is carried into the retarget
    # (#2520), and its bulk switch is not: the bulk path is the only one.
    assert "PARISHKIT_STEWARDSHIP_BULK_SEND_BATCH=25" in calls[retarget]
    assert "BULK_FAMILY_SEND" not in calls[retarget]
    assert "    bulk send batch is 25; keeping it\n" in output
    # Static: refreshed in place from static.next, previous tree kept by digest.
    cache = root / "cache"
    assert not (cache / "static.next").exists()
    assert (cache / "static" / "new.js").exists()
    assert not (cache / "static" / "old.js").exists()
    assert (cache / f"static.{'a' * 64}" / "old.js").exists()
    # The sign-in page once, never / (#3660).
    assert [call for call in calls if call.startswith("curl ")] == [PAGE_PROBE]
    assert f"Upgraded to {TARGET} in" in output
    assert f"Replaced release: {CURRENT}" in output


def test_an_upgrade_with_a_schema_change_refuses_without_the_override(tmp_path):
    """Anything but t before the stops needs STEWARDSHIP_SCHEMA_CHANGE=1."""
    calls, output, _ = run_host(tmp_path, "upgrade", noop="f", status=1)
    assert "set STEWARDSHIP_SCHEMA_CHANGE=1" in output
    assert "deploy --schema-change" not in output
    assert "Failed before anything stopped; nothing changed" in output
    assert not any(" stop " in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)
    # Local mode names the operator command instead.
    calls, output, _ = run_host(
        tmp_path / "local", "upgrade", noop="f", status=1, profile="local"
    )
    assert "re-run as 'deploy --schema-change'" in output
    assert "STEWARDSHIP_SCHEMA_CHANGE" not in output
    assert not any(" stop " in call for call in calls)


def test_an_owning_inspection_login_refuses_before_anything_stops(tmp_path):
    """The ownership cause (#2291) stops step 1 even with the override.

    database-grants would refuse it in step 4, after everything stopped.
    """
    cause = "The inspection login owns objects (large objects in database x: 1)."
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop=cause, schema_change="1", status=1
    )
    assert f"advisory answer: {cause}" in output
    assert "#clean-up-when-the-inspection-login-owns-objects" in output
    assert "Failed before anything stopped; nothing changed" in output
    assert not any(" stop " in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)


@pytest.mark.parametrize("code", ["connection_budget_exceeded", "unlimited_login"])
def test_limits_the_server_cannot_honour_refuse_before_anything_stops(tmp_path, code):
    """The capacity cause (#2333) stops step 1 even with the override.

    Step 4's --limits-only would refuse it only after web stopped and the
    documents were retargeted.
    """
    cause = f"The database logins' connection limits ... ({code}); raise ..."
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop=cause, schema_change="1", status=1
    )
    assert f"advisory answer: {cause}" in output
    assert "#connection-limits-2333" in output
    assert "Failed before anything stopped; nothing changed" in output
    assert not any(" stop " in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)


def test_a_refused_limits_step_stops_before_the_migration(tmp_path):
    """A --limits-only refusal leaves the maintenance page up, nothing migrated."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1, limits_fail=True
    )
    assert any("database-grants --limits-only" in call for call in calls)
    assert not any("--rm -T migration" in call for call in calls)
    assert not any("database-grants --config" in call for call in calls)
    assert "FAILED: database-grants --limits-only exited with status 1" in output
    assert "    | limits refused" in output
    assert "caddy serves the maintenance page" in output


def test_an_upgrade_with_the_override_runs_migration_and_grants(tmp_path):
    """With the override, both commands run after the retarget, before web."""
    calls, output, _ = run_host(tmp_path, "upgrade", noop="f", schema_change="1")
    retarget = first(calls, " retarget-image ")
    migration = first(calls, "--rm -T migration")
    limits = first(calls, "database-grants --limits-only")
    assert retarget < limits < migration < first(calls, "database-grants --config")
    assert calls[limits].endswith(
        f"--config {tmp_path}/root/config/services/database-provision.yaml "
        f"--confirm-deployment {UUID}"
    )
    assert "4. Connection limits" in output
    assert migration < first(calls, "up --detach --wait web")
    assert "running migration and grants: the check answered: f" in output


def test_the_operator_installs_the_text_search_extension_before_migrating(tmp_path):
    """pg_trgm (#765) is installed as the superuser right before the
    migration, only when step 4 migrates; a refusal stops the run with the
    maintenance page up and nothing migrated."""
    install = "psql -U pk_stewardship_operator -d stewardship -At -v ON_ERROR_STOP=1 "
    calls, output, _ = run_host(tmp_path, "upgrade", noop="f", schema_change="1")
    extension = first(
        calls, "CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public"
    )
    assert install in calls[extension] and " exec -T postgres " in calls[extension]
    assert (
        first(calls, " retarget-image ") < extension < first(calls, "--rm -T migration")
    )
    assert "pg_trgm is installed" in output
    # The users upgrade installs it before its base migration too.
    calls, _, _ = run_host(
        tmp_path / "users", "upgrade", noop="f", schema_change="1", env=USERS
    )
    assert first(calls, "pg_trgm") < first(calls, "--users-upgrade-base")
    # A release that migrates nothing never touches it.
    calls, _, _ = run_host(tmp_path / "current", "upgrade")
    assert not any("pg_trgm" in call for call in calls)
    calls, output, _ = run_host(
        tmp_path / "refused",
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        extension_fail=True,
    )
    refused = 'ERROR:  permission denied to create extension "pg_trgm"'
    assert f"Could not install the pg_trgm extension: {refused}" in output
    assert not any(" migration" in call for call in calls)
    assert "caddy serves the maintenance page" in output
    # A hung install is killed under its own limit and logged: what ran,
    # the limit and the elapsed time; nothing migrates, the page stays up.
    calls, output, _ = run_host(
        tmp_path / "hung",
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        timeout="CREATE EXTENSION",
    )
    killed = next(call for call in calls if call.startswith("timeout "))
    assert killed.startswith("timeout --kill-after=10 60 docker compose ")
    assert "TIMEOUT: installing the pg_trgm extension killed after " in output
    assert "(limit 60s)" in output
    assert not any(" migration" in call for call in calls)
    assert "caddy serves the maintenance page" in output
    log = next((tmp_path / "hung" / "logs").glob("stewardship-upgrade-*.log"))
    assert "TIMEOUT: installing the pg_trgm extension killed after " in log.read_text()


def test_a_failed_backup_abandons_before_web_stops(tmp_path):
    """No off-host copy: the background services come back, web never stops."""
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, backup_fail=True)
    assert "did not complete with its off-host copy" in output
    assert "restarting the background services" in output
    assert not any(" stop web" in call for call in calls)
    restart = first(calls, "up --detach --wait worker scheduler mail-dispatch")
    assert first(calls, "backup-worker") < restart
    assert not any(" retarget-image " in call for call in calls)


@pytest.mark.parametrize("profile", [None, "local"])
def test_a_backup_that_prints_no_json_abandons_before_web_stops(tmp_path, profile):
    """A refusal line instead of the JSON document is read as no backup."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, profile=profile, backup_garbage=True
    )
    assert "ERROR: backup refused; no JSON" in output
    assert "did not complete with its off-host copy; abandoning the upgrade" in output
    assert "restarting the background services" in output
    assert not any(" stop web" in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)
    # Nor is the upgrade lock taken (#3622): only a recorded backup takes it.
    assert flock_calls(tmp_path) == []
    assert "Holding the upgrade lock" not in output


def test_a_failed_stop_of_web_starts_everything_again(tmp_path):
    """With nothing retargeted, a failure after the stop restarts the services."""
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, stop_fail=True)
    assert "stop refused by the stand-in" in output
    assert "nothing retargeted; starting everything again" in output
    assert not any(" retarget-image " in call for call in calls)
    # One `up` for every online service of the current file, and nothing after.
    restart = first(
        calls, "up --detach --wait web worker scheduler mail-dispatch caddy"
    )
    assert first(calls, " stop web") < restart == len(calls) - 1


def test_the_retirement_guard_names_the_real_retire_digests_migration():
    """The host script's release-order guard must name a migration that exists.

    The guard probes the image for one hard-coded file name; a later renumber
    would make that probe always miss and silently disable the guard.
    """
    names = re.findall(r"/migrations/(\d{4}_[a-z_]+\.sql)$", HOST.read_text(), re.M)
    assert names == [
        "0171_retire_digests.sql",
        "0212_draft_links.sql",
        "0215_testing_credentials.sql",
    ]
    migrations = ROOT / "src/parishkit/stewardship/schema/migrations"
    for name in names:
        assert (migrations / name).is_file()
    assert "retire" in names[0] and "digest" in names[0]


def test_the_draft_links_guard_asks_what_the_migration_refuses():
    """Step 1's query is 0212's own two refusals, read from the same tables.

    It names the function 0212 creates, so an installed 0212 is never asked.
    """
    host, frozen = (
        HOST.read_text(),
        (
            ROOT / "src/parishkit/stewardship/schema/migrations/0212_draft_links.sql"
        ).read_text(),
    )
    for shared in (
        "state NOT IN ('cancelled','activated')",
        "state='draft' AND ",
        "state IN ('building','ready')",
    ):
        assert shared in host and shared in frozen
    assert "proname='stewardship_draft_links_v1'" in host
    assert "CREATE FUNCTION public.stewardship_draft_links_v1(" in frozen


@pytest.mark.parametrize("answer", ["f", 'ERROR:  relation "x" does not exist'])
@pytest.mark.parametrize("profile", [None, "local"])
def test_an_open_go_live_refuses_the_draft_links_release_first(
    tmp_path, answer, profile
):
    """A release with 0212 while a go-live is open stops before anything.

    A leftover link preparation or a failed query also answers something
    other than t: the run refuses in step 1 with nothing stopped.
    """
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1,
        no_go_live=answer, profile=profile,
    )  # fmt: skip
    query = first(calls, "stewardship_draft_links_v1")
    assert "default_transaction_read_only=on" in calls[query]
    assert "could not be confirmed that no go-live is in progress" in output
    assert f"preparation is left to discard (answer: {answer})." in output
    assert "Nothing was stopped or changed" in output
    assert "Failed before anything stopped; nothing changed" in output
    for effect in (" stop ", "backup-worker", " retarget-image "):
        assert not any(effect in call for call in calls)


def test_the_draft_links_check_needs_the_file_and_an_upgrade(tmp_path):
    """Only an upgrade to an image with 0212 asks; t passes; unknown refuses."""
    calls, _, _ = run_host(tmp_path / "absent", "upgrade", draft_links="1")
    assert not any("stewardship_draft_links_v1" in call for call in calls)
    calls, output, _ = run_host(tmp_path / "quiet", "upgrade")
    assert first(calls, "stewardship_draft_links_v1") < first(calls, " stop web")
    assert f"Upgraded to {TARGET} in" in output
    calls, _, _ = run_host(tmp_path / "rollback", "rollback", kept="kept\n")
    assert not any("stewardship_draft_links_v1" in call for call in calls)
    calls, output, _ = run_host(
        tmp_path / "broken", "upgrade", status=1, draft_links="125"
    )
    assert "makes the draft's Family links (exit 125); refusing" in output
    assert not any(" stop " in call for call in calls)


@pytest.mark.parametrize(
    ("fragment", "killed", "refusal"),
    [
        (
            "0171_retire_digests.sql",
            f"looking for 0171_retire_digests.sql in {TARGET}",
            "whether it retires the digests (exit 124); refusing",
        ),
        (
            "0041_report_conversion",
            "the report email conversion check",
            "has not finished the report email conversion",
        ),
        (
            "0212_draft_links.sql",
            f"looking for 0212_draft_links.sql in {TARGET}",
            "makes the draft's Family links (exit 124); refusing",
        ),
        (
            "stewardship_draft_links_v1",
            "the go-live check",
            "could not be confirmed that no go-live is in progress",
        ),
        (
            "0215_testing_credentials.sql",
            f"looking for 0215_testing_credentials.sql in {TARGET}",
            "retires the rehearsal credentials (exit 124); refusing",
        ),
        (
            "stewardship_rehearsal_credential",
            "the Testing mail check",
            "could not be confirmed that no go-live is in progress",
        ),
    ],
)
def test_a_release_order_check_that_hangs_is_logged_and_refuses(
    tmp_path, fragment, killed, refusal
):
    """Step 1's image probes and queries are bounded; a kill is logged.

    The stand-in `timeout` answers 124 at once: nothing waits or is signalled.
    """
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1, timeout=fragment
    )
    bounded = [call for call in calls if call.startswith("timeout ")]
    assert len(bounded) == 1
    assert bounded[0].startswith("timeout --kill-after=10 60 docker ")
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert re.search(rf"TIMEOUT: {re.escape(killed)} killed after \d+s", log)
    assert "(limit 60s)" in log
    assert refusal in output
    assert "Failed before anything stopped; nothing changed" in output
    for effect in (" stop ", "backup-worker", " retarget-image "):
        assert not any(effect in call for call in calls)


def test_the_testing_credentials_guard_asks_what_the_migration_refuses():
    """Step 1's query is 0215's own two refusals; the table it names first is
    one 0215 drops, so a database that has 0215 is never asked."""
    host = HOST.read_text()
    frozen = (
        ROOT
        / "src/parishkit/stewardship/schema/migrations/0215_testing_credentials.sql"
    ).read_text()
    refusal = frozen[frozen.index("DO $refuse$") : frozen.index("$refuse$;")]
    for shared in (
        "state NOT IN ('cancelled','activated')",
        "credential_namespace='rehearsal'",
        "state IN ('submitting','delivery_unknown')",
    ):
        assert shared in host and shared in refusal
    assert "to_regclass('public.stewardship_rehearsal_credential') IS NULL" in host
    assert "DROP TABLE public.stewardship_rehearsal_credential;" in frozen


@pytest.mark.parametrize("answer", ["f", 'ERROR:  relation "x" does not exist'])
@pytest.mark.parametrize("profile", [None, "local"])
def test_unsettled_testing_mail_refuses_the_release_before_anything_stops(
    tmp_path, answer, profile
):
    """An open go-live, unsettled old Testing mail or a failed query refuses."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1,
        testing_mail=answer, profile=profile,
    )  # fmt: skip
    query = first(calls, "stewardship_rehearsal_credential")
    assert "default_transaction_read_only=on" in calls[query]
    assert 'marked "Not sure it arrived" (answer:' in output
    assert f"{answer})." in output
    assert "Nothing was stopped or changed. Stop go-live" in output
    assert "Failed before anything stopped; nothing changed" in output
    for effect in (" stop ", "backup-worker", " retarget-image "):
        assert not any(effect in call for call in calls)


def test_a_send_begun_meanwhile_refuses_before_the_backup_and_restarts(tmp_path):
    """Asked again once the background services stopped; they are restarted."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1,
        testing_mail_later="f",
    )  # fmt: skip
    asked = [i for i, c in enumerate(calls) if "stewardship_rehearsal_credential" in c]
    stop = first(calls, " stop worker scheduler mail-dispatch")
    assert len(asked) == 2 and asked[0] < stop < asked[1]
    assert "Nothing was changed. Stop go-live" in output
    assert "restarting the background services" in output
    for effect in (" stop web", "run --rm -T backup-worker", " retarget-image "):
        assert not any(effect in call for call in calls)
    restart = first(calls, "up --detach --wait worker scheduler mail-dispatch")
    assert restart > asked[1]


def test_a_go_live_begun_during_the_backup_refuses_with_web_stopped(tmp_path):
    """Asked a third time once web stops; the current release starts again."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1,
        testing_mail_offline="f",
    )  # fmt: skip
    asked = [i for i, c in enumerate(calls) if "stewardship_rehearsal_credential" in c]
    web = first(calls, " stop web")
    assert len(asked) == 3 and asked[1] < web < asked[2]
    assert "default_transaction_read_only=on" in calls[asked[2]]
    assert "Nothing was changed; the current release starts again. Stop" in output
    assert "starting everything again" in output
    for effect in (" retarget-image ", "--users-upgrade-base", " migrate "):
        assert not any(effect in call for call in calls)
    assert first(calls, "up --detach --wait") > asked[2]


def test_the_testing_credentials_check_needs_the_file_and_an_upgrade(tmp_path):
    """Only an upgrade to an image with 0215 asks; unknown refuses."""
    name = "stewardship_rehearsal_credential"
    calls, _, _ = run_host(tmp_path / "absent", "upgrade", testing_credentials="1")
    assert not any(name in call for call in calls)
    calls, output, _ = run_host(tmp_path / "quiet", "upgrade")
    assert len([call for call in calls if name in call]) == 3
    assert f"Upgraded to {TARGET} in" in output
    calls, _, _ = run_host(tmp_path / "rollback", "rollback", kept="kept\n")
    assert not any(name in call for call in calls)
    calls, output, _ = run_host(
        tmp_path / "broken", "upgrade", status=1, testing_credentials="125"
    )
    assert "retires the rehearsal credentials (exit 125); refusing" in output
    assert not any(" stop " in call for call in calls)


def test_a_refused_draft_links_migration_names_the_restore(tmp_path):
    """The step-4 fallback: earlier migrations may have committed."""
    _, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1, migrate_fail="1"
    )
    assert "is left (migration 0212), the migrations before it may already" in output
    assert "stop the go-live there, then upgrade again" in output
    assert "(migration 0215): restore that backup the same way" in output


def test_the_retirement_guard_names_the_real_conversion_migration():
    """The guard's applied-migration probe must name a migration that exists.

    The query hard-codes the report email conversion's Django migration; a
    renumber of it would make every converted database answer f, so the
    guard would refuse every upgrade (closed, but disruptive).
    """
    names = re.findall(
        r"app='(stewardship_[a-z]+)' AND name='(\d{4}_[a-z_]+)'", HOST.read_text()
    )
    assert names == [("stewardship_reports", "0041_report_conversion")]
    migrations = ROOT / "src/parishkit/stewardship/reports/migrations"
    assert (migrations / f"{names[0][1]}.py").is_file()


@pytest.mark.parametrize("converted", ["f", 'ERROR:  relation "x" does not exist'])
def test_the_digest_retirement_refuses_an_unconverted_database_first(
    tmp_path, converted
):
    """A release with 0171 on an unconverted database stops before anything.

    The conversion's migration not applied, a definition still a digest or
    a failed query all answer something other than t: the run refuses in
    step 1, naming the converting release, with nothing stopped.
    """
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1, converted=converted
    )
    test = first(calls, " --entrypoint test ")
    assert "/app/src/parishkit/stewardship/schema/migrations/0171_" in calls[test]
    query = first(calls, "0041_report_conversion")
    assert "default_transaction_read_only=on" in calls[query]
    assert "kind IN ('daily_digest','weekly_digest')" in calls[query]
    assert "has not finished the report email conversion" in output
    assert "Deploy the release that converts the digests" in output
    assert "pk-stewardship upgrade-reports" in output
    assert "Failed before anything stopped; nothing changed" in output
    assert not any(" stop " in call for call in calls)
    assert not any("backup-worker" in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)
    assert "Locally:" not in output
    # The local profile has no releases: it names a commit to deploy.
    calls, output, _ = run_host(
        tmp_path / "local", "upgrade", noop="f", schema_change="1", status=1,
        converted=converted, profile="local",
    )  # fmt: skip
    assert "Locally: deploy a commit that converts the digests" in output
    assert "frozen file 0161 but not 0171" in output
    assert not any(" stop " in call for call in calls)


def test_the_digest_retirement_check_needs_the_file_and_an_upgrade(tmp_path):
    """Only an upgrade to an image with 0171 asks the database; t passes.

    An image without the file never runs the query, a converted database
    upgrades as usual, a rollback never asks, and a failure to ask the
    image refuses.
    """
    calls, _, _ = run_host(tmp_path / "absent", "upgrade", retirement="1")
    assert any(" --entrypoint test " in call for call in calls)
    assert not any("0041_report_conversion" in call for call in calls)
    calls, output, _ = run_host(tmp_path / "converted", "upgrade")
    assert first(calls, "0041_report_conversion") < first(calls, " stop web")
    assert f"Upgraded to {TARGET} in" in output
    calls, _, _ = run_host(tmp_path / "rollback", "rollback", kept="kept\n")
    assert not any(" --entrypoint test " in call for call in calls)
    calls, output, _ = run_host(
        tmp_path / "broken", "upgrade", status=1, retirement="125"
    )
    assert "whether it retires the digests (exit 125); refusing" in output
    assert not any(" stop " in call for call in calls)


def test_a_refused_retirement_migration_names_the_restore(tmp_path):
    """The step-4 fallback says 0161 and later may have committed: restore first."""
    _, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1, migrate_fail="1"
    )
    assert "the conversion's 0161 and any later one up to the one" in output
    assert "that refused) may already have committed" in output
    assert "Restore the pre-upgrade backup with the previous" in output
    assert "do not run the" in output


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_an_unreadable_render_refuses_before_anything_stops(tmp_path, mode):
    """Without a rendered check there is no proof, so nothing is touched. What the
    image says of it is shown, such as a changed deployment YAML (#4181); that such
    a YAML is refused is test_runtime_retarget.py's to prove."""
    said = "ERROR: deployment YAML changed: mail_consumers. Put it back."
    calls, output, _ = run_host(tmp_path, mode, status=1, render_fail=said)
    assert output.index(said) < output.index("Could not render the upgrade check")
    assert "Failed before anything stopped; nothing changed." in output
    assert not any(" stop " in call or " retarget-image " in call for call in calls)


def test_a_rollback_collects_the_static_files_and_never_migrates(tmp_path):
    """The rollback checks before retargeting. The tree kept under the release's
    name may be another release's (#4086): it is left alone, and not used."""
    calls, output, root = run_host(tmp_path, "rollback", kept="kept")
    collect = first(calls, " collect-static ")
    assert f" {TARGET} collect-static --destination " in calls[collect]
    assert collect < first(calls, " stop ")
    checks = [i for i, c in enumerate(calls) if "PGOPTIONS" in c]
    stop_web = first(calls, " stop web")
    retarget = first(calls, " retarget-image ")
    # Advisory before anything stops; decisive after web stops, before retarget.
    assert len(checks) == 2 and checks[0] < stop_web < checks[1] < retarget
    assert first(calls, "backup-worker") < stop_web
    assert "a rollback never migrates" in output
    assert "Migration: not repeated by a rollback" in output
    assert not any(" migration" in call or "database-grants" in call for call in calls)
    # Retargeted in the previous image, to the previous digest, with no
    # bulk variable (#2520).
    retarget_call = (
        f" {TARGET} retarget-image --config /run/operator.yaml --image {TARGET}"
    )
    assert retarget_call in calls[retarget]
    assert "BULK" not in calls[retarget]
    cache = root / "cache"
    assert [path.name for path in (cache / "static").iterdir()] == ["new.js"]
    assert not (cache / "static.next").exists()
    assert (cache / f"static.{'a' * 64}" / "old.js").exists()
    assert (cache / f"static.{'b' * 64}" / "kept.js").exists()
    start_web = first(calls, "up --detach --wait web")
    assert retarget < start_web < first(calls, "up --detach --wait worker")
    assert f"Rolled back to {TARGET} in" in output
    assert f"Replaced release: {CURRENT}" in output


def test_a_rollback_refuses_a_changed_schema_before_anything_stops(tmp_path):
    """The previous image's check not answering t means a database restore."""
    calls, output, _ = run_host(tmp_path, "rollback", noop="f", status=1)
    assert "image-only" in output and "never restores a database" in output
    assert "stewardship-deployment-runbook.md#rollback" in output
    assert "Failed before anything stopped; nothing changed" in output
    assert not any(" stop " in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)


def test_a_rollback_whose_decisive_check_fails_starts_everything_again(tmp_path):
    """A refusal after web stopped, before the retarget, restarts the services."""
    calls, output, _ = run_host(
        tmp_path, "rollback", noop="t", noop_later="f", status=1
    )
    assert "never restores a database" in output
    assert "nothing retargeted; starting everything again" in output
    assert not any(" retarget-image " in call for call in calls)
    stop_web = first(calls, " stop web")
    restart = first(
        calls, "up --detach --wait web worker scheduler mail-dispatch caddy"
    )
    assert stop_web < restart == len(calls) - 1


def test_a_rollback_passes_no_bulk_variable_and_says_so(tmp_path):
    """Not even a non-default batch: the previous release renders its own.

    The batch is not checked afterwards either, so a rendering that differs
    from the running documents' batch is no problem (#2520).
    """
    calls, output, _ = run_host(tmp_path, "rollback", retarget_batch=30)
    retarget = first(calls, " retarget-image ")
    assert not any("BULK" in call for call in calls)
    assert (
        "    a rollback renders the previous release's own bulk Family send"
        " setting (off unless the deployment YAML sets bulk_family_send: true)\n"
    ) in output
    assert "keeping it" not in output and "bulk send batch is" not in output
    assert first(calls, " stop web") < retarget
    assert f"Rolled back to {TARGET} in" in output


@pytest.mark.parametrize(
    "bulk, batch, carried",
    [
        # v1.33.0 with the switch on and a batch of 25: the batch is kept.
        (True, 25, "25"),
        # The switch on with the default batch: nothing bulk is passed.
        (True, None, None),
        (True, 20, None),
        # The switch off (no batch rendered): the bulk path, by this upgrade.
        (False, None, None),
        # A deployment already past #2520, with a batch of 40.
        (None, 40, "40"),
    ],
)
def test_an_upgrade_carries_only_a_non_default_batch(tmp_path, bulk, batch, carried):
    """The bulk switch is never carried; the batch only when it is not 20."""
    calls, output, root = run_host(tmp_path, "upgrade", bulk=bulk, batch=batch)
    assert not any("BULK_FAMILY_SEND" in call for call in calls)
    retarget = calls[first(calls, " retarget-image ")]
    services = root / "config" / "services"
    if carried is None:
        assert "BULK" not in retarget and "bulk send batch" not in output
    else:
        assert f"-e PARISHKIT_STEWARDSHIP_BULK_SEND_BATCH={carried} " in retarget
        assert f"    bulk send batch is {carried}; keeping it\n" in output
    # The rendered documents carry no switch, and the batch only when kept.
    for role in ("worker", "mail-dispatch", "scheduler"):
        deployment = json.loads((services / f"{role}.yaml").read_text())["deployment"]
        assert "bulk_family_send" not in deployment
        assert deployment.get("bulk_send_batch") == (
            None if carried is None else int(carried)
        )
    assert "NOT healthy" not in output and f"Upgraded to {TARGET} in" in output


def test_a_running_bulk_quick_stop_is_a_note_not_a_refusal(tmp_path):
    """v1.33.0's PARISHKIT_STEWARDSHIP_BULK_FAMILY_SEND=0 cannot be honoured."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        running_env="PARISHKIT_STEWARDSHIP_BULK_FAMILY_SEND=0",
    )
    for role in ("mail-dispatch", "worker", "scheduler"):
        assert (
            f"    {role} ran with PARISHKIT_STEWARDSHIP_BULK_FAMILY_SEND=0; this "
            "release has no such switch and always sends in bulk\n"
        ) in output
    assert "runtime fallback" not in output
    retarget = calls[first(calls, " retarget-image ")]
    assert "BULK_FAMILY_SEND" not in retarget
    assert f"Upgraded to {TARGET} in" in output


def test_an_empty_bulk_variable_in_a_running_container_is_ignored(tmp_path):
    """What a v1.33.0 render with the switch on passes: no note, no refusal."""
    _, output, _ = run_host(
        tmp_path, "upgrade", running_env="PARISHKIT_STEWARDSHIP_BULK_FAMILY_SEND="
    )
    assert "ran with" not in output and "runtime fallback" not in output
    assert f"Upgraded to {TARGET} in" in output


@pytest.mark.parametrize(
    "line",
    [
        "PARISHKIT_STEWARDSHIP_FAMILY_MAIL_TRANSPORT=per_message",
        "PARISHKIT_STEWARDSHIP_MAIL_CONSUMERS=1",
    ],
)
@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_a_running_mail_fallback_still_refuses(tmp_path, mode, line):
    """Per-message transport and one mail consumer would be undone; refused."""
    calls, output, _ = run_host(tmp_path, mode, status=1, running_env=line)
    assert f"{line}\n" in output
    assert (
        "mail-dispatch has a container, running or stopped, with a runtime "
        f"fallback (above); {mode} by hand per the runbook.\n"
    ) in output
    assert not any(" stop " in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)


def test_a_scheduler_running_the_transport_fallback_refuses_too(tmp_path):
    """Compose passes the transport to the scheduler too (#2520); it counts."""
    line = "PARISHKIT_STEWARDSHIP_FAMILY_MAIL_TRANSPORT=per_message"
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, running_env=line, running_roles="scheduler"
    )
    assert (
        "scheduler has a container, running or stopped, with a runtime "
        "fallback (above); upgrade by hand per the runbook.\n"
    ) in output
    assert not any(" retarget-image " in call for call in calls)


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_a_pulled_image_without_the_reference_is_refused(tmp_path, mode):
    """A pull that does not carry exactly the named digest stops the run."""
    calls, output, _ = run_host(
        tmp_path, mode, status=1, digests=f"{REPO}@sha256:" + "c" * 64
    )
    assert "does not carry" in output
    assert not any(" stop " in call for call in calls)


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_problems_after_the_start_fail_the_run_and_name_them(tmp_path, mode):
    """Unhealthy web, debug logging on and a silent origin are each named."""
    calls, output, _ = run_host(
        tmp_path, mode, status=1, web_fail=True, debug_on=True, origin_fail=True
    )
    assert "NOT healthy" in output
    assert "web health check failing" in output
    assert "web: web running unhealthy" in output
    assert "/stewardship-id-worker: PARISHKIT_DEBUG_LOGGING=1" in output
    page = "https://stewardship.example.test/admin/login"
    assert f"the public address does not serve the sign-in page {page}: " in output
    # The other services were still started.
    assert any("up --detach --wait worker" in call for call in calls)
    # And web, so it is not called stopped (#4086).
    assert "Failed with web stopped" not in output
    assert "==> Failed: web was started, but was not seen healthy." in output
    assert " -p stewardship stop web\n    Re-run " in output


@pytest.mark.parametrize(
    "fake",
    [{"origin_fail": True}, {"origin_cut": True}, {"origin_server": "Caddy"}],
    ids=["curl fails", "curl fails after the headers", "caddy's own page answers"],
)
def test_the_local_origin_check_needs_the_applications_server_header(tmp_path, fake):
    """LOCAL: an unreachable origin, or Caddy's own page, is named (#3506).

    The check reads the headers into a variable before testing them, so
    that an early end of grep cannot turn a match into a failure; both
    outcomes that are not "gunicorn answered" must still be reported.
    """
    _, output, _ = run_host(tmp_path, "upgrade", status=1, profile="local", **fake)
    assert (
        "public origin https://localhost:8443 does not answer from the application"
        in output
    )


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_a_failed_retarget_leaves_the_maintenance_page_up(tmp_path, mode):
    """After the retarget began nothing is restarted; the message says why."""
    calls, output, _ = run_host(tmp_path, mode, status=1, retarget_fail=True)
    assert "retarget refused" in output
    assert "caddy serves the maintenance page" in output
    assert "starting everything again" not in output
    assert not any("up --detach" in call for call in calls)
    if mode == "rollback":
        assert "see the runbook's Rollback section" in output
    else:
        assert "Re-run with the same digest, or roll back" in output


def test_services_restarted_during_the_stop_come_back_on_abandon(tmp_path):
    """A worker that came back and was stopped again is started with the rest."""
    calls, output, _ = run_host(
        tmp_path, "rollback", noop_later="f", status=1, restart_worker=True
    )
    assert "Online services restarted meanwhile (worker); stopping them too." in output
    stop_web = first(calls, " stop web")
    assert any(call.endswith(" stop worker") for call in calls[stop_web:])
    assert "starting everything again" in output
    assert "up --detach --wait web worker scheduler mail-dispatch caddy" in calls[-1]


def test_an_upgrade_starts_and_checks_a_service_the_new_release_adds(tmp_path):
    """Step 6 reads the re-rendered file: a new service is started and checked."""
    after = "postgres valkey web worker scheduler mail-dispatch caddy digests"
    calls, output, _ = run_host(tmp_path, "upgrade", services_after=after)
    retarget = first(calls, " retarget-image ")
    start_rest = first(
        calls, "up --detach --wait worker scheduler mail-dispatch digests"
    )
    assert retarget < start_rest
    assert "all 6 online services healthy" in output


def test_a_rollback_does_not_name_a_service_the_old_release_lacks(tmp_path):
    """A service only the newer release has is neither started nor a problem."""
    after = "postgres valkey web worker scheduler caddy"
    calls, output, _ = run_host(tmp_path, "rollback", services_after=after)
    assert any(call.endswith("up --detach --wait worker scheduler") for call in calls)
    assert not any("up --detach" in call and "mail-dispatch" in call for call in calls)
    assert "mail-dispatch: missing" not in output
    assert "all 4 online services healthy" in output


def test_a_changed_batch_size_is_a_named_problem(tmp_path):
    """The worker and mail-dispatch documents must render the batch carried."""
    _, output, _ = run_host(tmp_path, "upgrade", status=1, batch=25, retarget_batch=30)
    assert "NOT healthy" in output
    assert "    worker: bulk send batch is 30, not 25\n" in output
    assert "    mail-dispatch: bulk send batch is 30, not 25\n" in output
    assert "scheduler: bulk send batch" not in output


@pytest.mark.parametrize("bulk", [False, None])
def test_the_operator_yaml_batch_renders_on_the_first_upgrade(tmp_path, bulk):
    """A v1.33.0 render with the switch off has no batch key, though the
    operator YAML may set one: nothing is carried, the retarget renders the
    YAML's 10, and that is no problem (review of #2520)."""
    calls, output, root = run_host(
        tmp_path, "upgrade", bulk=bulk, batch=None, retarget_batch=10
    )
    assert "BULK" not in calls[first(calls, " retarget-image ")]
    assert "bulk send batch" not in output
    assert "NOT healthy" not in output and f"Upgraded to {TARGET} in" in output
    services = root / "config" / "services"
    for role in ("worker", "mail-dispatch"):
        document = json.loads((services / f"{role}.yaml").read_text())
        assert document["deployment"]["bulk_send_batch"] == 10


def test_worker_and_mail_dispatch_must_agree_when_no_batch_is_carried(tmp_path):
    """With nothing carried, the two documents are checked against each other."""
    _, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=1,
        batch=None,
        retarget_batch=10,
        retarget_mail_batch=12,
    )
    assert "NOT healthy" in output
    assert "    mail-dispatch: bulk send batch is 12, not 10\n" in output
    assert "worker: bulk send batch" not in output


def _window(minutes):
    """A ``prepare`` that renders the worker document with ``minutes``."""

    def prepare(root):
        """Add the export download window to the current worker document."""
        path = root / "config" / "services" / "worker.yaml"
        document = json.loads(path.read_text())
        document["deployment"]["export_download_window_minutes"] = minutes
        path.write_text(json.dumps(document))

    return prepare


def test_the_export_download_window_is_carried_over_and_can_change(tmp_path):
    """The default renders nothing; a set window is carried into the retarget,
    and the operator's variable changes it (#1398)."""
    name = "PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES"
    calls, output, _ = run_host(tmp_path / "default", "upgrade")
    assert name not in calls[first(calls, " retarget-image ")]
    assert "export download window" not in output
    calls, output, _ = run_host(tmp_path / "kept", "upgrade", prepare=_window(30))
    assert f"{name}=30" in calls[first(calls, " retarget-image ")]
    assert "export download window is 30 minutes; keeping it" in output
    calls, output, _ = run_host(
        tmp_path / "changed", "upgrade", prepare=_window(30), env={name: "15"}
    )
    assert f"{name}=15" in calls[first(calls, " retarget-image ")]
    # Base ten: 060 is 60, passed although it is the default (#4084).
    calls, output, _ = run_host(tmp_path / "zero", "upgrade", env={name: "060"})
    assert f"{name}=60 " in calls[first(calls, " retarget-image ")]
    assert "export download window is 60 minutes; keeping it" in output


@pytest.mark.parametrize(
    ("mode", "before"), [("upgrade", None), ("rollback", None), ("rollback", 240)]
)
def test_a_window_of_the_deployment_yaml_is_no_problem(tmp_path, mode, before):
    """None is passed, so the retarget renders the YAML's, and the last
    checks expect no other (#4084)."""
    name = "PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES"
    prepare = before and _window(before)
    calls, output, _ = run_host(tmp_path, mode, prepare=prepare, retarget_window=240)
    assert name not in calls[first(calls, " retarget-image ")]
    assert "window is 240 minutes, from the deployment YAML\n" in output
    assert "NOT healthy" not in output


@pytest.mark.parametrize(
    ("mode", "before", "expected"),
    [("upgrade", None, 240), ("rollback", None, 240), ("upgrade", 45, 45)],
)
def test_the_documents_must_agree_on_the_window(tmp_path, mode, before, expected):
    """With each other when none is passed, else with the one that is."""
    fake = {"retarget_window": 240, "retarget_web_window": 30}
    prepare = before and _window(before)
    _, output, _ = run_host(tmp_path, mode, status=1, prepare=prepare, **fake)
    problem = f"    web: export download window is 30 minutes, not {expected}\n"
    assert problem in output
    assert output.count("export download window is 30 minutes, not") == 1


def test_an_operators_own_60_wins_over_the_deployment_yaml(tmp_path):
    """Passed, although it is the default."""
    name = "PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES"
    given = {"env": {name: "60"}, "retarget_window": 240}
    calls, output, root = run_host(tmp_path, "upgrade", prepare=_window(240), **given)
    assert f"{name}=60 " in calls[first(calls, " retarget-image ")]
    web = json.loads((root / "config" / "services" / "web.yaml").read_text())
    assert web["deployment"]["export_download_window_minutes"] == 60
    assert "NOT healthy" not in output


@pytest.mark.parametrize("value", ["1h", "0", "14", "241", "1000", "-5", "15.5"])
def test_an_out_of_range_window_is_refused_before_anything_stops(tmp_path, value):
    """The window is bounded before web stops, as the SMTP latency is: the
    loader's own refusal would come only at the retarget, with web down."""
    name = "PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES"
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, env={name: value})
    assert "export download window must be 15-240 minutes" in output
    assert not any(" retarget-image " in call for call in calls)
    assert not any(" stop " in call for call in calls)


def test_a_rollback_does_not_carry_the_window(tmp_path):
    """A rollback passes none and says so: the previous release may not know
    the variable, and its loader would refuse it after web had stopped
    (#1398)."""
    name = "PARISHKIT_STEWARDSHIP_EXPORT_DOWNLOAD_WINDOW_MINUTES"
    calls, output, _ = run_host(tmp_path, "rollback", prepare=_window(30))
    assert name not in calls[first(calls, " retarget-image ")]
    assert "is not carried into a rollback" in output
    assert "export download window is 30 minutes; keeping it" not in output


def test_a_partial_static_refresh_says_to_repeat(tmp_path):
    """Not to copy the kept tree back: it may be another release's (#4086)."""
    if os.geteuid() == 0:
        pytest.skip("root can delete from a read-only directory")
    locked = tmp_path / "root" / "cache" / "static" / "locked"

    def lock(root):
        # A file in a read-only directory makes the in-place delete fail.
        locked.mkdir()
        (locked / "file.js").write_text("x")
        locked.chmod(0o500)

    try:
        _, output, root = run_host(tmp_path, "upgrade", status=1, prepare=lock)
    finally:
        # run_host skips before prepare runs where jq is missing (the compose
        # image), so the directory may not exist.
        if locked.exists():
            locked.chmod(0o700)
    aside = root / "cache" / f"static.{'a' * 64}"
    assert "Static refresh failed partway: repeat the upgrade, which" in output
    assert "cp -a" not in output
    assert (aside / "locked" / "file.js").exists()
    assert "caddy serves the maintenance page" in output


# ---------------------------------------------------------------------------
# The host half's local mode (#476, OPS-10.10): the local laptop environment's
# `deploy`, and the proof that Production is untouched by it.


def local_root_id(image):
    """What names a LOCAL image's kept static tree: the tag after the colon."""
    return image.split(":", 1)[1]


def test_production_mode_is_unchanged_by_a_local_marker(tmp_path):
    """Eight arguments are Production: the marker, clock and debug rules never apply."""

    def marked(root):
        (root / ".parishkit-local").write_text("marker\n")
        (root / "run" / "local" / "clock").mkdir(parents=True)
        (root / "run" / "local" / "clock" / "mode").write_text("fake\n")

    calls, output, _ = run_host(
        tmp_path, "upgrade", prepare=marked, env={"PARISHKIT_DEBUG_LOGGING": "1"}
    )
    assert any(f"pull --quiet {TARGET}" == c for c in calls)
    assert "clock mode" not in output and "faketime" not in "".join(calls)
    # Production exports 0 whatever the caller's environment says, so the
    # containers answering 0 is not a problem.
    assert "NOT healthy" not in output and f"Upgraded to {TARGET} in" in output
    assert PAGE_PROBE in calls


def test_production_mode_still_requires_the_uploaded_offsite_copy(tmp_path):
    """not_configured is accepted by local mode only; Production abandons."""
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, offsite="not_configured")
    assert "did not complete with its off-host copy" in output
    assert not any(" stop web" in call for call in calls)


def test_an_unknown_profile_or_a_local_mode_without_a_build_is_a_usage_error(tmp_path):
    """Only production (implicit) and `local BUILD` are accepted."""
    calls, output, _ = run_host(tmp_path / "a", "upgrade", status=2, profile="staging")
    assert "usage:" in output and calls == []
    # Local without the packed checkout directory.
    root = tmp_path / "b" / "root"
    arguments = [REPO, LOCAL_TARGET, str(root), "parishkit-local", "y", UUID, "0"]
    result = subprocess.run(
        ["bash", str(HOST), *arguments, "upgrade", "local"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2 and "packed checkout" in result.stderr


def test_local_mode_refuses_anything_but_a_local_deployment(tmp_path):
    """No marker, no LOCAL profile, a digest or an unbuilt image: nothing runs."""

    def unmarked(root):
        (root / ".parishkit-local").unlink()

    calls, output, _ = run_host(
        tmp_path / "marker", "upgrade", status=1, profile="local", prepare=unmarked
    )
    assert "does not carry the local marker" in output and calls == []

    def other_profile(root):
        yaml = root.parent / "deployment.yaml"
        yaml.write_text("deployment:\n  profile: production\n")

    calls, output, _ = run_host(
        tmp_path / "profile",
        "upgrade",
        status=1,
        profile="local",
        prepare=other_profile,
    )
    assert "does not say 'profile: local'" in output and calls == []
    calls, output, _ = run_host(
        tmp_path / "digest", "upgrade", status=1, profile="local", image=TARGET
    )
    assert "is not a LOCAL image tag" in output and calls == []

    def no_clock(root):
        (root / "run" / "local" / "clock" / "mode").unlink()

    calls, output, _ = run_host(
        tmp_path / "clock", "upgrade", status=1, profile="local", prepare=no_clock
    )
    assert "expected fake or normal" in output
    assert calls == [f"image inspect {LOCAL_TARGET}"]
    assert "Failed before anything stopped; nothing changed" in output


def test_a_local_upgrade_follows_the_production_steps_without_a_pull(tmp_path):
    """Same order as Production; the image is local, the off-site copy unconfigured."""
    calls, output, root = run_host(
        tmp_path,
        "upgrade",
        profile="local",
        offsite="not_configured",
        debug_value="1",
        env={"PARISHKIT_DEBUG_LOGGING": "1"},
    )
    assert not any(" pull " in call or "RepoDigests" in call for call in calls)
    assert "Using the local image" in output and "nothing to pull" in output
    inspect = first(calls, f"image inspect {LOCAL_TARGET}")
    stop_background = first(calls, " stop worker scheduler mail-dispatch")
    for fragment in (" collect-static ", " upgrade-check ", "PGOPTIONS"):
        assert inspect < first(calls, fragment) < stop_background, fragment
    backup = first(calls, "backup-worker")
    stop_web = first(calls, " stop web")
    retarget = first(calls, " retarget-image ")
    assert stop_background < backup < stop_web < retarget
    assert (
        f" {LOCAL_TARGET} retarget-image --config /run/operator.yaml" in calls[retarget]
    )
    assert calls[retarget].endswith(f" --image {LOCAL_TARGET}")
    assert retarget < first(calls, "up --detach --wait web")
    # Every Compose call names the local project and one file (normal mode).
    for call in calls:
        if call.startswith("compose -f"):
            assert "-p parishkit-local" in call and "faketime" not in call
    # The kept tree is named after the replaced tag, not a digest.
    kept = root / "cache" / f"static.{local_root_id(LOCAL_CURRENT)}"
    assert (kept / "old.js").exists()
    assert (root / "cache" / "static" / "new.js").exists()
    # The deployment's debug setting is kept and checked, not forced to 0.
    assert "debug logging 1" in output and "NOT healthy" not in output
    assert "curl -ksSI --max-time 20 https://localhost:8443/" in calls
    assert f"Upgraded to {LOCAL_TARGET} in" in output
    assert f"Replaced release: {LOCAL_CURRENT}" in output


def test_a_local_upgrade_still_requires_the_backup(tmp_path):
    """Local mode waives the off-host copy, not the backup: both failures abandon."""
    calls, output, _ = run_host(
        tmp_path / "unrecorded",
        "upgrade",
        status=1,
        profile="local",
        offsite="not_configured",
        backup_unrecorded=True,
    )
    assert "did not complete with its off-host copy; abandoning" in output
    assert "restarting the background services" in output
    assert not any(" stop web" in call for call in calls)
    # An unrecorded backup takes no upgrade lock (#3622).
    assert flock_calls(tmp_path / "unrecorded") == []
    # An off-site copy that was configured but failed is not "not configured".
    calls, output, _ = run_host(
        tmp_path / "failed", "upgrade", status=1, profile="local", backup_fail=True
    )
    assert "abandoning" in output and not any(" stop web" in c for c in calls)


def test_a_local_upgrade_in_fake_clock_mode_keeps_the_override(tmp_path):
    """Every Compose call carries the override; the derived image is built in step 3."""
    calls, output, root = run_host(
        tmp_path,
        "upgrade",
        profile="local",
        clock="fake",
        offsite="not_configured",
        compose_files=str(root_of(tmp_path) / "compose.json")
        + ","
        + str(root_of(tmp_path) / "compose.faketime.json"),
    )
    override = str(root / "config" / "services" / "compose.faketime.json")
    for call in calls:
        if call.startswith("compose -f"):
            assert f" -f {override} -p parishkit-local" in call, call
    assert "fake clock mode" in output
    retarget = first(calls, " retarget-image ")
    build = first(calls, "build --quiet --file")
    assert retarget < build < first(calls, "up --detach --wait web")
    dockerfile = tmp_path / "build" / "deploy" / "stewardship" / "Dockerfile.faketime"
    assert calls[build] == (
        f"build --quiet --file {dockerfile} --build-arg BASE={LOCAL_TARGET} "
        f"--tag {DERIVED_TARGET} {dockerfile.parent}"
    )
    # The store images' derived forms exist already: built once, never again.
    assert sum("build --quiet" in c for c in calls) == 1
    assert "faketime-postgres:x (already built)" in output
    assert f"Upgraded to {LOCAL_TARGET} in" in output


def root_of(tmp_path):
    """The services directory run_host lays out under tmp_path."""
    return tmp_path / "root" / "config" / "services"


def test_a_local_rollback_collects_and_refuses_a_changed_schema(tmp_path):
    """Image-only, as in Production: files collected, no pull, refusal on f."""
    calls, output, root = run_host(
        tmp_path / "ok",
        "rollback",
        profile="local",
        kept="kept",
        offsite="not_configured",
    )
    assert not any(" pull " in call for call in calls)
    assert any(" collect-static " in call for call in calls)
    assert [p.name for p in (root / "cache" / "static").iterdir()] == ["new.js"]
    assert f"Rolled back to {LOCAL_TARGET} in" in output
    calls, output, _ = run_host(
        tmp_path / "f", "rollback", status=1, profile="local", noop="f"
    )
    assert "never restores a database" in output
    assert not any(" stop " in call for call in calls)


# BG-12's rehearsal: local mode renders the modeled SMTP latency the
# caller chose; Production mode never reads the variable.
REHEARSAL = {"PARISHKIT_LOCAL_SMTP_LATENCY_MS": "600"}


def test_local_mode_renders_the_chosen_latency(tmp_path):
    """600 reaches retarget-image; the checks find it rendered."""
    calls, output, _ = run_host(tmp_path, "upgrade", profile="local", env=REHEARSAL)
    retarget = calls[first(calls, " retarget-image ")]
    assert "PARISHKIT_STEWARDSHIP_LOCAL_SMTP_LATENCY_MS=600" in retarget
    assert "modeled SMTP latency 600 ms per message" in output
    assert "NOT healthy" not in output


def test_local_mode_ignores_the_old_bulk_choice_and_carries_the_latency(tmp_path):
    """The retired PARISHKIT_LOCAL_BULK_FAMILY_SEND is ignored (#2520).

    The batch is carried as in Production, and an unset latency keeps the
    rendered one.
    """

    def rendered_latency(root):
        for role in ("worker", "mail-dispatch", "scheduler"):
            path = root / "config" / "services" / f"{role}.yaml"
            document = json.loads(path.read_text())
            document["deployment"]["local_smtp_latency_ms"] = 450
            path.write_text(json.dumps(document))

    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        profile="local",
        prepare=rendered_latency,
        env={"PARISHKIT_LOCAL_BULK_FAMILY_SEND": "maybe"},
    )
    retarget = calls[first(calls, " retarget-image ")]
    assert "BULK_FAMILY_SEND" not in retarget and "refusing" not in output
    assert "-e PARISHKIT_STEWARDSHIP_BULK_SEND_BATCH=25 " in retarget
    assert "PARISHKIT_STEWARDSHIP_LOCAL_SMTP_LATENCY_MS=450" in retarget
    assert "NOT healthy" not in output


def test_local_latency_is_base_ten_and_never_rendered_into_a_rollback(tmp_path):
    """0600 is 600 ms; a rollback drops the latency and says so."""
    calls, _, _ = run_host(
        tmp_path / "zeros",
        "upgrade",
        profile="local",
        env={"PARISHKIT_LOCAL_SMTP_LATENCY_MS": "0600"},
    )
    assert "LOCAL_SMTP_LATENCY_MS=600" in calls[first(calls, " retarget-image ")]
    calls, output, _ = run_host(
        tmp_path / "rollback",
        "rollback",
        profile="local",
        env={"PARISHKIT_LOCAL_SMTP_LATENCY_MS": "600"},
    )
    assert "LATENCY" not in calls[first(calls, " retarget-image ")]
    assert "not carried into a rollback" in output and "NOT healthy" not in output


@pytest.mark.parametrize(
    "name, value",
    [
        ("PARISHKIT_LOCAL_SMTP_LATENCY_MS", "fast"),
        ("PARISHKIT_LOCAL_SMTP_LATENCY_MS", "5001"),
    ],
)
def test_local_mode_refuses_an_unclear_rehearsal_choice(tmp_path, name, value):
    """Refused before anything stops."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", profile="local", status=1, env={name: value}
    )
    assert "refusing" in output
    assert not any(" stop " in call for call in calls)


def test_production_mode_never_reads_the_rehearsal_choices(tmp_path):
    """Eight arguments: no latency, ParishSoft or bulk choice is rendered."""
    env = REHEARSAL | {
        "PARISHKIT_LOCAL_PARISHSOFT": "real",
        "PARISHKIT_LOCAL_BULK_FAMILY_SEND": "on",
    }
    calls, output, _ = run_host(tmp_path, "upgrade", bulk=False, env=env)
    retarget = calls[first(calls, " retarget-image ")]
    assert "BULK_FAMILY_SEND" not in retarget and "LATENCY" not in retarget
    assert "PARISHSOFT" not in retarget and "ParishSoft" not in output
    assert "latency" not in output and f"Upgraded to {TARGET} in" in output


# Which ParishSoft pk-local reads (#1399): the fake unless the caller chose
# the real API, carried over like the latency and dropped from a rollback.
REAL_PARISHSOFT = "PARISHKIT_STEWARDSHIP_PARISHSOFT_BASE_URL=" + DEFAULT_API_BASE_URL


def rendered_real_parishsoft(root):
    """The running worker document already reads the real ParishSoft API."""
    path = root / "config" / "services" / "worker.yaml"
    document = json.loads(path.read_text())
    document["deployment"]["parishsoft_base_url"] = DEFAULT_API_BASE_URL
    path.write_text(json.dumps(document))


# Census publication (#1884): rendered with the fake, never with the real API
# and never into a rollback.
PUBLICATION = "PARISHKIT_STEWARDSHIP_PARISHSOFT_PUBLICATION=1"


def test_local_mode_renders_the_chosen_parishsoft(tmp_path):
    """real renders the real API; keep carries it; fake and rollback drop it.
    Publication is on with the fake, except in a rollback (#1884)."""
    calls, output, _ = run_host(
        tmp_path / "real",
        "upgrade",
        profile="local",
        env={"PARISHKIT_LOCAL_PARISHSOFT": "real"},
    )
    retarget = calls[first(calls, " retarget-image ")]
    assert REAL_PARISHSOFT in retarget and PUBLICATION not in retarget
    assert "reading the real ParishSoft API (never writing)" in output
    assert "Update ParishSoft" not in output
    assert "NOT healthy" not in output
    calls, output, _ = run_host(
        tmp_path / "keep", "upgrade", profile="local", prepare=rendered_real_parishsoft
    )
    retarget = calls[first(calls, " retarget-image ")]
    assert REAL_PARISHSOFT in retarget and PUBLICATION not in retarget
    assert "NOT healthy" not in output
    for mode, env, publication in (
        ("upgrade", {"PARISHKIT_LOCAL_PARISHSOFT": "fake"}, True),
        ("rollback", {}, False),
    ):
        calls, output, _ = run_host(
            tmp_path / mode,
            mode,
            profile="local",
            prepare=rendered_real_parishsoft,
            env=env,
        )
        retarget = calls[first(calls, " retarget-image ")]
        assert "PARISHSOFT_BASE_URL" not in retarget
        assert (PUBLICATION in retarget) is publication
        assert "NOT healthy" not in output
    assert "not carried into a rollback (it reads the fake)" in output
    assert "Update ParishSoft is not carried into a rollback" in output
    # The fake is still not rendered at all; publication is.
    calls, output, _ = run_host(tmp_path / "default", "upgrade", profile="local")
    retarget = calls[first(calls, " retarget-image ")]
    assert "PARISHSOFT_BASE_URL" not in retarget and PUBLICATION in retarget
    assert "Update ParishSoft writes to the fake ParishSoft only" in output


def test_local_mode_reports_a_publication_switch_the_retarget_lost(tmp_path):
    """The post-check names the publication switch it did not find rendered."""
    _, output, _ = run_host(
        tmp_path,
        "upgrade",
        profile="local",
        status=1,
        env={"FAKE_RETARGET_NO_PUBLICATION": "1"},
    )
    assert "NOT healthy" in output
    assert "worker: ParishSoft publication is false, not true" in output
    assert "web: ParishSoft publication is false, not true" in output


def test_local_mode_reports_a_parishsoft_choice_the_retarget_lost(tmp_path):
    """The post-check names the ParishSoft base URL it did not find rendered."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        profile="local",
        status=1,
        env={"PARISHKIT_LOCAL_PARISHSOFT": "real", "FAKE_RETARGET_NO_PARISHSOFT": "1"},
    )
    assert "NOT healthy" in output
    assert (
        f"worker: ParishSoft base URL is 'the fake', not '{DEFAULT_API_BASE_URL}'"
        in output
    )


def test_local_mode_warns_about_the_real_api_under_the_fake_clock(tmp_path):
    """Faked processes check ParishSoft's certificate against a past date."""
    env = {"PARISHKIT_LOCAL_PARISHSOFT": "real"}
    _, output, _ = run_host(
        tmp_path / "fake", "upgrade", profile="local", clock="fake", env=env
    )
    assert "WARNING: the real ParishSoft API under the fake clock" in output
    _, output, _ = run_host(tmp_path / "normal", "upgrade", profile="local", env=env)
    assert "WARNING" not in output


def test_local_mode_refuses_an_unclear_parishsoft_choice(tmp_path):
    """An unknown choice, or a rendered URL that is not the real API, is
    refused before anything stops."""

    def other(root):
        path = root / "config" / "services" / "worker.yaml"
        document = json.loads(path.read_text())
        document["deployment"]["parishsoft_base_url"] = "https://other.example"
        path.write_text(json.dumps(document))

    for name, prepare, env in (
        ("choice", None, {"PARISHKIT_LOCAL_PARISHSOFT": "production"}),
        ("rendered", other, {}),
    ):
        calls, output, _ = run_host(
            tmp_path / name,
            "upgrade",
            profile="local",
            status=1,
            prepare=prepare,
            env=env,
        )
        assert "refusing" in output
        assert not any(" stop " in call for call in calls)


# The forced mail redirect (#1399): carried over like the ParishSoft choice,
# "off" removes it, and a rollback drops it (a real key is then refused).
REDIRECT = "PARISHKIT_STEWARDSHIP_MAIL_REDIRECT=jeff@example.org"


def rendered_redirect(root):
    """The running worker document already carries a mail redirect."""
    path = root / "config" / "services" / "worker.yaml"
    document = json.loads(path.read_text())
    document["deployment"]["mail_redirect"] = "jeff@example.org"
    path.write_text(json.dumps(document))


def test_local_mode_renders_the_mail_redirect(tmp_path):
    """An address renders it; keep carries it; off and rollback drop it."""
    calls, output, _ = run_host(
        tmp_path / "set",
        "upgrade",
        profile="local",
        env={"PARISHKIT_LOCAL_MAIL_REDIRECT": "jeff@example.org"},
    )
    assert REDIRECT in calls[first(calls, " retarget-image ")]
    assert "every message goes only to the mail redirect jeff@example.org" in output
    assert "NOT healthy" not in output
    calls, output, _ = run_host(
        tmp_path / "keep", "upgrade", profile="local", prepare=rendered_redirect
    )
    assert REDIRECT in calls[first(calls, " retarget-image ")]
    assert "NOT healthy" not in output
    for mode, env in (
        ("upgrade", {"PARISHKIT_LOCAL_MAIL_REDIRECT": "off"}),
        ("rollback", {}),
    ):
        calls, output, _ = run_host(
            tmp_path / mode, mode, profile="local", prepare=rendered_redirect, env=env
        )
        assert "MAIL_REDIRECT" not in calls[first(calls, " retarget-image ")]
        assert "NOT healthy" not in output
    assert "mail redirect is not carried into a rollback" in output
    # Unchanged from before the setting: nothing is rendered by default.
    calls, _, _ = run_host(tmp_path / "default", "upgrade", profile="local")
    assert "MAIL_REDIRECT" not in calls[first(calls, " retarget-image ")]


def test_local_mode_reports_a_redirect_the_retarget_lost(tmp_path):
    """The post-check names the mail redirect it did not find rendered."""
    _, output, _ = run_host(
        tmp_path,
        "upgrade",
        profile="local",
        status=1,
        env={
            "PARISHKIT_LOCAL_MAIL_REDIRECT": "jeff@example.org",
            "FAKE_RETARGET_NO_REDIRECT": "1",
        },
    )
    assert "NOT healthy" in output
    assert "worker: mail redirect is 'unset', not 'jeff@example.org'" in output


@pytest.mark.parametrize(
    "value", ["Jeff <jeff@example.org>", "a@example.org,b@example.org", "nobody"]
)
def test_local_mode_refuses_an_unclear_redirect(tmp_path, value):
    """Anything but one plain address is refused before anything stops."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        profile="local",
        status=1,
        env={"PARISHKIT_LOCAL_MAIL_REDIRECT": value},
    )
    assert "The mail redirect must be one plain email address; refusing." in output
    assert not any(" stop " in call for call in calls)


def test_production_mode_never_reads_the_redirect(tmp_path):
    """Production renders no redirect whatever the caller's environment says."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        env={"PARISHKIT_LOCAL_MAIL_REDIRECT": "jeff@example.org"},
    )
    assert "MAIL_REDIRECT" not in calls[first(calls, " retarget-image ")]
    assert "redirect" not in output and f"Upgraded to {TARGET} in" in output


def test_host_half_names_the_real_parishsoft_api():
    """The host half's copy of the real API's base URL is the package's."""
    assert (
        f"parishsoft_api={DEFAULT_API_BASE_URL}\n"
        in (ROOT / "tools" / "stewardship-upgrade-host.sh").read_text()
    )


# ---------------------------------------------------------------------------
# The users upgrade (#952 slice 4): the conversion between two migrations.

USERS = {
    "STEWARDSHIP_USERS_OPERATION": "11111111-2222-4333-8444-555555555555",
    "STEWARDSHIP_USERS_OPERATOR": "Test Operator",
    "STEWARDSHIP_USERS_REASON": "Users revamp release",
    "STEWARDSHIP_USERS_ADMINISTRATORS": "first@example.test,second@example.test",
}


def test_the_users_upgrade_converts_between_the_two_migrations(tmp_path):
    """Base migration, grants, preview, conversion, migration, grants, then web."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", env=USERS
    )
    base = first(calls, "migration migrate --config ")
    assert calls[base].endswith(
        "--rm -T migration migrate --config "
        f"{tmp_path}/root/config/services/migration.yaml --users-upgrade-base"
    )
    grants = [i for i, call in enumerate(calls) if "database-grants --config" in call]
    # The connection limits (#2333) come before every migration.
    assert first(calls, "database-grants --limits-only") < base
    preview = first(calls, " upgrade-users ")
    convert = first(calls, "--operation-id ")
    full = next(i for i, call in enumerate(calls) if call.endswith("--rm -T migration"))
    assert first(calls, " retarget-image ") < base < grants[0] < preview < convert
    assert convert < full < grants[1] < first(calls, "up --detach --wait web")
    assert len(grants) == 2
    assert calls[preview].endswith(
        f"--config {tmp_path}/root/config/services/admin-recovery.yaml "
        f"--confirm-deployment {UUID} --preview"
    )
    # The operator's inputs reach the command exactly, one argument each.
    assert calls[convert].endswith(
        f"--confirm-deployment {UUID} "
        "--operation-id 11111111-2222-4333-8444-555555555555 "
        "--operator-name Test Operator --reason Users revamp release "
        "--confirm-administrators first@example.test,second@example.test"
    )
    assert "users upgrade: operation 11111111-2222-4333-8444-555555555555, " in output
    assert "keeping 2 confirmed Administrators" in output
    # No address is printed by the script itself.
    assert "first@example.test" not in output.replace(calls[convert], "")
    # Already current: the decisive check's t skips all of it.
    calls, output, _ = run_host(
        tmp_path / "current",
        "upgrade",
        noop="f",
        noop_later="t",
        schema_change="1",
        env=USERS,
    )
    assert not any("upgrade-users" in call or " migration" in call for call in calls)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"STEWARDSHIP_USERS_REASON": ""}, "needs all four"),
        ({"STEWARDSHIP_USERS_OPERATION": "not-a-uuid"}, "lowercase UUID"),
        (
            {"STEWARDSHIP_USERS_ADMINISTRATORS": "a@example.test, b@example.test"},
            "comma-separated addresses",
        ),
        ({"STEWARDSHIP_USERS_ADMINISTRATORS": "nobody"}, "comma-separated addresses"),
    ],
)
def test_users_upgrade_inputs_are_refused_before_anything_stops(
    tmp_path, change, message
):
    """Partial or malformed inputs end the run while the site is still up."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", status=1, schema_change="1", env=USERS | change
    )
    assert message in output
    assert "Failed before anything stopped; nothing changed" in output
    assert not any(" stop " in call for call in calls)


def test_users_upgrade_needs_the_override_and_never_rolls_back(tmp_path):
    """The conversion migrates, so it needs the override; a rollback refuses it."""
    calls, output, _ = run_host(tmp_path, "upgrade", noop="f", status=1, env=USERS)
    assert "needs the schema-change override as well" in output
    assert not any(" stop " in call for call in calls)
    calls, output, _ = run_host(
        tmp_path / "rollback", "rollback", noop="f", status=1, env=USERS
    )
    assert "A rollback never converts" in output
    assert not any(" stop " in call for call in calls)


def test_a_refused_conversion_stops_before_the_swap_with_web_down(tmp_path):
    """No full migration, no web; the message names recovery and the repeat."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        users_fail=True,
        env=USERS,
    )
    assert "The users upgrade did not complete" in output
    assert "Admin-access recovery works" in output
    assert "caddy serves the maintenance page" in output
    assert not any(call.endswith("--rm -T migration") for call in calls)
    assert not any("up --detach --wait web" in call for call in calls)


def test_a_release_needing_the_conversion_without_it_stops_at_its_swap(tmp_path):
    """Without the inputs the swap's refusal ends the run and says what to do."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        migrate_fail=True,
    )
    assert "repeat the run with the" in output and "STEWARDSHIP_USERS_*" in output
    assert "caddy serves the maintenance page" in output
    assert not any("upgrade-users" in call for call in calls)
    assert not any("database-grants --config" in call for call in calls)
    assert not any("up --detach --wait web" in call for call in calls)


def test_the_laptop_half_passes_the_users_inputs_only_when_set(tmp_path):
    """An env prefix, %q-quoted, before the host half; refused for a rollback."""
    result, calls, _ = run_local(tmp_path, env=USERS)
    assert result.returncode == 0, result.stderr
    assert (
        'cat > "$f" && env '
        "STEWARDSHIP_USERS_OPERATION=11111111-2222-4333-8444-555555555555 "
        "STEWARDSHIP_USERS_OPERATOR=Test\\ Operator "
        "STEWARDSHIP_USERS_REASON=Users\\ revamp\\ release "
        "STEWARDSHIP_USERS_ADMINISTRATORS=first@example.test\\,second@example.test "
        'bash "$f" '
    ) in calls[0]
    result, calls, _ = run_local(tmp_path / "rollback", "--rollback", env=USERS)
    assert result.returncode == 1 and calls == []
    assert "A rollback never converts" in result.stderr


# Each way a users-release run can stop in step 4 with the base migration
# applied (only the users swap pending): the first run's FAKE_* switches,
# environment and exit status (a killed command's own, under `set -e`), and
# what its output says.
STOPPED_IN_STEP_4 = {
    "without the users inputs": (
        dict(migrate_fail=True),
        {},
        1,
        "repeat the run with the",
    ),
    "a refused conversion": (
        dict(users_fail=True),
        USERS,
        1,
        "The users upgrade did not complete",
    ),
    "a failed final migration": (
        dict(migrate_fail=True),
        USERS,
        1,
        "Migration 0052 refused",
    ),
    "an interruption after the base migration": (
        dict(timeout=" upgrade-users "),
        USERS,
        124,
        "TIMEOUT: the users upgrade preview killed after",
    ),
}


def stopped_in_step_4(tmp_path, case):
    """Run the first, failing upgrade; return its root with the swap pending."""
    fake, env, status, message = STOPPED_IN_STEP_4[case]
    calls, output, root = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=status,
        schema_change="1",
        env=env,
        **fake,
    )
    assert message in output
    assert "caddy serves the maintenance page" in output
    assert (tmp_path / "state" / "swap_pending").exists()
    assert not any(" up --detach " in call for call in calls)
    return root


@pytest.mark.parametrize("case", sorted(STOPPED_IN_STEP_4))
def test_a_repeated_run_finishes_the_users_upgrade_after_step_4_stopped(tmp_path, case):
    """The repeat backs up, converts and migrates, and only then starts anything.

    Web is already down when it begins, so it says so; its step-1 backup
    runs on the swap-pending schema (the backup command admits it); and no
    service is started until the full migration cleared the pending swap.
    """
    stopped_in_step_4(tmp_path, case)
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", env=USERS, again=True
    )
    assert "web is not running: repeating a run" in output
    assert "(same digest: re-running the upgrade)" in output
    backup = first(calls, "backup-worker")
    convert = first(calls, "--operation-id ")
    full = next(i for i, call in enumerate(calls) if call.endswith("--rm -T migration"))
    assert backup < first(calls, " retarget-image ") < convert < full
    assert full < first(calls, " up --detach ")
    assert not (tmp_path / "state" / "refused").exists()
    assert f"Upgraded to {TARGET} in" in output


@pytest.mark.parametrize(
    ("fake", "phase"),
    [
        (dict(backup_fail=True), "backup"),
        (dict(stop_fail=True), "stop web"),
        (dict(retarget_fail=True), "retarget"),
    ],
)
def test_a_repeated_run_that_fails_before_the_retarget_starts_nothing(
    tmp_path, fake, phase
):
    """Web was down when the repeat began, so no failure starts a service.

    Before this rule, a failed stop started every service and a failed
    backup restarted the background ones, into a schema they refuse.
    """
    stopped_in_step_4(tmp_path, "a refused conversion")
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        env=USERS,
        again=True,
        **fake,
    )
    assert not any(" up --detach " in call for call in calls), phase
    assert not (tmp_path / "state" / "refused").exists(), phase
    assert "caddy serves the maintenance page" in output, phase
    assert "restarting the background services" not in output, phase
    assert "starting everything again" not in output, phase


def test_a_normal_run_still_restarts_what_it_stopped(tmp_path):
    """With web up when the run began, an abandoned backup restarts the rest."""
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, backup_fail=True)
    assert "web is not running" not in output
    assert "restarting the background services" in output
    assert any(" up --detach --wait worker" in call for call in calls)


@pytest.mark.parametrize(
    ("fragment", "what", "limit", "status"),
    [
        (
            "--users-upgrade-base",
            "the migration to the users upgrade's base",
            1800,
            124,
        ),
        ("database-grants --config", "database-grants", 600, 124),
        (
            "database-grants --limits-only",
            "database-grants --limits-only",
            600,
            124,
        ),
        (" upgrade-users ", "the users upgrade preview", 600, 124),
        ("--operation-id", "the users upgrade", 900, 1),
    ],
)
def test_each_step_4_command_runs_under_a_logged_time_limit(
    tmp_path, fragment, what, limit, status
):
    """A killed step-4 command is logged with its limit; the page stays up."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=status,
        schema_change="1",
        env=USERS,
        timeout=fragment,
    )
    killed = next(call for call in calls if call.startswith("timeout "))
    assert killed.startswith(f"timeout --kill-after=30 {limit} docker compose ")
    assert f"TIMEOUT: {what} killed after " in output
    assert f"(limit {limit}s)" in output
    # The one-off container itself is killed and removed by its name.
    name = one_off_name(killed)
    assert calls.index(f"kill {name}") < calls.index(f"rm --force {name}")
    assert f"one-off container {name} killed and removed (time limit)" in output
    assert "caddy serves the maintenance page" in output
    assert not any(" up --detach " in call for call in calls)
    # The kill is in the run's persistent log as well.
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert f"TIMEOUT: {what} killed after " in log


def test_a_failed_step_4_command_prints_and_logs_its_full_output(tmp_path):
    """Every output line of a failed command is shown, not just its last.

    The fake grants end their output with an empty line, as a traceback
    does, so the last line alone would hide the cause.
    """
    _, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        env=USERS,
        grants_fail=True,
    )
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    for text in (output, log):
        assert "FAILED: database-grants exited with status 1; its full output:" in text
        assert "    | grants refused\n    | UndefinedFunction: no such" in text
        assert "caddy serves the maintenance page" in text
    # A command that succeeds still prints only its last line.
    assert "    | migrated to the base" not in output
    assert "migrated to the base" in output


def test_a_failed_migration_withholds_database_values_from_the_log(tmp_path):
    """A traceback's frames, message and DETAIL never reach the output or log.

    Each traceback is reduced to its exception's class; a DETAIL line
    outside one is withheld too. The lines around them are kept.
    """
    _, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        migrate_fail=True,
        env={"FAKE_MIGRATE_TRACEBACK": "1"},
    )
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    for text in (output, log):
        assert "secret" not in text and "duplicate key" not in text
        assert (
            "    | Migration 0052 refused\n"
            "    | Traceback withheld (it may carry database values)\n"
            "    | Exception class: psycopg.errors.UniqueViolation\n"
            "    | The above exception was the direct cause"
            " of the following exception:\n"
            "    | \n"
            "    | Traceback withheld (it may carry database values)\n"
            "    | Exception class: django.db.utils.IntegrityError\n"
            "    | ERROR: IntegrityError (SQLSTATE 23505)\n"
            "    | DETAIL withheld\n"
        ) in text


def test_the_final_migration_runs_under_a_logged_time_limit(tmp_path):
    """The full migration of every schema-change run is limited the same way."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        timeout="-T migration",
    )
    assert any(call.startswith("timeout --kill-after=30 1800 ") for call in calls)
    assert "TIMEOUT: the migration killed after " in output
    assert "caddy serves the maintenance page" in output


def one_off_name(call):
    """The --name a recorded `docker compose run` call gave its container."""
    return re.search(r" run --name (\S+) --rm -T ", call).group(1)


def test_each_step_4_one_off_container_has_its_own_name(tmp_path):
    """Named after the project, mode, run and step; no two alike."""
    calls, _, _ = run_host(tmp_path, "upgrade", noop="f", schema_change="1", env=USERS)
    names = [one_off_name(call) for call in calls if " run --name " in call]
    # Step 1's backup (#2671), then step 4: the connection limits first
    # (#2333); the eighth and ninth: the grants, then the report email
    # conversion (#1786).
    assert len(names) == 9 == len(set(names))
    assert names[-1].endswith("-reports-upgrade")
    assert all(
        re.fullmatch(r"stewardship-upgrade-\d{8}T\d{6}Z-\d+-[a-z-]+", n) for n in names
    )
    assert [name.rsplit("-", 1)[-1] for name in names[:3]] == [
        "backup",
        "limits",
        "migration",
    ]


INTERRUPTS = pytest.mark.parametrize(
    ("signum", "name"),
    [(signal.SIGINT, "INT"), (signal.SIGTERM, "TERM"), (signal.SIGHUP, "HUP")],
)


def left_running(mark, wait=5):
    """Processes still running with this test's mark in their environment.

    Every process the run starts inherits PK_UPGRADE_TEST_MARK=mark; one
    that is still there after `wait` seconds was left behind. Only read
    from /proc, never signalled. A zombie's environment reads empty.
    """
    if not Path("/proc/self/environ").exists():
        pytest.skip("needs /proc (these tests run in the Linux test container)")
    line = f"PK_UPGRADE_TEST_MARK={mark}".encode()
    deadline = time.monotonic() + wait
    while True:
        found = []
        for entry in Path("/proc").glob("[0-9]*"):
            try:
                environ = (entry / "environ").read_bytes()
            except OSError:
                continue
            if line in environ.split(b"\0"):
                found.append(entry.name)
        if not found or time.monotonic() > deadline:
            return found
        time.sleep(0.1)


def interrupted_run(
    tmp_path, signum, name, fragment, phase, run=None, within=20, **kwargs
):
    """Signal the host half while the call containing `fragment` hangs.

    PS-R-016: the run ends with 128 plus the signal's number within
    `within` seconds of its start, well before the hung call's 60 s, the
    log names the signal and the phase, and no process of the run is left
    (PS-R-015). `run` is the runner (default run_host in upgrade mode).
    Returns the calls and the run's log.
    """
    mark = os.urandom(16).hex()
    kwargs["env"] = {**kwargs.get("env", {}), "PK_UPGRADE_TEST_MARK": mark}
    started = time.monotonic()
    calls, _, _ = (run or (lambda path, **kw: run_host(path, "upgrade", **kw)))(
        tmp_path,
        status=128 + signum,
        hang=fragment,
        interrupt=(fragment, signum),
        **kwargs,
    )
    assert time.monotonic() - started < within
    assert left_running(mark) == []
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert f"INTERRUPTED: SIG{name} received in phase {phase}" in log
    return calls, log


@INTERRUPTS
def test_a_signal_kills_and_removes_the_running_one_off_container(
    tmp_path, signum, name
):
    """Ctrl-C, kill or a hangup during a step-4 command reaches its container.

    The client is waited for in the background, so the trap runs at once;
    it kills and removes the named container, logs both, stops the client
    (stop_job), and the run ends with the maintenance page up.
    """
    calls, log = interrupted_run(
        tmp_path,
        signum,
        name,
        "--users-upgrade-base",
        "offline",
        noop="f",
        schema_change="1",
        env=USERS,
    )
    hung = next(call for call in calls if "--users-upgrade-base" in call)
    container = one_off_name(hung)
    assert calls.index(f"kill {container}") < calls.index(f"rm --force {container}")
    assert not any(" up --detach " in call for call in calls)
    assert not any("database-grants --config" in call for call in calls)
    assert f"one-off container {container} killed and removed (SIG{name})" in log
    assert "caddy serves the maintenance page" in log


@INTERRUPTS
def test_a_signal_during_the_pull_stops_it_at_once(tmp_path, signum, name):
    """The release pull is waited for in the background, so a signal acts.

    Before, the trap ran only once the pull returned. Nothing had stopped,
    so nothing is started and no container is touched.
    """
    calls, log = interrupted_run(tmp_path, signum, name, "pull --quiet", "prepare")
    assert calls[-1].startswith("pull --quiet ")
    assert "Failed before anything stopped; nothing changed." in log
    assert "sent KILL" not in log


def test_a_call_that_ignores_term_gets_kill_after_the_grace(tmp_path):
    """PS-R-013: TERM, the grace (the stand-in sleep ends it at once), KILL.

    The trap's wait for the pull would otherwise last as long as the pull.
    """
    _, log = interrupted_run(
        tmp_path, signal.SIGTERM, "TERM", "pull --quiet", "prepare", hang_deaf=1
    )
    assert "did not end within 5s of TERM; sent KILL" in log


def test_a_one_off_client_that_ignores_term_is_killed_with_its_timeout(tmp_path):
    """PS-R-013, PS-R-015 with the host's real GNU `timeout`.

    `timeout` leads its own process group and relays only TERM; a KILL
    sent to it alone left a client that ignores TERM running, holding the
    log's pipe, so the run's output stayed open until the client ended
    (60 s here). The KILL now reaches the group. The stand-in `sleep`
    makes the 5 s grace instant, so the run ends within a few seconds of
    the grace.
    """
    if shutil.which("timeout") is None or not Path("/proc/self/environ").exists():
        pytest.skip("needs GNU timeout and /proc (the Linux test container)")
    _, log = interrupted_run(
        tmp_path,
        signal.SIGINT,
        "INT",
        "--users-upgrade-base",
        "offline",
        within=15,
        noop="f",
        schema_change="1",
        env=USERS,
        hang_deaf=1,
        real_timeout=True,
    )
    assert "did not end within 5s of TERM; sent KILL" in log


def test_a_dropped_session_still_restarts_and_logs(tmp_path):
    """SIGPIPE: the log's tee has gone, so finish writes to the file itself.

    A dropped ssh session leaves no reader for the output; the restart of
    the background services still runs, and finish's lines reach the log
    (through the dead tee they were lost, and the restarts, no longer
    started with SIGPIPE ignored, would die writing to it).
    """
    calls, log = interrupted_run(
        tmp_path,
        signal.SIGPIPE,
        "PIPE",
        " backup-uploader upload ",
        "background",
        run=lambda path, **kw: copied_by_uploader(path, offsite="busy", **kw),
        drop_output=True,
    )
    assert "Failed before web stopped; restarting the background services." in log
    assert calls[-1].endswith("up --detach --wait worker scheduler mail-dispatch")


def test_a_dropped_sessions_restart_past_its_limit_is_logged(tmp_path):
    """PS-R-014 after SIGPIPE: `limited` records on fd 3, the dead tee's pipe.

    finish and the trap send fd 3 to the log file with the rest, so the
    restart's expired limit (the stand-in `timeout` answers 124) is still
    recorded once the session has dropped.
    """
    _, log = interrupted_run(
        tmp_path,
        signal.SIGPIPE,
        "PIPE",
        " backup-uploader upload ",
        "background",
        run=lambda path, **kw: copied_by_uploader(path, offsite="busy", **kw),
        drop_output=True,
        timeout="--wait-timeout 900 worker scheduler mail-dispatch",
    )
    assert "Failed before web stopped; restarting the background services." in log
    assert "TIMEOUT: restarting the background services killed after " in log


@INTERRUPTS
def test_a_signal_during_the_off_site_copy_stops_it_and_restarts(
    tmp_path, signum, name
):
    """The uploader's one-off, a call redirected to /dev/null, is reachable.

    It no longer runs inside $(...), where the trap ran only once the copy
    ended and could not see the container's name; and since the trap now
    runs inside that redirected call, finish's lines still reach the log
    and its wait for the log's tee is bounded (it hung before).
    """
    calls, log = interrupted_run(
        tmp_path,
        signum,
        name,
        " backup-uploader upload ",
        "background",
        run=lambda path, **kw: copied_by_uploader(path, offsite="busy", **kw),
    )
    container = one_off_name(calls[first(calls, " backup-uploader upload ")])
    assert f"one-off container {container} killed and removed (SIG{name})" in log
    assert "Failed before web stopped; restarting the background services." in log
    assert calls[-1].endswith("up --detach --wait worker scheduler mail-dispatch")
    assert not any(" stop web" in call for call in calls)


@pytest.mark.parametrize("posix", [False, True], ids=["bash", "posix"])
def test_the_ignored_signal_check_passes_bash_in_posix_mode(tmp_path, posix):
    """E11's check of `trap -p` lines passes with nothing ignored.

    bash in POSIX mode lists `trap -- ':' CHLD`, without the SIG prefix;
    the check must not read that as an ignored CHLD. Runs only the
    script's trap block, which sends no signal.
    """
    text = HOST.read_text()
    start = text.index("trap 'interrupted INT 2' INT\n")
    end = text.index("\ntrap - CHLD\n", start) + len("\ntrap - CHLD\n")
    result = subprocess.run(
        ["bash", *(["--posix"] if posix else []), "-s", str(tmp_path)],
        input="work=$1\n" + text[start:end] + "echo checked\n",
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert (result.returncode, result.stdout) == (0, "checked\n"), result.stderr


@pytest.mark.parametrize("ignored", ["HUP", "INT", "TERM", "CHLD"])
def test_a_signal_ignored_at_start_is_refused_before_anything(tmp_path, ignored):
    """A signal ignored at start cannot be trapped, so the run refuses.

    The process-safety spec's shell scripts section: under nohup, or as a
    background job of a non-interactive shell, an interrupt could never
    stop the run cleanly. Nothing is read or stopped.
    """
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=2,
        ignored=[getattr(signal, f"SIG{ignored}")],
    )
    assert calls == []
    assert f"SIG{ignored} was ignored when this script started" in output
    assert "Failed before anything stopped; nothing changed." in output


@pytest.mark.parametrize(
    ("fake", "reused"),
    [(dict(base_fail=True), True), (dict(grants_fail=True), False)],
    ids=["base migration stopped partway", "grants failed after it"],
)
def test_a_repeat_finishes_after_the_base_migration_or_its_grants_failed(
    tmp_path, fake, reused
):
    """Both failure points of the base step are resumed by repeating the run.

    A base migration stopped partway leaves migrations outside the swap
    pending, which a plain backup refuses: the repeat (same digest, web
    down, the users inputs) asks the backup to resume, which reports the
    first run's backup as the restore point; the run says so, records the
    line in stewardship-backup.log, and converts and migrates. After a
    grants failure only the swap is pending, so the same request takes a
    fresh backup. Repeating without the users inputs refuses at the backup
    and says to pass them.
    """
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        env=USERS,
        **fake,
    )
    assert "caddy serves the maintenance page" in output
    assert not any("upgrade-users" in call for call in calls)
    if reused:
        calls, output, _ = run_host(
            tmp_path, "upgrade", noop="f", status=1, schema_change="1", again=True
        )
        assert any(call.endswith("-backup --rm -T backup-worker") for call in calls)
        assert "repeat it with the" in output and "STEWARDSHIP_USERS_*" in output
        assert not any(" up --detach " in call for call in calls)
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", env=USERS, again=True
    )
    backup = first(calls, "backup-worker")
    assert calls[backup].endswith(
        f"-backup --rm -T backup-worker backup --config "
        f"{tmp_path}/root/config/services/backup-worker.yaml --users-upgrade-resume"
    )
    assert ("REUSED BACKUP" in output) is reused
    recorded = (tmp_path / "logs" / "stewardship-backup.log").read_text()
    assert ('"backup_reused": true' in recorded) is reused
    if reused:
        assert "2026-10-10T04:00:00+00:00 (manifest " + "e" * 64 in output
    base = first(calls, "--users-upgrade-base")
    convert = first(calls, "--operation-id ")
    full = next(i for i, call in enumerate(calls) if call.endswith("--rm -T migration"))
    assert backup < base < convert < full < first(calls, " up --detach ")
    assert f"Upgraded to {TARGET} in" in output


def test_a_resumed_run_refused_by_the_go_live_recheck_starts_nothing(tmp_path):
    """A repeat (web already down) has no EXIT-trap restart, so says so."""
    stopped_in_step_4(tmp_path, "a refused conversion")
    calls, output, _ = run_host(
        tmp_path, "upgrade", noop="f", schema_change="1", status=1,
        env={**USERS, "FAKE_RUN_TAG": "repeat"}, testing_mail_offline="f",
        again=True,
    )  # fmt: skip
    assert "web is not running: repeating a run" in output
    assert "nothing is started and the maintenance page stays up" in output
    assert "the current release starts again" not in output
    assert not any(" up --detach " in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)


def test_a_first_run_never_asks_the_backup_to_resume(tmp_path):
    """The resume option is only for a repeat whose documents name this image."""
    calls, _, _ = run_host(tmp_path, "upgrade", noop="f", schema_change="1", env=USERS)
    assert any(call.endswith("-backup --rm -T backup-worker") for call in calls)
    assert not any("--users-upgrade-resume" in call for call in calls)


# The database network layout (#2111): the release that adds PostgreSQL's
# source rules renders fixed backend addresses, a dynamic ip_range and a
# one-shot network per profile; the release before it renders none of them.
def _network(key, subnet, gateway, ip_range=None):
    """One network as `docker network inspect` reports it (Compose's labels)."""
    config = {"Subnet": subnet, "Gateway": gateway}
    if ip_range:
        config["IPRange"] = ip_range
    return {
        "Id": f"net-{key}",
        "Name": f"stewardship_{key}",
        "Internal": True,
        "Labels": {"com.docker.compose.network": key},
        "IPAM": {"Config": [config]},
    }


def _rendered(new):
    """The Compose file's database networks, as either release renders them."""
    backend = {"subnet": "172.29.240.0/24"}
    networks = {
        "backend": {"internal": True, "ipam": {"config": [backend]}},
        "proxy": {
            "internal": True,
            "ipam": {"config": [{"subnet": "172.29.241.0/24"}]},
        },
    }
    postgres = {"backend": {}}
    if new:
        backend.update(gateway="172.29.240.1", ip_range="172.29.240.128/25")
        networks["offline-migration"] = {
            "internal": True,
            "ipam": {
                "config": [
                    {
                        "subnet": "172.29.242.16/28",
                        "gateway": "172.29.242.17",
                        "ip_range": "172.29.242.24/29",
                    }
                ]
            },
        }
        postgres = {
            "backend": {"ipv4_address": "172.29.240.2"},
            "offline-migration": {"ipv4_address": "172.29.242.18"},
        }
    return {
        "services": {"web": {}, "postgres": {"networks": postgres}},
        "networks": networks,
    }


LAYOUT = {
    "networks_old": json.dumps(
        [
            _network("backend", "172.29.240.0/24", "172.29.240.1"),
            _network("proxy", "172.29.241.0/24", "172.29.241.1"),
        ]
    ),
    "networks_new": json.dumps(
        [
            _network("backend", "172.29.240.0/24", "172.29.240.1", "172.29.240.128/25"),
            _network(
                "offline-migration",
                "172.29.242.16/28",
                "172.29.242.17",
                "172.29.242.24/29",
            ),
            _network("proxy", "172.29.241.0/24", "172.29.241.1"),
        ]
    ),
    "postgres_old": json.dumps({"stewardship_backend": {}}),
    "postgres_new": json.dumps(
        {"stewardship_backend": {}, "stewardship_offline-migration": {}}
    ),
    "compose_old": json.dumps(_rendered(False)),
    "compose_new": json.dumps(_rendered(True)),
}


@pytest.mark.parametrize(
    ("mode", "running", "rendered"),
    [("upgrade", "old", "new"), ("rollback", "new", "old")],
    ids=["rollout", "rollback to a release before the rules"],
)
def test_a_database_network_change_fully_stops_after_the_retarget(
    tmp_path, mode, running, rendered
):
    """Both directions remove everything but caddy and restart the stores first.

    After the retarget (and before step 4 needs PostgreSQL), postgres and
    valkey stop through Compose, every container but caddy is removed, every
    network caddy is not on is removed, and postgres and valkey start again
    on the rendered networks, which then match. caddy is never stopped.
    """
    calls, output, _ = run_host(
        tmp_path,
        mode,
        layout_running=running,
        render_layout=rendered,
        **LAYOUT,
    )
    retarget = first(calls, " retarget-image ")
    stop = first(calls, " stop postgres valkey")
    remove = first(calls, "rm id-")
    start = first(calls, " up --detach --wait postgres valkey")
    assert retarget < stop < remove < start < first(calls, " up --detach --wait web")
    assert calls[remove] == "rm id-postgres id-valkey id-web"
    removed = [c for c in calls if c.startswith("network rm ")]
    assert "network rm net-proxy" not in removed and "network rm net-backend" in removed
    assert not any(" stop " in c and "caddy" in c for c in calls)
    if mode == "upgrade":
        # Step 4's decisive check runs on the recreated PostgreSQL.
        assert start < upgrade_checks(calls)[1]
    assert (
        "3. Full stop: the database layout changes (networks or PostgreSQL's command)"
        in output
    )
    assert "network backend differs from the rendered one (ip_range)" in output
    assert "postgres and valkey run with the rendered networks and command" in output
    done = "Upgraded" if mode == "upgrade" else "Rolled back"
    assert f"{done} to {TARGET} in" in output


def test_an_unchanged_database_layout_needs_no_full_stop(tmp_path):
    """A later upgrade finds the rendered networks running and stops nothing more."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", layout_running="new", render_layout="new", **LAYOUT
    )
    assert not any(" stop postgres valkey" in c for c in calls)
    assert not any(c.startswith(("rm ", "network rm ")) for c in calls)
    assert "Full stop" not in output
    assert f"Upgraded to {TARGET} in" in output


def test_a_changed_postgres_command_fully_stops_after_the_retarget(tmp_path):
    """#2625: a rendered PostgreSQL setting reaches a running deployment.

    Nothing else in the upgrade recreates postgres, so a postgres running
    another command than the retargeted file renders (the release that adds
    max_locks_per_transaction) takes the full stop, once: postgres and
    valkey start again with the rendered command before step 4.
    """
    rendered = _rendered(True)
    rendered["services"]["postgres"]["command"] = [
        "postgres",
        "-c",
        "max_locks_per_transaction=512",
    ]
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        layout_running="new",
        render_layout="new",
        **{
            **LAYOUT,
            "compose_new": json.dumps(rendered),
            "postgres_cmd": json.dumps(["postgres"]),
        },
    )
    retarget = first(calls, " retarget-image ")
    stop = first(calls, " stop postgres valkey")
    start = first(calls, " up --detach --wait postgres valkey")
    assert retarget < stop < start < upgrade_checks(calls)[1]
    assert "postgres runs a command other than the rendered one" in output
    assert "postgres and valkey run with the rendered networks and command" in output
    assert f"Upgraded to {TARGET} in" in output


def test_a_running_one_off_refuses_the_full_stop(tmp_path):
    """A cron backup is never killed mid-copy: nothing stops, the page stays up."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=1,
        layout_running="old",
        render_layout="new",
        oneoff="1",
        **LAYOUT,
    )
    assert (
        "One-off containers of stewardship are still running (backup-worker)" in output
    )
    assert "The full stop did not finish; caddy serves the maintenance page" in output
    assert "Failed with web stopped: caddy serves the maintenance page." in output
    assert not any(" stop postgres valkey" in c or c.startswith("rm ") for c in calls)
    assert not any(" up --detach " in c for c in calls)
    # Repeated once the backup finished, the full stop runs.
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        again=True,
        layout_running="old",
        render_layout="new",
        **LAYOUT,
    )
    assert any(" up --detach --wait postgres valkey" in c for c in calls)
    assert f"Upgraded to {TARGET} in" in output


def test_networks_that_still_differ_after_the_full_stop_stop_the_run(tmp_path):
    """The comparison after the restart must find nothing; else step 4 never runs."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=1,
        layout_running="old",
        render_layout="new",
        layout_stuck="1",
        **LAYOUT,
    )
    assert "After the full stop the database layout still differs" in output
    assert "caddy serves the maintenance page" in output
    assert not any(" up --detach --wait web" in c for c in calls)


def test_an_expired_restart_of_the_stores_is_logged(tmp_path):
    """A hung `up postgres valkey` is killed, logged with its limit; the run stops."""
    _, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=1,
        layout_running="old",
        render_layout="new",
        timeout="up --detach --wait postgres valkey",
        **LAYOUT,
    )
    assert re.search(
        r"TIMEOUT: starting postgres and valkey killed after \d+s \(limit 600s\)",
        output,
    )
    kept = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "TIMEOUT: starting postgres and valkey" in kept


@pytest.mark.parametrize(
    ("mode", "running", "rendered"),
    [("upgrade", "old", "new"), ("rollback", "new", "old")],
    ids=["rollout", "rollback"],
)
def test_a_repeat_finishes_a_failed_full_stop_before_step_one(
    tmp_path, mode, running, rendered
):
    """A full stop that failed after postgres stopped is finished first.

    Step 1's check and backup need PostgreSQL. The repeat finds web down
    and postgres gone, finishes the full stop under the file the earlier
    run retargeted, and only then checks: a rollback is never sent to a
    database restore it does not need.
    """
    common = dict(layout_running=running, render_layout=rendered, **LAYOUT)
    _, output, _ = run_host(
        tmp_path,
        mode,
        status=1,
        timeout="up --detach --wait postgres valkey",
        **common,
    )
    assert "The full stop did not finish" in output
    calls, output, _ = run_host(tmp_path, mode, again=True, **common)
    finish = first(calls, " up --detach --wait postgres valkey")
    assert finish < first(calls, "PGOPTIONS") < first(calls, " retarget-image ")
    assert "Finishing the full stop an earlier run began" in output
    assert "postgres is not running" in output
    assert "database-restore" not in output
    done = "Upgraded" if mode == "upgrade" else "Rolled back"
    assert f"{done} to {TARGET} in" in output


def test_caddy_keeps_its_networks_in_the_full_stop(tmp_path):
    """Only the networks caddy is not on are removed; caddy itself stays."""
    calls, _, _ = run_host(
        tmp_path, "upgrade", layout_running="old", render_layout="new", **LAYOUT
    )
    assert any("NetworkSettings" in c and c.endswith(" id-caddy") for c in calls)
    removed = [c for c in calls if c.startswith("network rm ")]
    assert removed == ["network rm net-backend"]


def test_the_source_rules_are_reloaded_and_checked_before_step_4(tmp_path):
    """After the retarget: render, reload, wait for the load, then migrate (#2111)."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        hba_rules=1,
        hba="hba_reload_pending hba_reload_pending t",
    )
    retarget = first(calls, " retarget-image ")
    render = first(calls, " hba-check --config /run/operator.yaml")
    reload = first(calls, "SELECT pg_reload_conf()")
    polls = [i for i, call in enumerate(calls) if " -v since=" in call]
    decisive = upgrade_checks(calls)[1]
    # One check before the reload (the file must already parse), then polls.
    assert retarget < render < polls[0] < reload < polls[1] < decisive
    assert len(polls) == 4
    # The file alone first; then the load must follow PostgreSQL's own
    # clock_timestamp() from just before the signal.
    assert "-v since=infinity" in calls[polls[0]]
    assert "SELECT clock_timestamp()" in calls[reload]
    for poll in polls[1:]:
        assert "-v since=2026-10-25 04:00:00.000001+00" in calls[poll]
    # The reload is sent as the operator over the socket; the check read-only.
    assert "exec -T postgres psql -U pk_stewardship_operator" in calls[reload]
    assert "default_transaction_read_only=on" in calls[polls[0]]
    assert "--network none" in calls[render]
    assert "the rendered source rules are in force (the reload took " in output
    # Step 6: every running application service by exec, each one-shot by
    # run, after the services start; caddy and PostgreSQL never.
    start_rest = first(calls, "up --detach --wait worker scheduler mail-dispatch")
    web = first(calls, "exec -T web pk-stewardship database-sources --config ")
    worker = first(calls, "exec -T worker pk-stewardship database-sources --config ")
    migration = first(calls, "-T migration database-sources --config ")
    assert start_rest < min(web, worker, migration)
    assert " run --name " in calls[migration]
    sources = [call for call in calls if "database-sources" in call]
    assert len(sources) == 3
    assert output.count("database sources match the rendered rules") == 3
    assert f"Upgraded to {TARGET} in" in output


def test_no_rendered_rules_means_nothing_to_reload_or_probe(tmp_path):
    """A release before #2111 (a rollback to it, say) renders no hba_file."""
    calls, output, _ = run_host(tmp_path, "upgrade")
    assert "PostgreSQL source rules: none rendered for" in output
    for fragment in ("hba-check", "pg_reload_conf", "database-sources"):
        assert not any(fragment in call for call in calls), fragment


def test_a_reload_that_never_takes_effect_stops_before_step_4(tmp_path):
    """The bounded wait logs what timed out, its limit and the time waited."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, hba_rules=1, hba="hba_reload_pending"
    )
    assert "TIMEOUT: the wait for the hba reload stopped after " in output
    assert "(limit 30s)" in output
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "TIMEOUT: the wait for the hba reload stopped after " in log
    assert len([call for call in calls if " -v since=" in call]) == 1 + 30
    assert "caddy serves the maintenance page" in output
    assert not any(" up --detach --wait web" in call for call in calls)
    assert not any("Report email conversion" in line for line in output.splitlines())


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        ("hba_file_not_mounted", "PostgreSQL does not use the mounted rules"),
        ("hba_file_differs", "the mounted pg_hba.conf differs from the rendered one"),
        ("hba_file_invalid", "pg_hba.conf has errors"),
        ("ERROR:", "the hba check did not answer: ERROR:"),
    ],
)
def test_a_failed_hba_condition_stops_with_the_page_up(tmp_path, answer, why):
    """Each condition is named; the maintenance page stays up; step 4 never runs.

    Found before the reload, nothing is reloaded; found after it (the
    pending answer first), the run stops all the same.
    """
    for reloaded in (False, True):
        answers = {"hba": answer} if reloaded else {"hba_file": answer}
        calls, output, _ = run_host(
            tmp_path / str(reloaded), "upgrade", status=1, hba_rules=1, **answers
        )
        assert f"The hba check failed: {why}" in output
        assert "caddy serves the maintenance page" in output
        assert any("pg_reload_conf" in call for call in calls) is reloaded
        assert not any(" up --detach --wait web" in call for call in calls)


def test_an_unrenderable_hba_check_stops_before_reloading(tmp_path):
    """The target image must render the check; nothing is reloaded without it."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, hba_rules=1, hba_render_fail=1
    )
    assert "Could not render the hba check in" in output
    assert not any("pg_reload_conf" in call for call in calls)


def test_a_source_difference_fails_the_run_with_the_site_up(tmp_path):
    """The login, source and service are named; web keeps serving (decision 7)."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, hba_rules=1, sources_fail="worker"
    )
    assert (
        "MISMATCH: pk_stewardship_operator is allowed from 172.29.240.13 (worker)"
    ) in output
    assert "worker: database sources differ from the rendered rules" in output
    assert f"Upgraded to {TARGET}, but NOT healthy:" in output
    assert f"Failed after web started healthy: {TARGET} is serving" in output
    assert "caddy serves the maintenance page" not in output
    # The other services were still checked, and web was started.
    assert any("exec -T web pk-stewardship database-sources" in c for c in calls)
    assert any("-T migration database-sources" in c for c in calls)
    assert "web was down for" in output


def test_a_rendering_that_hangs_is_logged_and_stops_before_reloading(tmp_path):
    """Rendering the hba check runs under a time limit; its kill is logged."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, hba_rules=1, timeout="hba-check"
    )
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "TIMEOUT: rendering the hba check killed after " in log
    assert "(limit 300s)" in log
    assert "Could not render the hba check in" in output
    assert not any("pg_reload_conf" in call for call in calls)


def test_a_reload_that_hangs_is_logged_and_stops_before_step_4(tmp_path):
    """The reload runs under a time limit like every other step."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, hba_rules=1, timeout="pg_reload_conf"
    )
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "TIMEOUT: the PostgreSQL configuration reload killed after " in log
    assert "(limit 30s)" in log
    assert "Could not reload PostgreSQL's configuration" in output
    assert "caddy serves the maintenance page" in output
    assert not any(" up --detach --wait web" in call for call in calls)


@pytest.mark.parametrize(
    ("fragment", "service", "limit"),
    [
        ("exec -T worker pk-stewardship database-sources", "worker", 60),
        ("-T migration database-sources", "migration", 120),
    ],
)
def test_a_source_check_that_hangs_is_logged_and_named(
    tmp_path, fragment, service, limit
):
    """A killed check is logged and named as unfinished, never as a difference."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, hba_rules=1, timeout=fragment
    )
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert f"TIMEOUT: the source check from {service} killed after " in log
    assert f"(limit {limit}s). Web keeps serving." in log
    assert f"{service}: the source check did not finish within {limit}s" in output
    assert f"{service}: database sources differ" not in output
    assert "Failed after web started healthy" in output
    # The rest of the list was still checked.
    assert len([call for call in calls if "database-sources --config" in call]) == 3


@pytest.mark.parametrize("failure", [None, "Error response from daemon: busy"])
def test_containers_of_services_that_no_longer_run_are_removed(tmp_path, failure):
    """The idle installers of the release before (#3901): stopped by the run,
    then removed by name, so that nothing keeps the old image. What fails
    there is said, and never fails an upgrade whose site is up."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", hba_rules=1, **({"rm_fail": failure} if failure else {})
    )
    (removal,) = [i for i, call in enumerate(calls) if " rm --force " in call]
    # Only the service with a profile: web's or a stopped worker's stays.
    assert calls[removal].endswith(" rm --force migration")
    assert first(calls, "up --detach --wait worker scheduler") < removal
    assert removal < first(calls, "database-sources --config")
    assert ("could not remove the stopped containers" in output) is bool(failure)
    assert failure is None or f"    | {failure}" in output
    assert f"Upgraded to {TARGET} in" in output


def test_a_service_with_a_profile_that_runs_is_asked_where_it_runs(tmp_path):
    """One started by hand holds the address that a one-off would take."""
    running = "postgres valkey web worker scheduler mail-dispatch caddy migration"
    calls, output, _ = run_host(
        tmp_path, "upgrade", hba_rules=1, services_after=running
    )
    asked = [call for call in calls if "migration" in call and "database-sou" in call]
    assert len(asked) == 1 and " exec -T migration pk-stewardship " in asked[0]
    assert f"Upgraded to {TARGET} in" in output


def test_a_one_off_that_runs_is_not_taken_for_its_service(tmp_path):
    """`exec` cannot reach it, and would fail as a difference does."""
    calls, output, _ = run_host(tmp_path, "upgrade", hba_rules=1, oneoff_of="migration")
    first(calls, " --rm -T migration database-sources")
    assert not any(" exec -T migration" in call for call in calls)
    assert f"Upgraded to {TARGET} in" in output


def test_nothing_is_removed_when_no_service_has_a_profile(tmp_path):
    """Without a name, Compose would remove every stopped service."""
    calls, _, _ = run_host(tmp_path, "upgrade")
    assert not any(" rm --force" in call for call in calls)


def test_a_rollback_to_a_release_with_rules_reloads_and_checks_them(tmp_path):
    """A rollback whose target renders hba_file goes through the same checks."""
    calls, output, _ = run_host(tmp_path, "rollback", hba_rules=1)
    retarget = first(calls, " retarget-image ")
    assert retarget < first(calls, "SELECT pg_reload_conf()")
    assert "the rendered source rules are in force" in output
    assert len([call for call in calls if "database-sources --config" in call]) == 3
    assert f"Rolled back to {TARGET} in" in output


def test_fake_clock_local_mode_checks_the_rules_under_both_compose_files(tmp_path):
    """The reload, the check and every probe run under the faketime override."""
    calls, output, root = run_host(
        tmp_path, "upgrade", profile="local", clock="fake", hba_rules=1
    )
    override = str(root / "config" / "services" / "compose.faketime.json")
    for fragment in ("SELECT pg_reload_conf()", " -v since=", "database-sources"):
        matched = [call for call in calls if fragment in call]
        assert matched and all(override in call for call in matched), fragment
    assert "the rendered source rules are in force" in output


def test_a_service_that_is_not_running_is_not_probed(tmp_path):
    """Only running online services are probed by exec; one-shots always run."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        hba_rules=1,
        services_after="postgres valkey web scheduler mail-dispatch caddy",
    )
    assert not any("exec -T worker pk-stewardship database-sources" in c for c in calls)
    assert any("exec -T web pk-stewardship database-sources" in c for c in calls)
    assert any("-T migration database-sources" in c for c in calls)
    assert f"Upgraded to {TARGET} in" in output


# ---------------------------------------------------------------------------
# The off-site uploader's preflights (#235): the command-list probe of both
# images, the read-only password check and the subnet-overlap check, all
# before step 1 stops anything.

UPLOADER_HELP = (
    "usage: pk-stewardship {config-check,retarget-image,smoke,uploader-password-check}"
)


def before_the_stop(calls, fragment):
    """The fragment's first call comes before any service is stopped."""
    stop = next((i for i, call in enumerate(calls) if " stop " in call), len(calls))
    return first(calls, fragment) < stop


def test_both_images_are_probed_and_no_marker_means_no_uploader_checks(tmp_path):
    """Without uploader-password-check the image has no uploader: nothing runs.

    Every image lists smoke, so smoke is not the marker.
    """
    calls, output, _ = run_host(tmp_path, "upgrade")
    helps = [call for call in calls if call.endswith(" --help")]
    assert [call.split()[-2] for call in helps] == [TARGET, CURRENT]
    assert all("--network none" in call for call in helps)
    assert not any(
        "pg_authid" in call or "uploader-password-check" in call for call in calls
    )
    assert "off-site uploader" not in output


@pytest.mark.parametrize("which", ["target", "running"])
def test_an_image_that_does_not_list_its_commands_refuses_first(tmp_path, which):
    """A probe failure stops the run before anything stops."""
    image = TARGET if which == "target" else CURRENT
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, help_fail=image)
    assert "Could not list the commands of" in output
    assert not any(" stop " in call for call in calls)


def test_a_command_list_without_retarget_image_is_not_an_answer(tmp_path):
    """Output that is not a command list refuses rather than reading as none."""
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, help="Error: nope")
    assert "Could not list the commands of" in output
    assert not any(" stop " in call for call in calls)


def test_no_uploader_login_yet_needs_no_file_check(tmp_path):
    """The expand upgrade: the count is 0, step 4 creates the login."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", help=UPLOADER_HELP, uploader_logins=0, routes=""
    )
    assert "no uploader login yet" in output
    assert before_the_stop(calls, "count(*) FROM pg_authid")
    assert "default_transaction_read_only=on" in calls[first(calls, "pg_authid")]
    assert not any("uploader-password-check" in call for call in calls)


def test_an_existing_login_needs_its_file_to_match(tmp_path):
    """A row: the new image's check answers match, in its isolated container."""
    calls, output, root = run_host(
        tmp_path, "upgrade", help=UPLOADER_HELP, uploader_logins=1, routes=""
    )
    assert "the uploader's password file matches its login" in output
    check = calls[first(calls, "uploader-password-check")]
    assert check.startswith("run -i --rm --init --network none")
    assert f"source={root},target={root},readonly" in check
    assert "target=/run/operator.yaml,readonly" in check
    assert check.endswith(
        f"{TARGET} uploader-password-check --config /run/operator.yaml"
    )
    assert before_the_stop(calls, "uploader-password-check")
    # The verifier reached the check on stdin, and never the log.
    assert (
        (tmp_path / "state" / "verifier_seen").read_text().startswith("SCRAM-SHA-256$")
    )
    assert "SCRAM-SHA-256$" not in output
    assert not any(
        "SCRAM-SHA-256$" in path.read_text() for path in (tmp_path / "logs").iterdir()
    )


@pytest.mark.parametrize(
    "fake",
    [
        {"uploader_answer": "mismatch"},
        {"uploader_check_fail": "1"},
        {"uploader_answer": "matched"},
    ],
)
def test_a_missing_or_mismatched_file_refuses_before_anything_stops(tmp_path, fake):
    """Any answer but match names the lost-file recovery; nothing stops."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=1,
        help=UPLOADER_HELP,
        uploader_logins=1,
        routes="",
        **fake,
    )
    assert "uploader-lost-file-recovery" in output
    assert "Nothing was" in output
    assert not any(" stop " in call for call in calls)


def test_a_killed_password_check_is_logged_removed_and_refuses(tmp_path):
    """The 120 s limit: the kill is logged, the container removed by name."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=1,
        help=UPLOADER_HELP,
        uploader_logins=1,
        routes="",
        timeout=" uploader-password-check ",
    )
    killed = next(call for call in calls if call.startswith("timeout "))
    assert killed.startswith("timeout --kill-after=30 120 docker run ")
    name = killed.split("--name ", 1)[1].split()[0]
    assert name.endswith("-uploader-password-check")
    assert calls.index(f"kill {name}") < calls.index(f"rm --force {name}")
    assert "TIMEOUT: the off-site uploader's password check killed after " in output
    assert "(limit 120s)" in output
    assert f"one-off container {name} killed and removed (time limit)" in output
    assert "answer: none" in output
    assert not any(" stop " in call for call in calls)
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "TIMEOUT: the off-site uploader's password check killed after " in log


@pytest.mark.parametrize(
    "fake, message",
    [
        ({"uploader_query_fail": "1"}, "Could not ask the database"),
        ({"uploader_logins": "t"}, "Unexpected answer"),
        ({"uploader_logins": ""}, "Unexpected answer"),
        ({"uploader_logins": "2"}, "Unexpected answer"),
    ],
)
def test_a_failed_login_query_is_never_read_as_no_login(tmp_path, fake, message):
    """The query's own failure, or an answer other than 0 or 1, refuses."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, help=UPLOADER_HELP, routes="", **fake
    )
    assert message in output
    assert not any(" stop " in call for call in calls)
    assert not any("uploader-password-check" in call for call in calls)


def test_only_the_new_image_decides_the_password_check(tmp_path):
    """A running image with the uploader and a new one without: no check."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        help_running=UPLOADER_HELP,
        running_image=CURRENT,
    )
    assert "the running image has the off-site uploader" in output
    assert not any("pg_authid" in call for call in calls)


def test_the_uploaders_subnet_is_checked_against_networks_and_routes(tmp_path):
    """Slice 5 of the default offline block, before anything stops."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        help=UPLOADER_HELP,
        subnets="bridge 172.17.0.0/16\nstewardship_offline-bootstrap 172.29.242.0/28",
        routes="default via 10.0.0.1 dev eth0\n172.17.0.0/16 dev docker0 scope link",
    )
    assert "172.29.242.80/28 overlaps no Docker network or host route" in output
    assert before_the_stop(calls, "network ls --quiet --no-trunc")
    assert before_the_stop(calls, "ip -4 route show")


@pytest.mark.parametrize(
    "fake, named",
    [
        ({"subnets": "vpn 172.29.242.64/26", "routes": ""}, "Docker network vpn"),
        ({"subnets": "", "routes": "172.16.0.0/12 via 10.0.0.1"}, "host route 172.16"),
        ({"subnets": "", "routes": "172.29.242.90 via 10.0.0.1"}, "host route 172.29"),
        (
            {"subnets": "", "routes": "blackhole 172.29.242.80/28"},
            "host route 172.29.242.80/28",
        ),
    ],
)
def test_an_overlapping_network_or_route_refuses_before_anything_stops(
    tmp_path, fake, named
):
    """It names what overlaps; the remedy is to move that, not the setting.

    retarget-image refuses any change to runtime_network.offline on an
    existing deployment, so the message must not send the operator there.
    """
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, help=UPLOADER_HELP, **fake
    )
    assert named in output
    assert "Move or remove the" in output
    assert "conflicting network or route" in output
    assert "Do not change" in output
    assert "Choose another" not in output
    assert "Nothing was stopped or changed" in output
    assert not any(" stop " in call for call in calls)


def test_a_chosen_offline_block_moves_the_uploaders_slice(tmp_path):
    """The /28 follows runtime_network.offline from the rendered documents."""

    def prepare(root):
        """Render a non-default offline block, as the record would carry it."""
        web = root / "config" / "services" / "web.yaml"
        document = json.loads(web.read_text())
        document["deployment"]["runtime_network"] = {"offline": "10.44.7.0/25"}
        web.write_text(json.dumps(document))

    _, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=1,
        prepare=prepare,
        help=UPLOADER_HELP,
        subnets="",
        routes="10.44.7.80/28 dev eth9",
    )
    assert "10.44.7.80/28 (slice 5 of runtime_network.offline" in output


def test_the_uploaders_existing_network_needs_no_overlap_check(tmp_path):
    """Its own bridge route would overlap itself; Docker already made it."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        help=UPLOADER_HELP,
        uploader_network="172.29.242.80/28",
        routes="172.29.242.80/28 dev br-1234 scope link",
    )
    assert "the uploader's network 172.29.242.80/28 already exists" in output
    assert not any(call.startswith("ip ") for call in calls)


# ---------------------------------------------------------------------------
# The off-site uploader's copy (#235, E2): step 1 keyed on the running
# image's `upload` command and the running topology's service, the host's
# copy lock for the offline work, and the expand rollback's cron preflight.

COPY_HELP = (
    "usage: pk-stewardship {config-check,retarget-image,smoke,upload,"
    "uploader-password-check}"
)
STEP_1_DIGEST = "f" * 64


def split_topology(root):
    """The running Compose file has the backup-uploader service (expand)."""
    compose = root / "config" / "services" / "compose.json"
    document = json.loads(compose.read_text())
    document["services"]["backup-uploader"] = {
        "profiles": ["backup-uploader"],
        "command": ["upload", "--config", "x"],
    }
    compose.write_text(json.dumps(document))


def copied_by_uploader(tmp_path, *, status=0, profile=None, **fake):
    """Upgrade from a running image with `upload` on a split topology."""
    return run_host(
        tmp_path,
        "upgrade",
        status=status,
        profile=profile,
        prepare=split_topology,
        help_running=COPY_HELP,
        running_image=LOCAL_CURRENT if profile == "local" else CURRENT,
        routes="",
        **fake,
    )


def test_step_1_runs_the_uploader_for_the_step_1_set(tmp_path):
    """It waits for a running copy and names the backup line's digest.

    The backup's own copy reporting busy (the uploader held the lock) does
    not abandon: the uploader's answer about the row decides.
    """
    calls, output, _ = copied_by_uploader(tmp_path, offsite="busy")
    upload = calls[first(calls, " backup-uploader upload ")]
    assert upload.endswith("--wait-lock 1800 --require-digest " + STEP_1_DIGEST), upload
    assert (
        "--config " + str(tmp_path / "root/config/services/backup-uploader.yaml")
        in upload
    )
    assert first(calls, "backup-worker") < first(calls, " backup-uploader upload ")
    assert first(calls, " backup-uploader upload ") < first(calls, " stop web")
    assert f"Upgraded to {TARGET} in" in output
    log = (tmp_path / "logs" / "stewardship-backup.log").read_text()
    assert '"required_copy": "uploaded"' in log


def test_the_reused_backup_of_a_users_resume_is_the_one_copied(tmp_path):
    """A repeated users upgrade copies the earlier run's backup (#952).

    The repeat's backup line reports the reused backup instead of a new
    one; the uploader is asked for that set's digest.
    """
    run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        env=USERS,
        base_fail=True,
        help=COPY_HELP,
        routes="",
    )
    split_topology(tmp_path / "root")
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        schema_change="1",
        env=USERS,
        again=True,
        help=COPY_HELP,
        routes="",
    )
    assert "REUSED BACKUP" in output
    upload = calls[first(calls, " backup-uploader upload ")]
    assert upload.endswith("--require-digest " + "e" * 64)
    assert f"Upgraded to {TARGET} in" in output


@pytest.mark.parametrize(
    "answer", [None, '{"state": "schema"}'], ids=["copied", "schema refused"]
)
def test_a_repeat_finishes_a_migration_chain_that_stopped_partway(tmp_path, answer):
    """A release's migrations stopped after the retarget; the repeat (#3191).

    The first run leaves the maintenance page up with part of the chain
    applied. The repeat finds web down, backs up on that schema and has the
    uploader copy the new set (its --require-digest pass admits what the
    backup admits), then migrates the rest; nothing starts before that.
    Should the uploader still refuse the schema (a migration outside what
    the backup admits), the repeat abandons with the page up and nothing
    started, as before.
    """
    run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=1,
        schema_change="1",
        migrate_partway=True,
        help=COPY_HELP,
        routes="",
    )
    assert (tmp_path / "state" / "chain_pending").exists()
    # The fake retarget rewrote the Compose file; give it the uploader back.
    split_topology(tmp_path / "root")
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        noop="f",
        status=0 if answer is None else 1,
        schema_change="1",
        again=True,
        help=COPY_HELP,
        routes="",
        **({} if answer is None else {"upload": answer}),
    )
    assert "web is not running: repeating a run" in output
    assert "(same digest: re-running the upgrade)" in output
    upload = first(calls, " backup-uploader upload ")
    assert first(calls, "backup-worker") < upload
    assert calls[upload].endswith("--require-digest " + STEP_1_DIGEST)
    migrations = [
        i for i, call in enumerate(calls) if call.endswith("--rm -T migration")
    ]
    assert not (tmp_path / "state" / "refused").exists()
    if answer is None:
        assert upload < migrations[0] < first(calls, " up --detach ")
        assert not (tmp_path / "state" / "chain_pending").exists()
        assert f"Upgraded to {TARGET} in" in output
    else:
        assert migrations == []
        assert not any(" up --detach " in call for call in calls)
        assert (
            "did not complete with its off-host copy; abandoning the upgrade" in output
        )
        assert "caddy serves the maintenance page" in output
        assert "restarting the background services" not in output


@pytest.mark.parametrize(
    "answer, message",
    [
        ('{"required_copy": "not_uploaded", "sets": 0, "state": "failed"}', None),
        ('{"state": "busy"}', "An off-site copy is still running"),
        ("ERROR: off-site upload refused or incomplete", None),
    ],
)
def test_a_step_1_copy_without_the_row_abandons_before_web_stops(
    tmp_path, answer, message
):
    """Anything but an uploaded row for the digest abandons the upgrade."""
    calls, output, _ = copied_by_uploader(tmp_path, status=1, upload=answer)
    assert "did not complete with its off-host copy; abandoning the upgrade" in output
    if message:
        assert message in output
    assert "restarting the background services" in output
    assert not any(" stop web" in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)


def test_a_failed_uploader_run_abandons_and_shows_its_output(tmp_path):
    """A refusal (exit 2) is a failure, its output shown less any values."""
    calls, output, _ = copied_by_uploader(tmp_path, status=1, upload_fail=1)
    assert "FAILED: the off-site uploader exited with status 2" in output
    assert not any(" stop web" in call for call in calls)


def test_an_uploader_killed_at_its_limit_is_logged_and_abandons(tmp_path):
    """The one-off's limit is the lock wait, the copy budget and a margin."""
    calls, output, _ = copied_by_uploader(
        tmp_path, status=1, timeout=" backup-uploader upload "
    )
    killed = next(call for call in calls if call.startswith("timeout "))
    assert killed.startswith(f"timeout --kill-after=30 {1800 + 4 * 3600 + 600} ")
    assert "TIMEOUT: the off-site uploader killed after" in output
    assert not any(" stop web" in call for call in calls)


def test_local_accepts_an_uploader_that_is_not_configured(tmp_path):
    """LOCAL has no off-host target, as for the backup's own line."""
    _, output, _ = copied_by_uploader(
        tmp_path,
        profile="local",
        upload='{"required_copy": "not_configured", "state": "not_configured"}',
    )
    assert "Upgraded to" in output
    _, output, _ = copied_by_uploader(
        tmp_path / "production",
        status=1,
        upload='{"required_copy": "not_configured", "state": "not_configured"}',
    )
    assert "abandoning the upgrade" in output


@pytest.mark.parametrize("case", ["no_upload_command", "no_service"])
def test_without_both_keys_step_1_keeps_the_backup_lines_rule(tmp_path, case):
    """An image between the expand parts, or a pre-split topology: no uploader."""
    fake = {"help_running": UPLOADER_HELP if case == "no_upload_command" else COPY_HELP}
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        prepare=split_topology if case == "no_upload_command" else None,
        running_image=CURRENT,
        routes="",
        **fake,
    )
    assert not any(" backup-uploader upload " in call for call in calls)
    assert f"Upgraded to {TARGET} in" in output
    _, output, _ = run_host(
        tmp_path / "busy",
        "upgrade",
        status=1,
        prepare=split_topology if case == "no_upload_command" else None,
        running_image=CURRENT,
        routes="",
        offsite="busy",
        **fake,
    )
    assert "abandoning the upgrade" in output


def flock_calls(tmp_path):
    """The flock stand-in's recorded calls, one per line, but for a run by
    hand's first question, whether another run goes on (`other_run`)."""
    path = tmp_path / "state" / "flock"
    calls = path.read_text().splitlines() if path.exists() else []
    return [call for call in calls if call != "-n -s -E 75 11"]


def assert_lock_waits(calls, limit):
    """The upgrade lock on the configuration directory (#3622), then the
    copy lock on the backups directory alone (since the contract release,
    #235), each bounded, then the startup interlock tested without waiting,
    on the descriptor the host half opened (10), never by name."""
    expected = [f"-E 75 -w {limit} 8", f"-E 75 -w {limit} 9"]
    assert calls == [*expected, "-n -E 75 10"], calls


def test_the_host_holds_the_copy_lock_for_the_offline_work(tmp_path):
    """The directory lock, bounded, after step 1's copy; nothing written there."""
    calls, output, root = run_host(tmp_path, "upgrade")
    assert_lock_waits(flock_calls(tmp_path), 1800)
    assert "1. Holding the off-site copy lock for the offline work" in output
    assert output.index("Holding the off-site copy lock") < output.index(
        "2. Stopping web"
    )
    # The expand release's legacy lock file is neither created nor locked.
    assert list((root / "backups").iterdir()) == []
    assert not (tmp_path / "state" / "chown").exists()


def test_a_leftover_legacy_lock_file_is_left_alone(tmp_path):
    """A leftover .offsite-copy.lock is never opened, replaced or removed."""

    def prepare(root):
        (root / "backups" / ".offsite-copy.lock").write_text("kept")

    _, _, root = run_host(tmp_path, "upgrade", prepare=prepare)
    assert (root / "backups" / ".offsite-copy.lock").read_text() == "kept"
    assert_lock_waits(flock_calls(tmp_path), 1800)


@pytest.mark.parametrize("plant", ["link", "file"])
def test_a_planted_backups_directory_refuses_before_web_stops(tmp_path, plant):
    """A link or a file at the backups name is never opened or locked."""

    def prepare(root):
        backups = root / "backups"
        backups.rmdir()
        if plant == "link":
            (root / "elsewhere").mkdir()
            backups.symlink_to(root / "elsewhere")
        else:
            backups.write_text("")

    calls, output, _ = run_host(tmp_path, "upgrade", status=1, prepare=prepare)
    assert "is not a directory" in output
    assert "abandoning the upgrade" in output
    assert not any(" stop web" in call for call in calls)
    # Only the upgrade lock (#3622), taken before the copy, was taken.
    assert flock_calls(tmp_path) == ["-E 75 -w 1800 8"]


def test_an_expired_copy_lock_wait_is_logged_and_abandons(tmp_path):
    """A copy started since step 1 and still running: no web stop."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, flock_fail=75, flock_fail_on=" 9"
    )
    assert "TIMEOUT: waiting for the off-site copy lock on" in output
    assert "(limit 1800s)" in output
    assert "holds the copy lock; abandoning the upgrade" in output
    assert "restarting the background services" in output
    assert not any(" stop web" in call for call in calls)
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "TIMEOUT: waiting for the off-site copy lock" in log


def test_a_failed_copy_lock_call_is_not_logged_as_a_timeout(tmp_path):
    """Only flock's 75 is an expired wait; another failure says it failed."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, flock_fail=1, flock_fail_on=" 9"
    )
    assert "FAILED: flock on the off-site copy lock on" in output
    assert "exited with status 1" in output
    assert "TIMEOUT" not in output
    assert "abandoning the upgrade" in output
    assert not any(" stop web" in call for call in calls)


# The upgrade lock and the startup interlock's test (#3622): a backup that
# cron starts after step 1's must not hold the interlock when the retarget,
# which refuses at once past the point of no return, takes it. The backup's
# side is in test_backup.py.


def test_the_upgrade_lock_is_held_from_the_backup_to_the_end(tmp_path):
    """Taken once step 1's backup has ended (it takes the lock too) and before
    its off-site copy, on descriptor 8, which no one-off inherits; the
    interlock is tested after web stops, last before the retarget."""
    calls, output, _ = run_host(tmp_path, "upgrade")
    assert_lock_waits(flock_calls(tmp_path), 1800)
    order = [
        "1. Backup (required) and its off-host copy",
        "1. Holding the upgrade lock: no backup starts until this run ends",
        "1. Holding the off-site copy lock for the offline work",
        "2. Stopping web",
        "2. Checking that nothing holds the startup interlock",
        "3. Retargeting the image",
    ]
    assert [output.index(step) for step in order] == sorted(
        output.index(step) for step in order
    )
    assert any(" run --name " in call for call in calls)
    assert not (tmp_path / "state" / "held-fds").exists()


def assert_abandoned_at_the_upgrade_lock(calls, output, tmp_path):
    """Abandoned at the upgrade lock: the background services started again,
    web never stopped, the copy lock never taken."""
    assert "restarting the background services" in output
    assert not any(" stop web" in call for call in calls)
    assert not any(call.endswith(" 9") for call in flock_calls(tmp_path))


def test_a_backup_still_running_at_the_upgrade_lock_abandons_before_web_stops(
    tmp_path,
):
    """One that began during step 1's and outlives the wait (the copy's,
    within the shared window under the updater): logged as a timeout, and
    only this says a backup still runs."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, flock_fail=75, flock_fail_on=" 8"
    )
    assert "TIMEOUT: waiting for the upgrade lock on" in output
    assert "(limit 1800s)" in output
    assert "still runs; abandoning the upgrade" in output
    assert "Could not take the upgrade lock" not in output
    assert_abandoned_at_the_upgrade_lock(calls, output, tmp_path)


def test_a_failed_upgrade_lock_call_does_not_blame_a_backup(tmp_path):
    """Only flock's 75 is an expired wait; another failure says it failed,
    and the run says it could not take the lock, not that a backup runs."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, flock_fail=1, flock_fail_on=" 8"
    )
    assert "FAILED: flock on the upgrade lock on" in output
    assert "exited with status 1" in output
    assert "TIMEOUT" not in output
    assert "Could not take the upgrade lock; abandoning the upgrade" in output
    assert "still runs" not in output
    assert_abandoned_at_the_upgrade_lock(calls, output, tmp_path)


@pytest.mark.parametrize("plant", ["link", "file"])
def test_a_planted_configuration_directory_is_never_locked(tmp_path, plant):
    """A link or a file at web.yaml's configuration directory: refused before
    web stops, never opened or locked, and no backup blamed."""

    def prepare(root):
        planted = root / "planted"
        if plant == "link":
            planted.symlink_to(root / "config")
        else:
            planted.write_text("")
        web = root / "config" / "services" / "web.yaml"
        document = json.loads(web.read_text())
        document["deployment"]["paths"]["config"] = str(planted)
        web.write_text(json.dumps(document))

    calls, output, _ = run_host(tmp_path, "upgrade", status=1, prepare=prepare)
    assert "is not a directory" in output
    assert "Could not take the upgrade lock; abandoning the upgrade" in output
    assert "still runs" not in output
    assert flock_calls(tmp_path) == []
    assert_abandoned_at_the_upgrade_lock(calls, output, tmp_path)


@pytest.mark.parametrize("status", [75, 1])
def test_a_held_interlock_abandons_before_the_retarget(tmp_path, status):
    """A one-off of an older release, or a person's, holding the interlock
    after web stopped: nothing retargeted, everything started again, rather
    than the retarget's refusal leaving the site down."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, flock_fail=status, flock_fail_on=" 10"
    )
    if status == 75:
        assert "Something still holds the startup interlock" in output
        assert "Find it with: sudo fuser -v " in output
    else:
        assert "FAILED: flock on the startup interlock" in output
        assert "fuser" not in output
    assert "nothing was retargeted" in output
    assert "Failed with web stopped but nothing retargeted" in output
    assert any(" stop web" in call for call in calls)
    assert not any("retarget-image" in call for call in calls)


@pytest.mark.parametrize("plant", ["link", "directory", "missing"])
def test_a_planted_interlock_is_never_locked(tmp_path, plant):
    """A link, a directory or nothing at the interlock's name: refused before
    the retarget, never opened or made."""

    def prepare(root):
        interlock = root / "run" / "startup.lock"
        interlock.unlink()
        if plant == "link":
            (root / "elsewhere").write_text("")
            interlock.symlink_to(root / "elsewhere")
        elif plant == "directory":
            interlock.mkdir()

    calls, output, root = run_host(tmp_path, "upgrade", status=1, prepare=prepare)
    assert "is not a plain file; nothing was retargeted" in output
    assert not any("retarget-image" in call for call in calls)
    assert not any(call.endswith(" 10") for call in flock_calls(tmp_path))
    assert plant != "missing" or not (root / "run" / "startup.lock").exists()


@pytest.mark.parametrize(
    ("name", "word"), [("config", "configuration"), ("run", "run")]
)
def test_a_document_without_the_lock_paths_refuses_before_web_stops(
    tmp_path, name, word
):
    """web.yaml must name both directories; read before web stops."""

    def prepare(root):
        web = root / "config" / "services" / "web.yaml"
        document = json.loads(web.read_text())
        del document["deployment"]["paths"][name]
        web.write_text(json.dumps(document))

    calls, output, _ = run_host(tmp_path, "upgrade", status=1, prepare=prepare)
    assert f"Could not read the {word} directory from" in output
    assert "abandoning the upgrade" in output
    assert not any(" stop web" in call for call in calls)
    assert flock_calls(tmp_path) == []


def test_one_off_containers_do_not_inherit_the_copy_lock(tmp_path):
    """A client left by a killed run cannot keep the lock (#235, B-L4)."""
    calls, _, _ = run_host(tmp_path, "upgrade")
    assert flock_calls(tmp_path) and any(" run --name " in call for call in calls)
    assert not (tmp_path / "state" / "held-fds").exists()


def test_flock_is_checked_before_step_1():
    """A host without util-linux flock refuses before the backup (#235, B-L3)."""
    script = HOST.read_text()
    preflight = script.index("flock is not installed (util-linux); refusing.")
    line = script[script.rindex("\n", 0, preflight) + 1 : preflight]
    assert line.startswith("command -v flock >/dev/null || ")
    assert preflight > script.index("# END off-site copy lock (#235).")
    assert preflight < script.index('step "1. ')


def test_a_rollback_holds_the_copy_lock_too(tmp_path):
    """Every offline phase holds it, whichever direction."""
    run_host(tmp_path, "rollback")
    assert_lock_waits(flock_calls(tmp_path), 1800)


# The uploader's command as the runbook gives it, and with docker by path,
# its `upload` command and a redirection. A user crontab's line has no user
# field; /etc/crontab's and cron.d's have one.
UPLOADER_COMMANDS = {
    "compose": (
        "docker compose -f /opt/parishkit/config/services/"
        "compose.json -p stewardship run --rm -T backup-uploader"
    ),
    "path": (
        "/usr/bin/docker compose -p stewardship run --rm -T backup-uploader "
        "upload >>/var/log/up 2>&1"
    ),
}
UPLOADER_LINE = "*/5 * * * * " + UPLOADER_COMMANDS["compose"]


@pytest.mark.parametrize("form", sorted(UPLOADER_COMMANDS))
@pytest.mark.parametrize("where", ["crontab", "system", "cron.d"])
def test_an_image_without_upload_refuses_while_the_uploader_line_is_installed(
    tmp_path, where, form
):
    """The expand rollback's preflight, through the shared crontab block."""
    user = "" if where == "crontab" else "root "
    line = f"*/5 * * * * {user}{UPLOADER_COMMANDS[form]}"
    fake = {}
    if where == "crontab":
        fake["crontab"] = line
    else:

        def install(root):
            if where == "system":
                (tmp_path / "crontab").write_text(line + "\n")
            else:
                (tmp_path / "cron.d").mkdir()
                (tmp_path / "cron.d" / "stewardship").write_text(line + "\n")

        fake["prepare"] = install
    calls, output, _ = run_host(tmp_path, "rollback", status=1, **fake)
    assert "has no off-site uploader, but this host's cron still runs it" in output
    assert f"    | {line}" in output
    assert "#rolling-back-the-expand-release" in output
    assert "Nothing was stopped or changed" in output
    assert not any(" stop " in call for call in calls)


def test_a_commented_uploader_line_or_an_image_with_upload_passes(tmp_path):
    """Only an uncommented line refuses, and only for an image without upload."""
    _, output, _ = run_host(tmp_path, "rollback", crontab="# " + UPLOADER_LINE)
    assert "Rolled back to" in output
    _, output, _ = run_host(
        tmp_path / "with-upload",
        "upgrade",
        crontab=UPLOADER_LINE,
        help=COPY_HELP,
        uploader_logins=0,
        routes="",
    )
    assert f"Upgraded to {TARGET} in" in output


def test_another_backup_line_is_not_the_uploaders(tmp_path):
    """The backup's own cron line names backup-worker, not the uploader."""
    line = UPLOADER_LINE.replace("backup-uploader", "backup-worker")
    _, output, _ = run_host(tmp_path, "rollback", crontab=line)
    assert "Rolled back to" in output


# The contract release's route-out preflight (#235, operations specification,
# "No route out"): keyed on the new image listing egress-probe, before
# anything stops; Production refuses, LOCAL only reports.

CONTRACT_HELP = (
    "usage: pk-stewardship {config-check,retarget-image,smoke,upload,egress-probe}"
)


def contract(tmp_path, *, status=0, profile=None, **fake):
    """Run an upgrade to a contract image whose host meets every condition."""
    values = {"help": CONTRACT_HELP, "crontab": UPLOADER_LINE, **fake}
    return run_host(tmp_path, "upgrade", status=status, profile=profile, **values)


def test_the_contract_preflight_probes_the_backup_network_first(tmp_path):
    """Every condition met: the probe runs from the backup network, then the run."""
    calls, output, _ = contract(tmp_path)
    assert f"Upgraded to {TARGET} in" in output
    assert before_the_stop(calls, " egress-probe --gateway ")
    probe = (tmp_path / "state" / "probe").read_text().split()
    assert probe[probe.index("--network") + 1] == "stewardship_offline-backup-worker"
    for option, value in (
        ("--gateway", "172.29.242.65"),
        ("--google-address", "142.250.1.95"),
        ("--listen", "tcp:22,tcp:443,tcp:80,tcp:9999,udp:68"),
        ("--engine-version", "27.3.1"),
        ("--user", "10001:10001"),
    ):
        assert probe[probe.index(option) + 1] == value
    assert {"--read-only", "--cap-drop", "--rm"} <= set(probe)
    assert "iptables -w 5 -S INPUT" in calls
    assert (
        "systemctl is-enabled --quiet stewardship-offline-input-drop.service" in calls
    )
    assert "ahead of any rule that could admit them" in output
    assert "the backup worker's network reaches nothing outside" in output
    log = (tmp_path / "logs" / "stewardship-backup.log").read_text()
    assert "egress probe: " in log and '"closed": true' in log


def test_an_image_without_egress_probe_runs_no_route_out_check(tmp_path):
    """The expand release and earlier: no probe, no firewall or version question."""
    calls, _, _ = run_host(tmp_path, "upgrade", help=COPY_HELP, routes="")
    assert not any(
        "egress-probe" in call
        or call.startswith("iptables")
        or "Server.Version" in call
        or "compose version" in call
        for call in calls
    )


@pytest.mark.parametrize(
    ("fake", "message"),
    [
        (
            {"help_running": UPLOADER_HELP, "running_image": CURRENT},
            "has no off-site uploader: deploy the expand release",
        ),
        ({"crontab": "# " + UPLOADER_LINE}, "runs no off-site uploader line"),
        ({"crontab": ""}, "runs no off-site uploader line"),
        ({"engine": "24.0.7"}, "Docker Engine '24.0.7' will not do: 26.0.0 or later"),
        ({"engine": "25.0.4"}, "Docker Engine '25.0.4' will not do"),
        ({"engine": "23.0.10"}, "Docker Engine '23.0.10' will not do"),
        # It has the fix, but not the health checks' start_interval (#3560).
        (
            {"engine": "23.0.11"},
            "Docker Engine '23.0.11' will not do: 26.0.0 or later is needed (or "
            "25.0.5 or a later 25), not a pre-release. An older one cannot start the "
            "site, or lets a container that should have no internet access send data "
            "out (CVE-2024-29018). Upgrade it, with the Administrator's approval "
            "(docs/guides/stewardship-backup-runbook.md#upgrading-docker-engine).",
        ),
        ({"engine": "23.1.0"}, "Docker Engine '23.1.0' will not do"),
        ({"engine": "20.10.24+dfsg1"}, "Docker Engine '20.10.24+dfsg1' will not do"),
        ({"engine": "26.0.0-rc2"}, "Docker Engine '26.0.0-rc2' will not do"),
        ({"engine": "26.1.0-RC1"}, "Docker Engine '26.1.0-RC1' will not do"),
        ({"engine": "27.0.0-beta.1"}, "Docker Engine '27.0.0-beta.1' will not do"),
        ({"engine": "25.0.5~rc1"}, "Docker Engine '25.0.5~rc1' will not do"),
        ({"engine": "27.0.0~beta"}, "Docker Engine '27.0.0~beta' will not do"),
        ({"engine": "not a version"}, "Docker Engine 'not a version' will not do"),
        ({"engine_fail": "1"}, "Docker Engine 'unknown' will not do"),
        # It reads the health checks' start_interval but drops it (#3572).
        (
            {"compose_version": "2.23.3"},
            "Docker Compose '2.23.3' will not do: 2.24.0 or later is needed. With an "
            "older one each service takes a minute to count as healthy, so the "
            "upgrade's downtime is much longer. Upgrade it, with the Administrator's "
            "approval "
            "(docs/guides/stewardship-backup-runbook.md#upgrading-docker-engine).",
        ),
        (
            {"compose_version": "v2.20.2+ds1-0ubuntu1"},
            "Docker Compose 'v2.20.2+ds1-0ubuntu1' will not do",
        ),
        ({"compose_version": "1.29.2"}, "Docker Compose '1.29.2' will not do"),
        ({"compose_version": "2.24"}, "Docker Compose '2.24' will not do"),
        ({"compose_version": "dev"}, "Docker Compose 'dev' will not do"),
        ({"compose_version_fail": "1"}, "Docker Compose 'unknown' will not do"),
        (
            {"input": "-P INPUT ACCEPT\n-A INPUT -i lo -j ACCEPT"},
            "The host has no INPUT drop for the one-shot networks (172.29.242.0/24)",
        ),
        (
            {
                "input": INPUT_CHAIN.replace(
                    "-A INPUT -s 172.29.242.0/24 -j DROP\n", ""
                )
                + "\n-A INPUT -s 172.29.242.0/24 -j DROP"
            },
            "comes after a rule that could admit them: "
            "-A INPUT -j ufw-before-logging-input;-A INPUT -j ufw-before-input",
        ),
        (
            {"input": "-A INPUT -s 172.29.0.0/16 -j ACCEPT\n" + INPUT_CHAIN},
            "admit them: -A INPUT -s 172.29.0.0/16 -j ACCEPT. Put it first",
        ),
        ({"iptables_fail": "1"}, "Could not list the host's INPUT chain"),
        ({"unit_disabled": "1"}, "is not persisted"),
        ({"unit": runbook_unit("172.29.243.0/24")}, "is not persisted"),
        (
            {"unit": runbook_unit().replace("ExecStart=", "#ExecStart=")},
            "is not persisted",
        ),
        ({"probe_internal": "false"}, "Could not read the backup worker's internal"),
        ({"probe_gateway": ""}, "Could not read the backup worker's internal"),
        ({"no_google": "1"}, "could not resolve www.googleapis.com"),
        ({"ss_fail": "1"}, "Could not list the host's listening ports"),
        (
            {
                "probe": '{"closed": false, "reached": ["172.29.242.65:443 (gw)"]}',
                "probe_rc": "3",
            },
            "The egress probe reached 172.29.242.65:443 (gw) from",
        ),
        ({"probe": "", "probe_rc": "2"}, "The egress probe did not answer (exit 2)"),
        ({"probe": '{"closed": false}', "probe_rc": "0"}, "The egress probe reached"),
        ({"probe": "garbage", "probe_rc": "0"}, "The egress probe did not answer"),
    ],
)
def test_production_refuses_the_contract_before_anything_stops(tmp_path, fake, message):
    """Each missing condition, and each failure to ask, refuses on Production."""
    calls, output, _ = contract(tmp_path, status=1, **fake)
    assert message in output
    assert "Nothing was stopped or changed; refusing." in output
    assert not any(" stop " in call for call in calls)


def test_an_expired_probe_is_killed_logged_and_refuses(tmp_path):
    """A probe past its limit: what, the limit and the elapsed time are logged."""
    calls, output, _ = contract(tmp_path, status=1, timeout=" egress-probe ")
    assert "TIMEOUT: the egress probe killed after" in output
    assert "(limit 120s)" in output
    assert "The egress probe did not answer (exit 124)" in output
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "TIMEOUT: the egress probe killed after" in log
    assert not any(" stop " in call for call in calls)


@pytest.mark.parametrize(
    "engine", ["26.0.0", "25.0.5", "25.0.10", "28.1.1+dfsg1", "29.8.1"]
)
def test_every_fixed_engine_passes(tmp_path, engine):
    """The floor (CVE-2024-29018, #3560): 26.0.0 or later, or a 25 from 25.0.5."""
    _, output, _ = contract(tmp_path, engine=engine)
    assert f"Docker Engine {engine} has the embedded-DNS fix" in output


@pytest.mark.parametrize(
    "version",
    # The floor, the forms distributions print, and a pre-release.
    ["2.24.0", "v2.24.0", "2.37.1+ds1-0ubuntu2~24.04.1", "5.8.1", "2.24.0-rc1"],
)
def test_every_new_enough_compose_passes(tmp_path, version):
    """The floor (#3572): 2.24.0 or later, whatever suffix follows."""
    _, output, _ = contract(tmp_path, compose_version=version)
    assert f"    Docker Compose {version} is new enough for the services'" in output


def test_local_mode_only_reports_the_contract_checks(tmp_path):
    """pk-local has no off-site target or host firewall rule: report, continue."""
    _, output, _ = contract(
        tmp_path,
        profile="local",
        crontab="",
        compose_version="2.23.3",
        input="",
        probe='{"closed": false, "reached": ["172.29.242.65:22 (gateway)"]}',
        probe_rc="3",
    )
    assert "runs no off-site uploader line" in output
    assert "Docker Compose '2.23.3' will not do" in output
    assert "no INPUT drop for the one-shot networks" in output
    assert "The egress probe reached 172.29.242.65:22 (gateway)" in output
    assert "LOCAL: the checks above only report here; continuing" in output
    assert "Upgraded to " in output


@pytest.mark.parametrize(
    "chain",
    [
        # Rules that cannot admit the block may come first.
        "-A INPUT -i lo -j ACCEPT\n-A INPUT -s 10.0.0.0/8 -j ACCEPT\n"
        "-A INPUT -s 172.29.243.0/24 -j ACCEPT\n-A INPUT -p udp -j REJECT\n"
        '-A INPUT -m comment --comment "count"\n' + INPUT_CHAIN,
    ],
)
def test_rules_that_cannot_admit_the_block_may_precede_the_drop(tmp_path, chain):
    """Loopback, disjoint sources, drops and counters ahead of the drop: accepted."""
    _, output, _ = contract(tmp_path, input=chain)
    assert "ahead of any rule that could admit them" in output


@pytest.mark.parametrize(
    "earlier",
    [
        "-A INPUT -s 172.29.242.72/29 -j ACCEPT",
        "-A INPUT ! -s 10.0.0.0/8 -j ACCEPT",
        "-A INPUT ! -i lo -j ACCEPT",
        '-A INPUT -m comment --comment "-i lo" -j ACCEPT',
        "-A INPUT -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT",
        "-A INPUT -j RETURN",
    ],
)
def test_a_rule_that_could_admit_the_block_ahead_of_the_drop_refuses(tmp_path, earlier):
    """An overlapping, negated or unknown match ahead of the drop refuses."""
    _, output, _ = contract(tmp_path, status=1, input=earlier + "\n" + INPUT_CHAIN)
    assert f"comes after a rule that could admit them: {earlier}." in output


@pytest.mark.parametrize(
    ("fragment", "what", "message"),
    [
        (
            "Server.Version",
            "asking Docker Engine for its version",
            "Docker Engine 'unknown' will not do",
        ),
        (
            "compose version",
            "asking Docker Compose for its version",
            "Docker Compose 'unknown' will not do",
        ),
        (
            "-S INPUT",
            "listing the host's INPUT chain",
            "Could not list the host's INPUT",
        ),
        ("is-enabled", "asking systemd whether", "is not persisted"),
        (" cat stewardship-offline", "reading stewardship-offline", "is not persisted"),
        (
            "{{.Internal}}",
            "inspecting stewardship_offline",
            "Could not read the backup",
        ),
        ("{{.Gateway}}", "reading the gateway of", "Could not read the backup"),
        ("ahostsv4", "resolving www.googleapis.com", "could not resolve"),
        (
            "ss -Htlnu",
            "listing the host's listening ports",
            "Could not list the host's",
        ),
    ],
)
def test_every_host_question_is_bounded_and_its_kill_logged(
    tmp_path, fragment, what, message
):
    """A preflight question past its limit: logged (what, limit, elapsed), refused."""
    _, output, _ = contract(tmp_path, status=1, timeout=fragment)
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert re.search(
        f"TIMEOUT: {re.escape(what)}.* killed after [0-9]+s \\(limit 30s\\)", log
    )
    assert message in output


def test_the_probes_error_output_is_kept_in_the_log(tmp_path):
    """A refused argument's message reaches the log, not only its exit status."""
    _, output, _ = contract(
        tmp_path,
        status=1,
        probe="",
        probe_rc="2",
        probe_err="ERROR: egress-probe --listen takes tcp:PORT and udp:PORT items.",
    )
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert "    | ERROR: egress-probe --listen takes tcp:PORT" in log
    assert "The egress probe did not answer (exit 2)" in output


def test_caddys_published_ports_are_probed_without_a_listener(tmp_path):
    """No userland proxy: 80 and 443 have no `ss` line but are probed anyway."""
    contract(
        tmp_path, ss="tcp   LISTEN 0      4096         0.0.0.0:22         0.0.0.0:*"
    )
    probe = (tmp_path / "state" / "probe").read_text().split()
    assert probe[probe.index("--listen") + 1] == "tcp:22,tcp:443,tcp:80"


@pytest.mark.parametrize(
    "line",
    [
        # Mentions of the name that do not run the uploader (review B M1).
        "*/5 * * * * /usr/local/sbin/pk-backup-uploader",
        "*/5 * * * * /usr/local/bin/backup.sh # backup-uploader off",
        "*/5 * * * * docker compose -p other run --rm -T backup-worker",
        "*/5 * * * * cd /opt && " + UPLOADER_COMMANDS["compose"],
        "*/5 * * * * docker compose run --entrypoint sh backup-uploader",
    ],
)
def test_the_contract_refuses_a_line_that_only_names_the_uploader(tmp_path, line):
    """The shared strict match: a wrapper, comment or other command is no uploader."""
    _, output, _ = contract(tmp_path, status=1, crontab=line)
    assert "runs no off-site uploader line" in output
    assert "Nothing was stopped or changed; refusing." in output


def test_the_contract_ignores_a_cron_d_file_cron_skips(tmp_path):
    """A dotted cron.d name is never read by cron, so it is no uploader line."""

    def install(root):
        (tmp_path / "cron.d").mkdir()
        (tmp_path / "cron.d" / "stewardship.bak").write_text(
            "*/5 * * * * root " + UPLOADER_COMMANDS["compose"] + "\n"
        )

    _, output, _ = contract(tmp_path, status=1, crontab="", prepare=install)
    assert "runs no off-site uploader line" in output


@pytest.mark.parametrize("form", sorted(UPLOADER_COMMANDS))
@pytest.mark.parametrize("where", ["crontab", "system", "cron.d"])
def test_the_contract_accepts_the_uploader_line_and_logs_it(tmp_path, where, form):
    """Each form in each place cron reads passes, and the line is the evidence."""
    user = "" if where == "crontab" else "root "
    line = f"*/5 * * * * {user}{UPLOADER_COMMANDS[form]}"
    fake = {"crontab": line if where == "crontab" else ""}
    if where != "crontab":

        def install(root):
            if where == "system":
                (tmp_path / "crontab").write_text(line + "\n")
            else:
                (tmp_path / "cron.d").mkdir()
                (tmp_path / "cron.d" / "stewardship").write_text(line + "\n")

        fake["prepare"] = install
    _, output, _ = contract(tmp_path, **fake)
    assert "this host's cron runs the off-site uploader:" in output
    assert f"    | {line}" in output
    assert f"Upgraded to {TARGET} in" in output


# ---------------------------------------------------------------------------
# Every Docker and Compose call of the host half under a time limit (#2671,
# step 6: E3, E4, E5, E9; PS-R-012, PS-R-013, PS-R-014).

# The runs whose calls together reach every Docker and Compose call of the
# host half: every step of an upgrade and a rollback, local mode with the
# fake clock, the users upgrade with the source rules, the off-site uploader
# and its password check, the contract's route-out check, the database
# layout's full stop, and the three failure paths that restart services.
LIMITED_RUNS = {
    "upgrade": lambda path: run_host(path, "upgrade"),
    "rollback": lambda path: run_host(path, "rollback"),
    "local fake clock": lambda path: run_host(
        path, "upgrade", profile="local", clock="fake"
    ),
    "users upgrade with rules": lambda path: run_host(
        path, "upgrade", noop="f", schema_change="1", env=USERS, hba_rules=1
    ),
    "uploader": lambda path: copied_by_uploader(
        path, offsite="busy", help=COPY_HELP, uploader_logins=1
    ),
    "contract": lambda path: contract(path),
    "layout": lambda path: run_host(
        path, "upgrade", layout_running="old", render_layout="new", **LAYOUT
    ),
    "background restart": lambda path: run_host(
        path, "upgrade", status=1, backup_fail=True
    ),
    "everything restarted": lambda path: run_host(
        path, "upgrade", status=1, stop_fail=True
    ),
    "web unhealthy": lambda path: run_host(path, "upgrade", status=1, web_fail=True),
    "valkey's image moves": lambda path: run_host(
        path, "upgrade", run_valkey=OLD_VALKEY
    ),
    "postgres's image moves": lambda path: run_host(
        path, "upgrade", run_postgres=OLD_POSTGRES
    ),
}


@pytest.mark.parametrize("case", sorted(LIMITED_RUNS))
def test_every_docker_call_runs_under_a_time_limit(tmp_path, case):
    """PS-R-012: no Docker or Compose call of the host half is unbounded.

    The stand-in `timeout` marks what it starts, and the stand-in docker
    records every call that does not carry the mark.
    """
    calls, _, _ = LIMITED_RUNS[case](tmp_path)
    assert calls
    unlimited = tmp_path / "state" / "unlimited"
    assert not unlimited.exists(), unlimited.read_text()


def test_every_limited_call_prefers_gnus_timeout(tmp_path):
    """With a `gnutimeout` on the host (Ubuntu 26.04), each call runs under it
    (#3563). It hands over to the stand-in `timeout`, which notes it too."""
    run_host(
        tmp_path,
        "upgrade",
        prepare=lambda root: install_gnutimeout(root.parent / "bin"),
    )
    asked = (tmp_path / "bin" / "gnutimeout.calls").read_text()
    assert asked and asked == (tmp_path / "state" / "limited").read_text()


def test_every_up_wait_has_a_wait_timeout(tmp_path):
    """E5: Compose's own wait for health ends at 900 s, inside the call's limit.

    Every `up --wait` of an upgrade and of the two restart paths carries
    `--wait-timeout 900` under a 3000 s limit (the stop grace an `up` may
    wait for when it recreates, 1800 s, 300 s for the daemon, and the
    wait). The one exception is the shared database-layout block's start of
    postgres and valkey, kept identical with pk-restore, which is bounded by
    its own 600 s limit instead.
    """
    ups = []
    for name, fake in (
        ("ok", {}),
        ("restart", dict(status=1, backup_fail=True)),
        ("again", dict(status=1, stop_fail=True)),
        ("layout", dict(layout_running="old", render_layout="new", **LAYOUT)),
        ("valkey", dict(run_valkey=OLD_VALKEY)),
    ):
        run_host(tmp_path / name, "upgrade", **fake)
        raw = (tmp_path / name / "docker.log").read_text().splitlines()
        ups += [call for call in raw if " up " in call and "--wait" in call]
        limited = (tmp_path / name / "state" / "limited").read_text().splitlines()
        for call in limited:
            if " up " in call and "--wait-timeout" in call:
                assert call.startswith("--kill-after=30 3000 docker compose "), call
    assert len(ups) >= 6
    for call in ups:
        if call.endswith(" up --detach --wait postgres valkey"):
            continue
        assert " up --detach --wait --wait-timeout 900 " in f"{call} ", call


@pytest.mark.parametrize(
    ("fragment", "what", "limit", "status", "after"),
    [
        (
            "compose ls",
            "listing the Compose projects",
            60,
            124,
            "Failed before anything stopped; nothing changed.",
        ),
        (
            " config --services",
            "listing the Compose file's services",
            60,
            1,
            "lists no online services; refusing.",
        ),
        (
            "pull --quiet",
            f"pulling {TARGET}",
            3600,
            124,
            "Failed before anything stopped; nothing changed.",
        ),
        (
            " collect-static ",
            "collecting the static files",
            600,
            124,
            "Failed before anything stopped; nothing changed.",
        ),
        (
            " upgrade-check ",
            "rendering the upgrade check",
            600,
            1,
            "Could not render the upgrade check",
        ),
        (
            "--kill-after=30 300 docker compose ",
            "the upgrade check",
            300,
            1,
            "The upgrade check expects migration or grants to change something.",
        ),
        (
            " stop worker scheduler mail-dispatch",
            "stopping the background services",
            2100,
            124,
            "Failed before web stopped; restarting the background services.",
        ),
        (
            " stop web",
            "stopping web",
            2100,
            124,
            "Failed with web stopped but nothing retargeted; starting everything",
        ),
        (
            " retarget-image ",
            "retarget-image",
            600,
            124,
            "caddy serves the maintenance page",
        ),
        (
            "--wait-timeout 900 web",
            "starting web",
            3000,
            0,
            "(healthy: 0)",
        ),
        (
            " pk-stewardship health ",
            "the web health check",
            60,
            1,
            "web health check failing",
        ),
    ],
)
def test_each_call_is_killed_at_its_limit_and_logged(
    tmp_path, fragment, what, limit, status, after
):
    """PS-R-012, PS-R-014: a call past its limit is logged and the run goes on.

    The stand-in `timeout` answers as an expired limit does (124). The run's
    log names what was killed, its limit and the elapsed time; the run then
    takes the path a failure of that call takes, which `after` names.
    """
    calls, output, _ = run_host(tmp_path, "upgrade", status=status, timeout=fragment)
    killed = next(call for call in calls if call.startswith("timeout "))
    assert killed.startswith(f"timeout --kill-after=30 {limit} "), killed
    assert f"TIMEOUT: {what} killed after " in output
    assert f"(limit {limit}s)" in output
    assert after in output
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    assert f"TIMEOUT: {what} killed after " in log


@pytest.mark.parametrize("step", ["collect-static", "upgrade-check", "retarget"])
def test_a_one_shot_container_killed_at_its_limit_is_removed_by_name(tmp_path, step):
    """The target image's one-shot runs are named, so a kill reaches the container.

    Killing the `docker run` client alone may leave the container running;
    its name, unique to the run and the step, lets the kill remove it.
    """
    fragment = {"upgrade-check": " upgrade-check ", "retarget": " retarget-image "}
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=124 if step != "upgrade-check" else 1,
        timeout=fragment.get(step, f" {step} "),
    )
    killed = next(call for call in calls if call.startswith("timeout "))
    name = killed.split("--name ", 1)[1].split()[0]
    assert re.fullmatch(rf"stewardship-upgrade-\d{{8}}T\d{{6}}Z-\d+-{step}", name)
    assert calls.index(f"kill {name}") < calls.index(f"rm --force {name}")
    assert f"one-off container {name} killed and removed (time limit)" in output


def test_the_pre_upgrade_backup_is_a_named_limited_one_off(tmp_path):
    """E4: the backup runs through `oneoff`, above the backup's own limit.

    Its limit is backup.BACKUP_RUN_MIN_OUTER_SECONDS (9075 s) plus 600 s, so
    the backup's own stop of its dump, and its record, come first. A kill is
    logged, the container removed by name, web keeps serving, and the run
    abandons and restarts the background services.
    """
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, timeout="-T backup-worker"
    )
    killed = next(call for call in calls if call.startswith("timeout "))
    assert killed.startswith("timeout --kill-after=30 9675 docker compose ")
    name = one_off_name(killed)
    assert name.endswith("-backup")
    assert re.search(
        r"TIMEOUT: the pre-upgrade backup killed after \d+s \(limit 9675s\)\. "
        r"Web keeps serving\.",
        output,
    )
    assert calls.index(f"kill {name}") < calls.index(f"rm --force {name}")
    assert "did not complete with its off-host copy; abandoning the upgrade" in output
    assert calls[-1].endswith("up --detach --wait worker scheduler mail-dispatch")
    assert not any(" stop web" in call for call in calls)


def test_the_backup_limit_outlasts_the_backups_own():
    """The host half cannot import backup.py; its copy of the floor must hold.

    backup_limit is backup.BACKUP_RUN_MIN_OUTER_SECONDS plus a margin for
    the files step and the manifest (PS-R-013: the backup's own stop and
    record come first).
    """
    text = HOST.read_text()
    pattern = r"^backup_limit=\$\(\((\d+) \+ (\d+)\)\)$"
    ((floor, margin),) = re.findall(pattern, text, re.M)
    from parishkit.stewardship import backup

    minimum = getattr(backup, "BACKUP_RUN_MIN_OUTER_SECONDS", None)
    if minimum is None:
        pytest.skip("backup.BACKUP_RUN_MIN_OUTER_SECONDS is not on this branch yet")
    assert int(floor) == minimum and int(margin) >= 300


def limit_reached(tmp_path, fragment, status, **kwargs):
    """Run with the host's GNU timeout, the call containing `fragment` hung.

    The shim cuts that call's limit to 2 s (and its --kill-after to 1 s), so
    the real TERM, and KILL if needed, reach it at its limit. The run must
    end within 20 s of its start, leaving no process of its own behind.
    Returns the calls, the output and the run's log.
    """
    if shutil.which("timeout") is None or not Path("/proc/self/environ").exists():
        pytest.skip("needs GNU timeout and /proc (the Linux test container)")
    mark = os.urandom(16).hex()
    kwargs["env"] = {**kwargs.get("env", {}), "PK_UPGRADE_TEST_MARK": mark}
    started = time.monotonic()
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=status,
        hang=fragment,
        shorten=fragment,
        real_timeout=True,
        **kwargs,
    )
    assert time.monotonic() - started < 20
    assert left_running(mark) == []
    log = next((tmp_path / "logs").glob("stewardship-upgrade-*.log")).read_text()
    return calls, output, log


def test_a_hung_pull_ends_at_its_limit(tmp_path):
    """E3: a pull that never ends is killed at its limit, before anything stops."""
    calls, output, log = limit_reached(tmp_path, "pull --quiet", 124)
    assert re.search(rf"TIMEOUT: pulling {re.escape(TARGET)} killed after \d+s", log)
    assert "(limit 3600s)" in log
    assert "Failed before anything stopped; nothing changed." in output
    assert calls[-1].startswith("pull --quiet ")


def test_a_hung_up_wait_ends_at_its_limit(tmp_path):
    """E5: an `up --wait` that never returns is killed, and the run goes on.

    A failed start of web is only reported (healthy: 0); the checks decide.
    """
    calls, output, log = limit_reached(tmp_path, "--wait-timeout 900 web", 0)
    assert re.search(r"TIMEOUT: starting web killed after \d+s \(limit 3000s\)", log)
    assert "(healthy: 0)" in output
    assert first(calls, " up --detach --wait web") < first(
        calls, " up --detach --wait caddy"
    )
    assert f"Upgraded to {TARGET} in" in output


def test_a_hung_pre_upgrade_backup_ends_at_its_limit(tmp_path):
    """E4: the backup's one-off is killed at its limit and removed by name."""
    calls, output, log = limit_reached(tmp_path, "-T backup-worker", 1)
    name = one_off_name(calls[first(calls, "-T backup-worker")])
    assert re.search(
        r"TIMEOUT: the pre-upgrade backup killed after \d+s \(limit 9675s\)\. "
        r"Web keeps serving\.",
        log,
    )
    assert f"one-off container {name} killed and removed (time limit)" in log
    assert "Failed before web stopped; restarting the background services." in log
    assert calls[-1].endswith("up --detach --wait worker scheduler mail-dispatch")


INTERRUPTED_CALLS = {
    "collect-static": (" collect-static ", "prepare", {}),
    "egress probe": (" egress-probe ", "prepare", {"contract": True}),
    "password check": (
        " uploader-password-check ",
        "prepare",
        {"help": UPLOADER_HELP, "uploader_logins": 1, "routes": ""},
    ),
    "backup": ("-T backup-worker", "background", {}),
    "web start": ("--wait-timeout 900 web", "offline", {}),
    "one-off wait": ("oneoff=True", "offline", {"run_postgres": OLD_POSTGRES}),
}


@pytest.mark.parametrize("case", sorted(INTERRUPTED_CALLS))
def test_a_signal_during_a_limited_call_acts_at_once(tmp_path, case):
    """PS-R-016: the call is a job the shell waits for, never inside $(...).

    Before, the key check, the egress probe and the password check ran
    inside $(...), and the backup and every Compose call in a pipeline, so
    a signal acted only once the call ended. A named container is killed
    and removed by name.
    """
    fragment, phase, fake = INTERRUPTED_CALLS[case]
    fake = dict(fake)
    run = None
    if fake.pop("contract", False):
        run = lambda path, **kw: contract(path, **kw)  # noqa: E731
    calls, log = interrupted_run(
        tmp_path, signal.SIGTERM, "TERM", fragment, phase, run=run, **fake
    )
    raw = (tmp_path / "docker.log").read_text().splitlines()
    hung = next(call for call in raw if fragment.strip() in call)
    if "--name " in hung:
        name = hung.split("--name ", 1)[1].split()[0]
        assert f"one-off container {name} killed and removed (SIGTERM)" in log


# ---------------------------------------------------------------------------
# The images of postgres, valkey and caddy (#3126): a release that only moves
# a pinned image reaches a running install.

FULL_STOP = " stop postgres valkey"
START_STORES = " up --detach --wait postgres valkey"
RECREATE_VALKEY = " up --detach --wait --force-recreate --no-deps valkey"
LIMITER_NOTE = (
    'expect one "Sign-in rate limiter state was lost" alert (limiter_state_lost), '
    "which clears by itself"
)
NO_RESTORE = "that alone is no reason to restore the\ndatabase: "
FINISHING = "Finishing the full stop an earlier run began (postgres does not run)"
SAME_IMAGES = (
    "    service images: postgres postgres:18.7-trixie (111111111111), "
    "valkey valkey/valkey:9.2.2 (222222222222), "
    "caddy caddy:2.11.9-alpine (333333333333)\n"
)


def has_call(calls, fragment):
    """Whether any recorded call contains the fragment."""
    return any(fragment in call for call in calls)


def assert_untouched(calls, output):
    """The run refused before anything stopped and started nothing."""
    assert not has_call(calls, " stop ") and not has_call(calls, " up --detach ")
    assert not has_call(calls, " retarget-image ")
    assert not any(call.startswith(("rm ", "network rm ")) for call in calls)
    assert "Failed before anything stopped; nothing changed." in output


def both_modes(function):
    """Run the test for an upgrade and for a rollback."""
    return pytest.mark.parametrize("mode", ["upgrade", "rollback"])(function)


@both_modes
def test_the_same_images_change_nothing_but_the_final_line(tmp_path, mode):
    """With nothing to move, nothing more is pulled, said or recreated."""
    calls, output, _ = run_host(tmp_path, mode)
    assert [call for call in calls if call.startswith("pull ")] == [
        f"pull --quiet {TARGET}"
    ]
    assert not has_call(calls, FULL_STOP) and not has_call(calls, RECREATE_VALKEY)
    assert not any(call.startswith(("rm ", "network rm ")) for call in calls)
    said = [line for line in output.splitlines() if "image" in line]
    assert [line for line in said if "service images: " in line] == [
        SAME_IMAGES.rstrip("\n")
    ]
    for text in ("Fetching the image", "Full stop", "limiter_state_lost", "not the"):
        assert text not in output


@both_modes
def test_a_moved_valkey_is_recreated_alone(tmp_path, mode):
    """Only valkey's image differs: fetched first, recreated once web is down.

    The running Compose file already names the image the release pins (the
    earlier upgrade rendered it), and only the container shows that nothing
    runs it. postgres is never stopped.
    """
    calls, output, _ = run_host(tmp_path, mode, run_valkey=OLD_VALKEY)
    pin = PINS["valkey"]
    fetch = first(calls, f"pull --quiet {pin}")
    recreate = first(calls, RECREATE_VALKEY)
    assert fetch < first(calls, " stop worker scheduler mail-dispatch")
    assert first(calls, " retarget-image ") < recreate
    assert recreate < first(calls, " up --detach --wait web")
    if mode == "upgrade":
        assert recreate < upgrade_checks(calls)[1]
    assert not has_call(calls, FULL_STOP)
    assert not any(call.startswith(("rm ", "network rm ")) for call in calls)
    differs = f"    valkey runs {OLD_VALKEY}, not the release's {pin}\n"
    assert output.count(differs) == 2
    assert "1. Fetching the image valkey moves to" in output
    assert "3. Recreating valkey on its new image (postgres keeps running)" in output
    assert LIMITER_NOTE in output
    assert SAME_IMAGES in output


@both_modes
def test_a_moved_postgres_takes_the_full_stop_once(tmp_path, mode):
    """Only PostgreSQL's image differs: one full stop, after the fetch and backup."""
    calls, output, _ = run_host(tmp_path, mode, run_postgres=OLD_POSTGRES)
    fetch = first(calls, f"pull --quiet {PINS['postgres']}")
    stops = [i for i, call in enumerate(calls) if FULL_STOP in call]
    assert len(stops) == 1
    assert fetch < first(calls, " stop worker scheduler mail-dispatch")
    assert first(calls, "backup-worker") < first(calls, " retarget-image ") < stops[0]
    assert stops[0] < first(calls, START_STORES) < first(calls, "--wait web")
    assert not has_call(calls, RECREATE_VALKEY)
    assert "3. Full stop: PostgreSQL's image changes" in output
    assert f"    postgres runs {OLD_POSTGRES}, not the release's" in output
    assert LIMITER_NOTE in output
    assert SAME_IMAGES in output


def test_both_stores_and_a_layout_change_share_one_full_stop(tmp_path):
    """valkey is not recreated a second time after a full stop that moved it."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        run_postgres=OLD_POSTGRES,
        run_valkey=OLD_VALKEY,
        layout_running="old",
        render_layout="new",
        **LAYOUT,
    )
    assert len([call for call in calls if FULL_STOP in call]) == 1
    assert not has_call(calls, RECREATE_VALKEY)
    stop = output[output.index("3. Full stop: the database layout changes") :]
    assert "network backend differs" in stop
    assert f"postgres runs {OLD_POSTGRES}" in stop
    assert f"valkey runs {OLD_VALKEY}" in stop
    assert SAME_IMAGES in output


def test_a_moved_caddy_is_fetched_first_and_recreated_by_step_6(tmp_path):
    """caddy's own `up` already recreates it; only its download moves earlier."""
    calls, output, _ = run_host(tmp_path, "upgrade", run_caddy=OLD_CADDY)
    assert first(calls, f"pull --quiet {PINS['caddy']}") < first(calls, " stop worker")
    assert not has_call(calls, FULL_STOP) and not has_call(calls, RECREATE_VALKEY)
    assert "limiter_state_lost" not in output
    assert SAME_IMAGES in output


@pytest.mark.parametrize(
    ("service", "failure"), [("valkey", "fails"), ("postgres", "hangs")]
)
def test_a_failed_fetch_leaves_the_site_untouched(tmp_path, service, failure):
    """A registry that refuses or hangs ends the run before anything stops."""
    name = PINS[service].split("@")[0]
    fake = {"run_" + service: OLD_IMAGES[service]}
    if failure == "fails":
        fake["pull_fail"] = name
    else:
        fake["timeout"] = f"pull --quiet {name}"
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, **fake)
    assert_untouched(calls, output)
    assert f"Could not fetch {PINS[service]}; refusing." in output
    if failure == "hangs":
        assert re.search(
            rf"TIMEOUT: pulling {re.escape(PINS[service])} killed after \d+s "
            r"\(limit 3600s\)",
            output,
        )


def test_an_image_already_here_needs_no_registry(tmp_path):
    """A rollback finds the image it moves back to on the host.

    The stand-in has every image a container runs: caddy "runs" the pinned
    Valkey image here, so valkey's is present and its pull would fail.
    """
    calls, output, _ = run_host(
        tmp_path,
        "rollback",
        run_valkey=OLD_VALKEY,
        run_caddy=PINS["valkey"],
        pull_fail="valkey/",
    )
    assert not has_call(calls, f"pull --quiet {PINS['valkey']}")
    assert has_call(calls, RECREATE_VALKEY)
    assert SAME_IMAGES in output


@INTERRUPTS
def test_a_signal_during_a_fetch_stops_it_at_once(tmp_path, signum, name):
    """The fetch is waited for in the background, like the release's own pull."""
    calls, log = interrupted_run(
        tmp_path,
        signum,
        name,
        "pull --quiet valkey/",
        "prepare",
        run_valkey=OLD_VALKEY,
    )
    assert_untouched(calls, log)


@both_modes
def test_a_valkey_that_does_not_start_is_finished_by_a_repeat(tmp_path, mode):
    """The page stays up, the refusal names the runbook, and a repeat finishes."""
    fake = {"run_valkey": OLD_VALKEY}
    calls, output, _ = run_host(tmp_path, mode, status=1, up_fail="valkey", **fake)
    assert "valkey did not start on its new image" in output
    assert "do not run the rendered images" not in output  # it stopped there
    assert "#service-images-3126" in output
    assert "Failed with web stopped: caddy serves the maintenance page." in output
    assert not has_call(calls, " up --detach --wait web")
    calls, output, _ = run_host(tmp_path, mode, again=True, **fake)
    # The image was fetched by the first run.
    assert not has_call(calls, f"pull --quiet {PINS['valkey']}")
    assert has_call(calls, RECREATE_VALKEY) and not has_call(calls, FULL_STOP)
    assert SAME_IMAGES in output


@both_modes
def test_a_postgres_that_does_not_start_is_finished_by_a_repeat(tmp_path, mode):
    """The repeat finishes the full stop before its step 1 needs PostgreSQL."""
    fake = {"run_postgres": OLD_POSTGRES, "run_valkey": OLD_VALKEY}
    _, output, _ = run_host(tmp_path, mode, status=1, up_fail="postgres valkey", **fake)
    assert "The full stop did not finish" in output
    assert NO_RESTORE in output
    calls, output, _ = run_host(tmp_path, mode, again=True, **fake)
    assert first(calls, FULL_STOP) < first(calls, START_STORES)
    assert first(calls, START_STORES) < first(calls, "PGOPTIONS")
    assert len([call for call in calls if FULL_STOP in call]) == 1
    assert FINISHING in output and "    postgres is restarting\n" in output
    assert LIMITER_NOTE in output
    assert SAME_IMAGES in output


@both_modes
def test_a_postgres_that_still_does_not_start_is_not_a_restore(tmp_path, mode):
    """After a failed upgrade, neither a repeat nor a rollback blames the data.

    A postgres that keeps crashing answers no upgrade check, which used to
    read as a schema that differs: a database restore for an image that only
    did not start, or STEWARDSHIP_SCHEMA_CHANGE=1 for an upgrade.
    """
    fake = {"run_postgres": OLD_POSTGRES, "up_fail": "postgres valkey", "status": 1}
    _, output, _ = run_host(tmp_path, "upgrade", **fake)
    assert "or roll back (runbook, Service images, first)" in output
    calls, output, _ = run_host(
        tmp_path, mode, again=True, **fake, **(old_pins() if mode == "rollback" else {})
    )
    assert FINISHING in output and "    postgres is restarting\n" in output
    assert NO_RESTORE in output and "#service-images-3126" in output
    assert "or roll back (runbook, Service images, first)" in output
    assert not has_call(calls, "PGOPTIONS") and not has_call(calls, " retarget-image ")
    assert "restore rollback" not in output and "SCHEMA_CHANGE" not in output


def test_a_rollback_never_blames_the_schema_for_a_postgres_that_is_down(tmp_path):
    """The same with web up, where no full stop is finished first."""
    calls, output, _ = run_host(
        tmp_path, "rollback", status=1, state_of="postgres restarting"
    )
    assert_untouched(calls, output)
    assert "postgres is restarting, so it could not answer" in output
    assert NO_RESTORE in output and "restore rollback" not in output


def old_pins():
    """What the previous release pins: the images the host ran before."""
    return {"pin_postgres": OLD_POSTGRES, "pin_valkey": OLD_VALKEY}


def test_a_rollback_after_a_valkey_that_does_not_start(tmp_path):
    """The scripted rollback alone puts the older patch version back."""
    _, output, _ = run_host(
        tmp_path, "upgrade", run_valkey=OLD_VALKEY, status=1, up_fail="valkey"
    )
    assert "valkey did not start on its new image" in output
    calls, output, _ = run_host(tmp_path, "rollback", again=True, pin_valkey=OLD_VALKEY)
    assert "    valkey is restarting\n" in output
    assert has_call(calls, RECREATE_VALKEY) and not has_call(calls, FULL_STOP)
    assert "valkey valkey/valkey:9.2.1 (555555555555)" in output


def test_a_rollback_after_a_postgres_that_does_not_start(tmp_path):
    """The runbook's way back: retarget and recreate by hand, then roll back."""
    _, _, root = run_host(
        tmp_path,
        "upgrade",
        status=1,
        up_fail="postgres valkey",
        run_postgres=OLD_POSTGRES,
    )
    compose = root / "config" / "services" / "compose.json"
    document = json.loads(compose.read_text())
    document["services"]["web"]["image"] = CURRENT
    document["services"]["postgres"]["image"] = OLD_POSTGRES
    document["services"]["valkey"]["image"] = OLD_VALKEY
    compose.write_text(json.dumps(document))
    # `docker compose rm` and `up postgres valkey` with the previous file.
    state = tmp_path / "state"
    (state / "crashing-postgres").unlink()
    (state / "image-postgres").write_text(OLD_POSTGRES + "\n")
    (state / "image-valkey").write_text(OLD_VALKEY + "\n")
    calls, output, _ = run_host(
        tmp_path, "rollback", again=True, image=CURRENT, **old_pins()
    )
    assert not has_call(calls, FULL_STOP) and not has_call(calls, RECREATE_VALKEY)
    assert "postgres postgres:18.6-trixie (444444444444)" in output
    assert f"Rolled back to {CURRENT} in" in output


def test_a_run_stopped_before_the_recreate_is_finished_by_a_repeat(tmp_path):
    """The file names the new images and nothing runs them: a repeat sees it."""
    fake = {"run_postgres": OLD_POSTGRES, "run_valkey": OLD_VALKEY}
    _, output, _ = run_host(tmp_path, "upgrade", status=1, oneoff="1", **fake)
    assert "One-off containers of stewardship are still running" in output
    # web is down, so "nothing was stopped" alone would be untrue.
    assert "(backup-worker); this try stopped nothing.\n" in output
    assert LET_IT_END in output
    calls, output, _ = run_host(tmp_path, "upgrade", again=True, **fake)
    # postgres still runs its old image, which step 1's check and backup
    # use, so the full stop waits for its place after the retarget.
    assert "Finishing the full stop" not in output
    assert first(calls, " retarget-image ") < first(calls, FULL_STOP)
    assert SAME_IMAGES in output


@pytest.mark.parametrize(
    ("mode", "runs", "pins", "words"),
    [
        ("upgrade", PINS["postgres"], "postgres:19.1-trixie", "version 18 to 19"),
        ("rollback", "postgres:19.1-trixie", PINS["postgres"], "version 19 to 18"),
    ],
)
def test_another_postgresql_major_version_is_refused_first(
    tmp_path, mode, runs, pins, words
):
    """Either way, before anything stops, with what to do."""
    runs, pins = (
        image if "@" in image else image + "@sha256:" + "7" * 64
        for image in (runs, pins)
    )
    calls, output, _ = run_host(
        tmp_path, mode, status=1, run_postgres=runs, pin_postgres=pins
    )
    assert_untouched(calls, output)
    assert f"This {mode} would move PostgreSQL from major {words}." in output
    assert "#service-images-3126" in output


@pytest.mark.parametrize("side", ["container", "image"])
@pytest.mark.parametrize("service", ["postgres", "valkey"])
def test_a_version_that_cannot_be_told_is_refused(tmp_path, service, side):
    """No version on either side is not taken for the same one."""
    fake = {"run_" + service: OLD_IMAGES[service], "no_version": side}
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, **fake)
    assert_untouched(calls, output)
    assert f"Could not tell which {service} version the move is from or to" in output


@pytest.mark.parametrize(
    ("debian", "words"),
    [
        ("12", "another Debian release\n(pgdg12 to pgdg13)"),
        ("", "Could not tell which postgres version the move is from or to"),
    ],
)
def test_another_debian_release_is_refused_first(tmp_path, debian, words):
    """Same major version, another C library: text indexes could break silently."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, run_postgres=OLD_POSTGRES, debian=debian
    )
    assert_untouched(calls, output)
    assert words in output


@pytest.mark.parametrize(
    ("version", "moves"),
    [("9.1.4", False), ("8.10.0", False), ("9.2.0", True), ("9.10.0", True)],
)
def test_an_older_valkey_line_is_refused_first(tmp_path, version, moves):
    """A rollback to Valkey 9.1 might not start on 9.2's data; 9.2.x does."""
    pin = f"valkey/valkey:{version}@sha256:" + "8" * 64
    calls, output, _ = run_host(
        tmp_path, "rollback", status=0 if moves else 1, pin_valkey=pin
    )
    if moves:
        assert has_call(calls, RECREATE_VALKEY)
    else:
        assert_untouched(calls, output)
        assert f"would move Valkey back from 9.2.2 to {version}" in output


def test_an_emptied_valkey_may_move_to_an_older_line(tmp_path):
    """The runbook's way past that refusal: no container left, data emptied."""
    pin = "valkey/valkey:9.1.4@sha256:" + "8" * 64
    calls, output, _ = run_host(tmp_path, "rollback", pin_valkey=pin, gone="valkey")
    assert has_call(calls, RECREATE_VALKEY)
    assert "    valkey has no container\n" in output
    assert "valkey valkey/valkey:9.1.4 (888888888888)" in output


@pytest.mark.parametrize(
    ("service", "value"),
    [
        ("postgres", "postgres:18.7-trixie"),
        ("valkey", "sha256:" + "1" * 64),
        ("caddy", ""),
    ],
)
def test_an_unreadable_image_is_refused_not_taken_for_the_same(
    tmp_path, service, value
):
    """A running container whose reference names no digest stops the run first."""
    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, **{"run_" + service: value}
    )
    assert_untouched(calls, output)
    assert (
        f"Docker names no image digest for the running {service} container ('{value}')."
        in output
    )


@pytest.mark.parametrize("service", sorted(PINS))
def test_a_release_that_names_no_digest_is_refused(tmp_path, service):
    """The release's own side is read as strictly."""
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, **{"pin_" + service: ""})
    assert_untouched(calls, output)
    assert f"The release names no image digest for {service} ('')." in output


def test_a_release_that_does_not_answer_is_refused(tmp_path):
    """So is a release that cannot be asked which images it pins."""
    calls, output, _ = run_host(tmp_path, "upgrade", status=1, images_fail=1)
    assert_untouched(calls, output)
    assert f"Could not ask {TARGET} which service images it pins; refusing." in output


@pytest.mark.parametrize(
    ("fake", "words"),
    [
        ({"down": "valkey"}, "is not running"),
        ({"gone": "valkey"}, "has no container"),
        ({"twice": "valkey"}, "has several containers"),
        ({"state_of": "valkey restarting"}, "is restarting"),
        ({"state_of": "valkey starting"}, "is starting"),
        ({"state_of": "valkey unhealthy"}, "is unhealthy"),
    ],
    ids=["down", "gone", "twice", "restarting", "starting", "unhealthy"],
)
def test_a_valkey_that_does_not_run_once_is_recreated(tmp_path, fake, words):
    """Anything but one healthy container, as a run that failed may leave it."""
    calls, output, _ = run_host(tmp_path, "upgrade", **fake)
    assert has_call(calls, RECREATE_VALKEY)
    assert f"    valkey {words}\n" in output
    assert "1. Checking the release's image for valkey" in output
    assert "1. Fetching the image" not in output
    assert SAME_IMAGES in output


def test_a_container_without_a_health_check_is_not_a_difference(tmp_path):
    """Docker then names no health at all."""
    calls, output, _ = run_host(tmp_path, "upgrade", state_of="valkey none")
    assert not has_call(calls, RECREATE_VALKEY)
    assert SAME_IMAGES in output


@pytest.mark.parametrize("service", ["postgres", "valkey"])
def test_a_store_still_on_its_old_image_stops_the_run(tmp_path, service):
    """What runs is read again after the recreate; web never starts on a guess."""
    calls, output, _ = run_host(
        tmp_path,
        "upgrade",
        status=1,
        image_stuck=service,
        **{"run_" + service: OLD_IMAGES[service]},
    )
    assert "were recreated but do not run the rendered images" in output
    assert not has_call(calls, " up --detach --wait web")


def test_the_final_check_fails_on_an_image_that_does_not_run(tmp_path):
    """The last line names what runs, and a difference fails the run."""
    _, output, _ = run_host(
        tmp_path, "upgrade", status=1, run_caddy=OLD_CADDY, image_stuck="caddy"
    )
    assert "caddy caddy:2.11.4-alpine (666666666666)\n" in output
    assert f"but NOT healthy:\n    caddy runs {OLD_CADDY}, not the release's" in output


def test_a_resumed_full_stop_refuses_another_major_version(tmp_path):
    """A file retargeted by hand is checked before its postgres image starts."""
    other = "postgres:19.1-trixie@sha256:" + "7" * 64

    def by_hand(root):
        """postgres stopped, and a Compose file naming another major version."""
        compose = root / "config" / "services" / "compose.json"
        document = json.loads(compose.read_text())
        document["services"]["postgres"]["image"] = other
        compose.write_text(json.dumps(document))

    calls, output, _ = run_host(
        tmp_path, "upgrade", status=1, prepare=by_hand, down="postgres", web_down=1
    )
    assert "Finishing the full stop an earlier run began" in output
    assert "would move PostgreSQL from major version 18 to 19" in output
    assert "refusing the full stop" in output
    assert not has_call(calls, FULL_STOP)
    assert not any(call.startswith(("rm ", "network rm ")) for call in calls)


@pytest.mark.parametrize("moves", [False, True])
def test_fake_clock_mode_compares_the_derived_images(tmp_path, moves):
    """A derived image's tag is its base's digest, so the same rule applies."""
    derived = "parishkit-stewardship-local-faketime-valkey:"
    fake = {"run_valkey": derived + "5" * 64} if moves else {}
    calls, output, _ = run_host(
        tmp_path, "upgrade", profile="local", clock="fake", **fake
    )
    assert has_call(calls, RECREATE_VALKEY) is moves
    if moves:
        assert "compose.faketime.json" in calls[first(calls, RECREATE_VALKEY)]
    assert f"valkey {derived[:-1]} (222222222222)" in output
    assert "caddy caddy:2.11.9-alpine (333333333333)" in output


def test_the_release_is_asked_for_the_images_it_renders():
    """The one-line program the host half runs in the image, run here.

    It must answer with the images this release's Compose file renders, each
    pinned by digest, or the check before web stops would compare others.
    """
    from parishkit.stewardship.runtime_topology import render_runtime

    from .test_runtime_topology import IMAGE, configuration_at

    program = re.search(r"python \"\$image\" -c '([^']+)'", host_script()).group(1)
    answer = json.loads(
        subprocess.run(
            [sys.executable, "-c", program],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
    )
    compose, _ = render_runtime(
        configuration_at(Path("/srv/parishkit"), production=True), image=IMAGE
    )
    assert answer == {
        service: compose["services"][service]["image"] for service in PINS
    }
    for reference in answer.values():
        assert re.search(r":[^@]+@sha256:[0-9a-f]{64}$", reference)


# ---------------------------------------------------------------------------
# One-off containers and the full stop (#3129): cron starts two every five
# minutes, and the full stop refuses while one runs, with web already down.

ASKED = "oneoff=True --format "
LOOK = '{{.ID}} {{.State}} {{.Label "com.docker.compose.service"}}'
WAITING = "s for one-off containers to end: backup-worker\n"
AGAIN = (
    "    a one-off container most likely ran, started or ended meanwhile; "
    "trying the full stop again ({} of 3):\n"
)
SITE_DOWN = (
    "The full stop did not finish; caddy serves the maintenance page: the site is down."
)
LET_IT_END = "Let the one-off container named above end by itself, then repeat the"
JUST_REPEAT = "started or ended in the\nmiddle of it: repeat the"
FIX_IT = "Fix the cause and repeat the"


MOVED_LAYOUT = {"layout_running": "old", "render_layout": "new", **LAYOUT}


def full_stops(tmp_path, *, mode="upgrade", resumed=False, status=0, done=None, **fake):
    """Run one full stop of the host half with one-off containers about.

    Either step 3's, for a moved PostgreSQL image, or with `resumed` the one
    that finishes an earlier run's, which left postgres down. Checks that no
    call ever named the one-off container, and that the full stop stopped
    the stores `done` times. Only one that the full stop's first look takes
    for finished is named, and only to remove it, never to stop it (#3132).
    Returns the calls, the output and the log.
    """
    runs = {"down": "postgres", "web_down": 1} if resumed else {}
    calls, output, _ = run_host(
        tmp_path,
        mode,
        status=status,
        **{"run_postgres": OLD_POSTGRES, **runs, **fake},
    )
    assert ("Finishing the full stop an earlier run began" in output) is resumed
    leftover = (
        (fake.get("oneoff_state") == "created" and "race" in fake)
        or fake.get("oneoff_state") == "exited"
        or "oneoff_new" in fake
    )
    assert has_call(calls, "rm id-postgres id-valkey id-web id-backup") is leftover
    named = [call for call in calls if "id-backup" in call]
    assert bool(named) is leftover and all(" rm id-" in f" {c}" for c in named)
    if done is not None:
        assert len([call for call in calls if FULL_STOP in call]) == done
    log = next((tmp_path / "logs").glob(f"stewardship-{mode}-*.log")).read_text()
    return calls, output, log


def both_places(function):
    """Run the test for the full stop after step 3 and for the resumed one."""
    return pytest.mark.parametrize("resumed", [False, True], ids=["step 3", "resumed"])(
        function
    )


@pytest.mark.parametrize(
    ("state", "mode", "resumed"),
    [
        ("created", "upgrade", False),
        ("running", "upgrade", False),
        ("paused", "upgrade", False),
        ("removing", "upgrade", False),
        ("running", "upgrade", True),
        ("running", "rollback", False),
        ("running", "rollback", True),
    ],
)
def test_the_full_stop_waits_for_a_one_off_to_end(tmp_path, mode, resumed, state):
    """A cron job's container that ends in time costs only the wait."""
    calls, output, _ = full_stops(
        tmp_path,
        mode=mode,
        resumed=resumed,
        oneoff_ends=7,
        oneoff_state=state,
        done=1,
    )
    assert output.count("    waiting up to 120" + WAITING) == 1
    assert "TIMEOUT" not in output and "trying the full stop again" not in output
    asked = [i for i, call in enumerate(calls) if ASKED in call]
    assert len(asked) == 5  # at 0, 2, 4, 6 and 8 seconds
    assert "label=com.docker.compose.project=stewardship " in calls[asked[0]]
    assert asked[-1] < first(calls, LOOK) < first(calls, FULL_STOP)
    assert SAME_IMAGES in output


@both_places
def test_a_one_off_that_never_ends_stops_the_run_and_is_left_alone(tmp_path, resumed):
    """The wait is logged with its limit, and the refusal says what to do."""
    calls, output, log = full_stops(
        tmp_path, resumed=resumed, oneoff=1, status=1, done=0
    )
    for text in (output, log):
        assert (
            "TIMEOUT: waiting for one-off containers of stewardship to end "
            "(backup-worker) gave up after 120s (limit 120s)\n"
        ) in text
    assert output.count(WAITING) == 1
    # The full stop looks once for itself, refuses, and is not tried again.
    assert len([call for call in calls if LOOK in call]) == 1
    assert "trying the full stop again" not in output
    assert "(backup-worker); this try stopped nothing.\n" in output
    assert SITE_DOWN in output and LET_IT_END + " upgrade with the\nsame" in output
    assert "two and a half hours (a backup) or four (an upload)" in output
    assert "`docker stats --no-stream NAME`" in output
    assert '"A one-off container that does not end".' in output
    # Nothing is wrong with the images.
    assert NO_RESTORE not in output and "Service images, first" not in output


def test_a_one_off_that_ends_just_after_the_wait_does_not_stop_the_run(tmp_path):
    """The full stop looks for itself after a wait that expired."""
    _, output, _ = full_stops(
        tmp_path,
        oneoff_ends=124,
        slow="5 ps --all --filter label=com.docker.compose.project=stewardship "
        "--format",
        done=1,
    )
    assert "TIMEOUT: waiting for one-off containers" in output
    assert SAME_IMAGES in output


def test_slow_answers_count_toward_the_wait(tmp_path):
    """Seconds end the wait, not only polls: Docker may take up to 60 s each."""
    calls, output, _ = full_stops(
        tmp_path,
        oneoff=1,
        slow="30 ps --all --filter label=com.docker.compose.project=stewardship "
        "--filter",
        status=1,
        done=0,
    )
    assert "gave up after 126s (limit 120s)" in output
    assert len([call for call in calls if ASKED in call]) == 4


@both_places
def test_a_one_off_that_starts_during_the_full_stop_is_waited_for(tmp_path, resumed):
    """It runs at the second look, once postgres is down: wait, then repeat."""
    calls, output, _ = full_stops(tmp_path, resumed=resumed, oneoff_mid="1 9", done=2)
    # Why it is tried again is quoted below the line that says so, without
    # the shared block's own advice, which would read like a failure.
    assert (
        AGAIN.format(2) + "    | One-off containers of stewardship are still running "
        "(backup-worker); postgres and valkey are stopped.\n"
        "    waiting up to 120" + WAITING
    ) in output
    assert AGAIN.format(3) not in output
    assert "did not finish" not in output and "Repeat once" not in output
    assert len([call for call in calls if START_STORES in call]) == 1
    assert SAME_IMAGES in output


@pytest.mark.parametrize(
    ("call", "what", "why"),
    [
        (
            "stop --time 60 id-",
            "stopping the other containers",
            "No such container: id-backup",
        ),
        ("rm id-", "removing the containers", "No such container: id-backup"),
        (
            "network rm ",
            "removing network stewardship_backend",
            "network net-backend has active endpoints",
        ),
    ],
)
def test_a_one_off_that_changes_during_the_full_stop_is_tried_again(
    tmp_path, call, what, why
):
    """One that removed itself, or joined a network, fails one Docker call."""
    calls, output, _ = full_stops(
        tmp_path,
        race=f"1 {call}",
        done=2,
        **MOVED_LAYOUT,
    )
    assert (
        AGAIN.format(2) + f"    | FAILED: {what} (exit 1):\n"
        f"    |     | Error response from daemon: {why}\n"
    ) in output
    assert WAITING not in output
    # What the first try removed is not named again.
    assert len([c for c in calls if c.startswith("rm id-")]) == 1
    assert SAME_IMAGES in output


@pytest.mark.parametrize(
    ("call", "resumed"),
    [
        (" stop postgres valkey", False),
        (" stop postgres valkey", True),
        ("stop --time 60 id-", False),
        ("rm id-", False),
    ],
)
def test_a_one_off_created_at_the_first_look_is_left_to_run(tmp_path, call, resumed):
    """#3132: cron creates one at that instant, and it starts soon after.

    It is never sent a `docker stop`. Docker refuses to remove it, the second
    look says that it runs, and the full stop waits for it and is repeated.
    """
    calls, output, _ = full_stops(
        tmp_path, resumed=resumed, oneoff_new=f"9 {call}", done=2
    )
    assert (
        AGAIN.format(2) + "    | FAILED: removing the containers (exit 1):\n"
        '    |     | Error response from daemon: cannot remove container "id-backup": '
        "container is running: stop the container before removing or force remove\n"
        "    | One-off containers of stewardship are still running "
        "(backup-worker); postgres and valkey are stopped.\n"
        "    waiting up to 120" + WAITING
    ) in output
    # The second try had nothing left to stop or to remove.
    assert len([c for c in calls if c.startswith(("stop ", "rm "))]) == 2
    assert len([call for call in calls if START_STORES in call]) == 1
    assert SAME_IMAGES in output


@pytest.mark.parametrize(
    "fake",
    [{"oneoff": 1, "oneoff_state": "exited"}, {"oneoff_new": "9 never"}],
    ids=["finished", "never started"],
)
def test_a_one_off_that_does_not_run_is_removed_but_not_stopped(tmp_path, fake):
    """One that finished long ago, or never started, costs nothing (#3132)."""
    calls, output, _ = full_stops(tmp_path, done=1, **fake)
    assert first(calls, "stop --time 60 id-postgres id-valkey id-web") < first(
        calls, "rm id-postgres id-valkey id-web id-backup"
    )
    assert WAITING not in output and "one-off" not in output
    assert SAME_IMAGES in output


def test_a_finished_one_off_left_alone_is_removed_without_a_stop(tmp_path):
    """The second try finds only that one: there is nothing to stop (#3132)."""
    calls, output, _ = full_stops(
        tmp_path, oneoff=1, oneoff_state="exited", race="1 rm id-", done=2
    )
    assert len([c for c in calls if c.startswith("stop ")]) == 1
    assert [c for c in calls if c.startswith("rm ")][1:] == ["rm id-backup"]
    assert SAME_IMAGES in output


@pytest.mark.parametrize("expired", [124, 137])
def test_an_expired_removal_is_not_tried_again_for_a_one_off(tmp_path, expired):
    """A Docker that hangs is not asked again, whatever runs (#3132).

    137 is a `docker rm` that ignored TERM and was killed.
    """
    calls, output, _ = full_stops(
        tmp_path,
        oneoff_new="9 stop --time 60 id-",
        timeout="rm id-",
        timeout_status=expired,
        status=1,
        done=1,
    )
    assert "TIMEOUT: removing the containers killed after" in output
    assert len([call for call in calls if LOOK in call]) == 1
    assert "One-off containers of" not in output and FIX_IT in output


def test_the_third_try_of_the_full_stop_may_succeed(tmp_path):
    """Two failures of a kind a repeat cures are not the end."""
    _, output, _ = full_stops(
        tmp_path,
        race="2 network rm ",
        done=3,
        **MOVED_LAYOUT,
    )
    assert AGAIN.format(2) in output and AGAIN.format(3) in output
    assert SAME_IMAGES in output


@both_places
@pytest.mark.parametrize("kind", ["race", "one-off"])
def test_three_tries_that_fail_are_the_last(tmp_path, resumed, kind):
    """The refusal then says what cures the last one."""
    if kind == "race":
        fake = {"race": "9 network rm ", **MOVED_LAYOUT}
    else:
        fake = {"oneoff_mid": "9 5"}
    _, output, _ = full_stops(tmp_path, resumed=resumed, status=1, done=3, **fake)
    assert AGAIN.format(3) in output and "(4 of 3)" not in output
    assert output.count(SITE_DOWN) == 1
    assert (LET_IT_END in output) is (kind == "one-off")
    assert (JUST_REPEAT in output) is (kind == "race")
    # Nothing to fix, and no image was started.
    assert FIX_IT not in output and NO_RESTORE not in output
    assert "caddy serves the maintenance page." in output


@pytest.mark.parametrize(
    "fake",
    [
        # `docker ps` fails once, so nothing was waited for.
        {
            "race": "1 ps --all --filter label=com.docker.compose.project=stewardship "
            "--filter",
            "oneoff_mid": "1 5",
        },
        # One left behind as "created" until the full stop's `rm`.
        {"race": "1 rm id-", "oneoff_ends": 121, "oneoff_state": "created"},
    ],
    ids=["no answer", "left behind"],
)
def test_a_race_after_a_wait_that_ended_badly_is_tried_again(tmp_path, fake):
    """Only a container that outlived the wait ends the run at once."""
    _, output, _ = full_stops(tmp_path, done=2, **fake)
    assert ("gave up after 120s" in output) is ("oneoff_ends" in fake)
    assert AGAIN.format(2) in output and AGAIN.format(3) not in output
    assert SAME_IMAGES in output


@pytest.mark.parametrize(
    "fake",
    [
        {"up_fail": "postgres valkey"},
        {"timeout": "up --detach --wait postgres valkey"},
        {"timeout": " stop postgres valkey"},
        {"timeout": "rm id-"},
        {"race": "1 network inspect --format {{.Name}}", **MOVED_LAYOUT},
        {"layout_stuck": 1, **MOVED_LAYOUT},
    ],
    ids=["no start", "slow start", "slow stop", "slow rm", "inspect", "layout"],
)
def test_a_failure_that_a_repeat_cannot_cure_is_not_tried_again(tmp_path, fake):
    """Trying again would only keep web down longer."""
    calls, output, _ = full_stops(tmp_path, status=1, **fake)
    assert len([call for call in calls if FULL_STOP in call]) <= 1
    assert "trying the full stop again" not in output
    assert SITE_DOWN in output and FIX_IT in output and NO_RESTORE in output


def test_the_advice_is_about_the_last_failure(tmp_path):
    """A one-off in the first try, a PostgreSQL that does not start in the second."""
    _, output, _ = full_stops(
        tmp_path, oneoff_mid="1 3", up_fail="postgres valkey", status=1, done=2
    )
    assert AGAIN.format(2) in output and AGAIN.format(3) not in output
    assert FIX_IT in output and NO_RESTORE in output and LET_IT_END not in output


def test_no_try_of_the_full_stop_starts_after_five_minutes(tmp_path):
    """A first try that took long is not followed by another."""
    _, output, log = full_stops(
        tmp_path, slow="300 rm id-", race="1 rm id-", status=1, done=1
    )
    expired = "TIMEOUT: trying the full stop again gave up after 300s (limit 300s)\n"
    assert expired in output and expired in log
    assert "trying the full stop again (" not in output
    assert SITE_DOWN in output and JUST_REPEAT in output


def test_the_waits_share_the_five_minutes(tmp_path):
    """Two waits of nearly two minutes leave the third the rest."""
    _, output, _ = full_stops(
        tmp_path, oneoff_ends=118, oneoff_mid="3 118", status=1, done=2
    )
    limits = re.findall(r"waiting up to (\d+)s for one-off", output)
    assert limits == ["120", "120", "64"]
    assert "gave up after 64s (limit 64s)" in output
    assert LET_IT_END in output
    assert (tmp_path / "state" / "clock").read_text() == "300\n"


def test_a_wait_that_docker_does_not_answer_leaves_it_to_the_full_stop(tmp_path):
    """Its own look decides."""
    _, output, _ = full_stops(tmp_path, timeout=ASKED, done=1)
    assert "TIMEOUT: looking for one-off containers killed after" in output
    assert "waiting up to" not in output
    assert SAME_IMAGES in output


@both_modes
@pytest.mark.parametrize("moves", ["nothing", "valkey"])
def test_a_run_without_a_full_stop_never_looks_at_one_offs(tmp_path, mode, moves):
    """With a one-off running or not, the calls and the output are the same."""
    fake = {} if moves == "nothing" else {"run_valkey": OLD_VALKEY}
    seen = []
    for name, more in (("without", {}), ("with", {"oneoff": 1})):
        calls, output, _ = run_host(tmp_path / name, mode, **fake, **more)
        text = re.sub(
            r"\d\d:\d\d:\d\d \(\+\d+s\)|\d{8}T\d{6}Z(-\d+)?|\b\d+s\b", "T", output
        )
        stamped = re.compile(r"\d{8}T\d{6}Z-\d+")
        path = str(tmp_path / name)
        seen.append(
            (
                [stamped.sub("T", call).replace(path, "P") for call in calls],
                text.replace(path, "P"),
            )
        )
        assert not has_call(calls, ASKED) and not has_call(calls, LOOK)
        assert "one-off" not in output
    assert seen[0] == seen[1]


def test_only_the_waiting_full_stop_calls_the_shared_one():
    """Both places go through `full_stop`, which is outside the shared block."""
    script = host_script()
    shared, own = script.split("# END database network layout (#2111).")
    assert "full_stop || exit 1" not in shared and "wait_for_oneoffs" not in shared
    assert len(re.findall(r"^ *(?:if ! )?layout_full_stop\b", own, re.M)) == 1
    assert own.count("    full_stop || exit 1\n") == 2


# ---------------------------------------------------------------------------
# A site that is down while the server's internet connection is bad (#4023;
# operations specification, "Production upgrades").

WITHOUT_INTERNET = {"STEWARDSHIP_WITHOUT_INTERNET": "1"}
NAMED = "again with STEWARDSHIP_WITHOUT_INTERNET=1 set"
ONLY_HERE = "this run's backup is ONLY on this server"
FAILED_COPY = (
    '{"failure_kind": "unavailable", "required_copy": "not_uploaded",'
    ' "state": "failed"}'
)
SEALED = {"database": b"the database", "files": b"the files"}
SET_MANIFEST = json.dumps(
    {
        part: {
            "file": f"{part}.sealed",
            "sealed_sha256": hashlib.sha256(content).hexdigest(),
        }
        for part, content in SEALED.items()
    }
).encode()


def with_a_backup_set(root):
    """The set the run's backup writes, beside an older one, and the uploader."""
    split_topology(root)
    older = root / "backups" / "20261226T060000Z"
    older.mkdir()
    (older / "manifest.json").write_text("{}")
    made = root / "backups" / "20261227T060000Z"
    made.mkdir()
    (made / "manifest.json").write_bytes(SET_MANIFEST)
    for part, content in SEALED.items():
        (made / f"{part}.sealed").write_bytes(content)


def site_down(tmp_path, mode, *, env=WITHOUT_INTERNET, **fake):
    """A run with web down and no internet: no registry, no DNS, no Drive."""
    values = {
        "web_down": 1,
        "pull_fail": "sha256",
        "no_google": 1,
        "upload": FAILED_COPY,
        "on_host": TARGET,
        "backup_digest": hashlib.sha256(SET_MANIFEST).hexdigest(),
        "help": CONTRACT_HELP,
        "crontab": UPLOADER_LINE,
        "prepare": with_a_backup_set,
        **fake,
    }
    return run_host(tmp_path, mode, env=env, **values)


def assert_left_down(calls):
    """Nothing was retargeted and nothing started."""
    assert not has_call(calls, " retarget-image ")
    assert not has_call(calls, " up --detach ")


@both_modes
def test_a_site_that_is_down_comes_back_without_the_internet(tmp_path, mode):
    """Nothing is fetched or copied; the backup is made and checked first."""
    calls, output, _ = site_down(tmp_path, mode)
    assert not has_call(calls, "pull --quiet") and not has_call(calls, " upload ")
    backup = first(calls, "-T backup-worker")
    assert backup < first(calls, " retarget-image ") < first(calls, " up --detach ")
    probe = (tmp_path / "state" / "probe").read_text().split()
    assert probe[probe.index("--google-address") + 1] == "8.8.8.8"
    log = (tmp_path / "logs" / "stewardship-backup.log").read_text()
    assert "egress probe (without the internet): " in log
    assert "resolving www.googleapis.com" not in output
    # The copy lock comes first, and is never opened again, which would free it.
    assert [call.split()[-1] for call in flock_calls(tmp_path)] == ["9", "8", "10"]
    assert flock_calls(tmp_path)[0] == "-E 75 -w 120 9"
    page = calls[first(calls, "curl ")]
    assert "--resolve stewardship.example.test:443:127.0.0.1" in page
    assert "every file of the backup is as its manifest says" in output
    # Said when it is so and at the end, before the line the laptop half reads.
    assert output.count(ONLY_HERE) == 2
    lines = output.splitlines()
    record = next(i for i, line in enumerate(lines) if "Replaced release: " in line)
    assert ONLY_HERE in lines[record - 1]
    assert ONLY_HERE in log


@both_modes
def test_the_variable_is_refused_while_web_runs(tmp_path, mode):
    """A site that is up never goes on without its off-site copy."""
    calls, output, _ = site_down(tmp_path, mode, status=1, web_down="")
    assert "Web runs, and STEWARDSHIP_WITHOUT_INTERNET=1 is only for" in output
    assert "Failed before anything stopped; nothing changed." in output
    assert not has_call(calls, " stop ") and not has_call(calls, "backup-worker")


NEEDS_INTERNET = {
    "pull": {"pull_fail": "sha256"},
    "name": {"no_google": 1},
    "copy failed": {"upload": FAILED_COPY},
    "copy busy": {"upload": '{"state": "busy"}'},
    "copy hangs": {"timeout": " backup-uploader upload "},
}


@both_modes
@pytest.mark.parametrize("down", [True, False], ids=["down", "up"])
@pytest.mark.parametrize("step", NEEDS_INTERNET)
def test_a_step_that_needs_the_internet_names_the_variable(tmp_path, mode, step, down):
    """Only for a site that is down; one that is up is told what it always was."""
    fake = {"pull_fail": "", "no_google": "", "upload": "", **NEEDS_INTERNET[step]}
    calls, output, _ = site_down(
        tmp_path, mode, env=None, status=1, web_down=1 if down else "", **fake
    )
    assert (NAMED in output) is down
    assert not has_call(calls, " retarget-image ")
    if down:
        assert_left_down(calls)
        assert ONLY_HERE not in output


@pytest.mark.parametrize("state", ["schema", "unavailable", "not_configured"])
def test_a_copy_refused_for_another_reason_does_not_name_it(tmp_path, state):
    """These answers are about the database or the settings."""
    fake = {"pull_fail": "", "no_google": "", "upload": json.dumps({"state": state})}
    calls, output, _ = site_down(tmp_path, "rollback", env=None, status=1, **fake)
    assert "did not complete with its off-host copy" in output
    assert NAMED not in output
    assert_left_down(calls)


def lose_a_file(made):
    """One sealed file is gone."""
    (made / "files.sealed").unlink()


def change_a_file(made):
    """One sealed file is not what the manifest says."""
    (made / "database.sealed").write_bytes(b"other")


def other_manifest(made):
    """No manifest on the disk has the digest the backup reported."""
    (made / "manifest.json").write_bytes(SET_MANIFEST + b" ")


@both_modes
@pytest.mark.parametrize("damage", [lose_a_file, change_a_file, other_manifest])
def test_a_backup_that_is_not_whole_leaves_the_site_as_it_was(tmp_path, mode, damage):
    """No way back or forward without a complete backup on the server."""

    def prepare(root):
        with_a_backup_set(root)
        damage(root / "backups" / "20261227T060000Z")

    calls, output, _ = site_down(tmp_path, mode, status=1, prepare=prepare)
    assert f"The backup is not whole on this server; abandoning the {mode}." in output
    assert "nothing is started; caddy serves the maintenance page" in output
    assert_left_down(calls)


@pytest.mark.parametrize("fake", [{"backup_unrecorded": 1}, {"backup_garbage": 1}])
def test_a_failed_backup_still_abandons_without_the_internet(tmp_path, fake):
    """The variable excuses the copy, never the backup."""
    calls, output, _ = site_down(tmp_path, "rollback", status=1, **fake)
    assert "did not complete with its off-host copy; abandoning" in output
    assert NAMED not in output
    assert_left_down(calls)


def test_checking_the_backup_has_a_logged_limit(tmp_path):
    """A disk that hangs ends the run, with nothing changed."""
    calls, output, _ = site_down(
        tmp_path, "rollback", status=1, timeout="sha256sum --check"
    )
    assert "TIMEOUT: checking the backup's files killed after" in output
    assert "(limit 1800s)" in output
    assert_left_down(calls)


@both_modes
@pytest.mark.parametrize(
    ("fake", "missing"),
    [
        ({"on_host": ""}, TARGET),
        ({"pin_caddy": "caddy:9@sha256:" + "9" * 64}, "caddy:9@sha256:" + "9" * 64),
    ],
    ids=["the release", "a service's"],
)
def test_an_image_that_is_not_here_is_refused_not_fetched(
    tmp_path, mode, fake, missing
):
    """Only what is on the server, by its digest, is started."""
    calls, output, _ = site_down(tmp_path, mode, status=1, **fake)
    assert f"{missing} is not on this host" in output
    assert not has_call(calls, "pull --quiet") and NAMED not in output
    assert_left_down(calls)


@both_modes
def test_an_upload_that_runs_refuses_before_anything_stops(tmp_path, mode):
    """Cron's uploader on a slow line: said how to stop it, not waited for."""
    calls, output, _ = site_down(
        tmp_path, mode, status=1, flock_fail=75, flock_fail_on=" 9"
    )
    assert "TIMEOUT: waiting for the off-site copy lock on" in output
    assert "(limit 120s)" in output
    assert "label=com.docker.compose.service=backup-uploader" in output
    assert "docker stop NAME" in output
    assert "Failed before anything stopped; nothing changed." in output
    assert not has_call(calls, "backup-worker") and not has_call(calls, " stop ")


@pytest.mark.parametrize("down", [True, False], ids=["down", "up"])
def test_ending_a_copy_that_hangs_names_the_variable(tmp_path, down):
    """Ctrl-C during the hours a copy may take, only where the site is down.

    From another computer that ends the view alone (#4086)."""
    _, log = interrupted_run(
        tmp_path,
        signal.SIGINT,
        "INT",
        " backup-uploader upload ",
        "background",
        run=lambda path, **kw: copied_by_uploader(path, **kw),
        web_down=1 if down else "",
    )
    assert (NAMED in log) is down
    assert ("Ctrl-C on this server itself ends it" in log) is down
    assert ("From another computer it ends only the view" in log) is down


def test_a_manifest_without_its_keys_is_no_backup(tmp_path):
    """The right digest, but nothing in it to check the files by."""
    empty = b"{}"

    def prepare(root):
        with_a_backup_set(root)
        made = root / "backups" / "20261227T060000Z"
        (made / "manifest.json").write_bytes(empty + b" ")

    calls, output, _ = site_down(
        tmp_path,
        "rollback",
        status=1,
        prepare=prepare,
        backup_digest=hashlib.sha256(empty + b" ").hexdigest(),
    )
    assert "The backup is not whole on this server" in output
    assert_left_down(calls)


@pytest.mark.parametrize(
    ("name", "whole", "status"),
    [
        ("20261225T060000Z", False, 0),
        ("20261228T060000Z", False, 0),
        ("0-copy", True, 1),
    ],
    ids=["damaged before", "damaged after", "whole, but no set's name"],
)
def test_the_set_is_found_beside_another_with_its_digest(tmp_path, name, whole, status):
    """A damaged copy hides nothing, and one under another name is no set."""

    def prepare(root):
        with_a_backup_set(root)
        made = root / "backups" / "20261227T060000Z"
        shutil.copytree(made, root / "backups" / name)
        lose_a_file(made if whole else root / "backups" / name)

    _, output, _ = site_down(tmp_path, "rollback", status=status, prepare=prepare)
    assert ("The backup is not whole on this server" in output) is bool(status)


def test_a_reused_backup_is_not_said_to_be_only_here(tmp_path):
    """The earlier run that made it may have copied it off-site (#952)."""
    first_run = {"schema_change": "1", "env": USERS, "base_fail": True}
    run_host(tmp_path, "upgrade", noop="f", status=1, **first_run)
    with_a_backup_set(tmp_path / "root")
    _, output, _ = site_down(
        tmp_path,
        "upgrade",
        noop="f",
        schema_change="1",
        env={**USERS, **WITHOUT_INTERNET},
        again=True,
    )
    assert "REUSED BACKUP" in output and ONLY_HERE not in output
    assert output.count("this run's backup may be ONLY on this server, unless") == 2


def test_a_later_failure_says_that_the_copy_is_missing(tmp_path):
    """The run's last lines, wherever it ends after the backup."""
    _, output, _ = site_down(tmp_path, "rollback", status=1, retarget_fail=1)
    assert output.count(ONLY_HERE) == 2


def test_the_variable_takes_1_or_0_and_a_production_run(tmp_path):
    """Anything else is refused before anything stops."""
    for name, value, profile, why in (
        ("bad", "yes", None, "must be 0 or 1"),
        ("local", "1", "local", "only for a Production run"),
    ):
        calls, output, _ = run_host(
            tmp_path / name,
            "upgrade",
            status=1,
            profile=profile,
            web_down=1,
            env={"STEWARDSHIP_WITHOUT_INTERNET": value},
        )
        assert why in output
        assert not has_call(calls, " stop ")


def test_the_laptop_half_passes_it_only_when_it_is_1(tmp_path):
    """Through `env`, as STEWARDSHIP_BESIDE_UPDATER; 0 changes nothing."""
    name = "STEWARDSHIP_WITHOUT_INTERNET"
    _, unset, _ = run_local(tmp_path / "unset")
    _, zero, _ = run_local(tmp_path / "zero", env={name: "0"})
    assert unset == zero and name not in unset[0]
    _, one, _ = run_local(
        tmp_path / "one", env={name: "1", "STEWARDSHIP_BESIDE_UPDATER": "1"}
    )
    sent = f'&& env STEWARDSHIP_BESIDE_UPDATER=1 {name}=1 bash "$f" '
    assert one == [unset[0].replace('&& bash "$f" ', sent)]
    _, sudo, _ = run_local(
        tmp_path / "sudo", env={name: "1", "STEWARDSHIP_HOST_SUDO": "1"}
    )
    sent = f'&& sudo -n env {name}=1 bash "$f" '
    assert sudo == [unset[0].replace('&& bash "$f" ', sent)]
    result, calls, _ = run_local(tmp_path / "bad", env={name: "yes"})
    assert result.returncode == 1 and calls == []
    assert f"{name} must be 0 or 1" in result.stderr
