"""The pre-launch dev deploy refuses a deployment already in Production (#326).

The script has no harness that could run it against a host, so this pins
the guard's query and its place: before the build, the push and the first
service stop, and exiting on anything but a clear "not activated".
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

import json
from pathlib import Path

import pytest

from . import updater_state
from .test_ops_ssh_kex import (
    NO_PQ,
    SSH_OPTIONS,
    SSH_OPTIONS_OLD,
    SSH_Q,
    SSH_Q_NONE,
    SSH_Q_OLD,
)

# This module runs the dev deploy script for real, kill paths included, so
# all of it, its static checks and any test added later too, runs only
# isolated (tests/conftest.py, #2743).
pytestmark = pytest.mark.container_only

SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "stewardship-dev-deploy.sh"


def test_the_production_guard_runs_before_anything_changes():
    """The activation check precedes every step that builds or stops."""
    text = SCRIPT.read_text()
    guard = text.index(
        "SELECT EXISTS (SELECT 1 FROM stewardship_production_request "
        "WHERE activated_at IS NOT NULL)"
    )
    refusal = text.index('if [ "$activated" != f ]; then', guard)
    assert "exit 1" in text[refusal : text.index("\nfi\n", refusal)]
    for step in ("docker build", "docker push", '"${dc[@]}" stop'):
        assert guard < text.index(step), step
    # The refusal names where a Production upgrade is described, but only
    # when the deployment is in Production: an unreadable answer (usually a
    # stopped database) says to start the database instead.
    production = text.index('if [ "$activated" = t ]; then', refusal)
    unreadable = text.index("    else\n", production)
    assert "stewardship-deployment-runbook.md#upgrade" in text[production:unreadable]
    rest = text[unreadable : text.index("\nfi\n", refusal)]
    assert "#upgrade" not in rest and "up --detach --wait postgres" in rest


def test_the_writer_guard_check_runs_before_anything_changes():
    """A host without the #293 writer guard is refused before any step."""
    text = SCRIPT.read_text()
    check = text.index("tgname='stewardship_operational_log_writer_v1'")
    refusal = text.index('if [ "$guard" != 1 ]; then', check)
    assert "exit 1" in text[refusal : text.index("\nfi\n", refusal)]
    for step in ("docker build", "docker push", '"${dc[@]}" stop'):
        assert check < text.index(step), step


def test_the_family_login_check_runs_before_anything_changes():
    """A host without the #306 Family login SQL is refused before any step."""
    text = SCRIPT.read_text()
    check = text.index("to_regprocedure('public.stewardship_family_login_v1(")
    assert "NOT has_table_privilege('pk_stewardship_web'" in text[check:]
    refusal = text.index('if [ "$family_login" != t ]; then', check)
    assert "exit 1" in text[refusal : text.index("\nfi\n", refusal)]
    for step in ("docker build", "docker push", '"${dc[@]}" stop'):
        assert check < text.index(step), step


# A stand-in for docker (and for the root-only `install -o`) that records
# every call and answers as a healthy, set-up deployment would. FAKE_NOOP is
# what the upgrade-check query answers; FAKE_RENDER_FAIL makes rendering
# it fail, FAKE_KEY_REFUSED makes it refuse the backup key (#2548),
# FAKE_YAML_CHANGED makes it refuse the deployment YAML (#4181),
# FAKE_WEB_FAIL makes web never turn healthy, and FAKE_STOP_FAIL makes
# every `compose stop` fail. FAKE_DIGESTS, when set, is what a RepoDigests
# inspect answers (a released image's pull check). FAKE_LONG_SERVICES adds
# three online services named with 100,000 characters each, after the usual
# ones: a service list that outgrows a pipe's buffer (#3378).
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "$*" >>"$FAKE_LOG"
services="postgres valkey web worker scheduler caddy"
if [ -n "$FAKE_LONG_SERVICES" ]; then
    long=$(head -c 99999 /dev/zero | tr '\0' x)
    services="$services ${long}1 ${long}2 ${long}3"
fi
# FAKE_IDLE: the old release also runs an installer that the new one, once
# retargeted, defines only under a profile (#3901).
if [ -n "$FAKE_IDLE" ] && ! grep -q " retarget-image " "$FAKE_LOG"; then
    services="$services credential-installer-metrics"
