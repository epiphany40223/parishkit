"""Every PID the operator tools pass to ``kill`` is checked first (#2562).

A value that is not a process ID (``-1`` means every process of the user) must
never reach ``kill``. These tests never run a whole script: they cut functions
out of the script text and run them in a shell where ``kill``, ``pgrep`` and
``ps`` are functions that record their arguments and ``docker`` is one that
fails. Three
things keep a real kill out of reach even if a script is later rewritten: every
kill in the scripts must be on a list before anything runs (``known_kills``),
``run`` refuses the known ways around the functions, and PATH is a directory of
only the tools the functions need, where ``kill``, ``xargs`` and the like are
stubs that refuse. The valid process IDs used are above every system's limit,
so none exists.

Python never signals a process here either, its own shells included. A shell
that outlives ``DEADLINE`` fails its test, which names its PID, and is left
alone to end by itself: the walk is bounded by the stub ``pgrep``, ``sleep``
and ``wait`` are stubs, standard input is /dev/null, output goes to files (or a
pipe the test holds open), the one FIFO has a reader, and each shell limits its
own CPU time. Only the system ends a shell then: past that CPU limit, or in the
tests whose subject is a closed pipe or a file size limit.

What is pinned: the refused values at each place a PID is read, that a refusal
is reported (its one line, naming the source and showing only digits) and the
rest still goes on with the same exit status, the order the process tree is
walked (each process frozen with STOP, and seen stopped by ``ps``, while its
children are listed, and sent CONT after its signal; #3340), the copies of the
check being identical, and the list of every kill.
A job of the script's own shell is signalled, and its tree walked, only while
the shell still lists it as running (an exact, whole-line match), TERM before
KILL (PS-R-009, PS-R-013, PS-R-015, proposed, #2670; #2671). The stub ``jobs``
answers from a file of running jobs, and the stub ``kill`` ends a job there
unless it is listed as ignoring TERM.
The host tools, ``tools/stewardship-*.sh``, are only scanned: each of their
kills is on a list of its own, and an unchecked PID is set only from ``$!``
(#2564).

The whole module runs only isolated (tests/conftest.py, PS-R-018): the
maintainers' standing safety rules treat it as container-only.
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

import ast
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from .shell_text import code, shell_files

pytestmark = pytest.mark.container_only

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "tools" / "stewardship-ops"
LIB = (OPS / "lib.sh").read_text()
ADMIN = (OPS / "pk-admin").read_text()
RESTORE = (OPS / "pk-restore").read_text()
TEXTS = {"lib.sh": LIB, "pk-admin": ADMIN, "pk-restore": RESTORE}
REFUSED = "not a process ID: "
BLOCK = re.compile(
    r"^# BEGIN process tree \(#2562\)\..*?^# END process tree \(#2562\)\.$", re.M | re.S
)
# The shells each script may run under (pk-admin is `#!/bin/sh`: dash on
# Debian, bash on a Mac), by absolute path: none is on the tests' PATH.
SH = [
    pytest.param(shutil.which(s), id=s)
    for s in ("sh", "dash", "bash")
    if shutil.which(s)
]
BASH = shutil.which("bash")
# All the functions need, and what would signal or start a program instead.
TOOLS = [
    "basename",
    "cat",
    "cp",
    "date",
    "dirname",
    "grep",
    "mkdir",
    "rm",
    "sed",
    "tr",
    "wc",
]
NEVER = [
    # What signals, or starts a program that would:
    *("kill", "pkill", "killall", "skill", "xargs", "timeout", "nohup", "setsid"),
    *("env", "busybox", "sh", "bash", "dash", "zsh", "perl", "python", "python3"),
    *("awk", "ruby", "find", "ssh", "docker", "nsenter", "sudo"),
]
# Seconds before a test gives up on its shell, and the CPU seconds each shell
# allows itself (so a runaway one ends well before that).
DEADLINE = 60
CPU_LIMIT = "ulimit -t 20\n"
# Shells that outlived their deadline; kept so that nothing is done to them.
LEFT = []
A, B, C, D, E, F = (str(900000000 + n) for n in range(1, 7))
FIXTURES = (A, B, C, D, E, F)
# SELF stands for the shell's own $$.
BAD = {
    "one": "1",
    "every process": "-1",
    "zero": "0",
    "itself": "SELF",
    "trailing letter": "12x",
    "leading zeros": "007",
    "plus sign": "+5",
    "wraps to -1": "4294967295",
    "ten digits": "1234567890",
    "huge": "9" * 40,
    "two numbers": "900000011 900000012",
    "leading space": " 900000013",
    "carriage return": f"{A}\r",
    "job": "%1",
    "option": "-KILL",
    "hexadecimal": "0x10",
    "glob": "*",
    "escape": "\x1b[31m5",
    "secret": "AGE-SECRET-KEY-1ABC",
}
bad_values = pytest.mark.parametrize("bad", BAD.values(), ids=BAD.keys())

# kill, pgrep, jobs, sleep and wait record what they are asked. pgrep answers
# from the directory $CHILDREN, a file per parent (SELF in it is the shell's
# own $$), and stops answering after 40 calls, so a walk that loops still ends
# by itself. jobs lists the running jobs in $CHILDREN/running: bash asks for
# -rp, one per line; dash for -l, in dash's form ("[N]", a mark of three
# characters, the process, "Running", padding), or $CHILDREN/lines as it is
# when that file exists, and nothing, failing, once $CHILDREN/unknown exists
# (a list that could not be had). `kill -s TERM` takes a job off the running
# list unless $CHILDREN/stubborn lists it, `kill -s KILL` always does; the
# walk's freezes (STOP, CONT) take nothing off. ps shows every process as
# stopped (T), or as $CHILDREN/state says.
STUBS = (
    CPU_LIMIT
    + """
