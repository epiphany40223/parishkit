"""The upgrade's host half, run by the updater (#3216, #3468; HT-R-047).

`PARISHKIT_UPDATE_RUN_ID` is the updater's one signal to
`tools/stewardship-upgrade-host.sh`. These tests run the script as
test_upgrade_script.py does, with its stand-ins and that variable set, and pin
the seven differences: the progress file, no pull, the public address asked at
the local proxy, the scheduler left alone, no background service before web is
healthy, one limit for the backup and its off-site copy, and a shell that stays
in the script's group while a call goes on. Without the
variable, test_upgrade_script.py holds the script to what it always did. What
the script does alike when it fails, with the variable and without (#3492), is
tested here for both (BOTH). In the last section, the updater's own runs
(#3549) read the progress file the script writes here, in place of their
fake host half's; their Docker is still host/test_change.py's fake, and the
script is run by this file's harness, not through the updater's call. Among
them, a `--resume` runs the real script again after a failed change, and the
next run starts again what a killed script only stopped (#3577), and the
updater has the script go back after a failure that began nothing (#3214).
Last, every
script and shell line the updater starts runs as it starts them, beside the
locks it holds (#3828).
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

import contextlib
import fcntl
import hashlib
import json
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from hosttools.fakeprogram import Outcome

from . import test_prune_images_script as prune
from . import test_updater_recovery as recovery
from . import test_upgrade_script as host_half
from .host import fakedocker
from .host import test_change as updater_run
from .host import test_docker as pinned
from .test_upgrade_script import (
    CONTRACT_HELP,
    COPY_HELP,
    CURRENT,
    HOST,
    INTERRUPTS,
    OLD_IMAGES,
    OLD_VALKEY,
    PINS,
    TARGET,
    UPLOADER_HELP,
    UPLOADER_LINE,
    executable_stub,
    first,
    flock_calls,
    interrupted_run,
    left_running,
    run_host,
    split_topology,
)

# This module runs the upgrade's host half for real, kill paths included, so
# all of it runs only isolated (tests/conftest.py, #2743).
pytestmark = pytest.mark.container_only

RUN = "20261219T090000Z-7f3a"
START = ["contract=1", "phase=prepare"]
STOPS = [*START, "phase=background", "phase=stopped"]
MIGRATIONS = ["migrations=started", "migrations=finished"]
# The last is a digest, which `progress` shows as this (#3664).
UP = ["phase=online", "background=started", "files=SHA256"]
SCHEMA_CHANGE = {"noop": "f", "schema_change": "1"}
STOP_BACKGROUND = " stop worker mail-dispatch"
START_BACKGROUND = " up --detach --wait worker mail-dispatch"

# What the stand-in docker does besides, once a call is recorded. In every run
# FAKE_PAUSE holds a call until the test releases it, however the script ends,
# and then fails it, while one that FAKE_HOLD holds then goes on;
# FAKE_SCHEDULER_DOWN keeps the scheduler stopped; FAKE_REFUSED ("1,3 PART")
# is Docker being down at the first and third call with PART: an error at once,
# where a slow one reaches the limit (FAKE_TIMEOUT). FAKE_REFUSAL is another
# answer there: slow (the limit's status), empty, partly (its first line, then
# an error), short (its first line alone) or gone. FAKE_STATES_ANSWER is what
# the services' states are, as Compose prints them. FAKE_LOST is the last call
# that Docker answers: from then on all but `config`, which does not ask the
# daemon, is refused. Under a run ID only: the
# updater has stopped the scheduler (unless FAKE_SCHEDULER_UP); `seen` gets
# the last progress line on disk when the call began, then the call;
# FAKE_TAKES gives calls a duration on the fake clock ("SECONDS PART", one a
# line); FAKE_SPOIL puts a directory where the progress file was, so no line
# can be written from then on. FAKE_ABSENT is an image that is not on the host,
# FAKE_FETCHED one the updater fetched. FAKE_UPLOADING is an off-site copy that
# cron started: stopping it lets the lock go (`unlocked`, for the flock stand-in).
# `ended` ends by itself before it is looked for, `gone` before it is stopped, and
# after `next` cron starts another, which the second stop ends.
UPDATER_DOCKER = r"""
if [ -n "${PARISHKIT_UPDATE_RUN_ID-}${FAKE_SCHEDULER_DOWN-}" ]; then
    [ -n "${FAKE_SCHEDULER_UP-}" ] ||
        grep -qxF scheduler "$FAKE_STATE/stopped" 2>/dev/null ||
        echo scheduler >>"$FAKE_STATE/stopped"
fi
if [ -n "${PARISHKIT_UPDATE_RUN_ID-}" ]; then
    on_disk=""
    while IFS= read -r line; do on_disk=$line; done <"$FAKE_STATE/synced"
    echo "$on_disk|$*" >>"$FAKE_STATE/seen"
    if [ -n "${FAKE_SPOIL-}" ] && [[ "$*" == *"$FAKE_SPOIL"* ]]; then
        mv "$PARISHKIT_UPDATE_PROGRESS_FILE" "$FAKE_STATE/spoiled"
        mkdir "$PARISHKIT_UPDATE_PROGRESS_FILE"
    fi
    while read -r seconds part; do
        [ -n "$seconds" ] && [[ "$*" == *"$part"* ]] || continue
        clock=0
        [ ! -e "$FAKE_STATE/clock" ] || read -r clock <"$FAKE_STATE/clock"
        echo $((clock + seconds)) >"$FAKE_STATE/clock"
    done <<<"${FAKE_TAKES-}"
    [ -z "${FAKE_FETCHED-}" ] || [ -e "$FAKE_STATE/pulled" ] ||
        echo "$FAKE_FETCHED" >"$FAKE_STATE/pulled"
    if [[ "$*" == "image inspect --format "*RepoDigests* ]]; then
        [ "${*: -1}" != "${FAKE_ABSENT-}" ] ||
            { echo "Error: No such image: ${*: -1}" >&2; exit 1; }
        echo "${FAKE_DIGESTS:-${*: -1}}"
        exit 0
    fi
fi
if [[ "$*" == "ps --quiet "*"service=backup-uploader" ]]; then
    case "${FAKE_UPLOADING-}" in
        "") ;;
        ended) : >"$FAKE_STATE/unlocked" ;;
        *) echo id-upload ;;
    esac
    exit 0
elif [ "$*" = "stop -t 20 id-upload" ]; then
    if [ "$FAKE_UPLOADING" = next ] && [ ! -e "$FAKE_STATE/next" ]; then
        : >"$FAKE_STATE/next"
        exit 0
    fi
    : >"$FAKE_STATE/unlocked"
    [ "$FAKE_UPLOADING" != gone ] || { echo "No such container" >&2; exit 1; }
    exit 0
fi
for held in "${FAKE_PAUSE-}" "${FAKE_HOLD-}"; do
    [ -n "$held" ] && [[ "$*" == *"$held"* ]] || continue
    for _ in {1..600}; do
        [ ! -e "$FAKE_STATE/release" ] || break
        /bin/sleep 0.05
    done
    [ "$held" = "${FAKE_HOLD-}" ] || exit 1
done
if [ -e "$FAKE_STATE/lost" ] && [[ "$*" != *" config "* ]]; then
    echo "Cannot connect to the Docker daemon. Is it running?" >&2
    exit 1
fi
[ -z "${FAKE_LOST-}" ] || [[ "$*" != *"$FAKE_LOST" ]] || : >"$FAKE_STATE/lost"
if [ -n "${FAKE_STATES_ANSWER-}" ] && [[ "$*" == *" ps --all --format json" ]]; then
    echo "$FAKE_STATES_ANSWER"
    exit 0
fi
if [ -n "${FAKE_REFUSED-}" ] && [[ "$*" == *"${FAKE_REFUSED#* }"* ]]; then
    echo x >>"$FAKE_STATE/refusals"
    nth=$(($(wc -l <"$FAKE_STATE/refusals")))
    [[ ",${FAKE_REFUSED%% *}," != *",$nth,"* ]] || case "${FAKE_REFUSAL:-down}" in
        slow) exit 124 ;;
        empty) exit 0 ;;
        partly | short)
            FAKE_REFUSED="" FAKE_LOG=/dev/null "$0" "$@" | head -n 1
            [ "$FAKE_REFUSAL" = short ] || echo "unexpected EOF" >&2
            [ "$FAKE_REFUSAL" = short ]
            exit ;;
        gone) echo "Error response from daemon: No such container: x" >&2; exit 1 ;;
        *)
            echo "Cannot connect to the Docker daemon. Is it running? dial unix" \
                "/var/run/docker.sock: connect: no such file or directory" >&2
            exit 1 ;;
    esac
fi
"""
# `sync FILE`: what is on disk from then on. FAKE_SYNC_REAL is the real one,
# run first with the same arguments. FAKE_SYNC_FAIL is the line whose flush
# fails, and FAKE_SYNC_HANG the one whose flush hangs, which is recorded as a
# call. A directory is only recorded.
SYNC = r"""
echo "$*" >>"$FAKE_STATE/syncs"
[ -z "${FAKE_SYNC_REAL-}" ] || "$FAKE_SYNC_REAL" "$@" || exit
[ -f "$1" ] || exit 0
on_disk=""
while IFS= read -r line; do on_disk=$line; done <"$1"
[ -z "${FAKE_SYNC_FAIL-}" ] || [ "$on_disk" != "$FAKE_SYNC_FAIL" ] || exit 1
if [ -n "${FAKE_SYNC_HANG-}" ] && [ "$on_disk" = "$FAKE_SYNC_HANG" ]; then
    echo "sync $on_disk" >>"$FAKE_LOG"
    exec /bin/sleep 60
fi
cp "$1" "$FAKE_STATE/synced"
"""


@pytest.fixture(autouse=True)
def updater_docker(monkeypatch):
    """Add the updater's part to the stand-in docker, after its first line."""
    record = 'echo "$*" >>"$FAKE_LOG"\n'
    assert host_half.FAKE_DOCKER.count(record) == 1
    monkeypatch.setattr(
        host_half,
        "FAKE_DOCKER",
        host_half.FAKE_DOCKER.replace(record, record + UPDATER_DOCKER),
    )


def progress_file(tmp_path):
    """Where the updater of these tests wants the progress."""
    return tmp_path / "updater" / "progress"


def update(tmp_path, mode="upgrade", *, env=None, **options):
    """`run_host` as the updater runs it; `env` may change what it sets.

    The calls come back as run_host returns them.
    """
    executable_stub(tmp_path / "bin", "sync", SYNC)
    (tmp_path / "updater").mkdir(mode=0o700, exist_ok=True)
    env = {
        "PARISHKIT_UPDATE_RUN_ID": RUN,
        "PARISHKIT_UPDATE_PROGRESS_FILE": str(progress_file(tmp_path)),
        **(env or {}),
    }
    return run_host(tmp_path, mode, env=env, **options)


def by_hand(tmp_path, mode="upgrade", **options):
    """`run_host` as the scripted upgrade runs it: no run ID, no progress."""
    return run_host(tmp_path, mode, **options)


# What both ways to run the script do alike (#3492). `run` is the runner.
BOTH = pytest.mark.parametrize("run", [by_hand, update], ids=["hand", "updater"])


def signalled(monkeypatch, tmp_path, *, group):
    """What FAKE_HOLD holds goes on once run_host has sent its signal.

    With `group` the script leads a process group of its own and the signal
    goes to all of it, the log's tee included, as the updater sends it.
    """

    class Script(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, start_new_session=group, **kwargs)

        def send_signal(self, signum):
            if not group:
                super().send_signal(signum)
            elif self.poll() is None:
                # PS-R-008: the group it leads, its leader not yet reaped.
                os.killpg(self.pid, signum)
            (tmp_path / "state" / "release").touch()

    stand_in = SimpleNamespace(**{**vars(subprocess), "Popen": Script})
    monkeypatch.setattr(host_half, "subprocess", stand_in)


def progress(tmp_path, file=None):
    """The progress file's lines, the files' digest as `files=SHA256`; every
    one of them is complete."""
    text = (file or progress_file(tmp_path)).read_text()
    assert text.endswith("\n")
    return re.sub("(?m)^files=[0-9a-f]{64}$", "files=SHA256", text).splitlines()


def on_disk_at(tmp_path, fragment):
    """The last progress line on disk when the first such call began."""
    seen = (tmp_path / "state" / "seen").read_text().splitlines()
    pairs = [re.sub(r" --wait-timeout \d+", "", pair).partition("|") for pair in seen]
    return next(line for line, _, call in pairs if fragment in call)


# The fixture that looks for the updater's state in the test's directories.
server = recovery.server


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_the_updaters_own_run_leaves_its_state_and_locks_to_it(server, mode):
    """The updater holds its locks and has recorded the unfinished change that
    this run is (#3550): the run neither asks for them nor is refused for it.
    Without the run ID the same server refuses (test_updater_recovery.py)."""
    before = recovery.contents(recovery.updater(server, failed=False))
    _, output, _ = update(server, mode)
    assert progress(server)[-1] == "outcome=done"
    # Only the run's own: the upgrade lock, the copy lock, the interlock's test.
    assert len(flock_calls(server)) == 3 and recovery.locks_made(server) == []
    assert recovery.NEXT not in output and "The updater" not in output
    assert recovery.contents(recovery.state_dir(server)) == before


# ---------------------------------------------------------------------------
# The progress file.


@pytest.mark.parametrize(
    ("mode", "fake", "lines"),
    [
        ("upgrade", SCHEMA_CHANGE, [*STOPS, "phase=offline", *MIGRATIONS, *UP]),
        ("upgrade", {}, [*STOPS, "phase=offline", *UP]),
        ("rollback", {}, [*STOPS, "phase=offline", *UP]),
        (
            "upgrade",
            {"web_down": 1},
            [*START, "resumed=yes", "phase=stopped", *STOPS[2:], "phase=offline", *UP],
        ),
    ],
    ids=["migrating", "same schema", "rollback", "web was down"],
)
def test_a_good_run_writes_exactly_these_lines(tmp_path, mode, fake, lines):
    """The whole file, in order, of the runs that end well.

    Here the real `sync` takes every call's arguments too.
    """
    update(tmp_path, mode, sync_real=shutil.which("sync"), **fake)
    assert progress(tmp_path) == [*lines, "outcome=done"]
    assert progress_file(tmp_path).stat().st_mode & 0o7777 == 0o600