fi
if [ -n "$FAKE_STOP_FAIL" ] && [[ "$*" == *" stop "* ]]; then
    echo "stop refused by the stand-in" >&2
    exit 1
fi
if [ -n "$FAKE_RENDER_FAIL" ] && [[ "$*" == *" upgrade-check "* ]]; then
    echo "ERROR: upgrade check unavailable; run migration and grants" >&2
    exit 2
fi
if [ -n "$FAKE_KEY_REFUSED" ] && [[ "$*" == *" upgrade-check "* ]]; then
    echo "ERROR: upgrade refused: the installed backup_data file holds no" \
        "usable backup encryption key" >&2
    exit 2
fi
if [ -n "$FAKE_YAML_CHANGED" ] && [[ "$*" == *" upgrade-check "* ]]; then
    echo "ERROR: deployment YAML changed: mail_consumers. Put it back." >&2
    exit 2
fi
if [ -n "$FAKE_WEB_FAIL" ]; then
    case "$*" in
        *"up --detach --wait --wait-timeout 600 web") exit 1 ;;
        *"exec -T web pk-stewardship health"*) exit 1 ;;
    esac
fi
case "$*" in
    *"stewardship_production_request"*) echo f ;;
    *"pg_trigger WHERE tgname"*) echo 1 ;;
    *"stewardship_family_login_v1"*) echo t ;;
    *"stewardship_setup_completion"*) echo t ;;
    inspect\ --format*) echo "${FAKE_DIGESTS:-$FAKE_REPO@sha256:0123}" ;;
    inspect\ -f*) echo "caddy run" ;;
    "compose ls"*) echo '[{"Name":"stewardship","ConfigFiles":"'"$FAKE_COMPOSE"'"}]' ;;
    *" config --services" | *"ps --services --status restarting --status running")
        printf '%s\n' $services ;;
    *"ps -q caddy") echo caddy-id ;;
    *" upgrade-check "*) echo "SELECT true;" ;;
    *"PGOPTIONS"*) cat >/dev/null; echo "$FAKE_NOOP" ;;
    *"exec -T caddy sha256sum"*) sha256sum "$FAKE_CADDYFILE" ;;
    *"ps --all --format json")
        for s in $services; do
            case $s in postgres | valkey) continue ;; esac
            health=healthy
            [ -n "$FAKE_WEB_FAIL" ] && [ "$s" = web ] && health=unhealthy
            echo '{"Service":"'$s'","State":"running","Health":"'$health'"}'
        done ;;