kill() {
    printf 'kill %s\\n' "$*" >>"$CALLS"
    case ${2-} in STOP | CONT) return 0 ;; esac
    if [ "${1-}" = -s ] && [ -f "$CHILDREN/running" ]; then
        if [ "$2" = KILL ] || ! grep -qxF -- "$3" "$CHILDREN/stubborn" 2>/dev/null; then
            grep -vxF -- "$3" "$CHILDREN/running" >"$CHILDREN/left" || :
            cat "$CHILDREN/left" >"$CHILDREN/running"
        fi
    fi
}
jobs() {
    printf 'jobs %s\\n' "$*" >>"$CALLS"
    [ ! -f "$CHILDREN/unknown" ] || return 1
    if [ "${1-}" = -l ] && [ -f "$CHILDREN/lines" ]; then
        cat "$CHILDREN/lines"
        return 0
    fi
    [ -f "$CHILDREN/running" ] || return 0
    case ${1-} in
        -rp) cat "$CHILDREN/running" ;;
        -l)
            stub_number=0
            while IFS= read -r stub_job; do
                stub_number=$((stub_number + 1))
                case $stub_number in
                    1) stub_mark=+ ;;
                    2) stub_mark=- ;;
                    *) stub_mark=' ' ;;
                esac
                printf '[%s] %s %s Running                 \\n' \\
                    "$stub_number" "$stub_mark" "$stub_job"
            done <"$CHILDREN/running"
            ;;
    esac
}
pgrep() {
    printf 'pgrep %s\\n' "$*" >>"$CALLS"
    [ "$(grep -c '^pgrep' "$CALLS")" -le 40 ] || return 1
    [ -f "$CHILDREN/$2" ] || return 1
    sed "s/SELF/$$/" "$CHILDREN/$2"
}
ps() {
    printf 'ps %s\\n' "$*" >>"$CALLS"
    if [ -f "$CHILDREN/state" ]; then cat "$CHILDREN/state"; else echo T; fi
}
sleep() { printf 'sleep %s\\n' "$*" >>"$CALLS"; }
wait() { printf 'wait %s\\n' "$*" >>"$CALLS"; }
docker() { return 98; }
case $(type kill) in *function*) ;; *) exit 99 ;; esac
[ "$BAD" != SELF ] || BAD=$$
"""
)


def line(value, source):
    """The line that reports a refused value (SELF: any digits)."""
    raw = value if isinstance(value, bytes) else value.encode()
    masked = re.sub(rb"[^0-9]", b"?", raw[:32]).decode()
    text = (
        f"{REFUSED}{masked} (length {len(raw)}), from {source}; "
        "not stopped: a process may have been left running"
    )
    if value == "SELF":
        return re.compile(
            re.escape(text).replace(r"\?\?\?\?\ \(length\ 4\)", r"\d+ \(length \d+\)")
        )
    return re.compile(re.escape(text))


def function(text, name):
    """The text of one top-level shell function."""
    found = re.findall(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S)
    assert len(found) == 1, (name, len(found))
    return found[0]


def block(text):
    """The shared process tree block of a script."""
    found = BLOCK.findall(text)
    assert len(found) == 1
    return found[0] + "\n"


def stop_watch():
    """The script pk-admin runs in the web container to stop a watch."""
    found = re.findall(r"^STOP_WATCH='\n(.*?)'$", ADMIN, re.M | re.S)
    assert len(found) == 1
    return found[0]


# Every kill in the directory's shell files, on a list that must be kept by
# hand: a new or changed one fails every test here until it is looked at. A
# file not named has none. The STOP is stop_children's freeze of the
# process whose children it lists (#3340), `kill -s "$3" "$1"` and the first
# CONT stop_tree's, the TERM, the second CONT and the KILL to "$1"
# stop_job's; the others not in DIRECT are tested below.
TREE_KILLS = [
    'kill -s STOP "$1" 2>/dev/null || :',
    'kill -s "$3" "$1" 2>/dev/null || :',
    'kill -s CONT "$1" 2>/dev/null || :',
    'kill -s TERM "$1" 2>/dev/null || :',
    'kill -s CONT "$1" 2>/dev/null || :',
    'kill -s KILL "$1" 2>/dev/null || :',
]
KILLS = {
    # ops_signal_job's: to the group of the job ops_limited is waiting for,
    # else to the job alone (#2671 step 5).
    "lib.sh": [
        'kill -s "$1" -- "-$OPS_JOB" 2>/dev/null || '
        'kill -s "$1" "$OPS_JOB" 2>/dev/null || true',
    ],
    "pk-admin": [
        *TREE_KILLS,
        'kill -INT "$pid" 2>/dev/null && found=0',
    ],
    "pk-restore": [
        'while kill -0 "$tee_pid" 2>/dev/null; do',
        *TREE_KILLS,
        'kill \\"\\$p\\" 2>/dev/null || true',
    ],
}
WALK = 'process_tree_children=$(pgrep -P "$1" 2>/dev/null) && return 0'
CHILD = 'stop_tree "${1%%"$NEWLINE"*}" "pgrep\'s list of process $2\'s children" "$3"'
PGREPS = {
    "pk-admin": [
        WALK,
        CHILD,
        "command -v pgrep >/dev/null 2>&1 || "
        'refuse "pgrep is not installed (procps); it stops what this wrapper starts"',
    ],
    "pk-restore": [
        WALK,
        CHILD,
        "command -v pgrep >/dev/null || "
        'refuse "pgrep is not installed (procps); it stops what this script starts"',
    ],
}
# Variables passed to kill unchecked: set only straight from $! (or emptied).
# lib.sh's OPS_JOB is the job ops_limited is waiting for (#2671 step 5).
# pk-restore's tee_pid gets only `kill -0`, which sends no signal: finish asks
# whether the run log's tee has ended before it waits for it.
DIRECT = {"lib.sh": ["OPS_JOB"], "pk-restore": ["tee_pid"]}
# Variables passed to stop_job, which signals only a running job of the shell:
# also set only straight from $! (or emptied).
JOBS = {
    "pk-admin": ["running", "writer", "stopper", "latest"],
    "pk-restore": ["job"],
}
# The host tools beside the directory, tools/stewardship-*.sh, held to the
# same list (#2564). Only the upgrade's host half signals: stop_job's TERM
# then KILL of a background job of its own shell (checked by job_running
# against `jobs -rp`), finish's signal-free `kill -0` of the run log's tee,
# and that one-off's container by name, under a time limit (`limited`,
# #2671 step 6): a container name, never a PID.
HOST_TOOLS = ROOT / "tools"
HOST_KILLS = {
    "stewardship-upgrade-host.sh": [
        'if [ "${output_gone-0}" = 0 ] && kill -0 "$tee_pid" 2>/dev/null; then',
        'while kill -0 "$tee_pid" 2>/dev/null || '
        'kill -0 "${view_pid:-$tee_pid}" 2>/dev/null; do',
        'kill -s TERM "$pid" 2>/dev/null || true',
        'kill -s KILL -- "-$pid" 2>/dev/null'
        ' || kill -s KILL "$pid" 2>/dev/null || true',
        'limited "$query_limit" "killing the one-off container $name" '
        'docker kill "$name" >/dev/null 2>&1 || true',
        '[ -n "$view_pid" ] && ! kill -0 "$view_pid" 2>/dev/null',
    ],
}
# $! variables: tee_pid and view_pid (the `cat` behind the tee, #4086) only get
# `kill -0`; job is what stop_job signals.
HOST_DIRECT = {"stewardship-upgrade-host.sh": ["tee_pid", "view_pid", "job"]}
# A line printed for a person who meets a lock of the updater's that is held
# (#3550), the startup interlock held before the retarget (#3622), or the
# restore's own lock (#3983): the script itself never runs fuser.
FUSER_HINT = 'echo "Find it with: sudo fuser -v $path" >&2'
INTERLOCK_FUSER_HINT = 'echo "Find it with: sudo fuser -v $lock" >&2'
ROOT_FUSER_HINT = 'echo "Find it with: sudo fuser -v $root" >&2'
# The one `jobs -…` line: job_running's list, only compared with a $!.
HOST_JOB_LISTS = {
    "stewardship-upgrade-host.sh": [
        "case $NEWLINE$(jobs -rp)$NEWLINE in",
        FUSER_HINT,
        INTERLOCK_FUSER_HINT,
    ],
    "stewardship-prune-images.sh": [FUSER_HINT],
}
OTHER_WAYS = re.compile(
    r"\b(pkill|killall|pidof|fuser|xargs|eval)\b|(?<![\w,])jobs\s+-"
)
# The only `jobs -…` lines: job_running's lists of the shell's running jobs,
# only ever compared with a $!, never used as a process ID (PS-R-006, the
# spec's shell reaping clause, proposed, #2670).
JOB_LISTS = [
    "process_tree_line=$(jobs -rp) || return 2",
    'jobs -l 2>/dev/null >"$work/jobs" || return 2',
]
# lib.sh's one `jobs -…` line: ops_job_running's list, likewise only compared
# with a $! (PS-R-006, PS-R-009 and the process-safety spec's shell scripts
# section; #2671 step 5), and read through a pipeline, never a $(...)
# (#2853).
LIB_JOB_LISTS = ['if jobs -rp | ops_line_is "$1"; then']


def check_kills(name, text, known=KILLS, pgrep=PGREPS, job_lists=None):
    """Each kill is on the list, and so is each way of finding processes."""
    lines = code(text)
    kills = [x for x in lines if re.search(r"(?<![\w-])kill(?![\w-])", x)]
    assert kills == known.get(name, []), name
    pgreps = [x for x in lines if re.search(r"\bpgrep\b", x)]
    assert pgreps == pgrep.get(name, []), name
    others = [x for x in lines if OTHER_WAYS.search(x)]
    if job_lists is None:
        job_lists = {n: JOB_LISTS for n in JOBS} | {"lib.sh": LIB_JOB_LISTS}
        job_lists["pk-restore"] = [*JOB_LISTS, ROOT_FUSER_HINT, FUSER_HINT]
    assert others == job_lists.get(name, []), name


def check_direct(name, text, variable):
    """Every assignment of an unchecked variable is `$!` (`${!-}` where none
    may have started yet), or empties it."""
    lines = code(text)
    assignment = rf"(?<![\w-]){variable}((?:\[[^]]*\])?[+:]?=)(\S*)"
    found = {pair for x in lines for pair in re.findall(assignment, x)}
    assert found & {("=", "$!"), ("=", "${!-}")}, (name, variable)
    assert found <= {("=", "$!"), ("=", "${!-}"), ("=", '""')}, (name, variable)
    others = r"for|read|getopts|printf\s+-v|mapfile|readarray|(local|declare)\s+-\w*n"
    others = rf"\b({others})\b[^;|]*\b{variable}\b"
    assert [x for x in lines if re.search(others, x)] == [], (name, variable)


@pytest.fixture(scope="module", autouse=True)
def known_kills():
    """Before anything runs: no kill in the scripts that is not on the list."""
    files = shell_files()
    assert set(KILLS) <= set(files) and len(files) > len(KILLS)
    for name, text in files.items():
        check_kills(name, text)
    for name, variables in (*DIRECT.items(), *JOBS.items()):
        for variable in variables:
            check_direct(name, files[name], variable)
    hosts = {
        path.name: path.read_text()
        for path in sorted(HOST_TOOLS.glob("stewardship-*.sh"))
    }
    assert set(HOST_KILLS) <= set(hosts) and len(hosts) > len(HOST_KILLS)
    for name, text in hosts.items():
        check_kills(name, text, HOST_KILLS, {}, HOST_JOB_LISTS)
    for name, variables in HOST_DIRECT.items():
        for variable in variables:
            check_direct(name, hosts[name], variable)


# The known ways to reach a program or a builtin around the stub functions (a
# shell of any name, or $BASH, $SHELL or $0, included). The allowed texts name
# a shell only as arguments of a stub (docker, `limited`), or $0 as a name to
# print; a printf's fixed text is not code, nor is a message to pk-admin's
# `notice` that holds only text and plain variables.
AROUND = re.compile(
    r"\b(command|builtin|enable|env|exec|busybox|xargs|timeout|nohup|setsid|pkill"
    r"|killall|skill|unset|eval|perl|python\d?|ruby|awk|find|sudo|nsenter"
    r"|hash|alias|coproc)\b"
    r"|(?<![\w$.-])(ba|da|z|k|a)?sh\b|\$\{?(BASH|SHELL|0)(?!\w)"
    r"|\bkill\s*\(\)|[\w}\"']/kill\b|/kill\b|(?<![\w}\"'.>/-])/(usr/|s?bin/|opt/)"
    r"|(^|[;&|({]\s*|\b(then|do|else)\s+)(\.|source)\s|\bPATH="
)
ALLOWED = (
    '$launch docker compose -f "$compose" -p "$project" exec -T web '
    'sh -c "$STOP_WATCH" sh "$token" ',
    '"${pg[@]}" sh -c "',
    'done" sh "$STORE_INSIDE" ',
    '$(basename "$0")',
)


def around(text):
    """The lines of ``text`` that could reach a real kill."""
    found = []
    for x in code(text):
        for allowed in ALLOWED:
            x = x.replace(allowed, "")
        x = re.sub(r"\bprintf '[^']*'", "printf ''", x)
        x = re.sub(r'\bnotice "(?:[^"$`\\]|\$\w+)*"', 'notice ""', x)
        x = re.sub(r"(>>?|<|&>)\s*/dev/null", "", x)
        if AROUND.search(x):
            found.append(x)
    return found


def tools(tmp_path):
    """The only directory on PATH: links to TOOLS, refusing stubs for NEVER.

    Where /tmp is mounted noexec a stub cannot run, which refuses as well.
    """
    directory = tmp_path / "tools"
    if not directory.exists():
        directory.mkdir()
        for name in TOOLS:
            (directory / name).symlink_to(shutil.which(name))
        for name in NEVER:
            stub = directory / name
            stub.write_text("#!/bin/sh\nexit 97\n")
            stub.chmod(0o755)
    return directory


class Result:
    """How a shell ended, and what it printed."""

    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def start(tmp_path, shell, text, *arguments, deadline=DEADLINE, stderr=None, env=None):
    """Run one shell to its end, never signalling it (see the docstring).

    It leads a session of its own, so that a Ctrl-C at the terminal does not
    reach it. Its output goes to files: nothing here reads a pipe or waits
    without a limit.
    """
    out, err = tmp_path / "stdout", tmp_path / "stderr"
    with out.open("wb") as out_to, err.open("wb") as err_to:
        child = subprocess.Popen(
            [shell, "-c", text, *arguments],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out_to,
            stderr=err_to if stderr is None else stderr,
            start_new_session=True,
        )
    LEFT.append(child)
    end = time.monotonic() + deadline
    while child.poll() is None:
        if time.monotonic() > end:
            pytest.fail(
                f"process {child.pid} has not ended after {deadline} seconds; "
                "it was left alone and ends by itself"
            )
        time.sleep(0.005)
    LEFT.remove(child)
    return Result(child.returncode, out.read_text(), err.read_text())


class Run:
    """What a shell run left: its result, and the recorded calls."""

    def __init__(self, result, calls):
        self.result = result
        self.calls = calls
        self.kills = [c for c in calls if c.startswith("kill")]
        self.signals = self.unfrozen()
        self.refusals = [x for x in result.stderr.splitlines() if REFUSED in x]

    def unfrozen(self, *more):
        """The kills but the walk's freezes (STOP, CONT; #3340) of the
        fixture PIDs and ``more``, values the test knows are accepted: a
        freeze of any other value, a refused one above all, stays."""
        frozen = {
            f"kill -s {s} {pid}" for s in ("STOP", "CONT") for pid in (*FIXTURES, *more)
        }
        return [c for c in self.kills if c not in frozen]


def run(tmp_path, shell, body, *, bad="", children=None, stderr=None, stubs="", **env):
    """Run ``body`` under the stubs (and ``stubs``, more of this file's own,
    which replace some); its stdout must stay empty."""
    assert around(body.replace(f"{tmp_path}/", "")) == []
    calls = tmp_path / "calls"
    directory = tmp_path / "children"
    directory.mkdir(exist_ok=True)
    for parent, listing in (children or {}).items():
        raw = listing if isinstance(listing, bytes) else listing.encode()
        (directory / parent).write_bytes(raw)
    result = start(
        tmp_path,
        shell,
        STUBS + stubs + body,
        "release.sh",
        stderr=stderr,
        env={
            "PATH": str(tools(tmp_path)),
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "CALLS": str(calls),
            "CHILDREN": str(directory),
            "BAD": bad,
            "STEWARDSHIP_OPS_LOG": str(tmp_path / "log" / "ops.log"),
            **env,
        },
    )
    assert result.returncode != 99, "kill was not the stub"
    assert result.stdout == ""
    # Split at newlines only: a carriage return (or another line break) that
    # reached a call stays in it, so a value carrying one is never taken
    # for an accepted one (#3340's review).
    text = calls.read_bytes().decode() if calls.exists() else ""
    return Run(result, text.removesuffix("\n").split("\n") if text else [])


def assert_refused(outcome, *expected, prefix=""):
    """Each (value, source) was refused, in order, on exactly its one line."""
    assert outcome.result.returncode == 0, outcome.result.stderr
    assert len(outcome.refusals) == len(expected), outcome.result.stderr
    for said, (value, source) in zip(outcome.refusals, expected, strict=True):
        assert said.startswith(prefix)
        assert line(value, source).fullmatch(said[len(prefix) :]), said
        assert said.isprintable() and "SECRET" not in said and "ABC" not in said


# The harness itself. None of these reaches a real kill: those that run a shell
# run only builtins in it, or programs that are stubs.

# A loop of builtins that takes a while and then ends by itself.
SLOW = CPU_LIMIT + 'i=0\nwhile [ "$i" -lt 200000 ]; do i=$((i + 1)); done\n'


def ends_by_itself():
    """The shell the last test left ends, unsignalled, within its CPU limit."""
    child = LEFT.pop()
    end = time.monotonic() + DEADLINE
    while child.poll() is None and time.monotonic() < end:
        time.sleep(0.05)
    assert child.returncode == 0


def test_a_shell_past_its_deadline_is_left_alone(tmp_path):
    """Its test fails, naming it, and it ends by itself."""
    with pytest.raises(pytest.fail.Exception) as failure:
        start(tmp_path, BASH, SLOW, deadline=0.02)
    assert f"process {LEFT[-1].pid} has not ended" in str(failure.value)
    ends_by_itself()


def test_an_interrupted_run_leaves_its_shell_alone(tmp_path, monkeypatch):
    """Ctrl-C while a test waits: the shell ends by itself."""

    def interrupt(seconds):
        """Stand in for time.sleep when the interrupt arrives."""
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(time, "sleep", interrupt)
        with pytest.raises(KeyboardInterrupt):
            start(tmp_path, BASH, SLOW)
    ends_by_itself()


@pytest.mark.parametrize("shell", SH)
def test_each_shell_limits_its_own_cpu_time(tmp_path, shell):
    """So one that loops for good is ended by the system, not by a test."""
    assert run(tmp_path, shell, '[ "$(ulimit -t)" = 20 ]\n').result.returncode == 0


def test_nothing_in_this_file_signals_a_process():
    """One Popen, never a context manager (which waits without a limit), and
    none of the calls that signal or wait for a process."""
    tree = ast.parse(Path(__file__).read_text())
    names = [x.attr for x in ast.walk(tree) if isinstance(x, ast.Attribute)]
    forbidden = "kill killpg terminate send_signal pidfd_send_signal wait communicate"
    assert not set(names) & set(forbidden.split())
    used = {
        x.attr
        for x in ast.walk(tree)
        if isinstance(x, ast.Attribute)
        and isinstance(x.value, ast.Name)
        and x.value.id == "subprocess"
    }
    assert used == {"Popen", "DEVNULL"}
    assert names.count("Popen") == 1
    imported = {
        alias.name
        for x in ast.walk(tree)
        if isinstance(x, ast.Import | ast.ImportFrom)
        for alias in x.names
    }
    assert imported == {
        *("ast", "os", "re", "shutil", "subprocess", "time", "Path", "pytest"),
        # The container-only guard's, and the text helpers (PS-R-018).
        *("sys", "code", "shell_files"),
    }
    # The helpers' module only reads text.
    helpers = ast.parse((Path(__file__).parent / "shell_text.py").read_text())
    assert {
        alias.name
        for x in ast.walk(helpers)
        if isinstance(x, ast.Import | ast.ImportFrom)
        for alias in x.names
    } == {"re", "Path"}
    managers = [
        ast.dump(item.context_expr)
        for x in ast.walk(tree)
        if isinstance(x, ast.With)
        for item in x.items
    ]
    assert not [x for x in managers if "Popen" in x]
    assert {
        x for x in names if x.startswith(("system", "popen", "spawn", "exec"))
    } == set()


@pytest.mark.parametrize(
    "text",
    [
        "pgrep -P 5 | xargs kill",
        "timeout 5 kill 5",
        "nohup kill 5",
        "setsid kill 5",
        "command kill 5",
        "command \\\n    kill 5",
        "builtin kill 5",
        "enable -n kill",
        "env kill 5",
        "exec kill 5",
        "busybox kill 5",
        "/bin/kill 5",
        '"$dir"/kill 5',
        "x=1; /usr/bin/env true",
        "pkill -P 5",
        "killall x",
        "sh -c 'kill 5'",
        "bash -c 'kill 5'",
        "echo 'kill 5' | sh -s",
        "echo 'kill 5' | sh",
        "(echo 'kill 5' | sh)",
        "echo 'kill 5' | sh; true",
        "echo 'kill 5' | bash|cat",
        "sh<other",
        "x=$(zsh)",
        "\"$BASH\" -c 'kill 5'",
        "${BASH} -c 'kill 5'",
        "$SHELL -c 'kill 5'",
        "\"$0\" -c 'kill 5'",
        "${0} other",
        "perl -e 'kill 9, 5'",
        "python3 -c 'import os'",
        "unset -f kill",
        "eval 'kill 5'",
        "kill() { :; }",
        ". ./other",
        "true && . ./other",
        "source ./other",
        "PATH=/bin:$PATH",
    ],
)
def test_text_around_the_stubs_is_refused(tmp_path, text):
    """run() starts nothing for text that could reach a real kill."""
    assert around(text), text
    with pytest.raises(AssertionError):
        run(tmp_path, BASH, text + "\n")
    assert not (tmp_path / "tools").exists(), "something was started"


@pytest.mark.parametrize(
    "addition",
    [
        'f() {\n    kill "$x"\n}\n',
        'f() {\n    command \\\n        kill "$x"\n}\n',
        "pgrep -P 5 | xargs echo\n",
        "pkill x\n",
        "killall x\n",
        "x=$(jobs -p)\n",
        "pidof x\n",
        # A job list used as process IDs, or taken anywhere but job_running
        # (lib.sh's ops_job_running).
        'for p in $(jobs -rp); do stop_tree "$p" x TERM; done\n',
        'stop_job "$(jobs -p)" x\n',
        'set -- "$1" "$(jobs -rp)"\n',
        'jobs -p >"$work/jobs" 2>/dev/null || return 1\n',
        "OPS_JOB=$(jobs -rp)\n",
        "case $OPS_NEWLINE$(jobs -rp)$OPS_NEWLINE in\n",
        "until list=$(jobs -rp); do :; done\n",
        'if jobs -rp | ops_line_is "$1"; then\n',
    ],
)
@pytest.mark.parametrize(
    "name", ["lib.sh", "pk-admin", "pk-restore", "ci-watch.sh", "pk-inspect"]
)
def test_a_kill_not_on_the_list_is_found(name, addition):
    """In any shell file of the directory, the named and the others; a job
    list only where job_running takes it, once in each script."""
    text = (OPS / name).read_text()
    check_kills(name, text)
    with pytest.raises(AssertionError):
        check_kills(name, text + addition)


def test_an_unchecked_variable_must_come_straight_from_the_shell():
    """One assignment from anywhere else is found."""
    check_direct("pk-admin", ADMIN, "running")
    for addition in (
        "running=$(cat x)",
        'running="$!$x"',
        "running+=1",
        "running[0]=1",
        ': "${running:=$(cat x)}"',
        ': "${running=$(cat x)}"',
        "read -r running",
        "getopts x running",
        "for running in 1; do :; done",
        "declare -n other=running",
    ):
        with pytest.raises(AssertionError):
            check_direct("pk-admin", f"{ADMIN}\n{addition}\n", "running")


def test_every_kind_of_shell_file_is_scanned(tmp_path):
    """By name or first line, with options; other files, even binary, are not."""
    shells = {
        "a": b"#!/bin/sh -eu\nkill 5\n",
        "b": b"#!/usr/bin/env -S bash -e\nkill 5\n",
        "c": b"#!/usr/bin/env bash\nkill 5\n",
        "d": b"#! /bin/dash",
        "e.sh": b"kill 5 \xff\n",
    }
    others = {
        ".DS_Store": b"\x00\xff\xfe\x80",
        "f.py": b"#!/usr/bin/env python3\n",
        "g.sql": b"SELECT 1;\n",
        "h": b"#!/usr/bin/fish\n",
    }
    (tmp_path / "directory.d").mkdir()
    for name, content in {**shells, **others}.items():
        (tmp_path / name).write_bytes(content)
    found = shell_files(tmp_path)
    assert set(found) == set(shells)
    for name in ("a", "b", "c", "e.sh"):
        with pytest.raises(AssertionError):
            check_kills(name, found[name])


@pytest.mark.parametrize("name", NEVER)
def test_only_stubs_are_on_the_path(tmp_path, name):
    """Past both checks, the program found is a stub (or cannot run at all)."""
    assert (tools(tmp_path) / name).read_text() == "#!/bin/sh\nexit 97\n"
    result = start(
        tmp_path,
        BASH,
        CPU_LIMIT + 'enable -n kill; "$0"',
        name,
        env={"PATH": str(tools(tmp_path))},
    )
    assert result.returncode in (97, 126)
    assert sorted(x.name for x in tools(tmp_path).iterdir()) == sorted(TOOLS + NEVER)


# The tree walkers: each script's shared block with its own refused_pid.
WALKERS = [
    *(pytest.param("pk-admin", *x.values, id=f"pk-admin-{x.id}") for x in SH),
    pytest.param("pk-restore", BASH, id="pk-restore-bash"),
]
walkers = pytest.mark.parametrize("name,shell", WALKERS)


def walker(name):
    """The functions that stop a process tree, under the script's options,
    with the test's directory as the work directory dash's job list needs.
    pk-admin's refusals and KILL records also go to its own log, here
    ``pk-admin.log`` in the test's directory (ADMIN_LOG)."""
    text = TEXTS[name]
    options = "set -eu\n" if name == "pk-admin" else "set -euo pipefail\n"
    if name == "pk-admin":
        options += "log_file=$TMPDIR/pk-admin.log\n"
        options += function(text, "log_line") + function(text, "notice")
    own = function(text, "refused_pid") + function(text, "killed_after_grace")
    return options + "work=$TMPDIR\n" + own + block(text)