def test_each_line_is_on_disk_before_the_act_it_announces(tmp_path):
    """Flushed by name, the directory first, and before the act's first call."""
    update(tmp_path, **SCHEMA_CHANGE)
    for fragment, line in (
        ("compose ls", "phase=prepare"),
        (STOP_BACKGROUND, "phase=background"),
        ("-T backup-worker", "phase=background"),
        (" stop web", "phase=stopped"),
        (" retarget-image ", "phase=offline"),
        ("CREATE EXTENSION", "migrations=started"),
        ("--limits-only", "migrations=started"),
        (" --rm -T migration", "migrations=started"),
        (" upgrade-reports ", "migrations=finished"),
        (" up --detach --wait web", "migrations=finished"),
        (START_BACKGROUND, "background=started"),
    ):
        assert on_disk_at(tmp_path, fragment) == line, fragment
    syncs = (tmp_path / "state" / "syncs").read_text().splitlines()
    file = progress_file(tmp_path)
    assert syncs == [str(file.parent)] + [str(file)] * len(progress(tmp_path))
    assert (tmp_path / "state" / "synced").read_text() == file.read_text()


# Where a run is cut short: the call it is making, the script's own phase, the
# lines on disk at that moment, what an interrupted run adds, and the options.
CUT_SHORT = {
    "collecting": (" collect-static ", "prepare", START, ["outcome=abandoned"], {}),
    "backup": (
        "-T backup-worker",
        "background",
        STOPS[:-1],
        ["undone=yes", "outcome=abandoned"],
        {},
    ),
    "stopping web": (
        " stop web",
        "stopped",
        STOPS,
        ["undone=yes", "outcome=abandoned"],
        {},
    ),
    "web answered": (
        "sync phase=online",
        "online",
        [*STOPS, "phase=offline", "phase=online"],
        ["outcome=failed"],
        {"sync_hang": "phase=online"},
    ),
    "retarget": (
        " retarget-image ",
        "offline",
        [*STOPS, "phase=offline"],
        ["outcome=failed"],
        {},
    ),
    "migration": (
        " --rm -T migration",
        "offline",
        [*STOPS, "phase=offline", "migrations=started"],
        ["outcome=failed"],
        SCHEMA_CHANGE,
    ),
    "after the migration": (
        " upgrade-reports ",
        "offline",
        [*STOPS, "phase=offline", *MIGRATIONS],
        ["outcome=failed"],
        SCHEMA_CHANGE,
    ),
    "starting web": (
        "--wait-timeout 900 web",
        "offline",
        [*STOPS, "phase=offline"],
        ["outcome=failed"],
        {},
    ),
    "starting the rest": (
        "--wait-timeout 900 worker mail-dispatch",
        "online",
        [*STOPS, "phase=offline", *UP[:2]],
        ["outcome=failed"],
        {},
    ),
}


def killed_run(tmp_path, case):
    """KILL the run of CUT_SHORT's `case` during its call; check what it left."""
    fragment, _, lines, _, options = CUT_SHORT[case]
    mark = os.urandom(16).hex()
    try:
        update(
            tmp_path,
            status=-signal.SIGKILL,
            pause=fragment,
            interrupt=(fragment, signal.SIGKILL),
            drop_output=True,
            env={"PK_UPGRADE_TEST_MARK": mark},
            **options,
        )
    finally:
        # The call the script was waiting for outlives it; let it end.
        (tmp_path / "state" / "release").touch()
    assert left_running(mark) == []
    assert progress(tmp_path) == lines
    assert (tmp_path / "state" / "synced").read_text().splitlines() == lines


# "web answered" is cut short in the flush itself, which a KILL leaves running.
@pytest.mark.parametrize("case", sorted(CUT_SHORT.keys() - {"web answered"}))
def test_a_killed_run_leaves_how_far_it_got(tmp_path, case):
    """A KILL, as a power cut, runs no trap: what was flushed is all there is."""
    killed_run(tmp_path, case)


def in_group(mark, group):
    """The names of the run's processes in its process group, read from /proc."""
    names = []
    for pid in left_running(mark, wait=0):
        with contextlib.suppress(OSError):  # it has just ended
            if os.getpgid(int(pid)) == group:
                names.append(Path(f"/proc/{pid}/comm").read_text().strip())
    return names


@pytest.mark.parametrize(
    ("run", "call", "stopped"),
    [
        (update, " retarget-image ", False),
        (update, "-T backup-worker", False),
        (update, "the clean-up's", False),
        (update, "the clean-up's", True),
        (by_hand, "the clean-up's", False),
    ],
    ids=["limited", "one-off", "clean-up", "clean-up, after TERM", "by hand"],
)
def test_a_killed_run_stays_in_its_group_until_its_call_ends(
    tmp_path, monkeypatch, run, call, stopped
):
    """The updater's lock holder waits until nothing in the script's group
    runs, and each call's real `timeout` leads another (#3561, R-LCK-8).

    The KILL is the script's alone; with ``stopped``, a TERM to its group came
    first, which ends the log's tee. What stays is a shell of the script's,
    under the updater only.
    """
    mark = os.urandom(16).hex()
    groups, terms = [], [signal.SIGTERM] if stopped else []
    fails = {}
    if call.startswith("the"):
        call = f" up --detach --wait --wait-timeout 900 {background_of(run)}"
        fails = {"backup_fail": 1}

    class Script(subprocess.Popen):
        """The script as the leader of a group of its own."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, start_new_session=True, **kwargs)
            groups.append(self.pid)

        def send_signal(self, signum):
            """Send ``signum`` to the script alone, after the group's TERM."""
            while terms and self.poll() is None:
                # PS-R-008: the group it leads, its leader not yet reaped.
                os.killpg(self.pid, terms.pop())
                (log,) = (tmp_path / "logs").glob("stewardship-upgrade-*.log")
                deadline = time.monotonic() + 10
                while "a signal came during the clean-up" not in log.read_text():
                    assert time.monotonic() < deadline, "the TERM was not noted"
                    time.sleep(0.02)
            super().send_signal(signum)

    stand_in = SimpleNamespace(**{**vars(subprocess), "Popen": Script})
    monkeypatch.setattr(host_half, "subprocess", stand_in)
    try:
        run(
            tmp_path,
            status=-signal.SIGKILL,
            hold=call,
            interrupt=(call, signal.SIGKILL),
            drop_output=True,
            real_timeout=True,
            env={"PK_UPGRADE_TEST_MARK": mark},
            **fails,
        )
        names = in_group(mark, groups[0])
        assert ("bash" in names) is (run is update), names
        assert len(left_running(mark, wait=0)) > len(names), "the call had ended"
    finally:
        (tmp_path / "state" / "release").touch()
    assert left_running(mark) == []


def services_down(tmp_path):
    """The services that do not run, but for the scheduler."""
    stopped = (tmp_path / "state" / "stopped").read_text().split()
    return sorted({"web", "worker", "mail-dispatch", "caddy"} & set(stopped))


@pytest.mark.parametrize("backup_fails", [False, True], ids=["good", "backup fails"])
@pytest.mark.parametrize(
    ("case", "down"),
    [
        ("backup", ["mail-dispatch", "worker"]),
        ("stopping web", ["mail-dispatch", "worker"]),
        ("migration", ["mail-dispatch", "web", "worker"]),
    ],
)
def test_a_run_repeated_after_a_kill(tmp_path, case, down, backup_fails):
    """HT-R-046, HT-R-047: what the killed run stopped is the updater's to start.

    It does so before the next run when nothing was retargeted. That run then
    stops, and on a failure starts again, all of them. After the retarget the
    next run is a resume, which finds web down and starts nothing on a failure.
    """
    killed_run(tmp_path, case)
    assert services_down(tmp_path) == down
    resume = case == "migration"
    if not resume:
        # The updater's `up` of every online service.
        (tmp_path / "state" / "stopped").write_text("")
    second = tmp_path / "updater" / "second"
    update(
        tmp_path,
        again=True,
        status=int(backup_fails),
        env={"PARISHKIT_UPDATE_PROGRESS_FILE": str(second)},
        **({"backup_fail": 1} if backup_fails else {}),
        **CUT_SHORT[case][4],
    )
    lines = [*START, "resumed=yes", "phase=stopped"] if resume else START
    lines = [*lines, "phase=background"]
    if backup_fails:
        end = ["outcome=failed"] if resume else ["undone=yes", "outcome=abandoned"]
    else:
        changed = MIGRATIONS if resume else []
        end = ["phase=stopped", "phase=offline", *changed, *UP, "outcome=done"]
    assert progress(tmp_path, second) == [*lines, *end]
    assert services_down(tmp_path) == (down if resume and backup_fails else [])
    # The first run's file is left as it was.
    assert progress(tmp_path) == CUT_SHORT[case][2]


@pytest.mark.parametrize("case", sorted(CUT_SHORT))
def test_an_interrupted_run_says_how_it_ended(tmp_path, case):
    """TERM runs the clean-up, whose result is the file's last lines."""
    fragment, phase, lines, end, options = CUT_SHORT[case]
    calls, _ = interrupted_run(
        tmp_path, signal.SIGTERM, "TERM", fragment, phase, run=update, **options
    )
    assert progress(tmp_path) == [*lines, *end]
    # Started again before it is said to be; web stopped, or left alone.
    if "undone=yes" in end:
        assert " up --detach --wait " in calls[-1]
        assert "scheduler" not in calls[-1]
    if case == "starting web":
        assert calls[-1].endswith(" stop web")
    if case in ("web answered", "starting the rest"):
        assert len([call for call in calls if call.endswith(" stop web")]) == 1


# How the clean-up's last line ends under the updater alone: it gives no
# command, since an earlier try may have gone further (#3832, #3834).
ASK_THE_UPDATER = (
    " The scheduler, left to the updater, is stopped. Do not start anything from "
    "here: the updater's own last lines, on its screen and in "
    "/var/log/parishkit/stewardship-update.log, say what to do."
)


def last_logged(tmp_path, mode="upgrade"):
    """The last line of the run's log on the host."""
    (log,) = (tmp_path / "logs").glob(f"stewardship-{mode}-*.log")
    return log.read_text().splitlines()[-1]


def background_of(run):
    """The services a run stops first: the scheduler is the updater's."""
    return "worker mail-dispatch" if run is update else "worker scheduler mail-dispatch"


# Every signal, to the script alone and to its group, whose log tee then ends.
DURING_THE_CLEAN_UP = [
    (signal.SIGTERM, False, "background"),
    (signal.SIGTERM, True, "stopped"),
    (signal.SIGHUP, True, "background"),
    (signal.SIGINT, True, "stopped"),
]


@BOTH
@pytest.mark.parametrize(("signum", "group", "phase"), DURING_THE_CLEAN_UP)
def test_a_signal_during_the_clean_up_does_not_cut_it_short(
    tmp_path, monkeypatch, signum, group, phase, run
):
    """PS-R-016: the first signal, while the services are starting again.

    The run had failed by itself, so it ends with its own status, and the log
    holds the signal and how the clean-up ended. With the host's real
    `timeout`, whose calls lead groups of their own.
    """
    signalled(monkeypatch, tmp_path, group=group)
    services = background_of(run)
    fails, end = {"backup_fail": 1}, STOPS[:-1]
    if phase == "stopped":
        services, fails, end = f"web {services} caddy", {"stop_fail": 1}, STOPS
    restart = f" up --detach --wait --wait-timeout 900 {services}"
    run(
        tmp_path,
        status=1,
        hold=restart,
        interrupt=(restart, signum),
        real_timeout=True,
        **fails,
    )
    stopped = (tmp_path / "state" / "stopped").read_text().split()
    assert stopped == (["scheduler"] if run is update else [])
    (log,) = (tmp_path / "logs").glob("stewardship-upgrade-*.log")
    assert "    a signal came during the clean-up, which goes on\n" in log.read_text()
    assert last_logged(tmp_path) == (
        f"==> Started again, on the release they ran before: {services}."
    )
    if run is update:
        assert progress(tmp_path) == [*end, "undone=yes", "outcome=abandoned"]


@BOTH
@pytest.mark.parametrize("signum", [0, signal.SIGHUP], ids=["dropped", "and HUP"])
def test_a_session_dropped_during_the_clean_up_keeps_its_end_in_the_log(
    tmp_path, monkeypatch, signum, run
):
    """Nobody reads the output any more, so the log's tee dies as it writes.

    Without a signal (0 sends none) or with a HUP to the group. The restart
    reaches its limit, cut to 2 s here: PS-R-014's line and the last one,
    which says what is left to do, are in the log all the same.
    """
    signalled(monkeypatch, tmp_path, group=bool(signum))
    services = background_of(run)
    restart = f" up --detach --wait --wait-timeout 900 {services}"
    run(
        tmp_path,
        status=1,
        backup_fail=1,
        hang=restart,
        shorten=restart,
        interrupt=(restart, signum),
        drop_output=True,
        real_timeout=True,
    )
    (log,) = (tmp_path / "logs").glob("stewardship-upgrade-*.log")
    said = log.read_text()
    assert "TIMEOUT: restarting the background services killed after " in said
    left = f"NOT everything started again. Still stopped: {services}. Web runs."
    left += ASK_THE_UPDATER if run is update else " Once "
    assert said.count(left) == 1
    end = ASK_THE_UPDATER if run is update else f" up --detach --wait {services}"
    assert last_logged(tmp_path).endswith(end)


GONE = "connection that showed this output is gone"


def without_a_reader(monkeypatch, tmp_path, run, call, *, knows_p=True, **options):
    """A run whose output loses its reader during `call`: calls, log, tee's options.

    ``knows_p`` False is a `tee` that has no -p, as the Mac's.
    """
    refuses = "" if knows_p else '[ "$1" != -p ] || exit 1; '
    asked = '[ "$1" != -p ] || echo p >>"$FAKE_STATE/tee"; '
    real = shutil.which("tee")
    executable_stub(tmp_path / "bin", "tee", f'{asked}{refuses}exec {real} "$@"')
    signalled(monkeypatch, tmp_path, group=False)
    calls, _, _ = run(
        tmp_path, hold=call, interrupt=(call, 0), drop_output=True, **options
    )
    (log,) = (tmp_path / "logs").glob("stewardship-upgrade-*.log")
    return calls, log.read_text(), (tmp_path / "state" / "tee").exists()


@pytest.mark.parametrize(
    ("call", "options"),
    [(" retarget-image ", {}), ("-T backup-worker", {"web_down": 1})],
    ids=["after the retarget", "web was down already"],
)
def test_a_run_by_hand_goes_on_without_a_reader_while_the_site_is_down(
    tmp_path, monkeypatch, call, options
):
    """#4086: ending there would leave the maintenance page up until somebody
    comes back. The log has every line, the last one too."""
    calls, log, _ = without_a_reader(monkeypatch, tmp_path, by_hand, call, **options)
    assert log.count(GONE) == 1 and "the run goes on" in log
    assert "all 5 online services healthy" in log and "INTERRUPTED" not in log
    assert last_logged(tmp_path).startswith("    Record in the operators' notes.")
    assert any(call.endswith(" up --detach --wait web") for call in calls)


