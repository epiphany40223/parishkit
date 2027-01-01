"""The waits' real loops (tier P; the deployment plan's "How the hooks wait").

Each of ``oneoff.WAITS`` runs here under the real bash, with programs of this
test's own for systemctl and Podman: how each answer ends it or has it go round
again, and that a signal, or its limit, ends the loop and its ``sleep`` at once.
What the real systemctl and Podman answer is the Podman job's to prove
(``podman/test_waits.py``).
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import signal  # noqa: E402
import time  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools.supervise import Call, Interrupted  # noqa: E402
from parishkit.sync.host import oneoff  # noqa: E402

from .test_syscalls import children_of, group_empty, read  # noqa: E402

ONE, TWO = "parishkit-sync.service", "parishkit-sync-caddy.service"
# A program that gives the next answer of its directory each time it is asked
# about NAME, its last argument, and then the last one again. One it has none
# for fails.
ANSWERS = """#!/bin/sh
for name; do :; done
where={where}/$name
[ -e {where}/fails ] && rm {where}/fails && exit 125
read -r at <"$where.at" || at=0
[ -e "$where.$((at + 1))" ] && at=$((at + 1))
echo "$at" >"$where.at"
echo "$@" >>{where}/asked
exec cat "$where.$at"
"""
UP = "ActiveState=active\nSubState=running\nNRestarts=0\n"
DOWN = "ActiveState=inactive\nSubState=dead\nNRestarts=0\n"
BUSY = "ActiveState=inactive\nSubState=dead\nNRestarts=3\nJob=41\n"
STARTING = "ActiveState=activating\nSubState=start\nNRestarts=0\n"
CRASHED = "ActiveState=activating\nSubState=auto-restart\nNRestarts=0\n"
AGAIN = "ActiveState=active\nSubState=running\nNRestarts=1\n"
FAILED = "ActiveState=failed\nSubState=failed\nNRestarts=0\n"
LEFT = f"Waiting for {ONE}=parishkit-sync"
SYNC = "name=^(systemd-)?parishkit-sync$"


@pytest.fixture
def wait(tmp_path, machine, output):
    """Run the wait ``name`` for both services, given each one's answers."""
    programs = []
    for program in ("systemctl", "podman"):
        where = tmp_path / f"{program}.answers"
        where.mkdir()
        made = tmp_path / program
        made.write_text(ANSWERS.format(where=where))
        made.chmod(0o755)
        programs.append(str(made))

    def waiting(name, units, podman=None, limit=20):
        told = {f"systemctl.answers/{unit}": units[unit] for unit in units}
        told |= {f"podman.answers/{key}": podman[key] for key in podman or {}}
        for where, answers in told.items():
            (tmp_path / f"{where}.at").write_text("0\n")
            for number, answer in enumerate(answers, 1):
                (tmp_path / f"{where}.{number}").write_text(answer)
        argv = (*oneoff.WAITS[name][:4], *programs, str(tmp_path / "hold"))
        return Call(name, (*argv, " ".join(units)), limit, 2, output=output.fileno())

    def ended(*args, **kwargs):
        supervisor, _ = machine
        result = supervisor.run(waiting(*args, **kwargs))
        assert group_empty(supervisor.children[-1].pid)
        return result, read(output)

    ended.call, ended.hold = waiting, tmp_path / "hold"
    ended.answers = tmp_path / "podman.answers"
    return ended


HEALTH = {"parishkit-sync": ["healthy\n"], "parishkit-sync-caddy": ["healthy\n"]}
NONE = {SYNC: [""], "name=^(systemd-)?parishkit-sync-caddy$": [""]}


@pytest.mark.parametrize(
    ("name", "first", "podman", "said"),
    [
        ("idle", [DOWN], {}, ""),
        ("idle", [BUSY, UP], {}, f"Waiting for {ONE}\n"),
        ("down", [DOWN], NONE, ""),
        ("down", [FAILED], NONE, ""),
        ("down", [UP, DOWN], NONE, f"Waiting for {ONE}\n"),
        # Its container outlives its service, in any state that has a process.
        ("down", [DOWN], NONE | {SYNC: ["running parishkit-sync\n", ""]}, f"{LEFT}\n"),
        ("down", [DOWN], NONE | {SYNC: ["paused parishkit-sync\n", ""]}, f"{LEFT}\n"),
        (
            *("down", [DOWN]),
            NONE | {SYNC: ["exited a\nstopping parishkit-sync\n", "exited a\n"]},
            f"{LEFT}\n",
        ),
        # The look before the hold: what is up, or about to start again, is no
        # fault, and nor is one that is down with no container.
        ("clear", [UP], NONE, ""),
        ("clear", [CRASHED], NONE, ""),
        ("clear", [FAILED], NONE, ""),
        ("clear", [DOWN], NONE | {SYNC: ["running parishkit-sync\n", ""]}, f"{LEFT}\n"),
        # One that only its record is left of is down.
        ("down", [DOWN], NONE | {SYNC: ["exited a\nstopped b\ncreated c\n"]}, ""),
        ("up", [UP], {}, ""),
        # What systemd says while it has a job for it is from before: a restart
        # counted then is none of this start's.
        ("up", [BUSY, STARTING, UP], {}, f"Waiting for {ONE}\n"),
        ("healthy", [UP], HEALTH, ""),
        ("healthy", [BUSY, UP], HEALTH, f"Waiting for {ONE}\n"),
        (
            *("healthy", [UP]),
            HEALTH | {"parishkit-sync": ["starting\n", "healthy\n"]},
            f"Waiting for {ONE}\n",
        ),
    ],
)
def test_a_wait_ends_well_once_every_service_is_right(wait, name, first, podman, said):
    other = DOWN if name == "down" else UP
    result, wrote = wait(name, {ONE: first, TWO: [other]}, podman)
    assert (result.status, wrote) == (0, said)
    if name == "down":
        # As Podman is to be asked: of every state, and looked at again.
        asked = (wait.answers / "asked").read_text().splitlines()
        assert all(line.startswith("ps --all --sync ") for line in asked)