# One line of pk-admin's own log: the time, the wrapper's process ID, the text.
ADMIN_LOG = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ pk-admin\[\d+\]: (.*)")


def admin_log(tmp_path):
    """The texts of pk-admin's log lines, in order ([] with no log)."""
    path = tmp_path / "pk-admin.log"
    if not path.exists():
        return []
    lines = path.read_text().splitlines()
    assert all(ADMIN_LOG.fullmatch(x) for x in lines), lines
    return [ADMIN_LOG.fullmatch(x).group(1) for x in lines]


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("bad", ["", "\n", f"{A}\n{B}", f"{A}\n", *BAD.values()])
def test_is_pid_refuses(tmp_path, shell, bad):
    """The check itself refuses every bad value, and a missing one."""
    body = function(LIB, "is_pid") + 'if is_pid "$BAD" || is_pid; then exit 7; fi\n'
    assert run(tmp_path, shell, body, bad=bad).result.returncode == 0


@pytest.mark.parametrize("shell", SH)
def test_is_pid_accepts_process_ids(tmp_path, shell):
    """Two and up, to nine digits."""
    body = function(LIB, "is_pid")
    for value in ("2", "9", "10", "11", "100", "4194304", "999999999"):
        body += f"is_pid {value} || exit 7\n"
    assert run(tmp_path, shell, body).result.returncode == 0


def test_the_copies_are_identical():
    """The check and its line are the same text everywhere, the walk in two."""
    for name in ("is_pid", "refused_line"):
        copies = [
            found
            for text in TEXTS.values()
            for found in re.findall(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S)
        ]
        # pk-admin carries a second one, sent into the web container.
        assert len(copies) == 4
        assert set(copies) == {function(LIB, name)}
        assert function(LIB, name) in stop_watch()
    assert block(ADMIN) == block(RESTORE)


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize(
    "value,shown",
    [
        ("", " (length 0)"),
        ("AGE-SECRET-KEY-1ABC", "???????????????1??? (length 19)"),
        ("a'\x1b\n$%s\\", "???????? (length 8)"),
        ("9" * 40, "9" * 32 + " (length 40)"),
        ("é5", "??5 (length 3)"),
        ("12 34", "12?34 (length 5)"),
    ],
)
def test_a_refused_value_shows_only_its_digits(tmp_path, shell, value, shown):
    """The whole line, word for word; every byte but a digit is masked."""
    body = function(LIB, "refused_line") + 'refused_line "$BAD" "the source" >&2\n'
    for locale in ("C", "en_US.UTF-8", "C.UTF-8"):
        outcome = run(tmp_path, shell, body, bad=value, LC_ALL=locale)
        said = [x for x in outcome.result.stderr.splitlines() if "locale" not in x]
        assert said == [
            f"not a process ID: {shown}, from the source; "
            "not stopped: a process may have been left running"
        ]


@walkers
def test_the_whole_tree_is_stopped_deepest_first(tmp_path, name, shell):
    """Children first, in pgrep's order, then the process itself. Each
    process is frozen (STOP), and seen stopped, before its children are
    listed, so none it starts meanwhile escapes the walk, and continued
    (CONT) after its own signal (#3340)."""
    children = {A: f"{B}\n{C}\n", B: f"{D}\n", C: f"{E}\n"}
    body = walker(name) + f"stop_tree {A} here TERM\n"
    outcome = run(tmp_path, shell, body, children=children)
    assert outcome.result.returncode == 0
    assert outcome.signals == [f"kill -s TERM {pid}" for pid in (D, B, E, C, A)]
    assert outcome.result.stderr == ""
    expected = node(A, "TERM", [*node(B, "TERM", node(D)), *node(C, "TERM", node(E))])
    assert outcome.calls == expected


def frozen(pid):
    """The calls that freeze a process and list its children: STOP, ps (here
    at once showing it stopped) and pgrep (#3340)."""
    return [f"kill -s STOP {pid}", f"ps -o stat= -p {pid}", f"pgrep -P {pid}"]


def node(pid, signal="TERM", below=()):
    """One process's calls in a walk: frozen and listed, its children's
    calls, then its signal and CONT."""
    return [*frozen(pid), *below, f"kill -s {signal} {pid}", f"kill -s CONT {pid}"]


@walkers
@pytest.mark.parametrize("state", ["S", "D+", "R", "", "Z", "X", "t", "Ts", "T+"])
def test_the_walk_waits_briefly_for_a_process_to_stop(tmp_path, name, shell, state):
    """After its STOP a process is listed only once ps shows it stopped
    (a fork under way when the STOP came has then completed, #3340), or
    gone (no state, a zombie, dead); one that does not stop is listed after
    ten looks 10 ms apart, so the walk never hangs."""
    (tmp_path / "children").mkdir()
    (tmp_path / "children" / "state").write_text(f"{state}\n" if state else "")
    body = walker(name) + f"stop_tree {A} here TERM\n"
    outcome = run(tmp_path, shell, body)
    assert outcome.result.returncode == 0 and outcome.result.stderr == ""
    look = f"ps -o stat= -p {A}"
    waited = [look, "sleep 0.01"] * 10 if state[:1] in ("S", "D", "R") else [look]
    assert outcome.calls == [
        f"kill -s STOP {A}",
        *waited,
        f"pgrep -P {A}",
        f"kill -s TERM {A}",
        f"kill -s CONT {A}",
    ]


@walkers
@pytest.mark.parametrize(
    "bad",
    [*BAD.values(), "", "\n", f"{A}\n{B}"],
    ids=[*BAD, "empty", "newline", "two lines"],
)
def test_a_bad_process_is_never_walked_or_stopped(tmp_path, name, shell, bad):
    """stop_tree checks its own argument, one value: no pgrep, no kill, one line."""
    body = walker(name) + 'stop_tree "$BAD" "its own job" TERM\n'
    outcome = run(tmp_path, shell, body, bad=bad)
    assert_refused(outcome, (bad, "its own job"), prefix=f"{name}: ")
    assert outcome.calls == []


@walkers
@bad_values
def test_a_bad_child_is_skipped_and_the_rest_stopped(tmp_path, name, shell, bad):
    """A bad pgrep line is refused whole, before recursing; the rest goes on.

    The line names the process whose children pgrep listed, below the top too.
    """
    body = walker(name) + f"stop_tree {A} here TERM\n"
    children = {A: f"{B}\n{bad}\n{C}\n", C: f"{D}\n{bad}\n"}
    outcome = run(tmp_path, shell, body, children=children)
    sources = [f"pgrep's list of process {parent}'s children" for parent in (A, C)]
    assert_refused(outcome, *((bad, s) for s in sources), prefix=f"{name}: ")
    assert outcome.signals == [f"kill -s TERM {pid}" for pid in (B, D, C, A)]
    walked = [c for c in outcome.calls if c.startswith("pgrep")]
    assert walked == [f"pgrep -P {pid}" for pid in (A, B, C, D)]


@walkers
def test_no_children_is_not_reported(tmp_path, name, shell):
    """An empty pgrep answer, or no pgrep at all, is normal."""
    stop = f"stop_tree {A} here TERM\n"
    for body, children in (
        (stop, {}),
        (stop, {A: "\n\n"}),
        (f"pgrep() {{ return 127; }}\n{stop}", {}),
    ):
        (tmp_path / "calls").unlink(missing_ok=True)
        outcome = run(tmp_path, shell, walker(name) + body, children=children)
        assert outcome.result.returncode == 0
        assert outcome.signals == [f"kill -s TERM {A}"]
        assert outcome.result.stderr == ""


@walkers
def test_a_gone_reader_does_not_end_the_walk(tmp_path, name, shell):
    """A report nobody can read (a closed pipe) never stops the cleanup."""
    reader, writer = os.pipe()
    os.close(reader)
    try:
        outcome = run(
            tmp_path,
            shell,
            walker(name) + f"stop_tree {A} here TERM\n",
            children={A: f"-1\n{B}\n"},
            stderr=writer,
        )
    finally:
        os.close(writer)
    assert outcome.result.returncode == 0
    assert outcome.signals == [f"kill -s TERM {B}", f"kill -s TERM {A}"]


@walkers
def test_a_closed_stderr_does_not_end_the_walk(tmp_path, name, shell):
    """Nor does a standard error that is closed."""
    body = walker(name) + f"stop_tree {A} here TERM 2>&-\n"
    outcome = run(tmp_path, shell, body, children={A: f"-1\n{B}\n"})
    assert outcome.result.returncode == 0
    assert outcome.signals == [f"kill -s TERM {B}", f"kill -s TERM {A}"]


# ps and pgrep as a second Ctrl-C at the terminal leaves them: ended by a
# signal (status above 128), the first time each is called, or every time.
# An ended pgrep has written CUT, what a block flushed before the signal
# may end in: a number cut short.
CUT = "9000000"
KILLED_LISTINGS = f"""
ps() {{
    printf 'ps %s\\n' "$*" >>"$CALLS"
    [ ! -f "$CHILDREN/ps-ended" ] || {{ echo T; return 0; }}
    : >"$CHILDREN/ps-ended"
    return 130
}}
pgrep() {{
    printf 'pgrep %s\\n' "$*" >>"$CALLS"
    if [ ! -f "$CHILDREN/pgrep-ended" ] || [ -f "$CHILDREN/always" ]; then
        : >"$CHILDREN/pgrep-ended"
        # (Not for CUT's own list, so a walk of CUT would end.)
        [ "$2" = {CUT} ] || echo {CUT}
        return 131
    fi
    [ -f "$CHILDREN/$2" ] || return 1
    cat "$CHILDREN/$2"
}}
"""


@walkers
def test_a_listing_a_signal_ended_is_run_again(tmp_path, name, shell):
    """A second Ctrl-C reaches the whole process group, the walk's ps and
    pgrep included. One that it ended is not taken for a process gone, nor
    for one without children, which would leave them unwalked: it is run
    again (#3340's review)."""
    body = walker(name) + f"stop_tree {A} here TERM\n"
    stubs = KILLED_LISTINGS
    outcome = run(tmp_path, shell, body, children={A: f"{B}\n"}, stubs=stubs)
    assert outcome.result.returncode == 0 and outcome.result.stderr == ""
    look = f"ps -o stat= -p {A}"
    listing = f"pgrep -P {A}"
    assert outcome.calls == [
        *(f"kill -s STOP {A}", look, "sleep 0.01", look, listing, listing),
        *node(B),
        *(f"kill -s TERM {A}", f"kill -s CONT {A}"),
    ]