@pytest.mark.parametrize("call", ["-T backup-worker", " stop web"])
def test_a_run_by_hand_without_a_reader_ends_before_the_retarget(
    tmp_path, monkeypatch, call
):
    """Ctrl-C at another computer looks the same, and an end changes nothing.
    Also when it comes at the last long call before the retarget."""
    calls, log, _ = without_a_reader(monkeypatch, tmp_path, by_hand, call, status=141)
    assert GONE in log and "nothing was retargeted: ending the run." in log
    assert not any(" retarget-image " in call for call in calls)
    assert last_logged(tmp_path).startswith("==> Started again, on the release")
    assert services_down(tmp_path) == []


@pytest.mark.parametrize(
    ("run", "knows_p"),
    [(by_hand, False), (update, True)],
    ids=["a tee without -p", "the updater's"],
)
def test_other_runs_without_a_reader_end_as_ever(tmp_path, monkeypatch, run, knows_p):
    """At their next output; the updater's own run never asks `tee` for -p."""
    _, log, asked = without_a_reader(
        monkeypatch, tmp_path, run, " retarget-image ", knows_p=knows_p, status=141
    )
    assert asked is (run is by_hand)
    assert "INTERRUPTED: SIGPIPE received in phase offline" in log and GONE not in log
    assert last_logged(tmp_path) == REPEAT


def test_a_terminal_that_closes_ends_a_run_by_hand_in_every_phase(
    tmp_path, monkeypatch
):
    """On the server itself (or `ssh -t`): HUP to the whole group, the tee and
    its reader included, and nobody reads the output. A signal always ends it."""
    signalled(monkeypatch, tmp_path, group=True)
    call = " retarget-image "
    by_hand(
        tmp_path,
        status=128 + signal.SIGHUP,
        hold=call,
        interrupt=(call, signal.SIGHUP),
        drop_output=True,
    )
    (log,) = (tmp_path / "logs").glob("stewardship-upgrade-*.log")
    assert "INTERRUPTED: SIGHUP received in phase offline" in log.read_text()
    assert last_logged(tmp_path) == REPEAT


def test_a_run_by_hand_refuses_beside_another_that_goes_on(tmp_path):
    """That one may be unseen and past its backup: this one touches nothing.

    Not under the updater, whose locks keep a second run away.
    """
    held = {"flock_fail": 75, "flock_fail_on": " 11"}
    calls, output, _ = by_hand(tmp_path / "hand", status=1, web_down=1, **held)
    assert "Another upgrade or rollback still runs on this server; refusing." in output
    assert "Failed before anything stopped; nothing changed." in output
    assert not any(" stop " in call or " run " in call for call in calls)
    update(tmp_path / "updater", **held)


@BOTH
def test_a_rollback_that_cannot_collect_changes_nothing(tmp_path, run):
    """A full disk, say. By hand on a site that is up; the updater goes back
    with web down already, and the site stays so."""
    down = {} if run is by_hand else {"web_down": 1}
    calls, output, root = run(tmp_path, "rollback", status=3, collect_fail=3, **down)
    assert not any(" stop " in call or " up --detach " in call for call in calls)
    assert not any(" retarget-image " in call for call in calls)
    assert [p.name for p in (root / "cache" / "static").iterdir()] == ["old.js"]
    if run is by_hand:
        assert "Failed before anything stopped; nothing changed." in output
    else:
        assert progress(tmp_path)[-1] == "outcome=failed"


REPEAT = "    Re-run with the same digest, or roll back (runbook, Rollback)."
ALL = "web worker scheduler mail-dispatch caddy"
BACKGROUND = "worker scheduler mail-dispatch"
QUESTION = "ps --services --status running"
# Step 1 and step 2 ask this too (#4091). So a good run asks QUESTION before step
# 1, in it and for its last list (the third), and ALIVE in steps 1 and 2.
ALIVE = "ps --services --status restarting --status running"


@pytest.mark.parametrize(
    ("fake", "last"),
    [
        ({"digests": CURRENT}, "==> Failed before anything stopped; nothing changed."),
        ({"backup_fail": 1}, (BACKGROUND, "")),
        ({"stop_fail": 1}, (ALL, "")),
        (
            {"backup_fail": 1, "up_fail": "mail-dispatch"},
            (BACKGROUND, f"{BACKGROUND}. Web runs."),
        ),
        (
            {"timeout": f" stop {BACKGROUND}", "up_fail": "mail-dispatch"},
            (BACKGROUND, "none, but not all of them are healthy. Web runs."),
        ),
        (
            {"refused": f"2 {ALIVE}", "up_fail": "caddy"},
            (ALL, f"web {BACKGROUND}. The site is down."),
        ),
        (
            # Step 2's question, and then the clean-up's own.
            {"refused": "4,5 --status running", "up_fail": "caddy"},
            (
                ALL,
                "not known. Nor is it known whether web runs: Docker does not answer.",
            ),
        ),
        ({"retarget_fail": 1}, REPEAT),
        ({"origin_fail": 1}, "    Fix forward or roll back (runbook, Rollback)."),
        (
            {"web_down": 1, "backup_fail": 1},
            "    the users upgrade), or roll back (runbook, Rollback).",
        ),
    ],
    ids=[
        "nothing stopped",
        "background started again",
        "everything started again",
        "background still stopped",
        "unhealthy",
        "site down",
        "not known",
        "retargeted",
        "online",
        "web was down",
    ],
)
def test_the_last_line_says_where_a_failed_run_left_the_site(tmp_path, fake, last):
    """By hand it is all a person has to go on, on the screen and in the log."""
    status = 124 if "timeout" in fake else 1
    _, output, root = run_host(tmp_path, "upgrade", status=status, **fake)
    if isinstance(last, tuple):
        services, stopped = last
        compose = root / "config" / "services" / "compose.json"
        last = f"==> Started again, on the release they ran before: {services}."
        if stopped:
            last = (
                f"==> NOT everything started again. Still stopped: {stopped} Once "
                f"`docker ps` answers: docker compose -f {compose} -p stewardship "
                f"up --detach --wait {services}"
            )
    assert output.splitlines()[-1] == last
    assert last_logged(tmp_path) == last


@BOTH
@pytest.mark.parametrize(
    ("fake", "last"),
    [
        ({"digests": CURRENT}, "==> Failed before anything stopped; nothing changed."),
        (
            {"backup_fail": 1},
            "==> Failed before web stopped; no background service ran, so none is "
            "started.",
        ),
    ],
    ids=["nothing stopped", "at the backup"],
)
def test_a_repeat_names_what_a_killed_run_left_stopped(tmp_path, run, fake, last):
    """#4086: web alone looks like a site that works. By hand only: the updater
    starts again what its own killed run had stopped."""
    backup = "-T backup-worker"
    run(
        tmp_path,
        status=-signal.SIGKILL,
        pause=backup,
        interrupt=(backup, signal.SIGKILL),
        drop_output=True,
    )
    (tmp_path / "state" / "release").touch()
    if run is update:
        fake = {"backup_fail": 1}  # it pulls nothing
        env = {"PARISHKIT_UPDATE_PROGRESS_FILE": str(tmp_path / "updater" / "second")}
        _, output, _ = run(tmp_path, again=True, status=1, env=env, **fake)
        assert "but not:" not in output and "Not running since" not in output
        return
    calls, output, root = run(tmp_path, again=True, status=1, **fake)
    compose = root / "config" / "services" / "compose.json"
    assert f"    web runs, but not: {BACKGROUND}. " in output
    assert output.splitlines()[-3:] == [
        f"==> Not running since before this run: {BACKGROUND}. Email and alerts may "
        "wait for them.",
        "    If nobody stopped them on purpose, start them: docker compose "
        f"-f {compose} -p stewardship up --detach --wait {BACKGROUND}",
        last,
    ]
    assert not any(" up --detach " in call for call in calls)


def test_a_service_that_was_idle_is_not_started_with_the_others(tmp_path):
    """Named, and left alone, while what this run stopped starts again."""
    by_hand(tmp_path, status=1, digests=CURRENT)
    (tmp_path / "state" / "stopped").write_text("mail-dispatch\n")
    _, output, _ = by_hand(tmp_path, again=True, status=1, backup_fail=1)
    idle, start, failed, last = output.splitlines()[-4:]
    assert idle.startswith("==> Not running since before this run: mail-dispatch. ")
    assert start.endswith(" up --detach --wait mail-dispatch")
    assert failed.endswith("; restarting the background services.")
    assert last == (
        "==> Started again, on the release they ran before: worker scheduler."
    )
    assert services_down(tmp_path) == ["mail-dispatch"]


def test_the_runbook_looks_for_lines_the_script_prints():
    """What decides, after a kill, whether services may be started by hand."""
    script, runbook = HOST.read_text(), " ".join(RUNBOOK.read_text().split())
    for line in ("3. Retargeting the image", "web is not running: repeating a run"):
        assert f'"{line}' in script or f'"    {line}' in script
        assert f'"{line}"' in runbook


def test_a_signal_as_a_call_ends_does_not_change_its_status(tmp_path):
    """`wait` answers with the signal; the call's own status is asked again.

    The script's `limited` alone. Its call ends only after the signal came,
    and the stand-in for job_running returns only once it has ended.
    """
    text = HOST.read_text()
    limited = text[text.index("limited() {\n") :]
    body = r"""
set -euo pipefail
job=""
cd "$1"
trap ': >signalled' TERM
timeout_cmd=timeout
timeout() {
    /bin/sleep 0.3
    : >started
    while [ ! -e signalled ]; do /bin/sleep 0.02; done
    return 3
}
job_running() {
    while [ -n "$(jobs -rp)" ]; do /bin/sleep 0.02; done
    return 1
}
"""
    body += limited[: limited.index("\n}\n") + 3]
    body += "rc=0\nlimited 60 'a call' true </dev/null || rc=$?\nexit \"$rc\"\n"
    script = tmp_path / "limited.sh"
    script.write_text(body)
    with subprocess.Popen(["bash", str(script), str(tmp_path)]) as process:
        try:
            deadline = time.monotonic() + 20
            while not (tmp_path / "started").exists():
                assert time.monotonic() < deadline and process.poll() is None
                time.sleep(0.02)
            process.send_signal(signal.SIGTERM)
            assert process.wait(timeout=20) == 3
        finally:
            (tmp_path / "signalled").touch()


def test_a_one_off_that_docker_does_not_remove_is_not_called_gone(tmp_path):
    """It may still work: the person looks before the next run."""
    _, log = interrupted_run(
        tmp_path,
        signal.SIGTERM,
        "TERM",
        "-T backup-worker",
        "background",
        refused="1 rm --force ",
    )
    assert "was already gone, or could not be removed (SIGTERM): look with" in log


@pytest.mark.parametrize(
    ("run", "fragment", "options"),
    [
        (by_hand, "image inspect ", {"profile": "local"}),
        (update, "sync contract=1", {"sync_hang": "contract=1"}),
    ],
    ids=["hand", "updater"],
)
def test_a_signal_in_the_first_call_ends_like_any(tmp_path, run, fragment, options):
    """What its trap calls is there by then: 128 plus the signal, never 127."""
    calls, log = interrupted_run(
        tmp_path, signal.SIGTERM, "TERM", fragment, "prepare", run=run, **options
    )
    assert len(calls) == 1 and fragment in calls[0]
    assert "Failed before anything stopped; nothing changed." in log
    assert "command not found" not in log


def test_a_signal_to_the_whole_group_ends_the_run_like_any(tmp_path, monkeypatch):
    """The log's tee ends with it; the clean-up and its lines do not."""
    signalled(monkeypatch, tmp_path, group=True)
    calls, log = interrupted_run(
        tmp_path,
        signal.SIGTERM,
        "TERM",
        "-T backup-worker",
        "background",
        run=update,
        real_timeout=True,
    )
    assert calls[-1].endswith(START_BACKGROUND)
    assert "restarting the background services" in log
    assert progress(tmp_path) == [*STOPS[:-1], "undone=yes", "outcome=abandoned"]


@INTERRUPTS
def test_every_signal_ends_the_file_alike(tmp_path, signum, name):
    """HUP, INT and TERM are one path."""
    interrupted_run(tmp_path, signum, name, " retarget-image ", "offline", run=update)
    assert progress(tmp_path) == [*STOPS, "phase=offline", "outcome=failed"]


@pytest.mark.parametrize(
    ("fake", "said", "lines"),
    [
        (
            {"backup_fail": 1, "up_fail": "mail-dispatch"},
            "restarting the background services",
            STOPS[:-1],
        ),
        ({"stop_fail": 1, "up_fail": "caddy"}, "starting everything again", STOPS),
    ],
    ids=["web serves", "web stopped"],
)
def test_a_failure_that_could_not_be_undone_is_failed(tmp_path, fake, said, lines):
    """`undone=yes` is a fact: services that do not start again are not undone.
    The last line names the scheduler and gives no command (#3832, #3834)."""
    _, output, _ = update(tmp_path, status=1, **fake)
    assert said in output
    last = output.splitlines()[-1]
    assert last.endswith(ASK_THE_UPDATER) and "compose" not in last
    assert progress(tmp_path) == [*lines, "outcome=failed"]


def test_a_repeat_that_fails_leaves_the_site_down_and_says_failed(tmp_path):
    """Web was down when it began, so nothing is started and nothing undone."""
    calls, _, _ = update(tmp_path, status=1, backup_fail=1, web_down=1)
    assert not any(" up --detach " in call for call in calls)
    lines = [*START, "resumed=yes", "phase=stopped", "phase=background"]
    assert progress(tmp_path) == [*lines, "outcome=failed"]


@pytest.mark.parametrize(
    ("line", "never", "undo"),
    [
        ("contract=1", "compose ls", None),
        ("phase=background", " stop ", None),
        ("phase=stopped", " stop web", " up --detach --wait worker mail-dispatch"),
        (
            "phase=offline",
            " retarget-image ",
            " up --detach --wait web worker mail-dispatch caddy",
        ),
    ],
)
def test_a_line_that_cannot_be_flushed_stops_the_run_while_it_can(
    tmp_path, line, never, undo
):
    """The act it announces does not happen; what was stopped starts again.

    Nothing follows the line, so the file's reader takes the run for cut short.
    """
    calls, output, _ = update(tmp_path, status=1, sync_fail=line)
    assert f"Could not write '{line}' to the progress file " in output
    assert "Stopping before the next step; nothing was retargeted." in output
    assert not any(never in call for call in calls)
    if undo is None:
        assert not any(" up --detach " in call for call in calls)
    else:
        assert calls[-1].endswith(undo)
    assert progress(tmp_path)[-1] == line