def test_a_look_that_fails_once_is_asked_again(wait):
    # A container that goes while ``ps --sync`` looks at it makes that fail.
    wait.answers.mkdir(exist_ok=True)
    (wait.answers / "fails").touch()
    result, _ = wait("down", {ONE: [DOWN]}, NONE)
    assert result.status == 0 and not (wait.answers / "fails").exists()


@pytest.mark.parametrize(
    ("name", "first", "podman", "said"),
    [
        ("up", [DOWN], {}, f"{ONE} did not start"),
        ("up", [STARTING, FAILED], {}, f"{ONE} did not start"),
        ("up", [CRASHED], {}, f"{ONE} stopped again after it was started"),
        ("healthy", [AGAIN], HEALTH, f"{ONE} stopped again after it was started"),
        ("healthy", [DOWN], HEALTH, f"{ONE} did not start"),
        (
            *("healthy", [UP]),
            HEALTH | {"parishkit-sync": ["starting\n", "unhealthy\n"]},
            f"{ONE} is not healthy: unhealthy",
        ),
        # No health check, as Podman 4.9 says it, and no answer at all.
        (*("healthy", [UP]), HEALTH | {"parishkit-sync": ["\n"]}, "is not healthy:"),
        ("healthy", [UP], {}, "No such file"),
        ("down", [DOWN], {}, "No such file"),
        ("idle", [], {}, "No such file"),
    ],
)
def test_a_wait_gives_up_at_once_on_a_clear_no(wait, name, first, podman, said):
    began = time.monotonic()
    result, wrote = wait(name, {ONE: first, TWO: [UP]}, podman)
    assert (result.status, result.timed_out) == (1, False)
    assert said in wrote.strip().splitlines()[-1]
    assert time.monotonic() - began < 10


@pytest.mark.parametrize("dangling", [False, True])
def test_a_hold_that_is_back_fails_the_start(wait, dangling):
    if dangling:
        wait.hold.symlink_to("/nowhere")
    else:
        wait.hold.touch()
    result, wrote = wait("healthy", {ONE: [UP]}, HEALTH)
    assert (result.status, wrote) == (1, f"{wait.hold} is there again\n")


@pytest.mark.parametrize("name", sorted(oneoff.WAITS))
def test_its_limit_ends_a_wait_and_its_sleep(wait, name):
    began = time.monotonic()
    result, wrote = wait(name, {ONE: [BUSY]}, limit=1)
    # ``wait`` has seen that nothing of the call's group is left.
    assert (result.status, result.timed_out) == (-signal.SIGTERM, True)
    assert wrote == f"Waiting for {ONE}\n"
    assert time.monotonic() - began < 2.9  # TERM was enough: no KILL after 2 s.


@pytest.mark.parametrize("name", sorted(oneoff.WAITS))
def test_a_signal_ends_a_wait_and_its_sleep(wait, machine, monkeypatch, name):
    supervisor, _ = machine
    real, sleeping = supervisor.syscalls, []
    waited = real.wait

    def interrupted(children, deadline):
        # The signal comes once the loop sleeps.
        if not sleeping:
            limit = time.monotonic() + 10
            while not (found := sleeps(supervisor.children[-1].pid)):
                assert time.monotonic() < limit, "the loop never slept"
                time.sleep(0.02)
            sleeping.extend(found)
            signal.raise_signal(signal.SIGTERM)
        waited(children, deadline)

    monkeypatch.setattr(real, "wait", interrupted)
    began = time.monotonic()
    with pytest.raises(Interrupted):
        supervisor.run(wait.call(name, {ONE: [BUSY]}, limit=60))
    assert group_empty(supervisor.children[-1].pid) and len(sleeping) == 1
    assert time.monotonic() - began < 11.5


def sleeps(pid):
    """The ``sleep`` that a loop waits for, if it does."""
    found = []
    for child in children_of(pid):
        try:
            with open(f"/proc/{child}/comm") as file:
                found += [child] if file.read() == "sleep\n" else []
        except (FileNotFoundError, ProcessLookupError):
            pass  # It has ended.
    return found