@walkers
def test_a_listing_a_signal_always_ends_is_given_up(tmp_path, name, shell):
    """Ten tries at most, then the walk goes on: it never hangs. What the
    last ended pgrep wrote is not walked: it may end in a number cut short
    (#3340's review)."""
    body = walker(name) + f"stop_tree {A} here TERM\n"
    children = {A: f"{B}\n", "always": ""}
    outcome = run(tmp_path, shell, body, children=children, stubs=KILLED_LISTINGS)
    assert outcome.result.returncode == 0 and outcome.result.stderr == ""
    assert outcome.calls.count(f"pgrep -P {A}") == 10
    assert outcome.kills == [f"kill -s {s} {A}" for s in ("STOP", "TERM", "CONT")]


@pytest.mark.parametrize("shell", SH)
def test_a_refused_value_is_kept_in_the_admin_log(tmp_path, shell):
    """PS-R-007 (proposed, #2670): pk-admin keeps each refused value in its
    own log, as the one line it shows on standard error, with the time and
    its process ID, in a file only its owner may read."""
    body = walker("pk-admin") + "stop_tree -1 here TERM\nstop_tree 007 there TERM\n"
    outcome = run(tmp_path, shell, body)
    assert_refused(outcome, ("-1", "here"), ("007", "there"), prefix="pk-admin: ")
    assert admin_log(tmp_path) == [x[len("pk-admin: ") :] for x in outcome.refusals]
    assert (tmp_path / "pk-admin.log").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("log", ["$TMPDIR/gone/pk-admin.log", "$TMPDIR", ""])
def test_an_admin_log_that_cannot_be_written_changes_nothing(tmp_path, shell, log):
    """PS-R-014 (proposed, #2670): a log in a missing directory, one that is
    a directory, or none at all, never fails the caller or changes its
    status; the refusal is still on standard error."""
    body = walker("pk-admin") + f'log_file="{log}"\nstop_tree -1 here TERM\n'
    outcome = run(tmp_path, shell, body)
    assert_refused(outcome, ("-1", "here"), prefix="pk-admin: ")
    assert not (tmp_path / "gone").exists()


@walkers
def test_a_report_never_joins_captured_output(tmp_path, name, shell):
    """Inside $(...), a refusal leaves the captured text alone."""
    body = walker(name) + '[ -z "$(stop_tree -1 here TERM)" ]\n'
    assert_refused(run(tmp_path, shell, body), ("-1", "here"), prefix=f"{name}: ")


# pk-admin refuses to start with a signal ignored at its start (the spec's
# shell scripts section; PS-R-003, PS-R-016, proposed, #2670). Its check reads
# SigIgn from /proc/$$/status on Linux; here from a file the test writes.
SIGNAL_BITS = {"HUP": 1, "INT": 2, "QUIT": 3, "PIPE": 13, "TERM": 15, "CHLD": 17}


def ignored_at_start(status, **variables):
    """pk-admin's check, reading ``status`` (None: no such file) for its
    SigIgn; it says its status and the names it found on standard error,
    then lists the traps left set (none, once it has reset its own)."""
    check = function(ADMIN, "ignored_at_start")
    assert check.count('"/proc/$$/status"') == 1
    check = check.replace('"/proc/$$/status"', '"$TMPDIR/status"')
    return (
        "set -eu\n"
        + "".join(f"{name}={value}\n" for name, value in variables.items())
        + check
        + "status=0\nignored_at_start || status=$?\n"
        + 'printf "%s:%s\\n" "$status" "$ignored" >&2\n'
        + "trap >&2\n"
    ), status


def check_ignored(tmp_path, shell, status, **variables):
    """Run the check; return its status and what it named, and that it left
    no trap set."""
    body, status = ignored_at_start(status, **variables)
    if status is not None:
        (tmp_path / "status").write_text(status)
    outcome = run(tmp_path, shell, body)
    assert outcome.result.returncode == 0, outcome.result.stderr
    said, *traps = outcome.result.stderr.splitlines()
    assert traps == []
    code, names = said.split(":", 1)
    return int(code), names.split()


def sigign(*names, high=""):
    """A /proc status file whose SigIgn lists these signals."""
    mask = sum(1 << (SIGNAL_BITS[x] - 1) for x in names)
    return f"Name:\tsh\nSigBlk:\t{0:016x}\nSigIgn:\t{high}{mask:0{16 - len(high)}x}\n"


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("name", ["HUP", "INT", "QUIT", "TERM", "CHLD"])
def test_a_signal_ignored_at_start_is_named(tmp_path, shell, name):
    """Each of the five signals the wrapper relies on is found ignored by
    its own bit of SigIgn."""
    assert check_ignored(tmp_path, shell, sigign(name)) == (0, [name])


@pytest.mark.parametrize("shell", SH)
def test_other_ignored_signals_are_not_named(tmp_path, shell):
    """PIPE (not on the spec's list: a write then fails instead of ending
    the wrapper), the bits of every other signal, and those above 32, are
    not checked."""
    others = sigign("PIPE", high="ffffffff")
    others = others.replace("00001000\n", "fffe3ef8\n")
    assert check_ignored(tmp_path, shell, others) == (0, [])
    assert check_ignored(tmp_path, shell, sigign()) == (0, [])


@pytest.mark.parametrize("shell", SH)
def test_several_ignored_signals_are_all_named(tmp_path, shell):
    """Every ignored one is named, in a fixed order."""
    status = sigign("TERM", "HUP", "CHLD")
    assert check_ignored(tmp_path, shell, status) == (0, ["HUP", "TERM", "CHLD"])


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize(
    "status",
    [None, "Name:\tsh\n", "SigIgn:\t0000000g00000002\n", "SigIgn:\t0002\n"],
    ids=["no file", "no line", "not hex", "short"],
)
def test_without_a_readable_mask_only_bash_can_tell(tmp_path, shell, status):
    """With no SigIgn to read, bash still tells by `trap -p` (here nothing
    was ignored); any other shell cannot tell and says so (status 1)."""
    expected = (0, []) if is_bash(shell) else (1, [])
    assert check_ignored(tmp_path, shell, status) == expected


def test_every_caller_names_a_source():
    """stop_tree is only the walk's; each stop_job names where its PID came
    from, a variable set only from $! (JOBS)."""
    calls = {"stop_tree": [], "stop_job": []}
    for text in (ADMIN, RESTORE):
        for x in code(text):
            for name, found in calls.items():
                if re.search(rf"\b{name}\s", x) and f"{name}()" not in x:
                    found.append(x)
    assert calls["stop_tree"] == [CHILD, CHILD]
    assert calls["stop_job"] == [
        'stop_job "$running" "the run\'s own job"',
        'stop_job "$writer" "the input writer\'s own job"',
        'stop_job "$stopper" "the watch stopper\'s own job"',
        'stop_job "$latest" "the last job started"',
        'stop_job "$writer" "the input writer\'s own job"',
        '[ -z "$job" ] || stop_job "$job" "the running step\'s own job"',
    ]
    # pk-restore's step is its recorded job, or the last one started while a
    # step starts, never the run log's tee.
    handler = code(function(RESTORE, "interrupted"))
    taken = handler.index("job=${!-}")
    assert handler[taken - 1 : taken + 3] == [
        'if [ -z "$job" ] && [ "$starting" = yes ]; then',
        "job=${!-}",
        "fi",
        '[ "$job" != "$tee_pid" ] || job=""',
    ]
    started = code(function(RESTORE, "background"))
    taken = started.index('limited "$@" <&0 &')
    assert started[taken - 1 : taken + 3] == [
        "starting=yes",
        'limited "$@" <&0 &',
        "job=$!",
        "starting=no",
    ]


# A job of the shell's own: signalled, and its tree walked, only while the
# shell lists it as running (PS-R-009, proposed, #2670), TERM, a grace, then
# KILL, then a wait (PS-R-013, PS-R-015, proposed, #2670).


def is_bash(shell):
    """Whether the shell is bash (sh may be either)."""
    return shell == BASH or "bash" in os.path.realpath(shell)


def jobs_asked(outcome, shell):
    """The job list each shell asks for: bash `jobs -rp`; dash, which has no
    -r, `jobs -l` (each job's process and state)."""
    asked = [c for c in outcome.calls if c.startswith("jobs")]
    return asked, ["jobs -rp"] if is_bash(shell) else ["jobs -l"]


def stop_a(tmp_path, name, shell, children):
    """Run the script's stop_job on job A, with these children and jobs."""
    return run(tmp_path, shell, walker(name) + f"stop_job {A} its\n", children=children)


@walkers
@pytest.mark.parametrize(
    "listed",
    [
        "",
        f"{A}0\n",
        f"1{A}\n",
        f" {A}\n",
        f"{A} \n",
        f"{A}\t\n",
        f"{C}\n{A}{D}\n",
        f"{C} {A}\n",
        "%1\n",
    ],
    ids=[
        *("none", "suffix", "prefix", "space", "trailing"),
        *("tab", "joined", "words", "job"),
    ],
)
def test_a_job_runs_only_as_a_whole_line_of_the_list(tmp_path, name, shell, listed):
    """No substring, word or other form matches; nothing is signalled."""
    body = walker(name) + f"if job_running {A}; then exit 7; fi\n"
    outcome = run(tmp_path, shell, body, children={"running": listed})
    assert outcome.result.returncode == 0
    asked, expected = jobs_asked(outcome, shell)
    assert asked == expected and outcome.kills == []


@walkers
def test_a_running_job_is_found_among_others(tmp_path, name, shell):
    """Its own line, wherever it is in the list; another number is not."""
    body = walker(name) + (
        f"job_running {A} || exit 7\njob_running {D} || exit 7\n"
        f"if job_running {B}; then exit 8; fi\n"
    )
    outcome = run(tmp_path, shell, body, children={"running": f"{C}\n{A}\n{D}\n"})
    assert outcome.result.returncode == 0
    asked, expected = jobs_asked(outcome, shell)
    assert asked == expected * 3 and outcome.kills == []


# Lines of dash's `jobs -l`, each with whether it says job A runs. Only the
# state "Running" counts: dash's `jobs -p` also lists a job that ended,
# though it may already have been reaped (#2689's review measured it).
DASH_LINES = {
    "running": (f"[1] + {A} Running                 \n", True),
    "with a command": (f"[12]   {A} Running                 sleep 5\n", True),
    "no padding": (f"[1] - {A} Running\n", True),
    "among others": (f"[2] + {C} Running \n[1] - {A} Running \n", True),
    "done": (f"[1] + {A} Done                    \n", False),
    "done with a status": (f"[1] + {A} Done(1)                 \n", False),
    "stopped": (f"[1] + {A} Stopped (SIGTSTP)       \n", False),
    "longer state": (f"[1] + {A} RunningX\n", False),
    "longer number": (f"[1] + {A}0 Running \n", False),
    "number prefix": (f"[1] + 1{A} Running \n", False),
    "two spaces": (f"[1] +  {A} Running \n", False),
    "short mark": (f"[1] {A} Running \n", False),
    "other mark": (f"[1] * {A} Running \n", False),
    "no job number": (f"[] + {A} Running \n", False),
    "job letters": (f"[x] + {A} Running \n", False),
    "indented": (f" [1] + {A} Running \n", False),
    "a pipeline's later process": (
        f"[1] + {C} Running                 |\n      {A} Running \n",
        False,
    ),
    "in a command": (f"[1] + {C} Running    echo ] + {A} Running \n", False),
}


@pytest.mark.parametrize("shell", [x for x in SH if not is_bash(x.values[0])])
@pytest.mark.parametrize("lines", DASH_LINES.values(), ids=DASH_LINES.keys())
def test_under_dash_a_job_runs_only_as_its_own_running_line(tmp_path, shell, lines):
    """dash's job list: the job's own line, its process exactly A and its
    state "Running"; nothing else counts (PS-R-009, proposed, #2670)."""
    listing, running = lines
    body = walker("pk-admin") + f"if job_running {A}; then exit 7; fi\n"
    outcome = run(tmp_path, shell, body, children={"lines": listing})
    assert outcome.result.returncode == (7 if running else 0)
    assert jobs_asked(outcome, shell)[0] == ["jobs -l"]


@walkers
def test_under_dash_the_list_needs_the_work_directory(tmp_path, name, shell):
    """Without $work (or where its file cannot be written) dash cannot list
    the jobs, so it cannot tell whether a job runs; before anything is
    frozen that leaves the job alone: nothing is signalled, or even waited
    for. bash needs no file."""
    for work in ("", f"{tmp_path}/absent"):
        body = walker(name) + f"work={work}\nstop_job {A} its\n"
        outcome = run(tmp_path, shell, body, children={"running": f"{A}\n"})
        assert outcome.result.returncode == 0
        if is_bash(shell):
            assert outcome.kills
        else:
            assert outcome.calls == []
        (tmp_path / "calls").unlink(missing_ok=True)


@walkers
@bad_values
def test_a_bad_job_is_never_checked_walked_or_stopped(tmp_path, name, shell, bad):
    """stop_job checks its own argument: one line, and nothing called."""
    body = walker(name) + 'stop_job "$BAD" "its own job"\n'
    outcome = run(tmp_path, shell, body, bad=bad, children={"running": f"{A}\n"})
    assert_refused(outcome, (bad, "its own job"), prefix=f"{name}: ")
    assert outcome.calls == []


@walkers
def test_a_job_that_ended_is_never_walked_or_signalled(tmp_path, name, shell):
    """Once it is off the list it may have been reaped and its number reused:
    one look at the list, then no pgrep, no kill and no wait (PS-R-009). A $!
    that is no job (a process substitution's, such as pk-restore's tee) is
    off the list too, and a wait for it would last until it ends."""
    children = {A: f"{B}\n", "running": f"{C}\n"}
    outcome = stop_a(tmp_path, name, shell, children)
    assert outcome.result.returncode == 0 and outcome.result.stderr == ""
    asked, expected = jobs_asked(outcome, shell)
    assert outcome.calls == asked == expected