@pytest.mark.parametrize("line", [*MIGRATIONS, *UP[:2]])
def test_a_lost_line_never_stops_the_run_after_the_retarget(tmp_path, line):
    """Stopping there would only leave the site down.

    Without an outcome the reader knows that lines may be missing, so it
    never takes a lost `migrations=started` for "no migration started".
    """
    _, output, _ = update(tmp_path, sync_fail=line, **SCHEMA_CHANGE)
    assert f"Upgraded to {TARGET} in" in output
    assert output.count("Could not write '") == 1
    assert "the run goes on; nothing more is written there." in output
    assert progress(tmp_path)[-1] == line


@pytest.mark.parametrize(
    ("line", "status"),
    [("phase=stopped", 1), ("migrations=started", 0)],
    ids=["site up", "retargeted"],
)
def test_a_flush_that_hangs_is_ended_and_acts_the_same(tmp_path, line, status):
    """PS-R-012, PS-R-014: the real `timeout`, its limit cut to 2 s here."""
    calls, output, _ = update(
        tmp_path,
        status=status,
        sync_hang=line,
        shorten="sync /",
        real_timeout=True,
        **SCHEMA_CHANGE,
    )
    assert "TIMEOUT: flushing the progress file to disk killed after " in output
    assert f"Could not write '{line}' to the progress file " in output
    assert any(call.endswith(" stop web") for call in calls) is (status == 0)
    assert progress(tmp_path)[-1] == line


@pytest.mark.parametrize(
    ("spoil", "status"),
    [(STOP_BACKGROUND, 1), (" retarget-image ", 0)],
    ids=["site up", "retargeted"],
)
def test_a_file_that_can_no_longer_be_written_acts_the_same(tmp_path, spoil, status):
    """The write itself fails here, not its flush."""
    calls, output, _ = update(tmp_path, status=status, spoil=spoil, **SCHEMA_CHANGE)
    assert "Could not write '" in output
    stopped_web = any(call.endswith(" stop web") for call in calls)
    assert stopped_web is (status == 0)


# ---------------------------------------------------------------------------
# What the updater sets.


@pytest.mark.parametrize(
    "kind", ["exists", "a dangling link", "no directory", "no name"]
)
def test_a_progress_file_that_is_not_new_is_refused_before_anything(tmp_path, kind):
    """Every run has a file of its own; nothing there is followed or changed."""
    directory = tmp_path / "updater"
    directory.mkdir(mode=0o700)
    file = directory / "progress"
    if kind == "exists":
        file.write_text("outcome=done\n")
    elif kind == "a dangling link":
        file.symlink_to(tmp_path / "elsewhere")
    elif kind == "no directory":
        file = tmp_path / "missing" / "progress"
    given = "" if kind == "no name" else str(file)
    calls, output, _ = update(
        tmp_path, status=2, env={"PARISHKIT_UPDATE_PROGRESS_FILE": given}
    )
    assert "could not make the progress file" in output
    assert calls == []
    assert not (tmp_path / "elsewhere").exists()
    if kind == "exists":
        assert progress(tmp_path) == ["outcome=done"]


def test_an_empty_run_id_is_refused(tmp_path):
    """It is never an ordinary run, which would pull."""
    calls, output, _ = update(tmp_path, status=2, env={"PARISHKIT_UPDATE_RUN_ID": ""})
    assert "PARISHKIT_UPDATE_RUN_ID is empty; refusing." in output
    assert calls == []
    assert not progress_file(tmp_path).exists()


def test_the_local_profile_is_not_the_updaters(tmp_path):
    """Its images, its clock and its origin are not a release's."""
    calls, output, _ = update(tmp_path, status=2, profile="local")
    assert "the updater runs only the production profile; refusing." in output
    assert calls == []


def test_the_contract_number_can_be_read_without_running_the_script(tmp_path):
    """The updater refuses a number it does not know before it runs anything."""
    (number,) = re.findall(r"^progress_contract=(.*)$", HOST.read_text(), re.M)
    update(tmp_path)
    assert progress(tmp_path)[0] == f"contract={number}" == "contract=1"


# ---------------------------------------------------------------------------
# No pull.


@pytest.mark.parametrize(
    ("fake", "also"),
    [
        ({}, " retarget-image "),
        ({"help": CONTRACT_HELP, "crontab": UPLOADER_LINE}, " egress-probe --gateway "),
        (
            {"help": UPLOADER_HELP, "uploader_logins": 1, "routes": ""},
            " uploader-password-check --config ",
        ),
    ],
    ids=["plain", "egress probe", "password check"],
)
def test_nothing_is_pulled(tmp_path, fake, also):
    """Neither by name nor by a `docker run` that misses its image."""
    calls, output, _ = update(
        tmp_path, run_valkey=OLD_VALKEY, fetched=PINS["valkey"], **fake
    )
    assert not any(call.startswith("pull ") for call in calls)
    runs = [call for call in calls if call.startswith("run ")]
    assert any(also in call for call in runs)
    assert all(" --pull never " in call for call in runs)
    assert "Using the image the updater fetched" in output
    # The moved image that the updater fetched is used.
    assert any("--force-recreate --no-deps valkey" in call for call in calls)


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
@pytest.mark.parametrize("fake", [{"absent": TARGET}, {"digests": CURRENT}])
def test_a_release_image_that_is_not_here_is_refused(tmp_path, mode, fake):
    """Missing, or here without that digest: refused with the site untouched."""
    calls, output, _ = update(tmp_path, mode, status=1, **fake)
    assert f"{TARGET} is not on this host by its digest" in output
    assert not any(call.startswith("pull ") or " stop " in call for call in calls)
    assert progress(tmp_path) == [*START, "outcome=abandoned"]


@pytest.mark.parametrize("service", sorted(PINS))
def test_a_service_image_that_is_not_here_is_refused(tmp_path, service):
    """The same for the images of postgres, valkey and caddy (#3126)."""
    calls, output, _ = update(
        tmp_path, status=1, **{f"run_{service}": OLD_IMAGES[service]}
    )
    assert f"{PINS[service]} is not on this host; the updater fetches" in output
    assert not any(call.startswith("pull ") or " stop " in call for call in calls)
    assert progress(tmp_path) == [*START, "outcome=abandoned"]


# ---------------------------------------------------------------------------
# The public address.


@pytest.mark.parametrize(
    ("origin", "address"),
    [
        ("https://stewardship.example.test", "stewardship.example.test:443"),
        ("https://stewardship.example.test:8443", "stewardship.example.test:8443"),
    ],
)
def test_the_public_address_is_asked_of_the_local_proxy(tmp_path, origin, address):
    """HT-R-027: the public name, at 127.0.0.1, with its certificate checked."""

    def named(root):
        path = root / "config" / "services" / "web.yaml"
        document = json.loads(path.read_text())
        document["deployment"]["public_origin"] = origin
        path.write_text(json.dumps(document))

    calls, _, _ = update(tmp_path, prepare=named)
    assert [call for call in calls if call.startswith("curl ")] == [
        "curl -q --noproxy * --proto =https "
        f"--resolve {address}:127.0.0.1 -fsS -o /dev/null -w %{{http_code}} "
        f"--max-time 20 {origin}/admin/login"
    ]


@BOTH
@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_a_page_that_answers_at_a_later_try_is_enough(tmp_path, run, mode):
    """#3660: one slow answer fails nothing, and each failed try is logged."""
    slow = "curl: (28) Operation timed out after 20000 milliseconds"
    calls, output, _ = run(tmp_path, mode, page=f"28 000 {slow}\n0 302\n0 200")
    assert len([call for call in calls if call.startswith("curl ")]) == 3
    page = "https://stewardship.example.test/admin/login"
    assert f"try 1 of 6, {page}: {slow}\n" in output
    assert f"try 2 of 6, {page}: curl ended with status 0, HTTP status 302" in output
    assert "NOT healthy" not in output and "online services healthy" in output


REFUSED = "curl: (22) The requested URL returned error: 503"
EXPIRED = "curl: (60) SSL certificate problem: certificate has expired"


@BOTH
@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (f"22 503 {REFUSED}", f"it answers 503: caddy's maintenance page, .*{REFUSED}"),
        # The same answer over HTTP/2 from some curls.
        ("56 503 curl: (56) Error: 503", "it answers 503: caddy's maintenance page"),
        (f"60 000 {EXPIRED}", f"its certificate, or .* not accepted ({EXPIRED})"),
        ("7 000 curl: (7) Refused", "no answer (curl: (7) Refused)"),
        ("0 302", "it answers HTTP 302, not 200 (curl ended with status 0, "),
    ],
    ids=["503", "503 over HTTP/2", "certificate", "no answer", "redirect"],
)
def test_a_page_that_never_answers_fails_the_run(tmp_path, run, answer, why):
    """Six tries, then a person is told what is wrong. Under the updater that is
    after the background services started (P-7)."""
    calls, output, _ = run(tmp_path, status=1, page=answer)
    assert len([call for call in calls if call.startswith("curl ")]) == 6
    where = "the local proxy" if run is update else "the public address"
    page = "https://stewardship.example.test/admin/login"
    said = f"{where} does not serve the sign-in page {page}: {why}"
    assert re.search(re.escape(said).replace(r"\.\*", ".*"), output)
    if run is update:
        assert progress(tmp_path) == [*STOPS, "phase=offline", *UP, "outcome=failed"]


# ---------------------------------------------------------------------------
# The scheduler.


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"mode": "rollback"},
        {"status": 1, "backup_fail": 1},
        {"status": 1, "stop_fail": 1},
        {"status": 1, "web_fail": 1},
    ],
    ids=["upgrade", "rollback", "backup fails", "web does not stop", "web unhealthy"],
)
def test_the_scheduler_is_neither_stopped_nor_started(tmp_path, options):
    """The updater stopped it, and starts it once the run has ended."""
    calls, output, _ = update(tmp_path, **options)
    acts = [call for call in calls if " stop " in call or " up --detach " in call]
    # Whole words: pytest names the temporary directory after this test.
    assert acts and not any("scheduler" in call.split() for call in acts)
    # Nor is it missed by the final check.
    assert "scheduler: " not in output


def test_a_scheduler_that_still_runs_is_refused(tmp_path):
    """The updater's barrier did not hold: nothing is stopped."""
    calls, output, _ = update(tmp_path, status=1, scheduler_up=1)
    assert "The scheduler still runs" in output
    assert not any(" stop " in call for call in calls)
    assert progress(tmp_path) == [*START, "outcome=abandoned"]


def test_a_repeat_refused_in_its_checks_is_not_abandoned(tmp_path):
    """Web was down: the scheduler must not start on a database half changed."""
    update(tmp_path, status=1, scheduler_up=1, web_down=1)
    assert progress(tmp_path) == [*START, "resumed=yes", "outcome=failed"]


@BOTH
@pytest.mark.parametrize("twice", ["", "scheduler"], ids=["one", "two containers"])
def test_a_stopped_scheduler_with_the_transport_fallback_refuses_too(
    tmp_path, run, twice
):
    """It is stopped, but its container still says how it ran.

    The twin of test_a_scheduler_running_the_transport_fallback_refuses_too.
    """
    line = "PARISHKIT_STEWARDSHIP_FAMILY_MAIL_TRANSPORT=per_message"
    calls, output, _ = run(
        tmp_path,
        status=1,
        scheduler_down=1,
        running_env=line,
        running_roles="scheduler",
        role_twice=twice,
    )
    assert "scheduler has a container, running or stopped, with a " in output
    assert "Failed before anything stopped; nothing changed." in output
    assert not any(" stop " in call for call in calls)
    if run is update:
        assert progress(tmp_path) == [*START, "outcome=abandoned"]


@BOTH
def test_a_fallback_is_seen_before_the_full_stop_removes_its_container(tmp_path, run):
    """A repeat with web and postgres down finishes the earlier full stop first."""
    line = "PARISHKIT_STEWARDSHIP_MAIL_CONSUMERS=1"
    calls, output, _ = run(
        tmp_path, status=1, web_down=1, down="postgres", running_env=line
    )
    assert "with a runtime fallback (above)" in output
    assert "Finishing the full stop" not in output
    assert not any(" stop " in call or call.startswith("rm ") for call in calls)


@BOTH
def test_only_a_services_own_containers_say_how_it_runs(tmp_path, run):
    """The stopped ones too, but no one-off's, which may end meanwhile."""
    calls, _, _ = run(tmp_path, running_env="OTHER=1")
    label = "--filter label=com.docker.compose"
    for role in ("mail-dispatch", "worker", "scheduler"):
        asked = (
            f"ps --all --quiet {label}.project=stewardship "
            f"{label}.service={role} {label}.oneoff=False"
        )
        assert calls.count(asked) == 1


@BOTH
@pytest.mark.parametrize(
    "containers", [{"running_env": "OTHER=1"}, {}], ids=["stopped", "never created"]
)
def test_a_repeat_after_a_half_finished_upgrade_is_not_refused(
    tmp_path, run, containers
):
    """Its services are stopped on purpose, or have no container at all."""
    run(tmp_path, status=1, retarget_fail=1, **containers)
    assert services_down(tmp_path) == ["mail-dispatch", "web", "worker"]
    second = tmp_path / "updater" / "second"
    _, output, _ = run(
        tmp_path,
        again=True,
        env={"PARISHKIT_UPDATE_PROGRESS_FILE": str(second)},
        **containers,
    )
    assert "web is not running: repeating a run" in output
    assert f"Upgraded to {TARGET} in" in output
    assert services_down(tmp_path) == []


@BOTH
@pytest.mark.parametrize("slow", [True, False], ids=["slow", "down"])
@pytest.mark.parametrize(
    ("question", "said"),
    [
        ("ps --services --status running", "which services run"),
        ("service=scheduler", "whether scheduler has a container"),
        ("Config.Env", "how scheduler's container runs"),
    ],
)
def test_docker_not_answering_is_a_refusal(tmp_path, question, said, run, slow):
    """Never taken for "web is down" or for "no fallback": nothing stops."""
    calls, output, _ = run(
        tmp_path,
        status=1,
        running_env="OTHER=1",
        running_roles="scheduler",
        **({"timeout": question} if slow else {"refused": f"1 {question}"}),
    )
    assert f"Docker did not say {said}; refusing. Repeat the upgrade once" in output
    assert "Failed before anything stopped; nothing changed." in output
    assert not any(" stop " in call for call in calls)
    if run is update:
        assert progress(tmp_path) == [*START, "outcome=abandoned"]


@BOTH
@pytest.mark.parametrize("question", [f"2 {QUESTION}", f"1 {ALIVE}"])
def test_what_runs_is_not_known_before_the_first_stop(tmp_path, run, question):
    """Asked again minutes after the first time: refused, with nothing stopped."""
    calls, output, _ = run(tmp_path, status=1, refused=question)
    assert "Docker did not say which services run; refusing." in output
    assert "Failed before anything stopped; nothing changed." in output
    assert not any(" stop " in call for call in calls)