esac
exit 0
"""


# How long the host-side script may run against the stand-ins.
REMOTE_LIMIT = 60


class Calls(list):
    """The recorded docker calls, keeping the run they came from (#3378).

    A failed lookup or exit status prints the script's exit status, its
    output and every call, so a recurrence names its own cause.
    """

    def __init__(self, calls, status, output):
        """Keep the calls, the exit status and the combined output."""
        super().__init__(calls)
        self.status, self.output = status, output

    def report(self):
        """The run as text, each long call cut to its start and its end.

        The end of a call names its services; the start, the command.
        """
        shown = "\n".join(
            f"  {i}: {call if len(call) <= 300 else call[:150] + ' ... ' + call[-150:]}"
            for i, call in enumerate(self)
        )
        return (
            f"exit status {self.status}\n--- output ---\n{self.output}\n"
            f"--- recorded docker calls ---\n{shown}"
        )


def host_part():
    """The shell that runs on the host: the block that meets the updater, from
    the upgrade's host half (#3556), then the deploy's own."""
    text = SCRIPT.read_text()
    begin = text.index("<<'REMOTE'\n") + len("<<'REMOTE'\n")
    own = text[begin : text.index("\nREMOTE\n", begin) + 1]
    return updater_state.block(updater_state.HOST) + own


def run_remote(
    tmp_path,
    noop,
    *,
    status=0,
    compose=None,
    image=None,
    digests=None,
    **fake,
):
    """Run the host-side half against the stand-in; return the docker calls.

    `fake` sets the stand-in's FAKE_* switches; `status` is the exit status
    the script must end with; `compose` is the rendered compose.json text;
    `image` is the released image to deploy (the ninth argument), and
    `digests` what the stand-in reports as that image's RepoDigests.
    The calls come back as `Calls`, which `first` reports on a miss.
    """
    import os
    import shutil
    import subprocess
    import time

    import pytest

    bash = shutil.which("bash")
    probe = subprocess.run([bash, "-c", "type mapfile"], capture_output=True)
    if probe.returncode != 0 or shutil.which("jq") is None:
        pytest.skip("the host-side script needs bash 4 or newer and jq")
    root = tmp_path / "root"
    services = root / "config" / "services"
    services.mkdir(parents=True)
    (services / "Caddyfile").write_text("caddy\n")
    if compose is not None:
        (services / "compose.json").write_text(compose)
    (root / "cache" / "static").mkdir(parents=True)
    (root / "cache" / "static" / "old.js").write_text("old")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in {
        "docker": FAKE_DOCKER,
        "install": '#!/usr/bin/env bash\nmkdir -p "${@: -1}"\n',
        # The health loop's retries need no real waiting here.
        "sleep": "#!/usr/bin/env bash\nexit 0\n",
    }.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    log = tmp_path / "docker.log"
    log.touch()
    script = tmp_path / "remote.sh"
    script.write_text(host_part())
    args = [
        bash,
        str(script),
        str(tmp_path / "build"),
        "ghcr.io/example/stewardship",
        "dev-tag",
        str(root),
        "stewardship",
        str(tmp_path / "deployment.yaml"),
        "00000000-0000-4000-8000-000000000000",
        "0",
        *([image] if image else []),
    ]
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_LOG": str(log),
        "FAKE_NOOP": noop,
        "FAKE_REPO": "ghcr.io/example/stewardship",
        "FAKE_COMPOSE": str(services / "compose.json"),
        "FAKE_CADDYFILE": str(services / "Caddyfile"),
        **({"FAKE_DIGESTS": digests} if digests is not None else {}),
        **{"FAKE_" + name.upper(): "1" for name in fake},
    }
    started = time.monotonic()
    try:
        result = subprocess.run(
            args,
            env=env,
            text=True,
            capture_output=True,
            timeout=REMOTE_LIMIT,
        )
    except subprocess.TimeoutExpired as error:
        # subprocess.run has killed the script: name what, the limit and the
        # time taken, with whatever it printed and called before then.
        elapsed = time.monotonic() - started
        output = "".join(
            part.decode(errors="replace") if isinstance(part, bytes) else part or ""
            for part in (error.stdout, error.stderr)
        )
        calls = Calls(log.read_text().splitlines(), "killed", output)
        pytest.fail(
            "TIMEOUT: the dev deploy's host-side script killed after "
            f"{elapsed:.1f}s (limit {REMOTE_LIMIT}s)\n{calls.report()}"
        )
    calls = Calls(
        log.read_text().splitlines(),
        result.returncode,
        result.stdout + result.stderr,
    )
    assert result.returncode == status, f"expected {status}; {calls.report()}"
    return calls, calls.output


def first(calls, fragment):
    """Index of the first recorded docker call containing the fragment.

    A miss fails naming the fragment and, for `Calls`, the whole run
    (#3378), rather than ending in a bare StopIteration.
    """
    found = next((i for i, call in enumerate(calls) if fragment in call), None)
    if found is None:
        run = calls.report() if isinstance(calls, Calls) else repr(calls)
        pytest.fail(f"no recorded docker call contains {fragment!r}; {run}")
    return found


def test_downtime_holds_only_what_needs_web_stopped(tmp_path):
    """Image-only work precedes the stops, and web stops last and starts first."""
    calls, output = run_remote(tmp_path, "t")
    stop_background = first(calls, " stop worker scheduler")
    stop_web = first(calls, " stop web")
    for early in (" upgrade-check ", " collect-static "):
        assert first(calls, early) < stop_background, early
    # The backup comes after the drain, while web still serves, so a
    # database-restore rollback loses only what web accepted meanwhile.
    backup = first(calls, "backup-worker")
    assert stop_background < backup < stop_web < first(calls, " retarget-image ")
    # caddy keeps serving the maintenance page; it is never stopped.
    assert not any(" stop " in call and "caddy" in call for call in calls)
    # The no-op query runs only once everything online is stopped.
    assert stop_web < first(calls, "PGOPTIONS")
    assert not any(" migration" in call for call in calls)
    assert not any("database-grants" in call for call in calls)
    start_web = first(calls, "up --detach --wait --wait-timeout 600 web")
    start_rest = first(calls, "up --detach --wait --wait-timeout 600 worker scheduler")
    assert first(calls, " retarget-image ") < start_web < start_rest
    assert output.index("Web was down for") < output.index("Starting the background")
    assert "skipped: the upgrade check answered t" in output
    static = tmp_path / "root" / "cache"
    assert not (static / "static.next").exists()
    assert (static / "static.previous" / "old.js").exists()


def test_migration_and_grants_run_without_a_clear_no_op(tmp_path):
    """Anything but "t" from the check runs both commands, after retarget."""
    calls, _ = run_remote(tmp_path, "f")
    retarget = first(calls, " retarget-image ")
    limits = first(calls, "database-grants --limits-only")
    migration = first(calls, "run --rm -T migration")
    # The migration login checks its own connection limit at startup, so
    # the limits come first (#2333); the full grants follow the migration.
    assert retarget < limits < migration < first(calls, "database-grants --config")
    assert "--confirm-deployment 00000000-0000-4000-8000-000000000000" in calls[limits]
    assert "database-provision.yaml" in calls[limits]
    assert migration < first(calls, "up --detach --wait --wait-timeout 600 web")


def test_a_long_service_list_still_starts_web_and_caddy(tmp_path):
    """Web and caddy start whatever follows them in the service list (#3378).

    The script once asked `printf | grep -qx web` under pipefail. grep -q
    quits at its match, and if printf had more to write, the SIGPIPE it got
    failed the whole test: web was never started, yet the deploy still
    ended healthy, as the stand-in reports web running. Here the services
    after web and caddy outgrow a pipe's buffer, so that race always loses.
    """
    calls, output = run_remote(tmp_path, "t", long_services=True)
    start_web = first(calls, "up --detach --wait --wait-timeout 600 web")
    assert start_web < first(calls, "up --detach --wait --wait-timeout 600 caddy")
    assert "Web was down for" in output
    assert "Web is still not healthy" not in output


def test_a_service_the_new_release_keeps_under_a_profile_is_not_started(tmp_path):
    """An idle credential installer (#3901): stopped with the others, never
    named to `up`, which would start it, and its container is removed."""
    idle = "credential-installer-metrics"
    compose = {"services": {"web": {}, idle: {"profiles": [idle]}}}
    calls, output = run_remote(tmp_path, "t", compose=json.dumps(compose), idle=True)
    assert idle in calls[first(calls, " stop worker scheduler")]
    assert not any(idle in call for call in calls if " up " in call)
    removal = first(calls, " rm --force ")
    assert calls[removal].endswith(" rm --force " + idle)
    assert first(calls, "--wait-timeout 600 worker scheduler") < removal
    assert "all 4 online services are running and healthy" in output


def test_nothing_is_removed_without_a_service_that_has_a_profile(tmp_path):
    """Without a name, Compose would remove every stopped service."""
    calls, _ = run_remote(tmp_path, "t", compose='{"services": {"web": {}}}')
    assert not any(" rm --force" in call for call in calls)


def test_the_check_answer_is_shown_when_both_commands_run(tmp_path):
    """The deploy log says why migration and grants ran."""
    _, output = run_remote(tmp_path, "f")
    assert "running both: the upgrade check answered: f" in output


def test_a_failed_render_runs_both_commands(tmp_path):
    """Without a rendered query there is no proof, so both commands run."""
    calls, output = run_remote(tmp_path, "t", render_fail=True)
    assert not any("PGOPTIONS" in call for call in calls)
    migration = first(calls, "run --rm -T migration")
    assert first(calls, "database-grants --limits-only") < migration
    assert migration < first(calls, "database-grants --config")
    assert "upgrade check could not be rendered" in output
    assert "answered: no query (the render failed)" in output
    # The check's own line stays visible; only a key refusal adds the hint.
    assert "ERROR: upgrade check unavailable" in output
    assert "backups will refuse" not in output


def test_a_refused_backup_key_names_what_backups_need(tmp_path):
    """A dev deployment with no openssl backup key deploys as on a failed
    render, and is told why its backups will refuse (#2548)."""
    calls, output = run_remote(tmp_path, "t", key_refused=True)
    assert not any("PGOPTIONS" in call for call in calls)
    assert first(calls, "run --rm -T migration") < first(
        calls, "database-grants --config"
    )
    assert "ERROR: upgrade refused: the installed backup_data file" in output
    hint = output.index("backups will refuse (CRITICAL) until the backup_data")
    assert output.index("upgrade check could not be rendered") < hint
    assert "ML-KEM-1024 public key made with openssl" in output[hint:]


def test_a_changed_deployment_yaml_ends_the_deploy_with_the_site_up(tmp_path):
    """The retarget would refuse it with the site down (#4181)."""
    calls, output = run_remote(tmp_path, "t", status=1, yaml_changed=True)
    assert "ERROR: deployment YAML changed: mail_consumers." in output
    assert "Nothing has stopped." in output
    assert "migration and grants will run" not in output
    for later in (" stop ", " collect-static ", " retarget-image "):
        assert not any(later in call for call in calls), calls.report()


def test_web_that_never_turns_healthy_fails_the_deploy(tmp_path):
    """The background services still start, and the run fails naming web."""
    calls, output = run_remote(tmp_path, "t", status=1, web_fail=True)
    assert first(calls, "up --detach --wait --wait-timeout 600 web") < first(
        calls, "up --detach --wait --wait-timeout 600 worker scheduler"
    )
    assert "Web is still not healthy after" in output
    assert "Web was down for" not in output
    assert "web health check still failing" in output
    assert "web: running unhealthy" in output


def test_the_replaced_image_is_named_before_retargeting(tmp_path):
    """A failed deploy can be rolled back to the digest the log names (#309)."""
    old = "ghcr.io/example/stewardship@sha256:" + "a" * 64
    compose = json.dumps({"services": {"web": {"image": old}}})
    _, output = run_remote(tmp_path, "t", compose=compose)
    assert f"replacing {old}" in output
    assert output.index(f"replacing {old}") < output.index("Migration and grants")


def test_a_failed_stop_ends_the_deploy_and_says_why(tmp_path):
    """A stop error is shown, and nothing is retargeted after it (#309)."""
    calls, output = run_remote(tmp_path, "t", status=1, stop_fail=True)
    assert "stop refused by the stand-in" in output
    assert not any(" retarget-image " in call for call in calls)


RELEASE = "ghcr.io/example/stewardship@sha256:" + "b" * 64


def test_a_released_image_is_pulled_not_built(tmp_path):
    """STEWARDSHIP_IMAGE deploys that digest: pulled, verified, never built."""
    calls, output = run_remote(tmp_path, "t", image=RELEASE, digests=RELEASE)
    assert not any(call.startswith(("build ", "push ")) for call in calls)
    pull = calls.index(f"pull --quiet {RELEASE}")
    # Every guard still comes first, and the pull precedes every stop.
    for guard in (
        "stewardship_production_request",
        "pg_trigger WHERE tgname",
        "stewardship_family_login_v1",
    ):
        assert first(calls, guard) < pull, guard
    assert pull < first(calls, "inspect --format") < first(calls, " stop ")
    assert f"Deploying released image {RELEASE}" in output
    assert "Building" not in output and "Pushing" not in output
    assert f"--image {RELEASE}" in calls[first(calls, " retarget-image ")]
    assert f"Deployed {RELEASE}" in output


def test_a_pulled_image_without_the_reference_is_refused(tmp_path):
    """A pull that does not carry exactly the named digest stops the deploy."""
    other = "ghcr.io/example/stewardship@sha256:" + "c" * 64
    calls, output = run_remote(tmp_path, "t", status=1, image=RELEASE, digests=other)
    assert "does not carry" in output
    assert not any(" stop " in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)


def test_a_bad_image_reference_is_refused_before_any_docker_call(tmp_path):
    """Host side: a malformed reference or another repository never runs docker."""
    for n, bad in enumerate(
        (
            "ghcr.io/other/stewardship@sha256:" + "b" * 64,
            "ghcr.io/example/stewardship:v0.3.0",
            "ghcr.io/example/stewardship@sha256:" + "B" * 64,
            "ghcr.io/example/stewardship@sha256:" + "b" * 63,
            RELEASE + "0",
        )
    ):
        calls, output = run_remote(tmp_path / str(n), "t", status=1, image=bad)
        assert calls == [], bad
        assert "refusing" in output, bad


def test_the_local_side_refuses_a_bad_image_before_ssh(tmp_path):
    """Local side: a bad STEWARDSHIP_IMAGE is refused before ssh or git runs."""
    import os
    import subprocess

    import pytest

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    for name in ("ssh", "docker", "git"):
        (bin_dir / name).write_text(
            "#!/bin/sh\n"
            + (SSH_Q if name == "ssh" else "")
            + f'echo "{name} $*" >>"{log}"\n'
        )
        (bin_dir / name).chmod(0o755)
    # The stand-in ssh now answers `ssh -Q kex` (#2594), so it runs; the
    # Compose test container mounts /tmp noexec and cannot run it (as in
    # run_local), but the other CI jobs still run this test.
    try:
        # Asking the stand-in ssh for its key exchanges logs nothing.
        subprocess.run([str(bin_dir / "ssh"), "-Q", "kex"], capture_output=True)
    except PermissionError:
        pytest.skip("the temporary directory cannot run the stand-in programs")
    for bad in (
        "ghcr.io/other/stewardship@sha256:" + "b" * 64,
        "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "b" * 10,
    ):
        result = subprocess.run(
            ["bash", str(SCRIPT)],
            env={
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "STEWARDSHIP_HOST": "host.invalid",
                "STEWARDSHIP_UUID": "00000000-0000-4000-8000-000000000000",
                "STEWARDSHIP_IMAGE": bad,
            },
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert result.returncode == 1, bad
        assert "STEWARDSHIP_IMAGE must be" in result.stderr
        assert not log.exists(), log.read_text()


def run_local(tmp_path, status=0, ssh_q=SSH_Q, **env):
    """Run the local half with stand-ins for ssh, git and docker.

    Returns the recorded calls and the script's output. The stand-in ssh
    keeps its last input in `calls.log.sent`, so nothing runs on a host.
    """
    import os
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    log = tmp_path / "calls.log"
    log.touch()
    stubs = {
        # FAKE_SSH_HANG: the ssh never ends (exec, so the limit's TERM
        # reaches the sleep itself).
        "ssh": ssh_q + 'echo "ssh $*" >>"$FAKE_LOG"; cat >"$FAKE_LOG.sent"\n'
        '[ -z "$FAKE_SSH_HANG" ] || exec sleep 30',
        "docker": 'echo "docker $*" >>"$FAKE_LOG"',
        "git": 'echo "git $*" >>"$FAKE_LOG"\n'
        '[ "$*" = "rev-parse --show-toplevel" ] && echo "$FAKE_TOP"; exit 0',
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (bin_dir / name).chmod(0o755)
    # The Compose test container mounts /tmp noexec, so the stand-ins could
    # not run there; the other CI jobs still run these tests.
    try:
        subprocess.run([str(bin_dir / "docker")], env={"FAKE_LOG": os.devnull})
    except PermissionError:
        import pytest

        pytest.skip("the temporary directory cannot run the stand-in programs")
    base = {k: v for k, v in os.environ.items() if not k.startswith("STEWARDSHIP_")}
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            **base,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FAKE_LOG": str(log),
            "FAKE_TOP": str(tmp_path),
            "STEWARDSHIP_HOST": "host.invalid",
            "STEWARDSHIP_UUID": "00000000-0000-4000-8000-000000000000",
            **env,
        },
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == status, result.stderr
    return log.read_text().splitlines(), result.stdout + result.stderr


OFFICIAL = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "d" * 64


def test_the_local_side_sends_a_valid_image_without_git(tmp_path):
    """A valid STEWARDSHIP_IMAGE skips the checkout and is the ninth argument."""
    calls, _ = run_local(tmp_path, STEWARDSHIP_IMAGE=OFFICIAL)
    assert not any(call.startswith(("git ", "docker ")) for call in calls)
    # Every ssh requires a post-quantum key exchange (#2594).
    assert len(calls) == 1
    assert calls[0].startswith(f"ssh {SSH_OPTIONS} host.invalid ")
    # build repo tag(empty) root project yaml uuid debug image, %q-quoted.
    assert " 00000000-0000-4000-8000-000000000000 0 " + OFFICIAL + " ; rc=" in calls[0]
    assert " '' /opt/parishkit " in calls[0]
    # What the host runs: the updater's block (#3556), then the deploy's own.
    assert (tmp_path / "calls.log.sent").read_text() == host_part()


def test_the_post_quantum_exchange_this_ssh_knows_is_required(tmp_path):
    """An older ssh offers the name it knows; one that knows none is refused
    before any connection, git or Docker call (#2594)."""
    calls, _ = run_local(tmp_path / "old", ssh_q=SSH_Q_OLD, STEWARDSHIP_IMAGE=OFFICIAL)
    assert len(calls) == 1
    assert calls[0].startswith(f"ssh {SSH_OPTIONS_OLD} host.invalid ")
    for n, env in enumerate(({"STEWARDSHIP_IMAGE": OFFICIAL}, {})):
        calls, output = run_local(tmp_path / str(n), status=1, ssh_q=SSH_Q_NONE, **env)
        assert NO_PQ in output
        assert calls == []


def test_debug_logging_defaults_off_only_for_a_released_image(tmp_path):
    """Digest mode defaults to 0, a checkout build to 1; explicit wins."""
    uuid = " 00000000-0000-4000-8000-000000000000 "
    calls, output = run_local(tmp_path / "a", STEWARDSHIP_IMAGE=OFFICIAL)
    assert uuid + "0 " + OFFICIAL in calls[-1]
    assert "Debug logging: 0 (default for a released image)" in output
    calls, output = run_local(
        tmp_path / "b", STEWARDSHIP_IMAGE=OFFICIAL, STEWARDSHIP_DEBUG_LOGGING="1"
    )
    assert uuid + "1 " + OFFICIAL in calls[-1]
    assert "Debug logging: 1 (from STEWARDSHIP_DEBUG_LOGGING)" in output
    calls, output = run_local(tmp_path / "c")
    assert any(call.startswith("git ") for call in calls)
    # The build path is %q-quoted into the upload's remote command (PS-R-001).
    upload = next(call for call in calls if " rm -rf " in call)
    assert upload.endswith(
        "rm -rf /var/tmp/stewardship-build && mkdir -p /var/tmp/stewardship-build"
        " && tar -xzf - -C /var/tmp/stewardship-build"
    )
    assert calls[-1].split(" ; rc=")[0].endswith(uuid + "1 ''")
    assert "Debug logging" not in output


def test_the_retired_bulk_switch_is_neither_passed_nor_refused(tmp_path):
    """The bulk Family send is the only path (#2520); the old variable is ignored."""
    calls, output = run_local(
        tmp_path,
        STEWARDSHIP_IMAGE=OFFICIAL,
        STEWARDSHIP_BULK_FAMILY_SEND="yes",
    )
    # The image is the last (ninth) argument; there is no tenth.
    assert calls[0].endswith(OFFICIAL + ' ; rc=$?; rm -f "$f"; exit $rc')
    assert "BULK" not in output


def test_the_host_side_passes_no_bulk_variable(tmp_path):
    """retarget-image renders the bulk path's own defaults (#2520)."""
    calls, output = run_remote(tmp_path, "t")
    assert first(calls, " retarget-image ") >= 0
    assert not any("BULK" in call for call in calls)
    assert "bulk" not in output.lower()


def test_a_hung_ssh_is_killed_at_its_limit_and_logged(tmp_path):
    """Each ssh has a time limit; a kill names what, the limit and the time.

    #2671 F2 (PS-R-012, PS-R-014). The stand-in ssh never ends; the run
    fails with the limit's status. Kills a stand-in, so it runs in CI or a
    container only.
    """
    calls, output = run_local(
        tmp_path,
        status=124,
        STEWARDSHIP_IMAGE=OFFICIAL,
        STEWARDSHIP_DEPLOY_TIMEOUT="1",
        FAKE_SSH_HANG="1",
    )
    assert len(calls) == 1 and calls[0].startswith(f"ssh {SSH_OPTIONS} host.invalid ")
    assert "TIMEOUT: the deploy on host.invalid killed after " in output
    assert "s (limit 1s)" in output


def test_a_bad_ssh_limit_is_refused_before_ssh(tmp_path):
    """A limit that is not 1-86400 seconds is refused before any call."""
    for n, (name, value) in enumerate(
        (
            ("STEWARDSHIP_DEPLOY_TIMEOUT", "0"),
            ("STEWARDSHIP_UPLOAD_TIMEOUT", "x"),
            ("STEWARDSHIP_DEPLOY_TIMEOUT", "86401"),
        )
    ):
        calls, output = run_local(
            tmp_path / str(n), status=1, STEWARDSHIP_IMAGE=OFFICIAL, **{name: value}
        )
        assert calls == [], name
        assert "must be 1-86400 seconds" in output