@walkers
def test_a_job_that_ends_on_term_gets_no_kill(tmp_path, name, shell):
    """Its tree deepest first, then the job, TERM only; no grace is waited,
    another running job is left alone, and the job is waited for."""
    children = {A: f"{B}\n", B: f"{D}\n", "running": f"{C}\n{A}\n"}
    outcome = stop_a(tmp_path, name, shell, children)
    assert outcome.result.returncode == 0 and outcome.result.stderr == ""
    assert outcome.signals == [f"kill -s TERM {pid}" for pid in (D, B, A)]
    assert not [c for c in outcome.calls if c.startswith("sleep")]
    assert outcome.calls[-1] == f"wait {A}"


@walkers
def test_a_job_that_ignores_term_gets_kill_after_the_grace(tmp_path, name, shell):
    """TERM to the tree and the job, and once more, the tree walked again,
    after the grace's first tick (a job caught as it started may have lost
    the first; #3340); the whole grace (STOP_GRACE tenths of a second); KILL
    to the tree, walked again, and the job; then the wait. The KILL is
    recorded first, with what and the grace it outlived (the time waited),
    on standard error and in pk-admin's log (PS-R-013, PS-R-014)."""
    children = {A: f"{B}\n", "running": f"{A}\n", "stubborn": f"{A}\n"}
    outcome = stop_a(tmp_path, name, shell, children)
    assert outcome.result.returncode == 0
    signals = [f"kill -s {s} {pid}" for s in ("TERM", "TERM", "KILL") for pid in (B, A)]
    assert outcome.signals == signals
    first_kill = outcome.calls.index(f"kill -s KILL {B}")
    sleeps = [c for c in outcome.calls[:first_kill] if c.startswith("sleep")]
    [grace] = re.findall(r"^STOP_GRACE=(\d+)$", block(TEXTS[name]), re.M)
    assert sleeps == ["sleep 0.1"] * int(grace)
    terms = [i for i, c in enumerate(outcome.calls) if c == f"kill -s TERM {A}"]
    assert [c for c in outcome.calls[: terms[1]] if c.startswith("sleep")] == [
        "sleep 0.1"
    ]
    assert not [c for c in outcome.calls[first_kill:] if c.startswith("sleep")]
    assert outcome.calls[-1] == f"wait {A}"
    # The walk with KILL freezes too: each process stopped and seen stopped
    # before it is listed, its KILL, then CONT; the job's own KILL ends the
    # freeze of the job (#3340).
    last_tick = len(outcome.calls) - outcome.calls[::-1].index("sleep 0.1")
    walk = ("kill", "ps", "pgrep")
    after = [c for c in outcome.calls[last_tick:] if c.startswith(walk)]
    assert after == [*frozen(A), *node(B, "KILL"), f"kill -s KILL {A}"]
    record = (
        f"its still running after TERM and the {int(grace) // 10} s grace; sending KILL"
    )
    assert outcome.result.stderr == f"{name}: {record}\n"
    assert admin_log(tmp_path) == ([record] if name == "pk-admin" else [])


@walkers
def test_a_job_that_ends_during_the_kill_record_gets_no_kill(tmp_path, name, shell):
    """The KILL's record runs subshells, long enough under dash for the job
    to end and be reaped, so the job is checked again after it: here it ends
    during the record and its tree is neither walked nor sent KILL, nor is
    the job itself (PS-R-009)."""
    children = {A: f"{B}\n", "running": f"{A}\n", "stubborn": f"{A}\n"}
    # The record ends the job (as its natural end might, meanwhile).
    body = walker(name) + (
        'killed_after_grace() { printf \'record %s\\n\' "$1" >>"$CALLS"; '
        ': >"$CHILDREN/running"; }\n'
        f"stop_job {A} its\n"
    )
    outcome = run(tmp_path, shell, body, children=children)
    assert outcome.result.returncode == 0
    assert outcome.signals == [f"kill -s TERM {pid}" for pid in (B, A, B, A)]
    after = outcome.calls[outcome.calls.index("record its") + 1 :]
    assert not [c for c in after if c.startswith(("pgrep", "kill"))]
    assert outcome.calls[-1] == f"wait {A}"


@walkers
def test_a_job_that_ends_before_its_kill_is_not_signalled_again(tmp_path, name, shell):
    """Each signal to the job is checked just before it: here the job ends
    while its tree is walked, so it gets nothing at all."""
    children = {A: f"{B}\n", "running": f"{A}\n"}
    # The walk's pgrep ends the job (as a child's TERM might).
    body = walker(name) + (
        'pgrep() { printf \'pgrep %s\\n\' "$*" >>"$CALLS"; '
        f': >"$CHILDREN/running"; [ "$2" != {A} ] || echo {B}; }}\n'
        f"stop_job {A} its\n"
    )
    outcome = run(tmp_path, shell, body, children=children)
    assert outcome.result.returncode == 0
    assert outcome.signals == [f"kill -s TERM {B}"]
    assert outcome.calls[-1] == f"wait {A}"


def kill_then(trigger, action):
    """A stub kill like STUBS', that also runs ``action`` (shell text) in
    the walking shell itself, once, just after the call ``trigger`` (its
    arguments): what a trap, or a failure, at that moment would do."""
    return f"""
kill() {{
    printf 'kill %s\\n' "$*" >>"$CALLS"
    case ${{2-}} in
        STOP | CONT) ;;
        *)
            if [ "$2" = KILL ] || ! grep -qxF -- "$3" "$CHILDREN/stubborn" 2>/dev/null
            then
                grep -vxF -- "$3" "$CHILDREN/running" >"$CHILDREN/left" || :
                cat "$CHILDREN/left" >"$CHILDREN/running"
            fi
            ;;
    esac
    if [ "$*" = "{trigger}" ] && [ -z "${{triggered-}}" ]; then
        triggered=yes
        {action}
    fi
}}
"""


@walkers
@pytest.mark.parametrize(
    "trigger,expected",
    [
        (f"-s STOP {A}", [f"kill -s TERM {B}", f"kill -s TERM {A}"]),
        (
            f"-s KILL {B}",
            [f"kill -s {s} {pid}" for s in ("TERM", "TERM", "KILL") for pid in (B, A)],
        ),
    ],
    ids=["after the first freeze", "after the freeze for KILL"],
)
def test_a_frozen_job_whose_list_cannot_be_had_is_not_left_frozen(
    tmp_path, name, shell, trigger, expected
):
    """Once a walk has frozen the job, a job list that cannot be had (a
    file not written under dash, a failed $(...) under bash) is not taken
    for the job's end: the job still gets its TERM and the CONT that ends
    the freeze, or its KILL, so the final wait is never left blocked on a
    frozen job (#3340's review)."""
    children = {A: f"{B}\n", "running": f"{A}\n", "stubborn": f"{A}\n"}
    stubs = kill_then(trigger, ': >"$CHILDREN/unknown"')
    body = walker(name) + f"stop_job {A} its\n"
    outcome = run(tmp_path, shell, body, children=children, stubs=stubs)
    assert outcome.result.returncode == 0
    assert outcome.signals == expected
    kills = outcome.kills
    assert kills.index(f"kill -s STOP {A}") < kills.index(f"kill -s TERM {A}")
    assert kills[-1] in (f"kill -s CONT {A}", f"kill -s KILL {A}")
    assert outcome.calls[-1] == f"wait {A}"


# The interrupt handlers, cut out and called; neither is ever signalled.


def admin_interrupt(number, **variables):
    """pk-admin's handler, with the state the script keeps, ready to run.

    The stop command it starts in the background is run in a subshell in its
    place instead, so nothing here waits for a process: its outcome is there
    (or never will be) when the handler looks for it.
    """
    handler = function(ADMIN, "interrupted")
    for old, new in (
        ("        {\n            # Its own", "        (\n            # Its own"),
        # A job number that is no running job: never signalled.
        ("        } &\n        stopper=$!\n", f"        ) || :\n        stopper={F}\n"),
    ):
        assert handler.count(old) == 1
        handler = handler.replace(old, new)
    state = {
        "work": '"$CHILDREN"',
        "file": '"$CHILDREN/session"',
        "created": "no",
        "started": "no",
        "launch": "",
        "compose": "c",
        "project": "p",
        "token": "",
        "stopper": "",
        "running": "",
        "writer": "",
        **variables,
    }
    return (
        walker("pk-admin")
        + function(ADMIN, "await")
        + function(ADMIN, "since")
        + handler
        + "STOP_WATCH=stop\n"
        + "".join(f"{name}={value}\n" for name, value in state.items())
        + f"interrupted {number}\n"
    )


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("number", [129, 130, 131, 143])
@pytest.mark.parametrize("refusing", [True, False])
def test_the_admin_interrupt_stops_only_process_ids(tmp_path, shell, number, refusing):
    """The run and the input writer, each with its tree (the writer's holds
    the key reader), while each is a running job; the stop command, no
    longer running, is left alone; the signal's status, whether or not
    anything was refused. Nothing is found by listing the shell's own
    children, which it may already have reaped."""
    secret = "AGE-SECRET-KEY-1ABC"
    children = {B: f"{D}\n", C: f"{E}\n", "running": f"{B}\n{C}\n"}
    if refusing:
        children[B] = f"0\n{D}\n{A} {B}\n-1\n{secret}\n"
    body = admin_interrupt(number, running=B, writer=C)
    outcome = run(tmp_path, shell, body, children=children)
    assert outcome.result.returncode == number
    assert outcome.signals == [f"kill -s TERM {pid}" for pid in (D, B, E, C)]
    walked = [c for c in outcome.calls if c.startswith("pgrep")]
    assert walked == [f"pgrep -P {pid}" for pid in (B, D, C, E)]
    waited = [c for c in outcome.calls if c.startswith("wait")]
    assert waited == [f"wait {B}", f"wait {C}"]
    said = outcome.refusals
    if not refusing:
        assert said == []
        return
    listed = re.compile(
        r"pk-admin: not a process ID: (\S+) \(length (\d+)\), from pgrep's list of "
        rf"process {B}'s children; not stopped: a process may have been left running"
    )
    assert [listed.fullmatch(x).groups() for x in said] == [
        ("0", "1"),
        (f"{A}?{B}", "19"),
        ("?1", "2"),
        ("???????????????1???", "19"),
    ]


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("latest", ["none", "the run"])
def test_the_admin_interrupt_never_signals_the_run_it_waited_for(
    tmp_path, shell, latest
):
    """After Ctrl-C the handler waits for the stopped watch's run to end;
    that wait reaps it, so the run is never signalled afterwards, even were
    the shell still to list it, nor when it is also the last job started
    (PS-R-009, proposed, #2670)."""
    body = admin_interrupt(130, started="yes", token="abc", running=B, writer=C)
    if latest == "the run":
        # $! as it is once the run has started: the run itself.
        assert body.count("    latest=${!-}\n") == 1
        body = body.replace("    latest=${!-}\n", f"    latest={B}\n")
    body = body.replace(
        "STOP_WATCH=stop\n",
        "STOP_WATCH=stop\n"
        "docker() { printf 'docker\\n' >>\"$CALLS\"; "
        "printf '%s\\n' 0 >\"$work/status\"; return 0; }\n",
    )
    children = {"running": f"{B}\n{C}\n"}
    outcome = run(tmp_path, shell, body, children=children)
    assert outcome.result.returncode == 130
    assert outcome.signals == [f"kill -s TERM {C}"]
    assert f"wait {B}" in outcome.calls


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("number", [129, 130, 131, 143])
@pytest.mark.parametrize("before", ["no job", "an ended job"])
def test_the_admin_interrupt_with_no_job_running_ends_at_once(
    tmp_path, shell, number, before
):
    """A signal before the input writer and the run start: nothing is
    walked, signalled or waited for, and the handler ends with the signal's
    status. The last job started, when there is one that is no longer
    running, gets one look at the job list and nothing more."""
    body = admin_interrupt(number)
    if before == "an ended job":
        body = body.replace(f"interrupted {number}\n", f": &\ninterrupted {number}\n")
    outcome = run(tmp_path, shell, body)
    assert outcome.result.returncode == number
    expected = [] if before == "no job" else jobs_asked(outcome, shell)[1]
    assert outcome.calls == expected


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("recorded", ["none", "writer"])
def test_the_admin_interrupt_stops_a_job_it_had_not_yet_recorded(
    tmp_path, shell, recorded
):
    """A signal just after a job started, before its $! was kept: the last
    job started is stopped too, while it runs. Its number comes straight
    from $! (the job here is a real one that ends at once; kill is the
    stub)."""
    body = admin_interrupt(143, writer=C if recorded == "writer" else '""')
    body = body.replace(
        "interrupted 143\n",
        ': &\nprintf \'%s\\n\' "$!" >"$CHILDREN/latest"\n'
        "printf '%s\\n%s\\n' \"$!\" " + C + ' >"$CHILDREN/running"\n'
        "interrupted 143\n",
    )
    outcome = run(tmp_path, shell, body)
    assert outcome.result.returncode == 143
    latest = (tmp_path / "children" / "latest").read_text().strip()
    stopped = [C, latest] if recorded == "writer" else [latest]
    assert outcome.unfrozen(latest) == [f"kill -s TERM {pid}" for pid in stopped]


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("number", [130, 131])
def test_an_interrupt_during_the_writers_stop_continues_what_it_froze(
    tmp_path, shell, number
):
    """pk-admin also stops the input writer once the run has ended, with
    its traps in place. A Ctrl-C (or Ctrl-\\) then runs the handler in the
    middle of that walk; here just after the writer's child is frozen, as a
    trap runs between commands. The handler's own stop walks the writer's
    tree again (every frozen process is still in it: its parent is frozen
    too), so each process the cut walk froze is continued, the tree gets
    TERM, and the handler exits with the signal's status (#3340)."""
    children = {C: f"{D}\n", D: f"{E}\n", "running": f"{C}\n"}
    normal = 'stop_job "$writer" "the input writer\'s own job"\nexit 7\n'
    body = admin_interrupt(number, writer=C).replace(f"interrupted {number}\n", normal)
    stubs = kill_then(f"-s STOP {D}", f"interrupted {number}")
    outcome = run(tmp_path, shell, body, children=children, stubs=stubs)
    assert outcome.result.returncode == number, outcome.result.stderr
    assert outcome.signals == [f"kill -s TERM {pid}" for pid in (E, D, C)]
    kills = outcome.kills
    for pid in (C, D, E):
        last_stop = len(kills) - kills[::-1].index(f"kill -s STOP {pid}")
        assert f"kill -s CONT {pid}" in kills[last_stop:], pid
    assert kills.count(f"kill -s STOP {D}") == 2
    assert [c for c in outcome.calls if c.startswith("wait")] == [f"wait {C}"]


