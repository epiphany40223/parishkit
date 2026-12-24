"""Pruning old release images after a scripted upgrade (#1661).

`tools/stewardship-prune-images.sh` runs on the host against Docker, so
these tests run it with a stand-in `docker` (a small Python program over a
JSON state file) that answers the few commands the script uses and records
every call. They pin which images are kept (any container's, the protected
release and rollback target, the newest N, anything of another repository),
that a dry run removes nothing, that a failure is reported without
stopping the rest, and that a failed lookup of what to keep stops it. The
local half of `tools/stewardship-upgrade.sh` is run with a recording `ssh`
to pin that it prunes only after a successful run that reported a
different replaced release, protects that release, removes by default
(a dry run only when asked), and never fails because pruning did.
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
import re
import shlex
import subprocess
import textwrap

import pytest

from tests.stewardship.host_stubs import install_gnutimeout
from tests.stewardship.test_ops_ssh_kex import SSH_Q
from tests.stewardship.test_upgrade_script import (
    OFFICIAL_REPO,
    PRUNE,
    SCRIPT,
    UUID,
    executable_stub,
)

# This module runs the prune script for real, kill paths included, so all of
# it, its static checks and any test added later too, runs only isolated
# (tests/conftest.py, #2743).
pytestmark = pytest.mark.container_only

REPO = "ghcr.io/example/stewardship"
OTHER = "docker.io/library/postgres"

FAKE_DOCKER = textwrap.dedent(
    '''
    """A stand-in docker CLI for the prune script's tests."""
    import json, os, sys, time

    state_path = os.environ["FAKE_DOCKER_STATE"]
    with open(state_path) as f:
        state = json.load(f)
    with open(os.environ["FAKE_DOCKER_CALLS"], "a") as f:
        f.write(" ".join(sys.argv[1:]) + "\\n")
    with open(os.environ["FAKE_DOCKER_CALLS"] + ".groups", "a") as f:
        f.write(f"{os.getpgrp()}\\n")
    args = sys.argv[1:]

    def refs(image):
        """Every reference an image carries, tags then digests."""
        return image["tags"] + image["digests"]

    def name(ref):
        """The repository part of a tag or digest reference."""
        if "@" in ref:
            return ref.split("@")[0]
        head, _, tail = ref.rpartition(":")
        return head if head and "/" not in tail else ref

    def find(ref):
        """The image a reference or ID names, or None."""
        for image in state["images"]:
            if ref == image["id"] or ref in refs(image):
                return image
        return None

    if args[:2] == ["info", "--format"]:
        print(state["root"])
    elif args[:1] == ["ps"]:
        if state.get("ps_fail"):
            sys.exit(1)
        for container in state["containers"]:
            print(container["id"])
    elif args[:2] == ["inspect", "--format"]:
        by_id = {c["id"]: c["image"] for c in state["containers"]}
        for cid in args[3:]:
            print(args[2].replace("{{.Image}}", by_id[cid]))
    elif args[:3] == ["image", "inspect", "--format"]:
        if args[4] in state.get("inspect_fail", []):
            print("Error response from daemon: i/o timeout", file=sys.stderr)
            sys.exit(1)
        image = find(args[4])
        if image is None:
            print("Error: No such image: " + args[4], file=sys.stderr)
            sys.exit(1)
        if args[3] == "{{.Id}}":
            print(image["id"])
        else:
            print(
                image["created"], image["id"], image["size"],
                ",".join(image["tags"]) + "," + ",".join(image["digests"]),
            )
    elif args[:2] == ["image", "ls"]:
        wanted = args[args.index("--filter") + 1].removeprefix("reference=")
        for image in state["images"]:
            if any(name(ref) == wanted for ref in refs(image)):
                print(image["id"])
    elif args[:2] == ["image", "rm"]:
        image = find(args[2])
        used = any(c["image"] == args[2] for c in state["containers"])
        if image is None or used or args[2] in state.get("rm_fail", []):
            print("Error response from daemon: conflict: unable to remove",
                  file=sys.stderr)
            sys.exit(1)
        state["images"].remove(image)
        with open(state_path, "w") as f:
            json.dump(state, f)
        print("Deleted: " + args[2])
    elif args[:3] == ["builder", "prune", "--force"]:
        if state.get("builder_hang"):
            time.sleep(60)
        if state.get("builder_fail"):
            print("Error: builder unavailable", file=sys.stderr)
            sys.exit(1)
        print("Total reclaimed space: 3.1GB")
    else:
        print("fake docker: unexpected " + " ".join(args), file=sys.stderr)
        sys.exit(99)
    '''
)


def image(n, created, repo=REPO, tags=(), size=380 * 1048576):
    """One fake image: ID n, its creation time and its references."""
    image_id = "sha256:" + f"{n:x}" * 64
    return {
        "id": image_id[:71],
        "created": created,
        "size": size,
        "tags": list(tags),
        "digests": [f"{repo}@sha256:" + f"{n:x}" * 64],
    }


def ids(images):
    """The IDs of the given fake images."""
    return {i["id"] for i in images}


def run_prune(tmp_path, images, *args, containers=(), env=None, command=None, **extra):
    """Run the prune script with the stand-in docker.

    `env` adds environment variables; `command` is a whole command to run in
    place of the script with `args`, with nothing of this process's
    environment but its PATH, as the updater runs one
    (`hosttools.syscalls.BASE_ENVIRONMENT`); `extra` goes into the fake's
    state. The process group of each docker call is in `docker.calls.groups`.
    Returns (result, docker calls, the image IDs left on the fake host).
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    bin_dir = tmp_path / "bin"
    fake = tmp_path / "fake_docker.py"
    fake.write_text(FAKE_DOCKER)
    executable_stub(bin_dir, "docker", f'exec "{sys.executable}" -I "{fake}" "$@"')
    state = tmp_path / "state.json"
    calls = tmp_path / "docker.calls"
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    state.write_text(
        json.dumps(
            {
                "root": str(tmp_path),
                "images": images,
                "containers": [
                    {"id": f"c{n}" * 8, "image": image_id}
                    for n, image_id in enumerate(containers)
                ],
                **extra,
            }
        )
    )
    env = {
        **({"LC_ALL": "C.UTF-8"} if command else os.environ),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_DOCKER_STATE": str(state),
        "FAKE_DOCKER_CALLS": str(calls),
        "STEWARDSHIP_LOG_DIR": str(logs),
        **(env or {}),
    }
    result = subprocess.run(
        command or ["bash", str(PRUNE), "--repo", REPO, *args],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
    )
    left = {i["id"] for i in json.loads(state.read_text())["images"]}
    recorded = calls.read_text().splitlines() if calls.exists() else []
    return result, recorded, left


def releases():
    """Eight release images, oldest first, created a day apart."""
    return [image(n, f"2026-10-{10 + n:02d}T03:00:00.{n}Z") for n in range(1, 9)]


def test_keeps_running_stopped_protected_newest_and_other_repositories(tmp_path):
    """Only unprotected older release images of the repository are removed."""
    rel = releases()
    running, stopped, rollback = rel[7], rel[0], rel[1]
    other = image(9, "2020-01-01T00:00:00Z", repo=OTHER, tags=[f"{OTHER}:16"])
    shared = image(10, "2020-01-02T00:00:00Z", tags=[f"{OTHER}:mirror"])
    result, calls, left = run_prune(
        tmp_path,
        [*rel, other, shared],
        "--keep",
        "2",
        "--protect",
        rel[1]["digests"][0],
        "--protect",
        f"{REPO}@sha256:" + "f" * 64,
        containers=[running["id"], stopped["id"]],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    # Kept: the running and the stopped container's images, the protected
    # rollback target, the two newest others (6 and 7), the other
    # repository's image and the one shared with another repository.
    assert left == ids([running, stopped, rollback, rel[6], rel[5], other, shared])
    removed = [c.split()[2] for c in calls if c.startswith("image rm")]
    assert sorted(removed) == sorted(ids(rel[2:5]))
    assert "builder prune --force" in calls
    # Nothing but per-image removal and the build cache: no blanket prune,
    # no volume, no other repository listed.
    assert not any(
        "volume" in c or ("prune" in c and not c.startswith("builder")) for c in calls
    )
    assert [c for c in calls if c.startswith("image ls")] == [
        f"image ls --no-trunc --quiet --filter reference={REPO}"
    ]
    out = result.stdout
    assert "(used by a container)" in out
    assert f"(protected ({rel[1]['digests'][0]}))" in out
    assert "(one of the 2 newest)" in out
    assert f"also named outside {REPO}" in out
    assert "protected image not on this host" in out
    assert "build cache cleared: Total reclaimed space: 3.1GB" in out
    assert "==> Removed 3 image(s); freed" in out
    log = next((tmp_path / "logs").glob("stewardship-prune-*.log")).read_text()
    assert "removed" in log and "==> Removed 3 image(s)" in log


def test_the_default_keeps_four_newest_besides_the_running_release(tmp_path):
    """Without --keep, the running release plus the four newest others stay."""
    rel = releases()
    result, _, left = run_prune(tmp_path, rel, containers=[rel[7]["id"]])
    assert result.returncode == 0, result.stdout + result.stderr
    assert left == ids(rel[3:])


def test_a_dry_run_removes_nothing(tmp_path):
    """A dry run lists what would go and removes no image and no cache."""
    rel = releases()
    result, calls, left = run_prune(
        tmp_path, rel, "--dry-run", "--keep", "1", containers=[rel[7]["id"]]
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert left == ids(rel)
    assert not any(c.startswith(("image rm", "builder")) for c in calls)
    assert result.stdout.count("would remove") == 6
    assert "would clear the build cache" in result.stdout
    assert "==> Removed 0 image(s)" in result.stdout


def test_the_build_cache_can_be_kept(tmp_path):
    """--keep-build-cache leaves the build cache alone."""
    result, calls, _ = run_prune(tmp_path, releases(), "--keep-build-cache")
    assert result.returncode == 0
    assert not any(c.startswith("builder") for c in calls)
    assert "build cache kept" in result.stdout


def test_a_failed_removal_is_reported_and_the_rest_continues(tmp_path):
    """One refused removal and a failed cache prune: exit 1, others removed."""
    rel = releases()
    result, _, left = run_prune(
        tmp_path,
        rel,
        "--keep",
        "1",
        containers=[rel[7]["id"]],
        rm_fail=[rel[3]["id"]],
        builder_fail=True,
    )
    assert result.returncode == 1
    assert left == ids([rel[7], rel[6], rel[3]])
    assert "WARNING: could not remove" in result.stdout
    assert "WARNING: could not clear the build cache" in result.stdout


def test_a_failed_lookup_removes_nothing(tmp_path):
    """When the containers cannot be listed, nothing is removed at all."""
    rel = releases()
    result, calls, left = run_prune(tmp_path, rel, "--keep", "1", ps_fail=True)
    assert result.returncode == 1
    assert left == ids(rel)
    assert not any(c.startswith(("image rm", "builder")) for c in calls)
    assert "WARNING: pruning stopped" in result.stdout


def test_a_failed_protect_lookup_removes_nothing(tmp_path):
    """Only "No such image" lets a protected image be skipped.

    A daemon error while resolving a protected image would silently drop
    that protection, so the run stops before any removal.
    """
    rel = releases()
    result, calls, left = run_prune(
        tmp_path,
        rel,
        "--keep",
        "1",
        "--protect",
        rel[1]["digests"][0],
        containers=[rel[7]["id"]],
        inspect_fail=[rel[1]["digests"][0]],
    )
    assert result.returncode == 1
    assert left == ids(rel)
    assert not any(c.startswith(("image rm", "image ls", "builder")) for c in calls)
    assert (
        f"WARNING: could not look up protected image {rel[1]['digests'][0]}: "
        "Error response from daemon: i/o timeout"
    ) in result.stdout
    assert "WARNING: pruning stopped" in result.stdout


def test_bad_options_are_usage_errors(tmp_path):
    """A keep count outside 1-99 or an unknown option touches nothing."""
    for n, args in enumerate((["--keep", "0"], ["--keep", "x"], ["--bogus"])):
        result, calls, _ = run_prune(tmp_path / str(n), releases(), *args)
        assert result.returncode == 2, args
        assert calls == [], args
    for value in ("0", "x", "86401"):
        result, calls, _ = run_prune(
            tmp_path / f"limit{value}",
            releases(),
            env={"STEWARDSHIP_PRUNE_CALL_TIMEOUT": value},
        )
        assert result.returncode == 2, value
        assert "STEWARDSHIP_PRUNE_CALL_TIMEOUT" in result.stderr
        assert calls == [], value


def test_a_hung_docker_call_is_killed_and_logged(tmp_path):
    """Each docker call has its own limit (#2671 F1, PS-R-012, PS-R-014).

    A build cache prune that never ends is killed at the limit; the kill
    is logged with what, the limit and the elapsed time, on stderr and in
    the host log, and the run fails as for any failed prune.
    """
    rel = releases()
    result, _, left = run_prune(
        tmp_path,
        rel,
        "--keep",
        "1",
        containers=[rel[7]["id"]],
        builder_hang=True,
        env={"STEWARDSHIP_PRUNE_CALL_TIMEOUT": "1"},
    )
    assert result.returncode == 1
    assert left == ids([rel[7], rel[6]])
    # The removal's own output is captured, so the line may reach either.
    output = result.stdout + result.stderr
    line = "TIMEOUT: docker builder prune killed after "
    assert line in output and "s (limit 1s)" in output
    assert "WARNING: could not clear the build cache" in result.stdout
    (log,) = (tmp_path / "logs").glob("stewardship-prune-*.log")
    assert line in log.read_text()


def test_every_docker_call_prefers_gnus_timeout(tmp_path):
    """With a `gnutimeout` on the host (Ubuntu 26.04), each call runs under it
    (#3563)."""
    install_gnutimeout(tmp_path / "bin")
    rel = releases()
    result, calls, _ = run_prune(
        tmp_path, rel, "--keep", "1", containers=[rel[7]["id"]]
    )
    assert result.returncode == 0, result.stdout + result.stderr
    asked = (tmp_path / "bin" / "gnutimeout.calls").read_text().splitlines()
    assert calls and asked == [f"--kill-after=10 600 docker {call}" for call in calls]


# ---------------------------------------------------------------------------
# The local half: when and how it prunes.

REPLACED = f"{OFFICIAL_REPO}@sha256:" + "a" * 64
IMAGE = f"{OFFICIAL_REPO}@sha256:" + "d" * 64
NOTES = "    Record in the operators' notes. Replaced release: "


def run_upgrade(
    tmp_path, *args, host_rc=0, prune_rc=0, env=None, last=NOTES + REPLACED
):
    """Run the local half with an ssh that answers as a finished host half.

    The first ssh call ends as a successful host half does, its last line
    `last` (by default naming the replaced release); the second (the
    pruning) exits with prune_rc.
    """
    bin_dir = tmp_path / "bin"
    calls = tmp_path / "ssh.calls"
    executable_stub(
        bin_dir,
        "ssh",
        f"""{SSH_Q}echo "ssh $*" >>"{calls}"; cat >/dev/null
n=$(wc -l <"{calls}")
if [ "$n" -eq 1 ]; then
    echo "==> Upgraded"
    printf '%s\\n' {shlex.quote(last)}
    exit {host_rc}
fi
echo "pruned"; exit {prune_rc}""",
    )
    base = {k: v for k, v in os.environ.items() if not k.startswith("STEWARDSHIP_")}
    full = {
        **base,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STEWARDSHIP_HOST": "host.invalid",
        "STEWARDSHIP_UUID": UUID,
        "STEWARDSHIP_IMAGE": IMAGE,
        **(env or {}),
    }
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        env=full,
        text=True,
        capture_output=True,
        timeout=30,
    )
    recorded = calls.read_text().splitlines() if calls.exists() else []
    return result, recorded


def test_a_successful_upgrade_prunes_keeping_both_releases(tmp_path):
    """The pruning protects the started and the replaced release.

    By default it removes (#1671); STEWARDSHIP_PRUNE=on says so explicitly
    and STEWARDSHIP_PRUNE=dry-run only lists what it would remove.
    """
    for n, mode in enumerate(((), ("--rollback",))):
        for prune, tail in (
            ({}, ""),
            ({"STEWARDSHIP_PRUNE": "on"}, ""),
            ({"STEWARDSHIP_PRUNE": "dry-run"}, " --dry-run"),
        ):
            tag = prune.get("STEWARDSHIP_PRUNE", "default")
            result, calls = run_upgrade(tmp_path / f"{n}{tag}", *mode, env=prune)
            assert result.returncode == 0, result.stderr
            assert len(calls) == 2
            assert (
                f'bash "$f" --repo {OFFICIAL_REPO} --keep 4 --protect {IMAGE} '
                f"--protect {REPLACED}{tail} ; rc="
            ) in calls[1]
            assert "Replaced release" in result.stdout and "pruned" in result.stdout


def test_an_unknown_replaced_release_skips_pruning(tmp_path):
    """No pruning unless the last line names a release digest of the repo.

    The replaced release is the rollback target, so a missing, reworded,
    empty or malformed report means nothing is pruned, even with
    STEWARDSHIP_PRUNE=on, and the upgrade still succeeds.
    """
    for n, last in enumerate(
        (
            "==> Upgraded to the new release",
            "    Record in the operator's notes. Replaced release: " + REPLACED,
            "    Replaced: " + REPLACED,
            NOTES,
            NOTES + f"{OFFICIAL_REPO}@sha256:" + "a" * 63,
            NOTES + f"{OFFICIAL_REPO}@sha256:" + "A" * 64,
            NOTES + "ghcr.io/other/stewardship@sha256:" + "a" * 64,
            NOTES + f"{OFFICIAL_REPO}:v1.0.0",
            NOTES + REPLACED + " ",
            # The report is not the last line, so it is not trusted.
            NOTES + REPLACED + "\nsomething after it",
        )
    ):
        result, calls = run_upgrade(
            tmp_path / str(n), env={"STEWARDSHIP_PRUNE": "on"}, last=last
        )
        assert result.returncode == 0, (last, result.stderr)
        assert len(calls) == 1, last
        assert "old release images are not pruned" in result.stderr, last


def test_a_same_version_rerun_skips_pruning(tmp_path):
    """A re-run that replaced the release with itself does not prune.

    The release before it is not known by name then; the next upgrade
    prunes.
    """
    result, calls = run_upgrade(
        tmp_path, env={"STEWARDSHIP_PRUNE": "on"}, last=NOTES + IMAGE
    )
    assert result.returncode == 0, result.stderr
    assert len(calls) == 1
    assert f"replaced {IMAGE} with itself" in result.stderr


def test_the_pruning_settings_reach_the_host(tmp_path):
    """Keep count, dry run and the build cache switch become options."""
    result, calls = run_upgrade(
        tmp_path,
        env={
            "STEWARDSHIP_PRUNE": "dry-run",
            "STEWARDSHIP_KEEP_RELEASES": "7",
            "STEWARDSHIP_KEEP_BUILD_CACHE": "1",
        },
    )
    assert result.returncode == 0, result.stderr
    assert (
        f"--keep 7 --protect {IMAGE} --protect {REPLACED} --dry-run "
        "--keep-build-cache ; rc="
    ) in calls[1]
    result, calls = run_upgrade(tmp_path / "off", env={"STEWARDSHIP_PRUNE": "off"})
    assert result.returncode == 0 and len(calls) == 1


def test_the_host_sudo_option_runs_the_pruning_under_sudo(tmp_path):
    """STEWARDSHIP_HOST_SUDO=1 (#2548) runs both host scripts as `sudo -n bash`."""
    result, calls = run_upgrade(tmp_path, env={"STEWARDSHIP_HOST_SUDO": "1"})
    assert result.returncode == 0, result.stderr
    assert len(calls) == 2
    assert 'cat > "$f" && sudo -n bash "$f" ' in calls[0]
    assert f'cat > "$f" && sudo -n bash "$f" --repo {OFFICIAL_REPO} ' in calls[1]
    result, calls = run_upgrade(tmp_path / "unset")
    assert result.returncode == 0, result.stderr
    assert not any("sudo" in call for call in calls)


def test_a_failed_pruning_never_fails_the_upgrade(tmp_path):
    """The upgrade succeeded, so a pruning failure is only a warning.

    That holds for the default (real removal), an explicit mode, a
    rollback, and an ssh failure (255) as much as the script's own exit 1.
    """
    cases = [
        ((), {}, 1),
        ((), {}, 255),
        (("--rollback",), {}, 1),
        ((), {"STEWARDSHIP_PRUNE": "on"}, 1),
        ((), {"STEWARDSHIP_PRUNE": "dry-run"}, 1),
    ]
    for n, (mode, env, rc) in enumerate(cases):
        result, calls = run_upgrade(tmp_path / str(n), *mode, prune_rc=rc, env=env)
        assert result.returncode == 0, (mode, env, rc, result.stderr)
        assert len(calls) == 2
        assert "WARNING: pruning old release images failed" in result.stderr


def test_a_hung_pruning_is_killed_logged_and_never_fails_the_upgrade(tmp_path):
    """A pruning ssh that outlives its limit is killed and only warned about.

    The stand-in's second call sleeps far past a 1 s limit; the run must end
    well before that sleep, exit 0, and log what was killed, the limit and
    the elapsed time, on standard error and in the operator log (#2671).
    """
    bin_dir = tmp_path / "bin"
    executable_stub(
        bin_dir,
        "ssh",
        f"""{SSH_Q}cat >/dev/null
if [ ! -e "$0.seen" ]; then
    touch "$0.seen"
    echo "==> Upgraded"
    printf '%s\\n' {shlex.quote(NOTES + REPLACED)}
    exit 0
fi
exec sleep 60""",
    )
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("STEWARDSHIP_")},
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STEWARDSHIP_HOST": "host.invalid",
        "STEWARDSHIP_UUID": UUID,
        "STEWARDSHIP_IMAGE": IMAGE,
        "STEWARDSHIP_PRUNE_TIMEOUT": "1",
        "STEWARDSHIP_OPS_LOG": str(tmp_path / "ops.log"),
    }
    result = subprocess.run(
        ["bash", str(SCRIPT)], env=env, text=True, capture_output=True, timeout=40
    )
    assert result.returncode == 0, result.stderr
    line = re.search(
        r"TIMEOUT: the pruning ssh to host.invalid killed after \d+s \(limit 1s\)",
        result.stderr,
    )
    assert line
    assert "pruning old release images timed out" in result.stderr
    assert line.group(0) in (tmp_path / "ops.log").read_text()


def test_a_bad_prune_timeout_is_refused_before_ssh(tmp_path):
    """A zero, non-numeric or absurd limit never reaches a host."""
    for n, value in enumerate(("0", "soon", "86401")):
        result, calls = run_upgrade(
            tmp_path / str(n), env={"STEWARDSHIP_PRUNE_TIMEOUT": value}
        )
        assert result.returncode == 1, value
        assert calls == [], value


def test_a_failed_upgrade_does_not_prune(tmp_path):
    """The host half's failure is the run's exit status, with no pruning."""
    result, calls = run_upgrade(tmp_path, host_rc=3)
    assert result.returncode == 3
    assert len(calls) == 1


def test_bad_pruning_settings_are_refused_before_ssh(tmp_path):
    """An unknown mode or keep count never reaches a host."""
    for n, env in enumerate(
        (
            {"STEWARDSHIP_PRUNE": "yes"},
            {"STEWARDSHIP_KEEP_RELEASES": "0"},
            {"STEWARDSHIP_KEEP_RELEASES": "100"},
        )
    ):
        result, calls = run_upgrade(tmp_path / str(n), env=env)
        assert result.returncode == 1, env
        assert calls == [], env
