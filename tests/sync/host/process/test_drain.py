"""The wait for a running job, under the real bash, supervisor and lock holder
(tier P; ``oneoff.DRAIN``).

Once a tool is told to end, its hook may start nothing more. So the waiting call has
to lower the maintenance flag by itself, in the grace that it has: on a Ctrl-C, when
the connection is lost, and when the tool is stopped. Podman is this test's own
program, which keeps the flag as a file and answers as Sync's container would.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import json  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools.supervise import Call, Child  # noqa: E402
from parishkit.sync.host import calls, oneoff  # noqa: E402

from .test_locks import (  # noqa: E402, F401 (fixtures)
    HOLDER,
    LOCKS,
    TOOL_RUNS_A_HELD_CALL,
    conflicts,
    eventually,
    files,
)
from .test_syscalls import (  # noqa: E402
    SOURCE,
    group_empty,
    read,
    tool,
    wait_for_end,
)
from .test_terminal import terminal  # noqa: E402, F401 (a fixture)

# It is as slow as Python in a container: each answer takes its time.
PODMAN = """#!/bin/bash
echo "$@" >>{where}/asked
sleep 0.3
case "$*$(cat {where}/late 2>/dev/null)" in
  *"maintenance on "*"left behind")
    setsid bash -c '
      echo $$ >"$0/left"; sleep 3; echo late >"$0/flag"; touch "$0/came"' {where} &
    exec sleep 30 ;;
  *"maintenance on "*"lives on")
    trap "" TERM; sleep 3; echo late >{where}/flag; touch {where}/came; exit ;;
esac
case "$*" in *healthcheck*) [ -e {where}/mute ] && exit 1 ;; esac
case "$*" in
  *"maintenance on "*) echo "${{@: -1}}" >{where}/flag; echo raised ;;
  *"maintenance off") rm -f {where}/flag; echo lowered ;;
  *--idle) [ -e {where}/unsure ] && exit 1; [ -e {where}/job ] && exit 3; exit 0 ;;
  *--json) [ -e {where}/job ] && echo running || echo none ;;
  *) exit 125 ;;
esac
"""
REASON = "Repairing Sync"
# The grace here, twice the product's: a slow test server needs some of it for itself.
ROOM = 2 * oneoff.GRACE


@pytest.fixture
def sync(tmp_path):
    """Sync's container with a job that runs; ``wait`` is a call of ``DRAIN``."""
    podman = tmp_path / "podman"
    podman.write_text(PODMAN.format(where=tmp_path))
    podman.chmod(0o755)
    (tmp_path / "job").touch()
    return tmp_path


def waiting(sync, told=oneoff.LOWER, seconds=30, reason=(REASON,)):
    return (*oneoff.DRAINING[:-1], str(sync / "podman"), told, str(seconds), *reason)


def spec_of(sync, files, argv):  # noqa: F811 (the fixture)
    return json.dumps(
        {
            "files": [str(files.deployment), str(files.intent), str(files.command)],
            "argv": list(argv),
            "limit": calls.limit("drain"),
            "grace": ROOM,
            "path": SOURCE,
            "holder": HOLDER,
            "holder_arguments": [],
            "output": str(sync / "output"),
        }
    )


def asked(sync, what):
    try:
        return (sync / "asked").read_text().count(what)
    except FileNotFoundError:
        return 0


def lowered(sync, files):  # noqa: F811 (the fixture)
    """The flag is down by the call's own doing, and its locks are gone."""
    eventually(lambda: not conflicts(files.deployment), what="the call's end")
    assert not (sync / "flag").exists()
    assert asked(sync, "maintenance off") >= 1
    # It was asked last: nothing raised the flag again.
    assert (sync / "asked").read_text().splitlines()[-1].endswith("maintenance off")