# sleep as a second Ctrl-C at the terminal leaves it: ended by the signal,
# so failed (status above 128).
ENDED_SLEEP = 'sleep() { printf \'sleep %s\\n\' "$*" >>"$CALLS"; return 130; }\n'


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("number", [130, 131])
@pytest.mark.parametrize("state", ["S", "T"], ids=["stopping", "grace"])
def test_a_sleep_a_signal_ended_does_not_end_the_admin_interrupt(
    tmp_path, shell, number, state
):
    """pk-admin's handler keeps `set -e`, and a second Ctrl-C reaches the
    whole process group, so it ends whatever sleep the stop is in: the
    walk's wait for a process to show as stopped ("stopping": ps never
    shows it stopped) or the grace after TERM (the run outlives its TERM).
    The failed sleep does not end the handler: every process the walk froze
    is continued (the run, killed after the grace, gets its KILL), the
    writer's stop after the run's still runs, and the status is the first
    signal's (#3340's review)."""
    children = {
        B: f"{D}\n",
        C: f"{E}\n",
        "running": f"{B}\n{C}\n",
        "stubborn": f"{B}\n",
        "state": f"{state}\n",
    }
    body = admin_interrupt(number, running=B, writer=C)
    outcome = run(tmp_path, shell, body, children=children, stubs=ENDED_SLEEP)
    assert outcome.result.returncode == number, outcome.result.stderr
    calls = outcome.calls
    assert ("sleep 0.01" in calls) == (state == "S")
    assert calls.count("sleep 0.1") == 50
    assert outcome.signals == [
        *(f"kill -s TERM {pid}" for pid in (D, B, D, B)),
        *(f"kill -s KILL {pid}" for pid in (D, B)),
        *(f"kill -s TERM {pid}" for pid in (E, C)),
    ]
    kills = outcome.kills
    for pid in (B, C, D, E):
        last_stop = len(kills) - kills[::-1].index(f"kill -s STOP {pid}")
        end = f"kill -s {'KILL' if pid == B else 'CONT'} {pid}"
        assert end in kills[last_stop:], pid
    assert [c for c in calls if c.startswith("wait")] == [f"wait {B}", f"wait {C}"]


WATCH_REFUSED = (
    "not a process ID: 12? (length 3), from /proc in the web container; "
    "not stopped: a process may have been left running"
)
WATCH_SAID = f"time=x level=warning msg=noise\n{WATCH_REFUSED}\n"


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("number", [129, 130, 143])
@pytest.mark.parametrize("stop", [0, 1, 3, 4, "none"])
@pytest.mark.parametrize("refused", [True, False])
def test_a_watch_s_refusals_are_shown(tmp_path, shell, number, stop, refused):
    """Whatever became of the stop, its refusals are shown, once each, and the
    handler's status is the signal's. A stop that worked or did not finish
    shows nothing else of its output; a failed one shows it all, as ever."""
    said = WATCH_SAID if refused else WATCH_SAID.split("\n")[0] + "\n"
    # "none": the stop never reports a status.
    end = "exit 0" if stop == "none" else f"return {stop}"
    body = admin_interrupt(number, started="yes", token="abc").replace(
        "STOP_WATCH=stop\n",
        "STOP_WATCH=stop\n"
        'docker() { printf \'docker\\n\' >>"$CALLS"; cat "$CHILDREN/said"; '
        + end
        + "; }\n",
    )
    outcome = run(tmp_path, shell, body, children={"said": said})
    assert outcome.result.returncode == number
    assert "docker" in outcome.calls and outcome.kills == []
    err = outcome.result.stderr
    # A finished stop of 3 found nothing, so it cannot have refused anything.
    shown = refused and stop != 3
    assert outcome.refusals == ([f"pk-admin:   {WATCH_REFUSED}"] if shown else [])
    assert ("msg=noise" in err) == (stop in (1, 4))
    assert ("could not be stopped (exit 4)" in err) == (stop == 4)
    assert ("did not finish within 10 seconds" in err) == (stop == "none")
    assert ("no running watch was found" in err) == (stop == 3)
    # PS-R-007, PS-R-014 (proposed, #2670): every refusal the stop reported
    # is kept in the wrapper's log, and so is the 10-second wait given up.
    logged = admin_log(tmp_path)
    if stop == "none":
        gave_up = (
            r"the stop command did not finish within 10 seconds \(\d+ s elapsed\); "
            r"the watch ends at its timeout, or revoke the session in Automation access"
        )
        assert re.fullmatch(gave_up, logged.pop()), logged
        assert re.search(gave_up, err)
    if stop == 0 and number == 130:
        # After Ctrl-C a stopped watch's last document is awaited; here none
        # comes, so that wait is given up too.
        assert logged.pop().startswith("the watch's last document did not arrive")
    kept = f"the watch's stop in the web container: {WATCH_REFUSED}"
    assert logged == ([kept] if refused else [])


@pytest.mark.parametrize("shell", SH)
def test_a_wait_for_the_last_document_given_up_is_logged(tmp_path, shell):
    """PS-R-014 (proposed, #2670): after Ctrl-C the handler waits at most 5
    seconds for the stopped watch's last document. Giving up is said on
    standard error and kept in the wrapper's log, with what was waited for,
    the limit and the elapsed seconds; the status is still the signal's."""
    body = admin_interrupt(130, started="yes", token="abc", running=B).replace(
        "STOP_WATCH=stop\n", "STOP_WATCH=stop\ndocker() { return 0; }\n"
    )
    outcome = run(tmp_path, shell, body)
    assert outcome.result.returncode == 130
    [logged] = admin_log(tmp_path)
    said = "the watch's last document did not arrive within 5 seconds"
    assert re.fullmatch(re.escape(said) + r" \(\d+ s elapsed\)", logged)
    assert f"pk-admin: {logged}\n" in outcome.result.stderr


@pytest.mark.parametrize("shell", SH)
def test_the_elapsed_time_of_a_wait_is_whole_seconds_or_unknown(tmp_path, shell):
    """The record of a wait given up says how long it took, in whole
    seconds, or "?" when the start was not read."""
    body = function(ADMIN, "since") + (
        '{ since ""; since 12x; since "$(($(date +%s) - 7))"; } >&2\n'
    )
    said = run(tmp_path, shell, body).result.stderr.split()
    assert said[:2] == ["?", "?"] and said[2] in ("7", "8")


# What pk-restore's interrupt handler calls besides the walk: its messages
# (echo, and back_to_log, which points them at the run's log) are dropped, and
# the one-off's removal is recorded.
RESTORE_HANDLER_STUBS = (
    "echo() { :; }\nback_to_log() { :; }\n"
    "stop_oneoff() { printf 'oneoff\\n' >>\"$CALLS\"; }\n"
)


@pytest.mark.parametrize("number", [2, 15, 1])
@pytest.mark.parametrize("bad", ["", "-1\n"])
@pytest.mark.parametrize("ended", [False, True])
def test_the_restore_interrupt_stops_only_process_ids(tmp_path, number, bad, ended):
    """The job's tree, while the job runs, then the one-off; the signal's
    status either way. A job that has ended is never walked or signalled."""
    body = (
        walker("pk-restore")
        + function(RESTORE, "interrupted")
        + RESTORE_HANDLER_STUBS
        + f"job={A} starting=no tee_pid={F} current=6\ninterrupted NAME {number}\n"
    )
    children = {A: f"{bad}{B}\n", "running": "" if ended else f"{A}\n"}
    outcome = run(tmp_path, BASH, body, children=children)
    assert outcome.result.returncode == 128 + number
    signals = [] if ended else [f"kill -s TERM {B}", f"kill -s TERM {A}"]
    assert outcome.signals == signals
    if ended:
        assert outcome.calls == ["jobs -rp", "oneoff"]
    else:
        assert outcome.calls[-2:] == [f"wait {A}", "oneoff"]
    source = f"pgrep's list of process {A}'s children"
    said = [x.removeprefix("pk-restore: ") for x in outcome.refusals]
    assert len(said) == (1 if bad and not ended else 0)
    assert all(line("-1", source).fullmatch(x) for x in said)


def test_the_restore_interrupt_stops_a_step_it_had_not_yet_recorded(tmp_path):
    """A signal just after the step's job started, before `job=$!`: the last
    job started is stopped, while it runs (a real job that ends at once;
    kill is the stub)."""
    body = (
        walker("pk-restore")
        + function(RESTORE, "interrupted")
        + RESTORE_HANDLER_STUBS
        + ': &\nprintf \'%s\\n\' "$!" >"$CHILDREN/running"\n'
        'cp "$CHILDREN/running" "$CHILDREN/latest"\n'
        f'job="" starting=yes tee_pid={F} current=6\ninterrupted NAME 15\n'
    )
    outcome = run(tmp_path, BASH, body)
    assert outcome.result.returncode == 143
    latest = (tmp_path / "children" / "latest").read_text().strip()
    assert outcome.unfrozen(latest) == [f"kill -s TERM {latest}"]
    assert outcome.calls[-2:] == [f"wait {latest}", "oneoff"]


def test_a_signal_as_a_step_starts_stops_that_step(tmp_path):
    """pk-restore's own `background`, signalled in the instant after its job
    started and before `job=$!`: it has marked the step as starting, so the
    handler takes the last job started and stops it. A DEBUG trap stands in
    for the signal, calling the handler just before that assignment runs,
    as bash runs a signal's trap between commands; the job is real (a stub
    `limited` that ends at once), kill the stub."""
    body = (
        walker("pk-restore")
        + function(RESTORE, "interrupted")
        + function(RESTORE, "background")
        + RESTORE_HANDLER_STUBS
        + "limited() { :; }\n"
        + f'job="" starting=no tee_pid={F} current=6\n'
        + "set -o functrace\n"
        + 'trap \'if [ "$BASH_COMMAND" = "job=\\$!" ]; then '
        + 'printf "%s\\n" "$!" >"$CHILDREN/running"; '
        + 'cp "$CHILDREN/running" "$CHILDREN/latest"; '
        + "interrupted TERM 15; fi' DEBUG\n"
        + 'background 60 "a step" step\n'
    )
    outcome = run(tmp_path, BASH, body)
    assert outcome.result.returncode == 143, outcome.result.stderr
    latest = (tmp_path / "children" / "latest").read_text().strip()
    assert outcome.unfrozen(latest) == [f"kill -s TERM {latest}"]
    assert outcome.calls[-2:] == [f"wait {latest}", "oneoff"]


@pytest.mark.parametrize("when", ["no step starting", "the tee"])
def test_the_restore_interrupt_never_takes_the_tee_or_a_stale_job(tmp_path, when):
    """$! is taken for the step only while one starts, and never when it is
    the run log's tee (here a real job, listed as running so that only the
    handler's own rule keeps it out): nothing is looked up, walked,
    signalled or waited for, and the one-off is still removed (#2689's
    review: a wait for the tee never returned)."""
    # Each case keeps the job out by one rule alone.
    starting, tee = ("no", F) if when == "no step starting" else ("yes", "$!")
    body = (
        walker("pk-restore")
        + function(RESTORE, "interrupted")
        + RESTORE_HANDLER_STUBS
        + ': &\nprintf \'%s\\n\' "$!" >"$CHILDREN/running"\n'
        f'tee_pid={tee} job="" starting={starting} current=1\n'
        "interrupted NAME 2\n"
    )
    outcome = run(tmp_path, BASH, body)
    assert outcome.result.returncode == 130
    assert outcome.calls == ["oneoff"]


# Refused values. No script reads a process ID back from a file any more
# (#2671): pk-admin's key reader and lib.sh's sleep went. lib.sh's report of
# a refused value stays, for ops_stop_job's guard of OPS_JOB.

FILE_BAD = {**BAD, "two lines": f"{A}\n{B}", "late": f"\n{A}"}
bad_files = pytest.mark.parametrize("bad", FILE_BAD.values(), ids=FILE_BAD.keys())


def library_refusal():
    """Run lib.sh's report of a refused value, ``$BAD`` from "a test"."""
    body = "set -euo pipefail\n"
    for name in ("is_pid", "refused_line", "ops_refused_pid", "ops_keep_line"):
        body += function(LIB, name)
    return body + 'ops_refused_pid "$BAD" "a test"\n'


STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ release\.sh: "


@bad_files
def test_the_library_reports_a_refused_value_in_its_log(tmp_path, bad):
    """On standard error and in lib.sh's log, the same one line."""
    outcome = run(tmp_path, BASH, library_refusal(), bad=bad)
    assert outcome.kills == []
    said = outcome.refusals
    prefix = re.match(STAMP, said[0]).group(0)
    assert_refused(outcome, (bad, "a test"), prefix=prefix)
    assert (tmp_path / "log" / "ops.log").read_text().splitlines() == said


def test_no_pid_is_kept_in_a_file():
    """No script writes a $! or $$ to a file for a later kill to read back: a
    process found that way may have been reaped, its number reused (PS-R-009,
    PS-R-011, proposed, #2670; #2671)."""
    for text in (ADMIN, RESTORE, LIB):
        kept = [x for x in code(text) if re.search(r'(\$!|\\?\$\\?\$)"?\s*>', x)]
        assert kept == []
    assert "key-reader" not in ADMIN
    assert "ops_stop_sleep" not in LIB


@pytest.mark.parametrize(
    "log", ["file/ops.log", "directory", "fifo", "to-fifo", "/dev/null"]
)
def test_a_log_that_is_no_file_never_holds_up_the_caller(tmp_path, log):
    """ops_refused_pid reports on stderr and returns 0.

    A FIFO nobody reads would hold its writer for good. Here the test is its
    reader throughout, so a write could not block; none may arrive.
    """
    (tmp_path / "file").touch()
    (tmp_path / "directory").mkdir()
    os.mkfifo(tmp_path / "fifo")
    (tmp_path / "to-fifo").symlink_to("fifo")
    reader = os.open(tmp_path / "fifo", os.O_RDONLY | os.O_NONBLOCK)
    try:
        outcome = run(
            tmp_path,
            BASH,
            library_refusal(),
            bad="-1",
            STEWARDSHIP_OPS_LOG=str(tmp_path / log),
        )
        assert os.read(reader, 4096) == b""
    finally:
        os.close(reader)
    assert outcome.result.returncode == 0
    assert len(outcome.refusals) == 1
    assert outcome.kills == []
    assert (tmp_path / "fifo").is_fifo() and (tmp_path / "directory").is_dir()