@BOTH
def test_what_runs_is_not_known_before_the_retarget(tmp_path, run):
    """An old service could run on through a migration: all is started again."""
    calls, output, _ = run(tmp_path, status=1, refused=f"2 {ALIVE}")
    assert "Docker did not say which services run; refusing." in output
    assert not any(" retarget-image " in call for call in calls)
    assert calls[-1].endswith(f" up --detach --wait web {background_of(run)} caddy")
    if run is update:
        assert progress(tmp_path) == [*STOPS, "undone=yes", "outcome=abandoned"]


@BOTH
def test_a_service_that_keeps_restarting_is_stopped_with_the_others(tmp_path, run):
    """#4091: it could start, and take the interlock, just before the offline
    step. The new release starts it like every other service."""
    calls, output, _ = run(tmp_path, looping="worker")
    stop = calls[first(calls, " stop ")].partition(" stop ")[2].split()
    assert sorted(stop) == sorted(background_of(run).split())
    assert "restarted meanwhile" not in output
    assert services_down(tmp_path) == []


@BOTH
def test_one_that_restarts_beside_webs_stop_is_stopped_too(tmp_path, run):
    """Something started it between the two stops, and it keeps failing."""
    calls, output, _ = run(tmp_path, looping="worker", restart_worker=1)
    assert "Online services restarted meanwhile (worker); stopping them too." in output
    stopped = [i for i, call in enumerate(calls) if call.endswith(" stop worker")]
    assert stopped and stopped[-1] < first(calls, " retarget-image ")


@BOTH
@pytest.mark.parametrize("starts", [True, False], ids=["starts", "does not"])
def test_an_abandoned_run_starts_it_again_without_a_wait(tmp_path, run, starts):
    """It may never be healthy; the healthy ones are waited for as ever."""
    calls, output, _ = run(
        tmp_path,
        status=1,
        looping="worker",
        backup_fail=1,
        **({} if starts else {"start_fail": 1}),
    )
    others = " ".join(x for x in background_of(run).split() if x != "worker")
    assert first(calls, " start worker") < first(calls, " up --detach ")
    assert calls[-1].endswith(f" up --detach --wait {others}")
    said = "started again" if starts else "NOT started again"
    assert f"==> Kept restarting before this run, and {said}: worker." in output
    assert "Not running since before this run" not in output
    assert services_down(tmp_path) == ([] if starts else ["worker"])
    if run is update:
        ended = ["undone=yes", "outcome=abandoned"] if starts else ["outcome=failed"]
        assert progress(tmp_path)[-len(ended) :] == ended


@BOTH
def test_a_run_abandoned_with_web_stopped_does_not_wait_for_it_either(tmp_path, run):
    """Something holds the interlock (#4091): web and the others are back, and
    the run is abandoned, not failed."""
    calls, output, _ = run(
        tmp_path, status=1, looping="worker", flock_fail=75, flock_fail_on=" 10"
    )
    others = " ".join(x for x in background_of(run).split() if x != "worker")
    assert first(calls, " stop web") < first(calls, " start worker")
    assert calls[-1].endswith(f" up --detach --wait web {others} caddy")
    assert "Kept restarting before this run, and started again: worker." in output
    assert "NOT everything started again" not in output
    assert services_down(tmp_path) == []
    if run is update:
        assert progress(tmp_path)[-2:] == ["undone=yes", "outcome=abandoned"]


# ---------------------------------------------------------------------------
# Web before any background service.


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_an_unhealthy_web_is_stopped_and_nothing_else_starts(tmp_path, mode):
    """The maintenance page shows: caddy serves, web does not run."""
    calls, output, _ = update(tmp_path, mode, status=1, web_fail=1)
    assert not any(START_BACKGROUND in call for call in calls)
    start_web = first(calls, " up --detach --wait web")
    start_caddy = first(calls, " up --detach --wait caddy")
    stops = [i for i, call in enumerate(calls) if call.endswith(" stop web")]
    assert len(stops) == 2
    assert stops[0] < start_web < start_caddy < stops[1] == len(calls) - 1
    stopped = (tmp_path / "state" / "stopped").read_text().splitlines()
    assert {"web", "worker", "mail-dispatch"} <= set(stopped)
    assert "caddy" not in stopped
    assert "web is not healthy; no background service was started." in output
    assert "caddy serves the maintenance page." in output
    assert progress(tmp_path) == [*STOPS, "phase=offline", "outcome=failed"]


def test_web_is_healthy_before_the_first_background_service(tmp_path):
    """Asked of web itself, not taken from `up --wait` alone."""
    calls, _, _ = update(tmp_path)
    healthy = first(calls, "pk-stewardship health")
    assert first(calls, " up --detach --wait web") < healthy
    assert healthy < first(calls, START_BACKGROUND)


# ---------------------------------------------------------------------------
# The checks after the start: one that could not look does not pass (#3494).

WEB_UP = f"==> Failed after web started healthy: {TARGET} is serving."
WEB_LEFT = WEB_UP.replace("is serving", "was left up, but its last health check failed")
NAME = "inspect --format {{.Name}} id-web"
ENVIRONMENT = r'inspect --format {{join .Config.Env "\n"}} id-web'
RUNBOOK = host_half.ROOT / "docs/guides/stewardship-deployment-runbook.md"
SECTION = "A check that could not look"
UNCHECKED = "could not check the database sources from "
# Each question of the checks: the part that names its call, which of these
# calls is the check's, what the log calls it, and what is said without an
# answer.
CHECKS = {
    "services": (
        " config --services",
        2,
        "listing the Compose file's services",
        "now lists no online services, or Compose could not read it (above).",
    ),
    "states": (
        " ps --all --format json",
        1,
        "listing the services' states",
        "Could not check the services, nor anything after them: no answer from",
    ),
    "containers": (
        " ps --quiet",
        1,
        "listing the project's containers",
        "could not check debug logging in any container: no answer from Docker,",
    ),
    "name": (
        NAME,
        1,
        "inspecting container id-web",
        "could not check debug logging in container id-web and those after it: ",
    ),
    "environment": (
        ENVIRONMENT,
        1,
        "inspecting container id-web",
        "could not check debug logging in /stewardship-id-web and those after it: ",
    ),
    "running": (
        QUESTION,
        3,
        "listing the running services",
        "could not check the database sources from web worker migration: not listed",
    ),
}


def by_hand_command(output, fragment):
    """The command that the closing line with FRAGMENT ends with."""
    (line,) = (x for x in output.splitlines() if fragment in x)
    start = f'First look by hand ({RUNBOOK.relative_to(host_half.ROOT)}, "{SECTION}")'
    assert start in line
    return line.partition(start)[2].partition(": ")[2]


@BOTH
@pytest.mark.parametrize("refusal", ["slow", "down", "empty", "partly", "gone"])
@pytest.mark.parametrize("check", sorted(CHECKS))
def test_a_check_that_gets_no_answer_fails_the_run(tmp_path, check, refusal, run):
    """Asked twice, each time under the limit, then named; the site stays up."""
    part, nth, what, said = CHECKS[check]
    calls, output, _ = run(
        tmp_path,
        status=1,
        hba_rules=1,
        refusal=refusal,
        refused=f"{nth},{nth + 1} {part}",
    )
    assert said in output
    assert "online services healthy" not in output
    assert len([call for call in calls if part in call]) == nth + 1
    limited = (tmp_path / "state" / "limited").read_text().splitlines()
    asked = [call for call in limited if part in call][-2:]
    assert all(call.startswith("--kill-after=30 60 docker ") for call in asked)
    if refusal == "slow":
        (log,) = (tmp_path / "logs").glob("stewardship-upgrade-*.log")
        timeout = rf"TIMEOUT: {re.escape(what)} killed after \d+s \(limit 60s\)"
        assert len(re.findall(timeout, log.read_text())) == 2
    # Docker's own error is shown each time.
    error = {"down": "Cannot connect to the Docker daemon.", "gone": "No such"}
    if refusal in error:
        assert output.count(error[refusal]) == 2
    # Nothing is stopped or undone: web serves, and the last words say so.
    assert not any(" stop " in call for call in calls[first(calls, "wait web") :])
    assert WEB_UP in output and "maintenance page" not in output.partition(WEB_UP)[2]
    if run is update:
        assert progress(tmp_path)[-1] == "outcome=failed"
    sources = [call for call in calls if "database-sources --config" in call]
    if check in ("services", "states"):
        # Nothing more is asked of a Docker that does not answer.
        assert part in calls[-1]
        return
    # The other checks were still made, and the list is the closing one.
    assert f"Upgraded to {TARGET}, but NOT healthy:\n    could not" in output
    assert any(call.startswith("curl ") for call in calls)
    assert len(sources) == (0 if check == "running" else 3)
    if check in ("name", "environment"):
        assert not any(call.endswith(" id-worker") for call in calls)


@BOTH
@pytest.mark.parametrize("refusal", ["slow", "gone"])
@pytest.mark.parametrize("check", sorted(CHECKS))
def test_one_missing_answer_does_not_fail_a_good_upgrade(tmp_path, check, refusal, run):
    """The second try answers, and the run ends as if the first one had.

    `docker compose ps` fails as a whole ("gone") when a one-off ends between
    its list and its look at each container, as cron's do every five minutes.
    """
    part, nth, what, _ = CHECKS[check]
    calls, output, _ = run(
        tmp_path, hba_rules=1, refusal=refusal, refused=f"{nth} {part}"
    )
    assert ("No such" if refusal == "gone" else f"TIMEOUT: {what} killed") in output
    # The wait before the second try, on the fake clock.
    assert int((tmp_path / "state" / "clock").read_text()) >= 5
    assert f"Upgraded to {TARGET} in" in output
    assert "could not check" not in output
    assert len([call for call in calls if part in call]) == nth + 1
    assert any(call.endswith('"\\n"}} id-worker') for call in calls)
    assert len([call for call in calls if "database-sources --config" in call]) == 3


@pytest.mark.parametrize(
    ("run", "last"),
    [(by_hand, " 900 web"), (update, " 900 worker mail-dispatch")],
    ids=["hand", "updater"],
)
def test_docker_lost_after_web_started_leaves_web_up(tmp_path, run, last):
    """The run ends at the states, and its last words do not say web is stopped.

    The problem found before that, web's health, is named there as well.
    """
    calls, output, _ = run(tmp_path, status=1, lost=last)
    assert (
        "    web health check failing\n"
        "    Could not check the services, nor anything after them: no answer from"
    ) in output
    assert calls[-1].endswith(" ps --all --format json")
    assert WEB_LEFT in output
    assert "caddy serves the maintenance page" not in output


@pytest.mark.parametrize(
    ("run", "nth"), [(by_hand, 1), (update, 2)], ids=["hand", "updater"]
)
def test_a_web_that_fails_after_its_start_is_not_said_to_serve(tmp_path, run, nth):
    """Docker answers, but web fails its whole last health check."""
    asked = ",".join(str(n) for n in range(nth, nth + 12))
    _, output, _ = run(
        tmp_path,
        status=1,
        hba_rules=1,
        refused=f"{asked} pk-stewardship health",
        timeout="exec -T worker pk-stewardship database-sources",
    )
    assert "but NOT healthy:\n    web health check failing\n" in output
    assert "(limit 60s). Web is not healthy." in output
    assert WEB_LEFT in output
    assert "caddy serves the maintenance page" not in output


def test_a_web_that_was_never_healthy_is_not_said_to_be_up(tmp_path):
    """By hand, with no list of services either: nor is it said to be stopped."""
    _, output, _ = by_hand(
        tmp_path, status=1, web_fail=1, refused="2,3  config --services"
    )
    assert CHECKS["services"][3] in output
    assert "Failed: web was started, but was not seen healthy." in output
    assert "web started healthy" not in output


def state(name, service, state, oneoff):
    """A line of `docker compose ps --format json`, its labels as 5.8.1 joins them."""
    labels = f"com.docker.compose.oneoff={oneoff},com.docker.compose.service={service}"
    health = "healthy" if state == "running" and oneoff == "False" else ""
    fields = {"Name": name, "Service": service, "State": state, "Health": health}
    return json.dumps({**fields, "Labels": labels})


@BOTH
@pytest.mark.parametrize(
    ("one_off", "own", "problem"),
    [
        ("running", "exited", "worker: worker exited none"),
        ("running", None, "worker: missing"),
        ("exited", "running", None),
    ],
    ids=["hides a stopped one", "hides a missing one", "only looks stopped"],
)
def test_a_one_off_is_not_taken_for_its_service(tmp_path, run, one_off, own, problem):
    """One started by hand under a name that sorts before the service's own."""
    others = ("caddy", "mail-dispatch", "scheduler", "web")
    lines = [state("a-hand-run", "worker", one_off, "True")]
    lines += [state(f"stewardship-{x}-1", x, "running", "False") for x in others]
    if own:
        lines.append(state("stewardship-worker-1", "worker", own, "False"))
    _, output, _ = run(
        tmp_path, status=1 if problem else 0, states_answer="\n".join(lines)
    )
    if problem:
        assert f"but NOT healthy:\n    {problem}\n" in output
    else:
        assert f"Upgraded to {TARGET} in" in output


@BOTH
def test_no_answer_hides_no_problem_that_was_found(tmp_path, run):
    """Each is in the closing list, the problem and what was not checked."""
    _, output, _ = run(
        tmp_path, status=1, hba_rules=1, debug_on=1, refused=f"3,4 {QUESTION}"
    )
    closing = output[output.index("but NOT healthy:") :]
    assert "    /stewardship-id-worker: PARISHKIT_DEBUG_LOGGING=1\n" in closing
    assert closing.count(UNCHECKED + "web worker migration: not listed") == 1


@BOTH
def test_a_service_missing_from_the_list_is_not_passed_over(tmp_path, run):
    """An answer without web and worker: both are named, the rest is checked."""
    calls, output, _ = run(
        tmp_path, status=1, hba_rules=1, refusal="short", refused=f"3 {QUESTION}"
    )
    assert len([call for call in calls if QUESTION in call]) == 3
    assert UNCHECKED + "web worker: not listed" in output
    assert len([call for call in calls if "database-sources --config" in call]) == 1


def rendered(*services):
    """What a retarget renders, with the source rules and these services."""
    rules = ["postgres", "-c", "hba_file=/etc/postgresql/hba/pg_hba.conf"]
    files = {"web": {}, "postgres": {"command": rules}}
    for name in services:
        files[name] = {"command": ["run", "--config", f"/services/{name}.yaml"]}
        if name == "migration":
            files[name]["profiles"] = [name]
    return {"render_layout": "bare", "compose_bare": json.dumps({"services": files})}


@BOTH
def test_two_source_checks_that_hang_end_the_source_checks(tmp_path, run):
    """With a Docker that hangs, the rest is named instead of waited for."""
    calls, output, _ = run(
        tmp_path,
        status=1,
        timeout="database-sources --config",
        **rendered("web", "worker", "mail-dispatch", "migration"),
    )
    assert len([call for call in calls if "database-sources --config" in call]) == 2
    for service in ("web", "worker"):
        assert f"{service}: the source check did not finish within 60s" in output
    assert UNCHECKED + "mail-dispatch migration: not listed as running, or" in output
    assert WEB_UP in output