@pytest.mark.parametrize("when", ["raising", "asking", "sleeping"])
@pytest.mark.parametrize("signum", [signal.SIGHUP, signal.SIGINT, signal.SIGTERM])
def test_a_told_tools_call_lowers_the_flag(machine, files, sync, signum, when):  # noqa: F811
    real = machine[0].syscalls
    call = tool(TOOL_RUNS_A_HELD_CALL, spec_of(sync, files, waiting(sync)))
    pid, handle = real.spawn(call)
    child = Child(pid, handle, call, real.now())
    first = "maintenance on" if when == "raising" else "--idle"
    eventually(lambda: asked(sync, first), what="the wait")
    if when == "sleeping":
        time.sleep(1)
    began = time.monotonic()
    real.killpg(pid, signum)
    wait_for_end(real, child)
    took = time.monotonic() - began
    real.reap(child)
    assert group_empty(pid)
    lowered(sync, files)
    # Only behind an "on" that may still be at work is "off" asked again.
    assert (asked(sync, "maintenance off") > 1) is (when == "raising")
    assert took < (ROOM if when == "raising" else ROOM / 2)


@pytest.mark.parametrize("late", ["left behind", "lives on"])
def test_a_flag_that_goes_up_late_comes_down_again(machine, files, sync, late):  # noqa: F811
    """The signal comes while "on" is at work, which goes on all the same: in the
    container, once Podman's client is gone, or with a client that is slow to end."""
    (sync / "late").write_text(late)
    real = machine[0].syscalls
    call = tool(TOOL_RUNS_A_HELD_CALL, spec_of(sync, files, waiting(sync)))
    pid, handle = real.spawn(call)
    child = Child(pid, handle, call, real.now())
    eventually(lambda: asked(sync, "maintenance on"), what="the wait")
    if late == "left behind":
        eventually(lambda: (sync / "left").exists(), what="what is left")
        # It has no lock: those go with the call's own group.
        left = (sync / "left").read_text().strip()
        held = {os.readlink(each) for each in Path(f"/proc/{left}/fd").iterdir()}
        assert not {each for each in held if each.endswith(LOCKS)}
    else:
        time.sleep(0.5)
    began = time.monotonic()
    real.killpg(pid, signal.SIGINT)
    # Not the flag itself, which may be lowered before this looks.
    eventually(lambda: (sync / "came").exists(), what="the late flag")
    wait_for_end(real, child)
    real.reap(child)
    assert time.monotonic() - began < ROOM
    eventually(lambda: not conflicts(files.deployment), what="the call's end")
    assert not (sync / "flag").exists()


def test_what_is_left_behind_keeps_no_lock(machine, files, sync):  # noqa: F811
    """Also once the tool and its call are gone, and it still runs."""
    (sync / "late").write_text("left behind")
    real = machine[0].syscalls
    call = tool(TOOL_RUNS_A_HELD_CALL, spec_of(sync, files, waiting(sync, "leave")))
    pid, handle = real.spawn(call)
    child = Child(pid, handle, call, real.now())
    eventually(lambda: (sync / "left").exists(), what="what is left")
    real.killpg(pid, signal.SIGINT)
    wait_for_end(real, child)
    real.reap(child)
    eventually(lambda: not conflicts(files.deployment), 2, "the locks' release")
    assert not (sync / "flag").exists()  # What is left still sleeps.
    eventually(lambda: (sync / "flag").exists(), what="its end")


# The tool as an administrator runs it: in the foreground of a terminal.
AT_A_TERMINAL = """
sys.argv[1:] = [{spec!r}]
{code}
"""


@pytest.mark.parametrize("how", ["ctrl-c", "twice", "hang-up"])
def test_a_terminals_end_lowers_the_flag(terminal, files, sync, how):  # noqa: F811
    spec = spec_of(sync, files, waiting(sync))
    shown = terminal(AT_A_TERMINAL.format(spec=spec, code=TOOL_RUNS_A_HELD_CALL))
    eventually(lambda: asked(sync, "--idle"), what="the wait")
    if how == "hang-up":
        nothing = os.open("/dev/null", os.O_RDWR)
        os.dup2(nothing, shown.master)  # The terminal's other end closes.
        os.close(nothing)
    else:
        shown.type(b"\x03")
    if how == "twice":
        eventually(lambda: asked(sync, "maintenance off"), what="the trap")
        shown.type(b"\x03")
    lowered(sync, files)