def test_a_log_that_is_a_link_to_a_file_is_written(tmp_path):
    """As for a timeout's record: to a file, or to one not there yet."""
    (tmp_path / "real").touch()
    for target in ("real", "absent"):
        (tmp_path / f"to-{target}").symlink_to(target)
        log = str(tmp_path / f"to-{target}")
        body = library_refusal()
        outcome = run(tmp_path, BASH, body, bad="-1", STEWARDSHIP_OPS_LOG=log)
        assert (tmp_path / target).read_text().splitlines() == outcome.refusals


def test_a_log_write_that_is_fatal_ends_only_itself(tmp_path):
    """The write runs in a subshell: past a file size limit the system ends
    whoever writes, and the caller goes on. (The limit is on files, so here
    standard error is a pipe, with room for what is said.)"""
    body = library_refusal().replace(
        "ops_refused_pid ", "ulimit -f 0\nops_refused_pid "
    )
    body += "true\n"
    reader, writer = os.pipe()
    os.set_blocking(reader, False)
    try:
        outcome = run(tmp_path, BASH, body, bad="-1", stderr=writer)
        said = os.read(reader, 65536).decode()
    finally:
        os.close(reader)
        os.close(writer)
    assert outcome.result.returncode == 0
    assert said.count(REFUSED) == 1
    assert (tmp_path / "log" / "ops.log").read_bytes() == b""


def test_the_library_report_is_never_on_standard_output(tmp_path):
    """Inside $(...) the captured output is untouched (a caller that captures
    standard error as well gets the line; the log has it either way)."""
    body = library_refusal().replace(
        'ops_refused_pid "$BAD" "a test"\n',
        '[ -z "$(ops_refused_pid "$BAD" "a test")" ]\n',
    )
    outcome = run(tmp_path, BASH, body, bad="1 2")
    assert outcome.result.returncode == 0
    assert len(outcome.refusals) == 1
    body = body.replace('[ -z "$(', '[ -n "$(').replace('")" ]', '" 2>&1)" ]')
    (tmp_path / "log" / "ops.log").unlink()
    outcome = run(tmp_path, BASH, body, bad="1 2")
    assert outcome.result.returncode == 0
    assert outcome.refusals == []
    assert (tmp_path / "log" / "ops.log").read_text().count(REFUSED) == 1


# The two scripts run inside a container, with a directory standing in for
# its /proc (so also on a Mac).


def conversion(tmp_path):
    """pk-restore's stop_conversion, as the container's sh would get it.

    The script it would send is written to a file, then run in this stubbed
    shell with the positional parameters it would get (`sh -c SCRIPT sh
    STORE`), its /proc being a directory of the test's.
    """
    store = tmp_path / "store"
    assert "'" not in str(store)
    text = function(RESTORE, "stop_conversion").replace("/proc", f"{tmp_path}/proc")
    body = function(RESTORE, "is_pid") + function(RESTORE, "refused_line") + text
    body += (
        'limited() { printf \'%s\' "${@: -3:1}" >"$CHILDREN/sent"\n'
        '    printf \'%s\\n\' "${@: -2}" >"$CHILDREN/sent-args"; }\n'
        f"STORE_INSIDE='{store}' LIMIT_QUERY=1 pg=(docker)\n"
        "stop_conversion\n"
    )
    run(tmp_path, BASH, body)
    sent = (tmp_path / "children" / "sent").read_text()
    assert sent.count("is_pid") == 2 and sent.count("refused_line") == 2
    # The script names no path: the store comes in as $1 (PS-R-001,
    # proposed, #2670).
    assert str(store) not in sent
    zero, directory = (tmp_path / "children" / "sent-args").read_text().splitlines()
    assert (zero, directory) == ("sh", str(store))
    return f"set -- '{directory}'\n" + sent


# Marks, as pk-restore makes them: 32 lowercase hexadecimal digits.
MARK, OTHER_MARK = "0123456789abcdef" * 2, "fedcba9876543210" * 2


def recorded(tmp_path, **marks):
    """The store, with a convert.mark (text or bytes) per directory name."""
    for name, content in marks.items():
        directory = tmp_path / "store" / f"pk-restore-{name}"
        directory.mkdir(parents=True)
        raw = content if isinstance(content, bytes) else content.encode()
        (directory / "convert.mark").write_bytes(raw)
    return tmp_path / "store"


def process(tmp_path, pid, **files):
    """A process in the /proc stand-in, with these files (or none). The
    stand-in counts as a /proc once it has a process 1."""
    directory = tmp_path / "proc" / pid
    directory.mkdir(parents=True)
    for name, content in files.items():
        (directory / name).write_bytes(content)


def marked(mark):
    """An environment that holds the conversion mark ``mark``."""
    return b"HOME=/x\0PK_RESTORE_RUN=" + mark.encode() + b"\0PATH=/bin\0"


def not_a_mark(tmp_path, name):
    """The line that reports the mark file of ``name`` was not a mark."""
    return (
        f"not a conversion mark, from {tmp_path}/store/pk-restore-{name}/"
        "convert.mark in the postgres container; not stopped: a process may "
        "have been left running"
    )


@pytest.mark.parametrize("shell", SH)
def test_only_the_marked_conversion_is_stopped(tmp_path, shell):
    """The exact line PK_RESTORE_RUN=MARK in its environment, nothing else: a
    pg_restore without it, a longer or prefixed line, or another run's mark
    that is not recorded, is left alone, silently (PS-R-011, proposed,
    #2670). No process ID is read from any file."""
    recorded(tmp_path, a=MARK)
    process(tmp_path, "1")
    process(tmp_path, A, environ=marked(MARK), cmdline=b"pg_restore\0")
    process(tmp_path, B, environ=b"PATH=/bin\0", cmdline=b"pg_restore\0")
    process(tmp_path, C, environ=marked(MARK + "0"))
    process(tmp_path, D, environ=b"XPK_RESTORE_RUN=" + MARK.encode() + b"\0")
    process(tmp_path, E, environ=marked(OTHER_MARK), cmdline=b"pg_restore\0")
    process(tmp_path, F)
    outcome = run(tmp_path, shell, conversion(tmp_path))
    assert outcome.result.returncode == 0
    assert outcome.kills == [f"kill {A}"]
    assert outcome.result.stderr == ""


@pytest.mark.parametrize("shell", SH)
def test_each_recorded_mark_is_stopped(tmp_path, shell):
    """Every run's mark in the store, and every process that carries one."""
    recorded(tmp_path, a=MARK, b=OTHER_MARK, c="")
    process(tmp_path, "1")
    process(tmp_path, A, environ=marked(MARK))
    process(tmp_path, B, environ=marked(OTHER_MARK))
    process(tmp_path, C, environ=marked(MARK))
    outcome = run(tmp_path, shell, conversion(tmp_path))
    assert outcome.result.returncode == 0 and outcome.result.stderr == ""
    assert sorted(outcome.kills) == sorted(f"kill {pid}" for pid in (A, B, C))


# Each is near OTHER_MARK, never MARK, which the good file holds.
BAD_MARKS = {
    "upper case": OTHER_MARK.upper(),
    "short": OTHER_MARK[:-1],
    "long": OTHER_MARK + "a",
    "newline": OTHER_MARK + "\n",
    "space": " " + OTHER_MARK,
    "not hexadecimal": "g" * 32,
    "glob": "*" * 32,
    "NUL": OTHER_MARK[:16] + "\0" + OTHER_MARK[16:],
    "a process ID": A,
}


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("bad", BAD_MARKS.values(), ids=BAD_MARKS.keys())
def test_a_bad_mark_is_reported_and_skipped(tmp_path, shell, bad):
    """Reported without its bytes, never searched for, even where a process
    carries it; another run's mark is still stopped."""
    recorded(tmp_path, a=bad, b=MARK)
    process(tmp_path, "1")
    process(tmp_path, A, environ=marked(bad.replace("\0", "")))
    process(tmp_path, B, environ=marked(MARK))
    outcome = run(tmp_path, shell, conversion(tmp_path))
    assert outcome.result.returncode == 0
    assert outcome.kills == [f"kill {B}"]
    assert outcome.result.stderr.splitlines() == [not_a_mark(tmp_path, "a")]


@pytest.mark.parametrize("shell", SH)
def test_a_marked_process_s_number_is_still_checked(tmp_path, shell):
    """A /proc entry that is no process ID is refused and reported (the
    stand-in's names: a real /proc has only numbers), the rest stopped."""
    recorded(tmp_path, a=MARK)
    for pid in ("1", "12x", A):
        process(tmp_path, pid, environ=marked(MARK))
    outcome = run(tmp_path, shell, conversion(tmp_path))
    assert outcome.kills == [f"kill {A}"]
    # The source names /proc, here the directory that stands in for it.
    source = f"{tmp_path}/proc in the postgres container"
    assert_refused(outcome, ("1", source), ("12x", source))


@pytest.mark.parametrize("shell", SH)
def test_a_mark_that_cannot_be_read_is_skipped(tmp_path, shell):
    """It goes on to the next one, and nothing is signalled for it."""
    recorded(tmp_path, b=MARK)
    (tmp_path / "store" / "pk-restore-a" / "convert.mark").mkdir(parents=True)
    (tmp_path / "store" / "pk-restore-a" / "convert.mark" / "x").touch()
    process(tmp_path, "1")
    process(tmp_path, B, environ=marked(MARK))
    outcome = run(tmp_path, shell, conversion(tmp_path))
    assert outcome.result.returncode == 0
    assert outcome.kills == [f"kill {B}"]
    assert outcome.refusals == []


@pytest.mark.parametrize("shell", SH)
def test_without_proc_nothing_is_signalled(tmp_path, shell):
    """A conversion that cannot be looked for is reported, not signalled."""
    recorded(tmp_path, a=MARK, b="-1\n", c="")
    outcome = run(tmp_path, shell, conversion(tmp_path))
    assert outcome.kills == []
    assert outcome.result.stderr.splitlines() == [
        f"cannot look for the conversion marked in {tmp_path}/store/pk-restore-a/"
        f"convert.mark in the postgres container (no {tmp_path}/proc); not "
        "stopped: a process may have been left running",
        not_a_mark(tmp_path, "b"),
    ]


def test_the_conversion_carries_the_mark_it_records():
    """pg_restore starts with the mark in its environment, written first to
    the convert.mark stop_conversion reads (PS-R-011, proposed, #2670)."""
    [start] = [x for x in code(RESTORE) if "pg_restore --file=" in x and "env" in x]
    assert (
        """sh -c 'printf %s "$2" >"$1/convert.mark" && exec env """
        """"PK_RESTORE_RUN=$2" pg_restore --file="$1/restore.sql" -- """
        """"$1/restore.pgdump"' sh "$inside" "$mark" </dev/null ||"""
    ) in start
    assert "mark=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \\n')" in code(RESTORE)
    assert "[[ $mark =~ ^[0-9a-f]{32}$ ]] || " in "\n".join(code(RESTORE))
    assert "convert.pid" not in RESTORE


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize(
    "names,kills,status",
    [
        ([A], [A], 0),
        (["1", A], [A], 0),
        ([A, "12x"], [A], 0),
        # Refused after one was signalled (99x sorts after A): still 0.
        ([A, "99x"], [A], 0),
        (["1"], [], 4),
        (["12x"], [], 4),
        (["1SECRET"], [], 4),
        ([], [], 3),
    ],
)
def test_stopping_a_watch_signals_only_process_ids(
    tmp_path, shell, names, kills, status
):
    """Exit 0 when one was signalled, else 4 when any was refused, else 3."""
    for name in (*names, B):
        token = b"other" if name == B else b"token"
        process(tmp_path, name, environ=b"A=1\0PK_ADMIN_RUN=" + token + b"\0")
    body = "set -- token\n" + stop_watch().replace("/proc/", f"{tmp_path}/proc/")
    outcome = run(tmp_path, shell, body)
    assert outcome.result.returncode == status
    assert outcome.kills == [f"kill -INT {pid}" for pid in kills]
    refused = [name for name in names if name != A]
    assert len(outcome.refusals) == len(refused)
    # The source names /proc whichever directory stands in for it here.
    for said, name in zip(outcome.refusals, refused, strict=True):
        assert line(name, "/proc in the web container").fullmatch(said)


@pytest.mark.parametrize("shell", SH)
def test_a_watch_that_could_not_be_signalled_and_a_refused_one(tmp_path, shell):
    """Exit 4: any refusal, though the other was a process ID; 3 without one."""
    for names, status in (([A], 3), ([A, "12x"], 4)):
        shutil.rmtree(tmp_path / "proc", ignore_errors=True)
        for name in names:
            process(tmp_path, name, environ=b"PK_ADMIN_RUN=token\0")
        body = "set -- token\n" + stop_watch().replace("/proc/", f"{tmp_path}/proc/")
        # The stub that records, failing as kill does when a process is gone.
        outcome = run(
            tmp_path,
            shell,
            body.replace("kill -INT", "recording_kill -INT").replace(
                "found=3\n",
                'found=3\nrecording_kill() { kill "$@"; return 1; }\n',
            ),
        )
        assert outcome.result.returncode == status
        assert f"kill -INT {A}" in outcome.kills


def test_the_watch_line_the_handler_looks_for_is_the_real_one(tmp_path):
    """WATCH_REFUSED, shown by the handler, is what STOP_WATCH prints."""
    process(tmp_path, "12x", environ=b"PK_ADMIN_RUN=token\0")
    body = "set -- token\n" + stop_watch().replace("/proc/", f"{tmp_path}/proc/")
    assert run(tmp_path, BASH, body).result.stderr == WATCH_REFUSED + "\n"