@BOTH
@pytest.mark.parametrize("differs", ["", "worker"], ids=["good", "differs"])
def test_source_checks_that_hang_now_and_then_do_not_end_them(tmp_path, run, differs):
    """Only two in a row do: here one between them answers, whatever it says."""
    calls, output, _ = run(
        tmp_path,
        status=1,
        sources_fail=differs,
        refusal="slow",
        refused="1,3 database-sources --config",
        **rendered("web", "worker", "mail-dispatch", "migration"),
    )
    assert output.count("the source check did not finish within 60s") == 2
    assert ("worker: database sources differ" in output) is bool(differs)
    assert any("-T migration database-sources" in call for call in calls)
    assert UNCHECKED not in output


def test_no_service_to_ask_for_the_sources_is_a_problem(tmp_path):
    """A Compose file whose services have another command: nothing was checked."""
    _, output, _ = by_hand(tmp_path, status=1, **rendered())
    assert "the rendered source rules are in force" in output
    assert "could not check the database sources: " in output
    assert "names no service to ask, a fault to report" in output


def test_the_commands_to_look_by_hand_are_the_runbooks(tmp_path):
    """Each closing line ends with a command of the runbook's section."""
    runbook = RUNBOOK.read_text()
    section = runbook.partition(f"\n#### {SECTION}\n")[2].partition("\n#")[0]
    blocks = re.findall(r"```sh\n(.*?)```", section, re.S)
    # Whole commands, each on one line: a part of one is another command.
    lines = "".join(blocks).replace("\\\n", " ").replace("|\n", "| ").splitlines()
    known = [" ".join(line.split()) for line in lines]
    for name, refused, fragment in (
        ("states", "1,2  ps --all --format json", "Could not check the services"),
        ("containers", "1,2  ps --quiet", "could not check debug logging"),
        ("running", f"3,4 {QUESTION}", UNCHECKED),
    ):
        path = tmp_path / name
        _, output, root = by_hand(path, status=1, hba_rules=1, refused=refused)
        command = by_hand_command(output, fragment)
        services = root / "config" / "services"
        for value, placeholder in (
            (str(services / "compose.json"), "COMPOSE_FILE"),
            (str(services), "ROOT/config/services"),
            ("-p stewardship", "-p PROJECT"),
            ("project=stewardship", "project=PROJECT"),
        ):
            command = command.replace(value, placeholder)
        assert command in known, (command, known)


# ---------------------------------------------------------------------------
# One limit for the backup and its off-site copy.


def limit_of(tmp_path, fragment):
    """The time limit the first call containing the fragment ran under."""
    limited = (tmp_path / "state" / "limited").read_text().splitlines()
    call = next(call for call in limited if fragment in call)
    return int(re.match(r"--kill-after=30 (\d+) ", call).group(1))


@pytest.mark.parametrize(
    ("backup", "copy", "copy_limit", "lock"),
    [(100, 200, 2600, 1800), (1000, 200, 1700, 1470), (100, 2590, 2600, 1)],
    ids=["quick", "slow", "used up"],
)
def test_the_backup_and_its_copy_share_45_minutes(
    tmp_path, backup, copy, copy_limit, lock
):
    """Each call gets what the ones before it left, and at least a second.

    A wait for the lock ends 30 s before the limit, so that a copy still
    running is reported as one, and not as a kill.
    """
    calls, _, _ = update(
        tmp_path,
        prepare=split_topology,
        help_running=COPY_HELP,
        running_image=CURRENT,
        routes="",
        takes=f"{backup} -T backup-worker\n{copy} -T backup-uploader",
    )
    assert limit_of(tmp_path, "-T backup-worker") == 2700
    assert limit_of(tmp_path, "-T backup-uploader") == copy_limit
    waits = calls[first(calls, "-T backup-uploader")]
    assert f" --wait-lock {min(copy_limit - 30, 1800)} " in waits
    assert f"-E 75 -w {lock} 9" in flock_calls(tmp_path)


def test_a_copy_that_cannot_end_in_time_is_not_begun(tmp_path):
    """The backup left less than a minute: abandoned at once."""
    calls, output, _ = update(
        tmp_path,
        status=1,
        prepare=split_topology,
        help_running=COPY_HELP,
        running_image=CURRENT,
        routes="",
        takes="2641 -T backup-worker",
    )
    assert "The 2700s for the backup and its off-site copy are used up" in output
    assert not any("-T backup-uploader" in call for call in calls)
    assert calls[-1].endswith(START_BACKGROUND)
    assert progress(tmp_path) == [*STOPS[:-1], "undone=yes", "outcome=abandoned"]


@pytest.mark.parametrize("call", ["-T backup-worker", "-T backup-uploader"])
def test_the_shared_limit_abandons_and_starts_the_services_again(tmp_path, call):
    """Reached with web still serving: the next window tries again."""
    calls, output, _ = update(
        tmp_path,
        status=1,
        timeout=call,
        prepare=split_topology,
        help_running=COPY_HELP,
        running_image=CURRENT,
        routes="",
    )
    assert "(limit 2700s). Web keeps serving." in output
    assert not any(" stop web" in call for call in calls)
    assert calls[-1].endswith(START_BACKGROUND)
    assert progress(tmp_path) == [*STOPS[:-1], "undone=yes", "outcome=abandoned"]


# ---------------------------------------------------------------------------
# A backup that cron starts during the run (#3622): each collision ends
# before the point of no return, so the updater reads an abandonment.


def test_a_backup_still_at_the_upgrade_lock_abandons_with_web_serving(tmp_path):
    """One that began during step 1's and outlives the wait, in the window."""
    calls, output, _ = update(tmp_path, status=1, flock_fail=75, flock_fail_on=" 8")
    assert "TIMEOUT: waiting for the upgrade lock on" in output
    assert not any(" stop web" in call for call in calls)
    assert calls[-1].endswith(START_BACKGROUND)
    assert progress(tmp_path) == [*STOPS[:-1], "undone=yes", "outcome=abandoned"]


def test_a_held_interlock_abandons_before_phase_offline(tmp_path):
    """A one-off of an older release holds it: nothing retargeted, all started."""
    # The test's call, on the interlock's descriptor 10.
    calls, output, _ = update(tmp_path, status=1, flock_fail=75, flock_fail_on=" 10")
    assert "Something still holds the startup interlock" in output
    assert "Find it with: sudo fuser -v" in output
    assert not any(" retarget-image " in call for call in calls)
    assert progress(tmp_path) == [*STOPS, "undone=yes", "outcome=abandoned"]


# ---------------------------------------------------------------------------
# An upgrade's last checks alone (#3664), after an upgrade in the same place.

# A docker call that would change something; the checks only ask.
CHANGES = re.compile(r"\b(stop|start|restart|up|down|run|create|rm|kill|pull)\b")


def files_line(file):
    """The line with the digest of what the upgrade put in place."""
    (line,) = re.findall("(?m)^files=[0-9a-f]{64}$", file.read_text())
    return line


def contents(root):
    """Every file under `root`, with what it holds."""
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def checked_again(tmp_path, **options):
    """`update` in the mode `check`; its calls, output and progress file."""
    second = tmp_path / "updater" / "second"
    env = {"PARISHKIT_UPDATE_PROGRESS_FILE": str(second)}
    calls, output, _ = update(tmp_path, "check", again=True, env=env, **options)
    return calls, output, second


def test_the_checks_alone_only_ask(tmp_path):
    """They ask what the upgrade's own did, of a site left as it is."""
    _, _, root = update(tmp_path)
    before = contents(root)
    made = tmp_path / "state" / "install"  # the updater's directories
    made.unlink()
    calls, output, second = checked_again(tmp_path)
    assert not made.exists()
    assert progress(tmp_path, second) == [*START, "files=SHA256", "outcome=done"]
    assert files_line(second) == files_line(progress_file(tmp_path))
    asked = [call for call in calls if not call.startswith("curl ")]
    assert asked and [call for call in asked if CHANGES.search(call)] == []
    for part in ("web pk-stewardship health", "ps --all --format json", "/admin/login"):
        assert any(part in call for call in calls), part
    assert contents(root) == before
    assert f"Making the last checks of {TARGET} again" in output
    assert "Upgrading" not in output and "re-running" not in output
    assert f"Checked the upgrade to {TARGET} in" in output
    assert "Replaced release" not in output


def test_the_checks_alone_ask_the_database_sources_too(tmp_path):
    """With source rules, as in Production: from every service, and only the
    one-shot service's one-off container is run for it."""
    update(tmp_path, hba_rules=1)
    calls, output, second = checked_again(tmp_path, hba_rules=1)
    assert progress(tmp_path, second) == [*START, "files=SHA256", "outcome=done"]
    sources = [call for call in calls if "database-sources" in call]
    assert len(sources) == 3
    for service in ("exec -T web ", "exec -T worker ", "-T migration "):
        assert any(service in call for call in sources), service
    asked = [call for call in calls if not call.startswith("curl ")]
    (ran,) = [call for call in asked if CHANGES.search(call)]
    assert " run --name " in ran and " --rm -T migration database-sources" in ran
    assert output.count("database sources match the rendered rules") == 3


def stale_caddyfile(tmp_path):
    """A Caddyfile that is not the rendered one, for caddy to run with."""
    (tmp_path / "stale").write_text("older\n")
    return {"caddy_loaded": tmp_path / "stale"}


@pytest.mark.parametrize(
    ("fake", "status"),
    [
        ({"up_fail": "caddy"}, 1),
        (
            {
                **{"run_caddy": OLD_IMAGES["caddy"], "image_stuck": "caddy"},
                "fetched": PINS["caddy"],
            },
            1,
        ),
        ({"caddy_loaded": "/nowhere/Caddyfile"}, 0),
        (stale_caddyfile, 0),
    ],
    ids=["not started", "the old image", "no answer", "the old Caddyfile"],
)
def test_no_digest_is_written_unless_caddy_runs_as_rendered(tmp_path, fake, status):
    """Only the whole upgrade starts caddy, so a resume must run it."""
    options = fake(tmp_path) if callable(fake) else fake
    _, output, _ = update(tmp_path, status=status, **options)
    end = "outcome=failed" if status else "outcome=done"
    assert progress(tmp_path) == [*STOPS, "phase=offline", *UP[:2], end]
    assert "caddy does not run as rendered, or the files" in output


@pytest.mark.parametrize("how", ["restarting", "no answer", "the old Caddyfile"])
def test_the_checks_alone_refuse_unless_caddy_runs_as_rendered(tmp_path, how):
    """They never pass, nor give the digest, with caddy down or out of date."""
    update(tmp_path)
    options = {}
    if how == "restarting":
        (tmp_path / "state" / "crashing-caddy").touch()
    elif how == "no answer":
        options = {"caddy_loaded": "/nowhere/Caddyfile"}
    else:
        options = stale_caddyfile(tmp_path)
    calls, output, second = checked_again(tmp_path, status=1, **options)
    assert progress(tmp_path, second) == [*START, "outcome=abandoned"]
    assert "The last checks cannot be made alone. Refusing." in output
    asked = [call for call in calls if not call.startswith("curl ")]
    assert [call for call in asked if CHANGES.search(call)] == []


@pytest.mark.parametrize("failing", ["find", "sha256sum"])
def test_no_digest_is_written_when_the_files_cannot_all_be_read(tmp_path, failing):
    """What was read has a digest too, which must not pass for the whole."""
    real = shutil.which(failing)
    # Fails after its work, and only for the files' digest.
    if failing == "find":
        fails = f'"{real}" "$@"; [[ "$*" != *"-exec sha256sum"* ]]'
    else:
        fails = f'"{real}" "$@" && [ $# -lt 2 ]'
    executable_stub(tmp_path / "bin", failing, fails)
    _, output, _ = update(tmp_path)
    assert progress(tmp_path) == [*STOPS, "phase=offline", *UP[:2], "outcome=done"]
    assert "or the files the upgrade put in place could not be read" in output


def test_checks_alone_that_fail_say_that_nothing_changed(tmp_path):
    """After an upgrade that failed there too."""
    update(tmp_path, status=1, origin_fail=1)
    assert progress(tmp_path) == [*STOPS, "phase=offline", *UP, "outcome=failed"]
    calls, output, second = checked_again(tmp_path, status=1, origin_fail=1)
    lines = [*START, "files=SHA256", "outcome=abandoned"]
    assert progress(tmp_path, second) == lines
    assert files_line(second) == files_line(progress_file(tmp_path))
    assert f"Checked the upgrade to {TARGET}, but NOT healthy:" in output
    assert "Failed before anything stopped; nothing changed." in output
    assert "maintenance page" not in output
    asked = [call for call in calls if not call.startswith("curl ")]
    assert [call for call in asked if CHANGES.search(call)] == []


@pytest.mark.parametrize("where", ["cache/static/added.css", "config/services/added"])
def test_the_digest_tells_of_a_file_changed_since(tmp_path, where):
    """The updater then runs the whole upgrade again."""
    _, _, root = update(tmp_path)
    (root / where).write_text("x")
    _, _, second = checked_again(tmp_path)
    assert files_line(second) != files_line(progress_file(tmp_path))


def test_the_checks_alone_refuse_a_site_that_is_down(tmp_path):
    """Nothing is finished, started or stopped for them."""
    update(tmp_path)
    calls, output, second = checked_again(tmp_path, status=1, web_down=1)
    assert progress(tmp_path, second) == [*START, "resumed=yes", "outcome=failed"]
    assert "its last checks cannot be made alone. Refusing." in output
    assert [call for call in calls if CHANGES.search(call)] == []


def test_only_the_updater_runs_the_checks_alone(tmp_path):
    """By hand it is a usage mistake, refused before anything is asked."""
    calls, output, _ = run_host(tmp_path, "check", status=2)
    assert calls == [] and "only the updater runs the last checks alone" in output


# ---------------------------------------------------------------------------
# Without the run ID.


@pytest.mark.parametrize("mode", ["upgrade", "rollback"])
def test_without_a_run_id_nothing_of_this_happens(tmp_path, mode):
    """The run ID alone decides: the other variable changes no byte."""
    seen = []
    for name in ("plain", "with"):
        path = tmp_path / name
        executable_stub(path / "bin", "sync", SYNC)
        (path / "updater").mkdir(mode=0o700)
        file = str(progress_file(path))
        env = {"PARISHKIT_UPDATE_PROGRESS_FILE": file} if name == "with" else {}
        calls, output, _ = run_host(path, mode, env=env)
        assert list((path / "updater").iterdir()) == []
        assert not (path / "state" / "syncs").exists()
        assert not any("--pull never" in call for call in calls)
        assert any(call == f"pull --quiet {TARGET}" for call in calls)
        text = "\n".join([*calls, output]).replace(str(path), "P")
        times = r"\d\d:\d\d:\d\d \(\+\d+s\)|\d{8}T\d{6}Z(-\d+)?|\b\d+s\b"
        seen.append(re.sub(times, "T", text))
    assert seen[0] == seen[1]