def call_of(sync, output, *told, limit=30, **more):
    """A call of the wait itself, with no tool or holder round it."""
    argv = waiting(sync, *told, **more)
    return Call("waiting", argv, limit, oneoff.GRACE, output=output.fileno())


def test_the_wait_ends_soon_after_the_job(machine, sync, output):
    supervisor, _ = machine
    ends = threading.Timer(1, (sync / "job").unlink)
    ends.start()
    began = time.monotonic()
    result = supervisor.run(call_of(sync, output))
    ends.join()
    assert (result.status, result.timed_out) == (0, False)
    assert time.monotonic() - began < 1 + 5 + 3
    # The flag stays up, and the answer to judge is the last line.
    assert (sync / "flag").read_text() == f"{REASON}\n"
    assert read(output).splitlines() == ["raised", "none"]


def test_a_turn_ends_while_the_job_runs_on(machine, sync, output):
    supervisor, _ = machine
    result = supervisor.run(call_of(sync, output, seconds=2, reason=()))
    assert result.status == 0 and read(output) == "running\n"
    assert asked(sync, "maintenance") == 0 and asked(sync, "--idle") == 1


def test_a_turn_is_never_at_once_while_sync_cannot_say(machine, sync, output):
    """As while its database fails. The next turn asks again."""
    supervisor, _ = machine
    (sync / "unsure").touch()
    began = time.monotonic()
    result = supervisor.run(call_of(sync, output, reason=()))
    took = time.monotonic() - began
    assert result.status == 0 and read(output) == "running\n"
    assert 5 <= took < 5 + 5 and asked(sync, "--idle") == 1
    assert asked(sync, "--json") == 1


def test_the_first_call_raises_the_flag_and_asks_at_once(machine, sync, output):
    supervisor, _ = machine
    began = time.monotonic()
    result = supervisor.run(call_of(sync, output, seconds=0))
    assert result.status == 0 and read(output) == "raised\nrunning\n"
    assert asked(sync, "--idle") == 0 and time.monotonic() - began < 3


@pytest.mark.parametrize("told", [oneoff.ASK_ONLY, oneoff.LEAVE])
def test_a_sync_that_gives_no_answer_is_asked_again(machine, sync, output, told):
    supervisor, _ = machine
    (sync / "mute").touch()
    speaks = threading.Timer(1, (sync / "mute").unlink)
    if told == oneoff.LEAVE:
        (sync / "job").unlink()
    speaks.start()
    result = supervisor.run(call_of(sync, output, told, reason=()))
    speaks.join()
    # Told to ask alone, it does not wait for the job that runs.
    wanted = "running\n" if told == oneoff.ASK_ONLY else "none\n"
    assert result.status == 0 and read(output) == wanted
    # The wait asks for the whole answer, after its pause, before it asks --idle again.
    wanted = (0, 2) if told == oneoff.ASK_ONLY else (1, 1)
    assert (asked(sync, "--idle"), asked(sync, "--json")) == wanted


def test_a_sync_that_never_answers_ends_the_call_with_a_failure(machine, sync, output):
    supervisor, _ = machine
    (sync / "mute").touch()
    result = supervisor.run(
        call_of(sync, output, oneoff.ASK_ONLY, seconds=6, reason=())
    )
    assert result.status == 1 and read(output) == "" and not result.timed_out


@pytest.mark.parametrize("told", [oneoff.LOWER, oneoff.LEAVE])
def test_its_limit_lowers_the_flag_unless_it_is_somebody_elses(
    machine, sync, output, told
):
    supervisor, _ = machine
    (sync / "flag").write_text("by hand\n")
    result = supervisor.run(call_of(sync, output, told, limit=1, reason=()))
    assert result.timed_out and group_empty(supervisor.children[-1].pid)
    assert (sync / "flag").exists() is (told == oneoff.LEAVE)