# lib.sh's own calls (#2671 step 5): ops_limited starts each as a job of the
# script's shell, in a process group of its own, and that shell stops it
# itself. Here `jobs -rp` answers from $CHILDREN/running (JOB in it stands for
# the job just started), `kill` takes a job off that list (unless
# $CHILDREN/stubborn exists, for every signal but KILL; CONT never), and
# fails a group signal when $CHILDREN/no-group exists; `sleep` moves $SECONDS
# on by one. $SECONDS is unset first, which makes it a plain variable for the
# rest of the shell, so real time never adds to the stub's count (#2851).
# Besides the stub's sed, the only processes started are the shell's own
# subshells, such as the pipeline that reads the job list.
LIB_STUBS = """
unset SECONDS; SECONDS=0
jobs() {
    [ "${1-}" = -rp ] && [ -f "$CHILDREN/running" ] || return 0
    sed "s/JOB/${OPS_JOB:-none}/" "$CHILDREN/running"
}
kill() {
    printf 'kill %s\\n' "$*" >>"$CALLS"
    [ -f "$CHILDREN/no-group" ] && [ "$3" = -- ] && return 1
    if [ "$2" = KILL ] || { [ "$2" != CONT ] && [ ! -f "$CHILDREN/stubborn" ]; }; then
        : >"$CHILDREN/running"
    fi
    return 0
}
wait() { printf 'wait %s\\n' "$*" >>"$CALLS"; }
sleep() { printf 'sleep %s\\n' "$*" >>"$CALLS"; SECONDS=$((SECONDS + 1)); }
OPS_TIMEOUT_STATUS=3 OPS_GRACE_SECONDS=5 OPS_NESTED_GRACE_SECONDS=15
OPS_JOB="" OPS_WHAT="" OPS_CAPTURE="" OPS_STOPPED="" OPS_LOOKUP=""
"""
LIB_FUNCTIONS = (
    "is_pid",
    "refused_line",
    "ops_refused_pid",
    "ops_keep_line",
    "ops_log",
    "ops_exit",
    "ops_record_timeout",
    "ops_interrupted",
    "ops_traps",
    "ops_job_running",
    "ops_line_is",
    "ops_signal_job",
    "ops_stop_job",
    "ops_start",
    "ops_limited",
    "ops_job",
    "ops_lookup",
    "ops_keep_stopped",
)


def library_jobs(tmp_path, body, running="", *flags, **env):
    """Run ``body`` with lib.sh's job functions under LIB_STUBS."""
    directory = tmp_path / "children"
    directory.mkdir(exist_ok=True)
    (directory / "running").write_text(running)
    for flag in flags:
        (directory / flag).touch()
    text = "set -euo pipefail\n"
    text += "".join(function(LIB, name) for name in LIB_FUNCTIONS)
    return run(tmp_path, BASH, text + body, stubs=LIB_STUBS, **env)


def test_a_running_job_is_sent_term_to_its_group_then_waited_for(tmp_path):
    """One that ends on TERM gets no CONT and no KILL (PS-R-013, PS-R-015)."""
    outcome = library_jobs(tmp_path, f"OPS_JOB={A}\nops_stop_job\n", f"{A}\n")
    assert outcome.result.returncode == 0, outcome.result.stderr
    assert outcome.kills == [f"kill -s TERM -- -{A}"]
    assert outcome.calls[-1] == f"wait {A}"
    assert outcome.result.stderr == ""


def test_a_library_job_that_ignores_term_gets_kill_after_the_grace(tmp_path):
    """TERM and CONT, five seconds, then KILL to the group (PS-R-013)."""
    body = f"OPS_JOB={A} OPS_WHAT='a test call'\nops_stop_job\n"
    outcome = library_jobs(tmp_path, body, f"{A}\n", "stubborn")
    assert outcome.kills == [
        f"kill -s TERM -- -{A}",
        f"kill -s CONT -- -{A}",
        f"kill -s KILL -- -{A}",
    ]
    assert outcome.calls.count("sleep 0.1") == 50
    assert outcome.calls[-1] == f"wait {A}"
    # Kept like a timeout's record: on stderr and in the log, with the time
    # since TERM (each stub sleep moves $SECONDS on by one).
    kept = "a test call did not end within 5s of TERM; sent KILL, elapsed 50 s"
    assert kept in outcome.result.stderr
    (logged,) = (tmp_path / "log" / "ops.log").read_text().splitlines()
    assert re.fullmatch(STAMP + re.escape(kept), logged)


def test_a_failed_job_list_is_read_again_not_taken_as_ended(tmp_path):
    """A second Ctrl-C can end the pipeline that reads `jobs -rp` (its
    processes start with INT at their default), cutting the list short.
    That is read again, never taken as "not running": the stop still sends
    TERM, the grace runs its full 5 s, and KILL follows. Here every other
    listing fails."""
    body = (
        "jobs() {\n"
        '    if [ -s "$CHILDREN/failed" ]; then\n'
        '        : >"$CHILDREN/failed"\n'
        '        sed "s/JOB/${OPS_JOB:-none}/" "$CHILDREN/running"\n'
        "    else\n"
        '        echo x >"$CHILDREN/failed"\n'
        "        return 130\n"
        "    fi\n"
        "}\n"
        f"OPS_JOB={A} OPS_WHAT='a test call'\nops_stop_job\n"
    )
    outcome = library_jobs(tmp_path, body, f"{A}\n", "stubborn")
    assert outcome.result.returncode == 0, outcome.result.stderr
    assert outcome.kills == [
        f"kill -s TERM -- -{A}",
        f"kill -s CONT -- -{A}",
        f"kill -s KILL -- -{A}",
    ]
    assert outcome.calls.count("sleep 0.1") == 50
    assert outcome.calls[-1] == f"wait {A}"


def test_a_job_without_a_group_of_its_own_is_signalled_alone(tmp_path):
    """No other group can carry the PID of an unreaped job (PS-R-008)."""
    outcome = library_jobs(
        tmp_path, f"OPS_JOB={A}\nops_stop_job\n", f"{A}\n", "no-group"
    )
    assert outcome.kills == [f"kill -s TERM -- -{A}", f"kill -s TERM {A}"]


@pytest.mark.parametrize("listed", ["", f"{A}0\n9{A}\n", f" {A}\n", f"{A} \n"])
def test_a_job_that_is_not_running_is_never_signalled(tmp_path, listed):
    """Only one whole line of `jobs -rp` counts; a job that ended was reaped
    (PS-R-009), so neither it nor its group is signalled or waited for."""
    outcome = library_jobs(
        tmp_path, f'OPS_JOB={A}\nops_stop_job\n[ -z "$OPS_JOB" ]\n', listed
    )
    assert outcome.result.returncode == 0, outcome.result.stderr
    assert outcome.calls == []


@bad_values
def test_a_bad_job_value_is_never_signalled(tmp_path, bad):
    """Even listed as running, a value that is not a process ID (PS-R-007)."""
    body = (
        'printf \'%s\\n\' "$BAD" >"$CHILDREN/running"\n'
        "OPS_JOB=$BAD\nops_signal_job TERM\n"
    )
    outcome = library_jobs(tmp_path, body, bad=bad)
    assert outcome.result.returncode == 0, outcome.result.stderr
    assert outcome.kills == []


@bad_values
def test_a_bad_job_value_is_reported_and_never_stopped(tmp_path, bad):
    """ops_stop_job reports it once, on stderr and in the log, and neither
    signals nor waits for it, even listed as running (PS-R-007)."""
    body = (
        'printf \'%s\\n\' "$BAD" >"$CHILDREN/running"\n'
        'OPS_JOB=$BAD\nops_stop_job\n[ -z "$OPS_JOB" ]\n'
    )
    outcome = library_jobs(tmp_path, body, bad=bad)
    assert outcome.calls == []
    said = outcome.refusals
    prefix = re.match(STAMP, said[0]).group(0)
    source = "the call being stopped (OPS_JOB)"
    assert_refused(outcome, (bad, source), prefix=prefix)
    assert (tmp_path / "log" / "ops.log").read_text().splitlines() == said


def test_a_job_call_gets_the_longer_grace(tmp_path):
    """ops_job's call stops calls of its own on TERM (release_evidence.py,
    ci-watch.sh), so a signal during its wait gives it 15 s, not 5, before
    KILL (PS-R-013). Here the stub wait takes the signal the first time."""
    body = (
        "wait() {\n"
        '    printf \'wait %s\\n\' "$*" >>"$CALLS"\n'
        '    [ -f "$CHILDREN/signalled" ] && return 0\n'
        '    : >"$CHILDREN/signalled"\n'
        "    ops_interrupted TERM 15\n"
        "}\n"
        'ops_job "a test tool" :\n'
    )
    outcome = library_jobs(tmp_path, body, "JOB\n", "stubborn")
    assert outcome.result.returncode == 143
    assert outcome.calls.count("sleep 0.1") == 150
    assert [k.split()[2] for k in outcome.kills] == ["TERM", "CONT", "KILL"]
    assert "a test tool did not end within 15s of TERM; sent KILL" in (
        outcome.result.stderr
    )


# Stand-ins for ops_lookup's file and for its job: a lookup that writes to
# its standard error and names the calls in $STOPPED, one per word, as the
# ones it stopped, then ends as $ENDS says.
LOOKUP_STUBS = """
mktemp() { : >"$CHILDREN/stopped"; echo "$CHILDREN/stopped"; }
ops_job() {
    echo "the lookup's own line" >&2
    for call in $STOPPED; do
        echo "git $call (limit 30 s, elapsed 30 s)" >>"$RELEASE_EVIDENCE_STOPPED"
    done
    $ENDS
}
"""


def lookup(tmp_path, stopped, ends, stubs="", **env):
    """ops_lookup's run under LOOKUP_STUBS: (exit status, stderr's lines
    after the lookup's own, the log's lines)."""
    body = LOOKUP_STUBS + stubs + 'ops_lookup "the lookup" a-call\n'
    outcome = library_jobs(tmp_path, body, STOPPED=stopped, ENDS=ends, **env)
    own, *said = outcome.result.stderr.splitlines()
    assert own == "the lookup's own line"
    assert not (tmp_path / "children" / "stopped").exists()
    log = tmp_path / "log" / "ops.log"
    kept = log.read_text().splitlines() if log.exists() else []
    return outcome.result.returncode, said, kept


@pytest.mark.parametrize(
    ("status", "last"),
    [
        (0, "which went on"),
        (1, "which went on"),
        (3, "which gave up"),
        (137, "which was itself stopped (status 137)"),
    ],
)
def test_each_call_a_lookup_stopped_is_recorded(tmp_path, status, last):
    """One line per stopped call, on stderr and in the log, with whether the
    lookup went on; its exit status is unchanged, also under set -e
    (PS-R-014, #3478)."""
    code, said, kept = lookup(tmp_path, "one two", f"return {status}")
    assert code == status
    assert said == kept
    for record, name, outcome in zip(
        kept, ("one", "two"), ("which went on", last), strict=True
    ):
        text = f"timed out in the lookup, {outcome}: git {name} (limit 30 s, elapsed "
        assert re.fullmatch(STAMP + re.escape(f"{text}30 s)"), record)


@pytest.mark.parametrize("status", [0, 1, 3])
def test_a_lookup_that_stopped_nothing_records_nothing(tmp_path, status):
    """Its status is its own, and nothing is added to its output."""
    assert lookup(tmp_path, "", f"return {status}") == (status, [], [])


@pytest.mark.parametrize("status", [0, 3])
def test_a_lookup_record_that_cannot_be_kept_changes_nothing(tmp_path, status):
    """An unwritable log leaves the line on stderr; without a file to name
    the calls in, the lookup's own output has them (PS-R-014)."""
    ends = f"return {status}"
    log = str(tmp_path)
    code, said, _ = lookup(tmp_path, "one", ends, STEWARDSHIP_OPS_LOG=log)
    assert (code, len(said)) == (status, 1)
    stubs = "mktemp() { return 1; }\n"
    assert lookup(tmp_path, "", ends, stubs) == (status, [], [])


def test_a_signal_during_a_lookup_still_records_what_it_stopped(tmp_path):
    """The trap ends the script from inside the wait (PS-R-016); the calls
    stopped before that are recorded first."""
    code, said, kept = lookup(tmp_path, "one", "ops_interrupted TERM 15")
    assert code == 143
    assert said[0].endswith("SIGTERM received")
    (record,) = kept
    assert said[1:] == kept
    assert "the lookup, which was itself stopped (status 143): git one (" in record


def test_a_signal_stops_the_job_and_exits_128_plus_its_number(tmp_path):
    """The trap stops the call, then exits 143 for TERM (PS-R-016)."""
    body = f"OPS_JOB={A} OPS_WHAT='a test call'\nops_interrupted TERM 15\n"
    outcome = library_jobs(tmp_path, body, f"{A}\n")
    assert outcome.result.returncode == 143
    assert outcome.kills == [f"kill -s TERM -- -{A}"]
    assert "SIGTERM received; stopping a test call" in outcome.result.stderr


@pytest.mark.parametrize("returns", [False, True])
def test_a_call_past_its_limit_is_recorded_then_stopped(tmp_path, returns):
    """The record first (what, limit, elapsed), then TERM to the job's group;
    exit 3, or return 3 with OPS_TIMEOUT_RETURNS=1 (PS-R-013, PS-R-014)."""
    call = "OPS_TIMEOUT_RETURNS=1 " if returns else ""
    body = f'{call}ops_limited 2 "a test call" : || exit "$?"\necho "not reached" >&2\n'
    outcome = library_jobs(tmp_path, body, "JOB\n")
    assert outcome.result.returncode == 3
    (term,) = outcome.kills
    assert re.fullmatch(r"kill -s TERM -- -[1-9][0-9]*", term)
    record = (tmp_path / "log" / "ops.log").read_text()
    assert re.fullmatch(
        rf"{STAMP}timed out waiting for a test call: limit 2 s, elapsed 3 s\n", record
    )
    assert "not reached" not in outcome.result.stderr
    # Recorded before the stop: the record's line comes before the wait.
    assert outcome.calls[-1] == f"wait {term.rsplit('-', 1)[1]}"


def test_a_call_that_ends_in_time_is_only_waited_for(tmp_path):
    """No signal, and the call's own status (here the stub wait's 0)."""
    outcome = library_jobs(
        tmp_path, 'ops_limited 2 "a test call" :\n[ -z "$OPS_JOB" ]\n'
    )
    assert outcome.result.returncode == 0, outcome.result.stderr
    assert outcome.kills == []
    assert [c.split()[0] for c in outcome.calls] == ["wait"]