# ---------------------------------------------------------------------------
# The updater's own runs (#3549), each judged by what this script reports.

# The server that host/test_change.py's runs update, Docker a fake there too.
site = updater_run.host


def back_file(tmp_path):
    """Where the real script reports when it goes back."""
    return tmp_path / "updater" / "back"


def run_by_the_updater(site, tmp_path, *arguments, file=None, back=None, **options):
    """Run `parishkit-stewardship-update --now` (or with `arguments`) with
    the real host half in place of its fake; return its status. The script
    reports in `file` (a repeat needs a new one: it refuses one that is
    there), which is copied to where the updater reads it, and the fake
    services then run as it says. Going back (P-7) runs it once more, with
    the options `back`, or the same ones, which fail it again."""
    pretend, checks = site.docker.host_half, site.docker.host_checks
    returns = site.docker.host_back
    report = file or progress_file(tmp_path)

    def real_checks(argv, call):
        run = dict(call.env)["PARISHKIT_UPDATE_RUN_ID"]
        env = {"PARISHKIT_UPDATE_RUN_ID": run}
        env["PARISHKIT_UPDATE_PROGRESS_FILE"] = str(report)
        update(tmp_path, argv[-1], schema_change=argv[-2], env=env, **options)
        site.docker.checks = report.read_text().splitlines()
        return checks(argv, call)

    def real_back(argv, call):
        run = dict(call.env)["PARISHKIT_UPDATE_RUN_ID"]
        env = {"PARISHKIT_UPDATE_RUN_ID": run}
        env["PARISHKIT_UPDATE_PROGRESS_FILE"] = str(back_file(tmp_path))
        given = (options if back is None else back) | {"again": True}
        given |= {"schema_change": argv[-2], "image": CURRENT, "env": env}
        update(tmp_path, argv[-1], **given)
        site.docker.back = back_file(tmp_path).read_text().splitlines()
        site.docker.back_half = Outcome(given.get("status", 0))
        return returns(argv, call)

    def real(argv, call):
        run = dict(call.env)["PARISHKIT_UPDATE_RUN_ID"]
        env = {"PARISHKIT_UPDATE_RUN_ID": run}
        env["PARISHKIT_UPDATE_PROGRESS_FILE"] = str(report)
        update(tmp_path, argv[-1], schema_change=argv[-2], env=env, **options)
        site.docker.reports = report.read_text()
        site.docker.half = Outcome(options.get("status", 0))
        return pretend(argv, call)

    site.docker.host_half, site.docker.host_checks = real, real_checks
    site.docker.host_back = real_back
    try:
        return updater_run.started(site, *(arguments or ("--now",)))[0]
    finally:
        site.docker.host_half, site.docker.host_checks = pretend, checks
        site.docker.host_back = returns


@pytest.mark.parametrize(
    ("options", "status", "outcome", "record"),
    [
        ({"noop": "f"}, 0, "done", None),
        # A scheduler that runs is refused in the first phase.
        ({"scheduler_up": 1, "status": 1}, 1, "abandoned", None),
        ({"backup_fail": 1, "status": 1}, 1, "abandoned", None),
        ({"web_fail": 1, "status": 1}, 2, "failed", ("none", False)),
        ({"origin_fail": 1, "status": 1}, 2, "failed", ("none", True)),
    ],
    ids=["migrating", "refused", "no backup", "web does not start", "no answer"],
)
def test_the_updater_ends_as_the_real_script_reports(
    site, tmp_path, options, status, outcome, record
):
    """What the script writes is what the hooks read, end to end."""
    assert run_by_the_updater(site, tmp_path, **options) == status
    assert updater_run.ended(site)["outcome"] == outcome
    left = updater_run.read(site, updater_run.paths.FILES.changing)
    kept = left and (left["migrations"], left["background"])
    assert kept == record


@pytest.mark.parametrize(
    ("first", "migrations"),
    [
        ({"web_fail": 1, "status": 1}, "none"),
        ({"noop": "f", "web_fail": 1, "status": 1}, "finished"),
    ],
    ids=["web did not start", "migrated, web did not start"],
)
def test_a_resume_runs_the_real_script_again_whole(site, tmp_path, first, migrations):
    """#3577: after a change that failed, `--resume` runs the host half again
    whole, as the spec says is safe; the script finds what the first left and
    this time finishes, and the record goes."""
    assert run_by_the_updater(site, tmp_path, **first) == 2
    kept = updater_run.read(site, updater_run.paths.FILES.changing)
    assert (kept["failed"], kept["migrations"]) == (True, migrations)
    second = tmp_path / "updater" / "second"
    again = {"noop": "f"} if "noop" in first else {}
    status = run_by_the_updater(
        site, tmp_path, "--resume", file=second, again=True, **again
    )
    assert status == 0
    assert updater_run.ended(site)["outcome"] == "done"
    assert updater_run.read(site, updater_run.paths.FILES.changing) is None
    assert progress(tmp_path, second)[-1] == "outcome=done"


def test_the_updater_goes_back_by_the_real_script(site, tmp_path):
    """P-7: the new web does not start, with no migration to make, so the
    script is run once more, as a rollback, and reports just what the fake
    one of host/test_going_back.py does."""
    failed = {"web_fail": 1, "status": 1}
    assert run_by_the_updater(site, tmp_path, back={}, **failed) == 2
    assert "Rolled back to " in updater_run.ended(site)["message"]
    assert updater_run.read(site, updater_run.paths.FILES.changing) is None
    compose = json.loads(
        (tmp_path / "root" / "config" / "services" / "compose.json").read_text()
    )
    assert compose["services"]["web"]["image"] == CURRENT
    shown = ["files=SHA256" if "files=" in x else x for x in fakedocker.WENT_BACK]
    assert progress(tmp_path, back_file(tmp_path)) == shown


def test_the_updater_goes_back_with_a_migration_still_to_come(site, tmp_path):
    """P-7: the new release has a migration, but fails before it begins; the
    old one's own check then finds the database as it left it."""
    failed = {"noop": "f", "retarget_fail": 1, "status": 1}
    assert run_by_the_updater(site, tmp_path, back={"noop": "t"}, **failed) == 2
    assert "Rolled back to " in updater_run.ended(site)["message"]
    for file in (progress_file(tmp_path), back_file(tmp_path)):
        assert "migrations=" not in file.read_text()
    assert updater_run.read(site, updater_run.paths.FILES.changing) is None


# What the retarget is given for the two settings that going back keeps.
KEPT = re.compile(r"PARISHKIT_STEWARDSHIP_(EXPORT\w+|BULK\w+)=(\d+)")
NOT_KEPT = "    the {} is not kept: "


def settings(**values):
    """A `prepare` that has worker.yaml say these of the deployment too."""

    def prepare(root):
        """Add them to the document."""
        path = root / "config" / "services" / "worker.yaml"
        document = json.loads(path.read_text())
        document["deployment"].update(values)
        path.write_text(json.dumps(document))

    return prepare


@pytest.mark.parametrize("fails", ["web_fail", "retarget_fail"])
def test_going_back_by_itself_keeps_both_settings(site, tmp_path, fails):
    """#4082: also once the failed release's documents are in place, and where
    its retarget never wrote any."""
    prepare = settings(export_download_window_minutes=240)
    failed = {fails: 1, "status": 1, "batch": 25, "prepare": prepare}
    assert run_by_the_updater(site, tmp_path, back={}, **failed) == 2
    assert "Rolled back to " in updater_run.ended(site)["message"]
    calls = (tmp_path / "docker.log").read_text().splitlines()
    given = [KEPT.findall(call) for call in calls if " retarget-image " in call]
    both = [("BULK_SEND_BATCH", "25"), ("EXPORT_DOWNLOAD_WINDOW_MINUTES", "240")]
    assert given == [both, both]
    for role in ("worker", "scheduler"):
        file = tmp_path / "root" / "config" / "services" / f"{role}.yaml"
        rendered = json.loads(file.read_text())["deployment"]
        assert rendered["bulk_send_batch"] == 25
        assert rendered["export_download_window_minutes"] == 240


def written(text):
    """A `prepare` that writes `text` as worker.yaml; None removes it."""

    def prepare(root):
        """Do it."""
        path = root / "config" / "services" / "worker.yaml"
        path.unlink() if text is None else path.write_text(text)

    return prepare


@pytest.mark.parametrize("yaml", [{}, {"retarget_window": 240}], ids=["", "in YAML"])
@pytest.mark.parametrize("text", [None, "", '{"deployment": {"bulk_s', "{}", "[]"])
def test_settings_that_cannot_be_read_never_stop_going_back(tmp_path, text, yaml):
    """The document is missing, torn or not one: both settings are left out,
    which the transcript says, and the release before is put back, with the
    window of the deployment YAML if that has one."""
    calls, output, _ = update(tmp_path, "rollback", prepare=written(text), **yaml)
    assert not KEPT.search(calls[host_half.first(calls, " retarget-image ")])
    for what in ("bulk send batch", "export download window"):
        assert output.count(NOT_KEPT.format(what)) == 1
    assert progress(tmp_path)[-1] == "outcome=done"


@pytest.mark.parametrize(
    ("batch", "window", "kept", "lost"),
    [
        (101, 240, ("EXPORT_DOWNLOAD_WINDOW_MINUTES", "240"), "bulk send batch"),
        (25, 241, ("BULK_SEND_BATCH", "25"), "export download window"),
        ("x", 15, ("EXPORT_DOWNLOAD_WINDOW_MINUTES", "15"), "bulk send batch"),
        (100, 14, ("BULK_SEND_BATCH", "100"), "export download window"),
    ],
)
def test_a_value_the_release_before_would_refuse_is_left_out(
    tmp_path, batch, window, kept, lost
):
    """Outside the limits: its loader would refuse it with the site down."""
    prepare = settings(bulk_send_batch=batch, export_download_window_minutes=window)
    calls, output, _ = update(tmp_path, "rollback", prepare=prepare)
    call = calls[host_half.first(calls, " retarget-image ")]
    assert KEPT.findall(call) == [kept]
    assert output.count(" is not kept: ") == output.count(NOT_KEPT.format(lost)) == 1


def test_the_defaults_are_neither_passed_nor_called_lost(tmp_path):
    """Nor does a window set in the deployment YAML since fail the checks."""
    calls, output, _ = update(tmp_path, "rollback", batch=None, retarget_window=240)
    assert not KEPT.search(calls[host_half.first(calls, " retarget-image ")])
    assert "not kept" not in output and "keeping it" not in output


def test_going_back_still_fails_when_the_documents_disagree(tmp_path):
    """Also when no window is passed."""
    fake = {"retarget_window": 240, "retarget_web_window": 30}
    _, output, _ = update(tmp_path, "rollback", batch=None, status=1, **fake)
    assert "    web: export download window is 30 minutes, not 240\n" in output


def test_a_rollback_by_hand_keeps_neither_setting(tmp_path):
    """It may go to a release from before them, whose loader would refuse
    them; and it still refuses at once without the document."""
    prepare = settings(export_download_window_minutes=240)
    calls, output, _ = by_hand(tmp_path / "a", "rollback", batch=25, prepare=prepare)
    assert not KEPT.search(calls[host_half.first(calls, " retarget-image ")])
    assert "window (240 minutes) is not carried into a rollback" in output
    _, output, _ = by_hand(tmp_path / "b", "rollback", status=1, prepare=written(None))
    assert "worker.yaml; refusing." in output


SET_DIGEST = hashlib.sha256(host_half.SET_MANIFEST).hexdigest()
# The progress of a going back that went on without its copy (#4116), up to that.
UNCOPIED = [
    *("contract=1", "phase=prepare", "resumed=yes"),
    *("phase=stopped", "phase=background", "copy=missing"),
]


def test_the_updater_goes_back_without_its_off_site_copy(site, tmp_path):
    """#4116: the internet went away since the change's own copy. The backup is
    whole on the server, so the old release is put back, and all is told."""
    failed = {"web_fail": 1, "status": 1, "prepare": host_half.with_a_backup_set}
    back = {"offsite": "failed", "backup_digest": SET_DIGEST}
    assert run_by_the_updater(site, tmp_path, back=back, **failed) == 2
    assert "Rolled back to " in updater_run.ended(site)["message"]
    assert "copy=" not in progress_file(tmp_path).read_text()
    assert progress(tmp_path, back_file(tmp_path)) == [*UNCOPIED, *AFTER_COPY]
    assert updater_run.change.NOT_COPIED in updater_run.said(site, "note")
    assert updater_run.read(site, updater_run.paths.FILES.changing) is None


def test_going_back_without_a_whole_backup_leaves_the_site_held(site, tmp_path):
    """The local backup is still required: here no set has its digest."""
    back = {"offsite": "failed", "status": 1}
    failed = {"web_fail": 1, "status": 1}
    assert run_by_the_updater(site, tmp_path, back=back, **failed) == 2
    assert progress(tmp_path, back_file(tmp_path)) == [*UNCOPIED[:-1], "outcome=failed"]
    assert "going back failed too" in updater_run.ended(site)["message"]
    notes = updater_run.said(site, "note")
    words = updater_run.change
    assert words.LOOK_BACK in notes and words.NO_LINK in notes
    assert words.NOT_COPIED not in notes
    assert "web" not in site.docker.running
    assert updater_run.read(site, updater_run.paths.FILES.changing)["failed"] is True


AFTER_COPY = ["phase=stopped", "phase=offline", *UP, "outcome=done"]
MORE = "The backup from the start of this update is off-site."


def go_back(tmp_path, mode="rollback", **fake):
    """The updater's going back, web down, with the uploader and a whole backup."""
    values = {
        "web_down": 1,
        "backup_digest": SET_DIGEST,
        "help": host_half.CONTRACT_HELP,
        "crontab": host_half.UPLOADER_LINE,
        "prepare": host_half.with_a_backup_set,
        **fake,
    }
    return update(tmp_path, mode, **values)


NO_COPY = {
    "failed": {"upload": host_half.FAILED_COPY},
    "no name": {"no_google": 1, "upload": host_half.FAILED_COPY},
    "busy": {"upload": '{"state": "busy"}'},
    "refused": {"upload_fail": 1},
    "hangs": {"timeout": " backup-uploader upload "},
}


@pytest.mark.parametrize("why", NO_COPY)
def test_a_copy_that_fails_does_not_stop_going_back(tmp_path, why):
    """However it fails; the transcript and the backup log say what is where."""
    calls, output, _ = go_back(tmp_path, **NO_COPY[why])
    assert progress(tmp_path) == [*UNCOPIED, *AFTER_COPY]
    upload = first(calls, " backup-uploader upload ")
    assert first(calls, "-T backup-worker") < upload < first(calls, " retarget-image ")
    assert "every file of the backup is as its manifest says" in output
    assert output.count(f"{host_half.ONLY_HERE}. ") == 2 and output.count(MORE) == 2
    log = (tmp_path / "logs" / "stewardship-backup.log").read_text()
    assert host_half.ONLY_HERE in log and MORE in log
    probe = (tmp_path / "state" / "probe").read_text().split()
    address = "8.8.8.8" if why == "no name" else "142.250.1.95"
    assert probe[probe.index("--google-address") + 1] == address
    # A brief wait for the lock, and nothing stopped that did not hold it.
    assert flock_calls(tmp_path)[1] == "-E 75 -w 120 9"
    assert not any("service=backup-uploader" in call for call in calls)


def test_going_back_with_its_copy_is_as_ever(tmp_path):
    """Nothing is said, or asked, of a copy that was made."""
    calls, output, _ = go_back(tmp_path)
    lines = [*UNCOPIED[:-1], *AFTER_COPY]
    assert progress(tmp_path) == lines
    assert host_half.ONLY_HERE not in output
    assert not any("service=backup-uploader" in call for call in calls)


@pytest.mark.parametrize("why", NO_COPY)
@pytest.mark.parametrize("down", [False, True], ids=["first try", "resume"])
def test_the_way_forward_still_needs_its_copy(tmp_path, why, down):
    """An upgrade never goes on without it, so ``phase=stopped`` after its
    backup, the updater's proof when it goes back, says that it was made."""
    calls, output, _ = go_back(
        tmp_path, "upgrade", status=1, web_down=1 if down else "", **NO_COPY[why]
    )
    lines = progress(tmp_path)
    assert "copy=missing" not in lines and "phase=offline" not in lines
    after = (
        lines[lines.index("phase=background") :] if "phase=background" in lines else []
    )
    assert "phase=stopped" not in after
    assert host_half.ONLY_HERE not in output
    assert not any(" retarget-image " in call for call in calls)


@pytest.mark.parametrize(
    "damage",
    [host_half.lose_a_file, host_half.change_a_file, host_half.other_manifest],
)
def test_going_back_needs_a_whole_backup_here(tmp_path, damage):
    """Only the copy may be missing."""

    def prepare(root):
        host_half.with_a_backup_set(root)
        damage(root / "backups" / "20261227T060000Z")

    fake = NO_COPY["failed"]
    calls, output, _ = go_back(tmp_path, status=1, prepare=prepare, **fake)
    assert "The backup is not whole on this server; abandoning the rollback." in output
    assert progress(tmp_path) == [*UNCOPIED[:-1], "outcome=failed"]
    assert not any(" retarget-image " in call for call in calls)


@pytest.mark.parametrize("fake", [{"backup_unrecorded": 1}, {"backup_garbage": 1}])
def test_going_back_needs_its_backup(tmp_path, fake):
    """One that failed ends it, as ever."""
    calls, output, _ = go_back(tmp_path, status=1, **fake)
    assert "did not complete with its off-host copy; abandoning" in output
    assert progress(tmp_path) == [*UNCOPIED[:-1], "outcome=failed"]
    assert not any(" retarget-image " in call for call in calls)


@pytest.mark.parametrize(("backup", "limit"), [(100, 600), (2300, 400), (2641, None)])
def test_the_copy_of_a_going_back_has_a_shorter_limit(tmp_path, backup, limit):
    """Ten minutes, within what is left of the 45; not begun in the last one."""
    fake = NO_COPY["failed"] | {"takes": f"{backup} -T backup-worker"}
    calls, output, _ = go_back(tmp_path, **fake)
    assert limit_of(tmp_path, "-T backup-worker") == 2700
    if limit:
        assert limit_of(tmp_path, "-T backup-uploader") == limit
        wait = calls[first(calls, "-T backup-uploader")]
        assert f" --wait-lock {limit - 30} " in wait
    else:
        assert "The 2700s for the backup and its off-site copy are used up" in output
        assert not any("-T backup-uploader" in call for call in calls)
    assert progress(tmp_path) == [*UNCOPIED, *AFTER_COPY]


@pytest.mark.parametrize("copied", [False, True], ids=["no copy", "copied"])
@pytest.mark.parametrize(
    ("uploading", "waits", "stops"),
    [("1", 2, 1), ("gone", 2, 1), ("ended", 2, 0), ("next", 3, 2), ("", 3, 0)],
)
def test_an_upload_that_holds_the_lock_is_stopped(
    tmp_path, uploading, waits, stops, copied
):
    """Cron may have begun an upload over the same bad line, which may also end
    by itself just then. What is no upload is not stopped: the run ends there,
    as ever."""
    fake = {} if copied else dict(NO_COPY["busy"])
    fake |= {"flock_fail": 75, "flock_fail_on": " 9", "uploading": uploading}
    calls, output, _ = go_back(tmp_path, status=0 if uploading else 1, **fake)
    assert "TIMEOUT: waiting for the off-site copy lock on" in output
    asked = [call for call in flock_calls(tmp_path) if call.endswith(" 9")]
    assert asked == ["-E 75 -w 120 9"] * waits
    assert calls.count("stop -t 20 id-upload") == stops
    before = UNCOPIED[:-1] if copied else UNCOPIED
    end = AFTER_COPY if uploading else ["outcome=failed"]
    assert progress(tmp_path) == [*before, *end]


def test_a_later_failure_of_a_going_back_says_that_the_copy_is_missing(tmp_path):
    """Among the transcript's last lines."""
    fake = NO_COPY["failed"] | {"retarget_fail": 1, "status": 1}
    _, output, _ = go_back(tmp_path, **fake)
    assert output.count(MORE) == 2
    ends = ["phase=stopped", "phase=offline", "outcome=failed"]
    assert progress(tmp_path) == [*UNCOPIED, *ends]


def test_a_resume_has_the_real_script_make_only_its_last_checks_again(site, tmp_path):
    """#3664: the site gave no answer, and does now."""
    failed = {"noop": "f", "origin_fail": 1, "status": 1}
    assert run_by_the_updater(site, tmp_path, **failed) == 2
    site.docker.done = []
    second = tmp_path / "updater" / "second"
    options = {"file": second, "again": True, "noop": "f"}
    assert run_by_the_updater(site, tmp_path, "--resume", **options) == 0
    done = site.docker.done
    assert "host checks" in done and "host half" not in done
    assert "compose stop" not in done and done.count("compose up") == 1
    assert progress(tmp_path, second) == [*START, "files=SHA256", "outcome=done"]
    assert updater_run.read(site, updater_run.paths.FILES.changing) is None


@pytest.mark.parametrize("case", ["backup", "stopping web"])
def test_the_updater_starts_again_what_a_killed_script_only_stopped(
    site, tmp_path, case
):
    """#3577, HT-R-047: a script killed with services stopped and nothing
    retargeted reports no outcome; the next run starts them all again
    (`start all`) and goes on, and its own repeat of the script finishes."""
    killed_run(tmp_path, case)
    # The updater's run that called it is cut short as the script was: its
    # fake host half reports what the real one flushed, and is stopped.
    site.docker.reports = progress_file(tmp_path).read_text()
    site.docker.half = updater_run.SIGNAL
    updater_run.started(site, "--now")
    assert updater_run.ended(site)["outcome"] == "interrupted"
    assert updater_run.read(site, updater_run.paths.FILES.changing)["failed"] is False
    # The next run starts them all, then runs the real script again.
    site.docker.done = []
    (tmp_path / "state" / "stopped").write_text("")
    second = tmp_path / "updater" / "second"
    assert run_by_the_updater(site, tmp_path, file=second, again=True) == 0
    done = site.docker.done
    assert done.index("compose up all") < done.index("host half")
    assert updater_run.said(site, "undo")
    assert progress(tmp_path, second)[-1] == "outcome=done"


# ---------------------------------------------------------------------------
# Beside the locks the updater holds (#3828): a script that took one would
# wait for the very run that started it.

real_flock = recovery.real_flock
# The updater's lock holder in short: it has the deployment lock and the
# server-wide one, and starts the program in its own group without them.
HOLDER = "import subprocess, sys\nsys.exit(subprocess.call(sys.argv[1:]))\n"


@pytest.fixture
def updating(server, real_flock, monkeypatch):
    """A server in an update: the three locks are held, and the host half, the
    clean-up and the updater's shell lines (all moved to the test's
    directories) are started by a stand-in for the lock holder, with the real
    `flock` and `jq`. The host half gets the updater's first words."""
    recovery.need_programs()
    clean = server / "copies" / prune.PRUNE.name
    clean.write_text(recovery.redirected(server, prune.PRUNE.read_text()))
    monkeypatch.setattr(prune, "PRUNE", clean)
    holder, popen = server / "holder.py", subprocess.Popen
    holder.write_text(HOLDER)
    with contextlib.ExitStack() as held:
        fds = []
        for name in recovery.LOCKS:
            path = server / "run" / f"parishkit-{name}"
            path.touch(mode=0o600)
            fds.append(held.enter_context(path.open("r+b")).fileno())
            fcntl.flock(fds[-1], fcntl.LOCK_EX | fcntl.LOCK_NB)

        def started(args, **options):
            """Start a program of the updater's as its holder does."""
            words = list(args)
            if words[1:2] == [str(host_half.HOST)]:
                words[:3] = ["/usr/bin/bash", words[1], "-"]
            if words[0] == "/usr/bin/bash":
                words = [sys.executable, "-I", str(holder), *words]
                options["pass_fds"] = (fds[2], fds[0])
            return popen(words, **options)

        monkeypatch.setattr(subprocess, "Popen", started)
        yield server


def clean_up_for_real(site, tmp_path, *, told=True):
    """Have the updater's runs on `site` run the real clean-up, with its own
    arguments and variables (none unless `told`), over eleven releases, the
    two oldest the running one and the target; return the list of what each
    run left and said."""
    repo = updater_run.release.REPOSITORY
    images = [
        prune.image(n, f"2026-10-{n + 10}T03:00:00Z", repo=repo) for n in range(1, 10)
    ]
    # Their digests are OWN's and NEXT's.
    images += [prune.image(n, f"2026-09-{n}T03:00:00Z", repo=repo) for n in (10, 11)]
    runs = []

    def real(argv, call):
        """The clean-up as the updater runs it, its copy moved."""
        command = [argv[0], str(prune.PRUNE), *argv[2:]]
        result, _, left = prune.run_prune(
            tmp_path / "clean",
            images,
            command=command,
            env=dict(call.env if told else ()),
        )
        said = result.stdout + result.stderr
        runs.append((len(left), prune.ids(images[-2:]) <= left, said))
        return Outcome(result.returncode, said.encode())

    site.docker.prune = real
    return runs


@pytest.mark.parametrize("resumed", [False, True])
def test_an_update_runs_the_real_clean_up_beside_its_own_locks(site, updating, resumed):
    """And removes all but the two releases and the two newest others. In a
    resume the failed change's record is there too."""
    recovery.updater(updating, failed=True if resumed else None)
    runs = clean_up_for_real(site, updating)
    if resumed:
        updater_run.failed_once(site)
    status = updater_run.started(site, "--resume" if resumed else "--now")[0]
    assert status == 0 and updater_run.ended(site)["outcome"] == "done"
    assert len(runs) == 1 + resumed
    for left, protected, said in runs:
        assert (left, protected) == (4, True), said
        assert "the updater" not in said and "build cache kept" in said
    # The holder waits for its own group alone (R-LCK-8), here this process's:
    # with the real `timeout`, every call is in it.
    groups = (updating / "clean" / "docker.calls.groups").read_text().split()
    assert set(groups) == {str(os.getpgrp())}


def test_an_updater_that_does_not_say_so_waits_for_its_own_lock(site, updating):
    """An updater from before #3828 with this script, or this one with the
    script of such a release, which passes the variable over: refused before
    anything stops."""
    recovery.updater(updating)
    runs = clean_up_for_real(site, updating, told=False)
    assert updater_run.started(site, "--now")[0] == 1
    ((left, _, said),) = runs
    assert left == 11 and "TIMEOUT: waiting for the updater's lock" in said
    ended = updater_run.ended(site)
    assert (ended["outcome"], ended["step"]) == ("refused", "prune")
    assert "compose stop" not in site.docker.done


def test_an_update_runs_the_real_host_half_beside_its_own_locks(site, updating):
    """With the change's own record there, not marked failed."""
    recovery.updater(updating, failed=False)
    assert run_by_the_updater(site, updating) == 0
    assert progress(updating)[-1] == "outcome=done"
    # Only the run's own: the upgrade lock, the copy lock, the interlock's test.
    assert len(flock_calls(updating)) == 3
    assert not (updating / "state" / "updater-fds").exists()


LINES = [name for name, (_, argv) in pinned.PINNED.items() if argv[1] == "-c"]


@pytest.mark.parametrize("name", LINES)
def test_every_shell_line_of_the_updater_runs_beside_its_locks(updating, name):
    """The rest of what it has bash run, `docker` a stand-in: each ends at
    once, having asked for no lock."""
    recovery.updater(updating, failed=False)
    given, programs = updating / "given", updating / "bin"
    (given / "update").mkdir(parents=True)
    (given / "update" / "running-predeploy.sql").touch()
    (given / "notice.json").touch()
    host = given / "update" / f"running-{host_half.HOST.name}"
    host.write_text(host_half.HOST.read_text())
    for program in ("docker", "crontab"):
        executable_stub(programs, program, "exit 0")
    executable_stub(programs, "flock", f"echo asked >>'{updating}/asked'; exit 1")
    moves = {pinned.D: str(programs / "docker")}
    moves["/run/parishkit-stewardship-"] = f"{given}/"
    argv = pinned.PINNED[name][1]
    for old, new in moves.items():
        argv = [word.replace(old, new) for word in argv]
    env = {
        "PATH": f"{programs}:{os.environ['PATH']}",
        "PK_RESTORE_CRONTAB": str(updating / "crontab"),
        "PK_RESTORE_CRON_DIR": str(updating / "cron.d"),
    }
    result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=30)
    assert (result.returncode, result.stderr) == (0, "")
    assert not (updating / "asked").exists()


def test_the_updaters_run_refuses_to_go_on_without_the_internet(tmp_path):
    """STEWARDSHIP_WITHOUT_INTERNET is a person's (#4023), never the updater's."""
    env = {"STEWARDSHIP_WITHOUT_INTERNET": "1"}
    calls, output, _ = update(tmp_path, status=1, web_down=1, env=env)
    assert "only for a Production run that a person starts" in output
    assert not any(" retarget-image " in call for call in calls)
