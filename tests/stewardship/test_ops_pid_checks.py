"""Every PID the operator tools pass to ``kill`` is checked first (#2562).

A value that is not a process ID (``-1`` means every process of the user) must
never reach ``kill``. These tests never run a whole script: they cut functions
out of the script text and run them in a shell where ``kill`` and ``pgrep`` are
functions that record their arguments and ``docker`` is one that fails. Three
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
walked, the copies of the check being identical, and the list of every kill.
The host tools, ``tools/stewardship-*.sh``, are only scanned: each of their
kills is on a list of its own, and an unchecked PID is set only from ``$!``
(#2564).
"""

import ast
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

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
TOOLS = ["basename", "cat", "cp", "date", "dirname", "grep", "mkdir", "rm", "sed", "tr"]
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
A, B, C, D, E = (str(900000000 + n) for n in range(1, 6))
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

# kill and pgrep record what they are asked. pgrep answers from the directory
# $CHILDREN, a file per parent (SELF in it is the shell's own $$), and stops
# answering after 40 calls, so a walk that loops still ends by itself.
STUBS = (
    CPU_LIMIT
    + """
kill() { printf 'kill %s\\n' "$*" >>"$CALLS"; }
pgrep() {
    printf 'pgrep %s\\n' "$*" >>"$CALLS"
    [ "$(grep -c '^pgrep' "$CALLS")" -le 40 ] || return 1
    [ -f "$CHILDREN/$2" ] || return 1
    sed "s/SELF/$$/" "$CHILDREN/$2"
}
sleep() { :; }
wait() { :; }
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


def code(text):
    """A script's lines: continued ones joined, without indentation, blank
    lines and comment lines (a comment line is never continued)."""
    text = "\n".join(x for x in text.split("\n") if not x.lstrip().startswith("#"))
    text = re.sub(r"\\\n\s*", "", text)
    return [x.strip() for x in text.splitlines() if x.strip()]


# Every kill in the directory's shell files, on a list that must be kept by
# hand: a new or changed one fails every test here until it is looked at. A
# file not named has none. `kill "$1"` is stop_tree's; the others not in
# DIRECT are tested below.
KILLS = {
    "lib.sh": [
        'kill -TERM "$pid"',
        'trap \'kill -TERM "$pid" "$watcher" 2>/dev/null; ops_stop_sleep "$flag"; '
        'rm -f "$flag"; exit 130\' INT TERM',
        'kill "$watcher" 2>/dev/null || true',
        'kill "$sleeper" 2>/dev/null || true',
    ],
    "pk-admin": [
        'kill "$1" 2>/dev/null || :',
        'kill "$key_reader" 2>/dev/null || :',
        'kill -INT "$pid" 2>/dev/null && found=0',
        'kill "$running" 2>/dev/null || :',
        'kill "$writer" 2>/dev/null || :',
    ],
    "pk-restore": [
        'kill "$1" 2>/dev/null || :',
        'kill \\"\\$p\\" 2>/dev/null || true',
    ],
}
CHILD = 'stop_tree "${1%%"$NEWLINE"*}" "pgrep\'s list of process $2\'s children"'
PGREPS = {
    "pk-admin": [
        'set -- "$(pgrep -P "$1" 2>/dev/null)" "$1"',
        CHILD,
        "command -v pgrep >/dev/null 2>&1 || "
        'refuse "export fetch needs pgrep (procps)"',
        'if [ -n "$token" ] && [ "$documents" = output ] '
        "&& command -v pgrep >/dev/null 2>&1 "
        "&& setsid -w true </dev/null >/dev/null 2>&1; then",
    ],
    "pk-restore": ['set -- "$(pgrep -P "$1" 2>/dev/null)" "$1"', CHILD],
}
# Variables passed to kill unchecked: set only straight from $! (or emptied).
DIRECT = {"lib.sh": ["pid", "watcher"], "pk-admin": ["running", "writer"]}
# The host tools beside the directory, tools/stewardship-*.sh, held to the
# same list (#2564). Only the upgrade's host half kills: the one-off client
# it started itself (from $!), and that one-off's container by name.
HOST_TOOLS = ROOT / "tools"
HOST_KILLS = {
    "stewardship-upgrade-host.sh": [
        '[ -z "$oneoff_pid" ] || kill "$oneoff_pid" 2>/dev/null || true',
        'docker kill "$name" >/dev/null 2>&1 || true',
    ],
}
HOST_DIRECT = {"stewardship-upgrade-host.sh": ["oneoff_pid"]}
OTHER_WAYS = re.compile(
    r"\b(pkill|killall|pidof|fuser|xargs|eval)\b|(?<![\w,])jobs\s+-"
)


def shell_files(directory=OPS):
    """Every shell file in the directory, by name; a file of any other kind
    (a binary one included) is passed over."""
    found = {}
    for path in sorted(directory.iterdir()):
        text = path.read_text(errors="replace") if path.is_file() else ""
        shebang = re.match(r"#!.*[/\s](ba|da|k|z|a)?sh(\s|$)", text)
        if path.suffix == ".sh" or shebang:
            found[path.name] = text
    return found


def check_kills(name, text, known=KILLS, pgrep=PGREPS):
    """Each kill is on the list, and so is each way of finding processes."""
    lines = code(text)
    kills = [x for x in lines if re.search(r"(?<![\w-])kill(?![\w-])", x)]
    assert kills == known.get(name, []), name
    pgreps = [x for x in lines if re.search(r"\bpgrep\b", x)]
    assert pgreps == pgrep.get(name, []), name
    assert [x for x in lines if OTHER_WAYS.search(x)] == [], name


def check_direct(name, text, variable):
    """Every assignment of an unchecked variable is `$!`, or empties it."""
    lines = code(text)
    assignment = rf"(?<![\w-]){variable}((?:\[[^]]*\])?[+:]?=)(\S*)"
    found = {pair for x in lines for pair in re.findall(assignment, x)}
    assert ("=", "$!") in found, (name, variable)
    assert found <= {("=", "$!"), ("=", '""')}, (name, variable)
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
    for name, variables in DIRECT.items():
        for variable in variables:
            check_direct(name, files[name], variable)
    hosts = {
        path.name: path.read_text()
        for path in sorted(HOST_TOOLS.glob("stewardship-*.sh"))
    }
    assert set(HOST_KILLS) <= set(hosts) and len(hosts) > len(HOST_KILLS)
    for name, text in hosts.items():
        check_kills(name, text, HOST_KILLS, {})
    for name, variables in HOST_DIRECT.items():
        for variable in variables:
            check_direct(name, hosts[name], variable)


# The known ways to reach a program or a builtin around the stub functions (a
# shell of any name, or $BASH, $SHELL or $0, included). The allowed texts name
# a shell only as arguments of a stub (docker, `limited`), or $0 as a name to
# print; a printf's fixed text is not code.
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
    '$(basename "$0")',
)


def around(text):
    """The lines of ``text`` that could reach a real kill."""
    found = []
    for x in code(text):
        for allowed in ALLOWED:
            x = x.replace(allowed, "")
        x = re.sub(r"\bprintf '[^']*'", "printf ''", x)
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
        self.refusals = [x for x in result.stderr.splitlines() if REFUSED in x]


def run(tmp_path, shell, body, *, bad="", children=None, stderr=None, **env):
    """Run ``body`` under the stubs; its stdout must stay empty."""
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
        STUBS + body,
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
    return Run(result, calls.read_text().splitlines() if calls.exists() else [])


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
        *("ast", "os", "re", "shutil", "subprocess", "time", "Path", "pytest")
    }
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
    ],
)
@pytest.mark.parametrize("name", ["lib.sh", "pk-restore", "ci-watch.sh", "pk-inspect"])
def test_a_kill_not_on_the_list_is_found(name, addition):
    """In any shell file of the directory, the named and the others."""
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
    """The functions that stop a process tree, under the script's options."""
    text = TEXTS[name]
    options = "set -eu\n" if name == "pk-admin" else "set -euo pipefail\n"
    return options + function(text, "refused_pid") + block(text)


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
    """Children first, in pgrep's order, then the process itself."""
    children = {A: f"{B}\n{C}\n", B: f"{D}\n", C: f"{E}\n"}
    body = walker(name) + f"stop_tree {A} here\n"
    outcome = run(tmp_path, shell, body, children=children)
    assert outcome.result.returncode == 0
    assert outcome.kills == [f"kill {pid}" for pid in (D, B, E, C, A)]
    assert outcome.result.stderr == ""


@walkers
@pytest.mark.parametrize(
    "bad",
    [*BAD.values(), "", "\n", f"{A}\n{B}"],
    ids=[*BAD, "empty", "newline", "two lines"],
)
def test_a_bad_process_is_never_walked_or_stopped(tmp_path, name, shell, bad):
    """stop_tree checks its own argument, one value: no pgrep, no kill, one line."""
    body = walker(name) + 'stop_tree "$BAD" "its own job"\n'
    outcome = run(tmp_path, shell, body, bad=bad)
    assert_refused(outcome, (bad, "its own job"), prefix=f"{name}: ")
    assert outcome.calls == []


@walkers
@bad_values
def test_a_bad_child_is_skipped_and_the_rest_stopped(tmp_path, name, shell, bad):
    """A bad pgrep line is refused whole, before recursing; the rest goes on.

    The line names the process whose children pgrep listed, below the top too.
    """
    body = walker(name) + f"stop_tree {A} here\n"
    children = {A: f"{B}\n{bad}\n{C}\n", C: f"{D}\n{bad}\n"}
    outcome = run(tmp_path, shell, body, children=children)
    sources = [f"pgrep's list of process {parent}'s children" for parent in (A, C)]
    assert_refused(outcome, *((bad, s) for s in sources), prefix=f"{name}: ")
    assert outcome.kills == [f"kill {pid}" for pid in (B, D, C, A)]
    walked = [c for c in outcome.calls if c.startswith("pgrep")]
    assert walked == [f"pgrep -P {pid}" for pid in (A, B, C, D)]


@walkers
def test_no_children_is_not_reported(tmp_path, name, shell):
    """An empty pgrep answer, or no pgrep at all, is normal."""
    stop = f"stop_tree {A} here\n"
    for body, children in (
        (stop, {}),
        (stop, {A: "\n\n"}),
        (f"pgrep() {{ return 127; }}\n{stop}", {}),
    ):
        (tmp_path / "calls").unlink(missing_ok=True)
        outcome = run(tmp_path, shell, walker(name) + body, children=children)
        assert outcome.result.returncode == 0
        assert outcome.kills == [f"kill {A}"]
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
            walker(name) + f"stop_tree {A} here\n",
            children={A: f"-1\n{B}\n"},
            stderr=writer,
        )
    finally:
        os.close(writer)
    assert outcome.result.returncode == 0
    assert outcome.kills == [f"kill {B}", f"kill {A}"]


@walkers
def test_a_closed_stderr_does_not_end_the_walk(tmp_path, name, shell):
    """Nor does a standard error that is closed."""
    body = walker(name) + f"stop_tree {A} here 2>&-\n"
    outcome = run(tmp_path, shell, body, children={A: f"-1\n{B}\n"})
    assert outcome.result.returncode == 0
    assert outcome.kills == [f"kill {B}", f"kill {A}"]


@walkers
def test_a_report_never_joins_captured_output(tmp_path, name, shell):
    """Inside $(...), a refusal leaves the captured text alone."""
    body = walker(name) + '[ -z "$(stop_tree -1 here)" ]\n'
    assert_refused(run(tmp_path, shell, body), ("-1", "here"), prefix=f"{name}: ")


def test_every_caller_of_stop_tree_names_a_source():
    """The five calls, each with where its PID came from."""
    calls = [
        x
        for text in (ADMIN, RESTORE)
        for x in code(text)
        if re.search(r"\bstop_tree\s", x) and "stop_tree()" not in x
    ]
    assert calls == [
        CHILD,
        'stop_tree "$download" "the download\'s own job"',
        'stop_tree "$writer" "the input writer\'s own job"',
        CHILD,
        '[ -z "$running" ] || stop_tree "$running" "the running step\'s own job"',
    ]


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
        ("        } &\n        stopper=$!\n", "        ) || :\n        stopper=job\n"),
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
        + function(ADMIN, "stop_key_reader")
        + function(ADMIN, "await")
        + handler
        + "STOP_WATCH=stop\n"
        + "".join(f"{name}={value}\n" for name, value in state.items())
        + 'if [ -f "$CHILDREN/mine" ]; then cp "$CHILDREN/mine" "$CHILDREN/$$"; fi\n'
        + f"interrupted {number}\n"
    )


@pytest.mark.parametrize("shell", SH)
@pytest.mark.parametrize("number", [129, 130, 131, 143])
@pytest.mark.parametrize("refusing", [True, False])
def test_the_admin_interrupt_stops_only_process_ids(tmp_path, shell, number, refusing):
    """Its children, the run, the writer and the key reader, as ever; the
    signal's status, whether or not anything was refused."""
    secret = "AGE-SECRET-KEY-1ABC"
    children = {"mine": f"{D}\n{B}\n", "key-reader": f"{E}\n"}
    if refusing:
        children = {
            "mine": f"0\n{D}\n{A} {B}\n-1\n{B}\n{secret}\n",
            "key-reader": f"{secret}\n",
        }
    body = admin_interrupt(number, running=B, writer=C)
    outcome = run(tmp_path, shell, body, children=children)
    assert outcome.result.returncode == number
    reader = [] if refusing else [E]
    assert outcome.kills == [f"kill {pid}" for pid in (D, B, B, C, *reader)]
    said = outcome.refusals
    if not refusing:
        assert said == []
        return
    listed = re.compile(
        r"pk-admin: not a process ID: (\S+) \(length (\d+)\), from pgrep's list of "
        r"process \d+'s children; not stopped: a process may have been left running"
    )
    assert [listed.fullmatch(x).groups() for x in said[:4]] == [
        ("0", "1"),
        (f"{A}?{B}", "19"),
        ("?1", "2"),
        ("???????????????1???", "19"),
    ]
    assert said[4:] == [
        "pk-admin: not a process ID: ???????????????1??? (length 19), from the "
        "key-reader file; not stopped: a process may have been left running"
    ]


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


@pytest.mark.parametrize("number", [2, 15, 1])
@pytest.mark.parametrize("bad", ["", "-1\n"])
def test_the_restore_interrupt_stops_only_process_ids(tmp_path, number, bad):
    """The job's tree, then the one-off; the signal's status either way."""
    body = (
        walker("pk-restore")
        + function(RESTORE, "interrupted")
        + "echo() { :; }\nstop_oneoff() { printf 'oneoff\\n' >>\"$CALLS\"; }\n"
        f"job={A} current=6\ninterrupted NAME {number}\n"
    )
    outcome = run(tmp_path, BASH, body, children={A: f"{bad}{B}\n"})
    assert outcome.result.returncode == 128 + number
    assert outcome.calls[-3:] == [f"kill {B}", f"kill {A}", "oneoff"]
    source = f"pgrep's list of process {A}'s children"
    said = [x.removeprefix("pk-restore: ") for x in outcome.refusals]
    assert len(said) == (1 if bad else 0)
    assert all(line("-1", source).fullmatch(x) for x in said)


# The PID files. Each holds one value, the whole file.

FILE_BAD = {**BAD, "two lines": f"{A}\n{B}", "late": f"\n{A}"}
bad_files = pytest.mark.parametrize("bad", FILE_BAD.values(), ids=FILE_BAD.keys())


def key_reader(content):
    """Run pk-admin's stop_key_reader on a file holding ``content``."""
    body = walker("pk-admin") + function(ADMIN, "stop_key_reader") + "work=$CHILDREN\n"
    if content is not None:
        body += 'printf \'%s\' "$BAD" >"$work/key-reader"\n'
    return body + "stop_key_reader\n"


def limit_sleep(content):
    """Run lib.sh's ops_stop_sleep on a file holding ``content``."""
    body = "set -euo pipefail\n"
    for name in ("is_pid", "refused_line", "ops_refused_pid", "ops_stop_sleep"):
        body += function(LIB, name)
    body += "flag=$CHILDREN/flag\n"
    if content is not None:
        body += 'printf \'%s\' "$BAD" >"$flag.sleep"\n'
    return body + 'ops_stop_sleep "$flag"\n[ ! -e "$flag.sleep" ]\n'


FILES = [
    *(pytest.param(key_reader, *x.values, id=f"pk-admin-{x.id}") for x in SH),
    pytest.param(limit_sleep, BASH, id="lib-bash"),
]
pid_files = pytest.mark.parametrize("reader,shell", FILES)
STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ release\.sh: "


@pid_files
@bad_files
def test_a_bad_pid_file_is_refused(tmp_path, reader, shell, bad):
    """Nothing is stopped, and the refusal is reported, in lib.sh's log too."""
    outcome = run(tmp_path, shell, reader(bad), bad=bad)
    assert outcome.kills == []
    if reader is key_reader:
        assert_refused(outcome, (bad, "the key-reader file"), prefix="pk-admin: ")
        return
    said = outcome.refusals
    prefix = re.match(STAMP, said[0]).group(0)
    source = f"{tmp_path}/children/flag.sleep"
    assert_refused(outcome, (bad, source), prefix=prefix)
    assert (tmp_path / "log" / "ops.log").read_text().splitlines() == said


# Bytes a shell variable cannot hold, or that a locale may refuse. Dropped, the
# NULs would leave a process ID.
BYTES = {
    "NUL in the middle": b"90000\x000001\n",
    "NULs only": b"\x00\x00",
    "one NUL": b"\x00",
    "NUL first": b"\x00900000001\n",
    "NUL last": b"900000001\x00",
    "NUL padding": b"900000001\n" + b"\x00" * 60,
    "not UTF-8": b"90000\xff0001\n",
    "half a character": b"900000001\xc3",
}
byte_files = pytest.mark.parametrize("raw", BYTES.values(), ids=BYTES.keys())
locales = pytest.mark.parametrize("locale", ["C", "en_US.UTF-8"])


@pid_files
@byte_files
@locales
def test_a_pid_file_of_other_bytes_is_refused(tmp_path, reader, shell, raw, locale):
    """Every byte counts, NULs included: nothing is stopped, and the one line
    has the whole length and is all that is said."""
    body = reader(None)
    children = {"key-reader": raw, "flag.sleep": raw}
    outcome = run(tmp_path, shell, body, children=children, LC_ALL=locale)
    assert outcome.kills == []
    source, prefix = "the key-reader file", "pk-admin: "
    if reader is limit_sleep:
        source = f"{tmp_path}/children/flag.sleep"
        prefix = re.match(STAMP, outcome.refusals[0]).group(0)
    assert_refused(outcome, (raw.removesuffix(b"\n"), source), prefix=prefix)
    said = outcome.result.stderr.splitlines()
    assert [x for x in said if "setlocale" not in x] == outcome.refusals


@pid_files
@pytest.mark.parametrize("content", [A, f"{A}\n"])
def test_a_good_pid_file_is_stopped(tmp_path, reader, shell, content):
    """With or without its trailing newline."""
    outcome = run(tmp_path, shell, reader(content), bad=content)
    assert outcome.result.returncode == 0
    assert outcome.kills == [f"kill {A}"]
    assert outcome.result.stderr == ""


@pid_files
def test_a_missing_or_empty_pid_file_is_silent(tmp_path, reader, shell):
    """No file, an empty one, or one that goes before it is read (or whose
    reading fails)."""
    gone = re.sub(r'\[ -s "\S+" \]', "true", reader(None))
    assert gone != reader(None)
    for body, bad in (
        (reader(None), ""),
        (gone, ""),
        (reader(""), ""),
        ("tr() { return 1; }\n" + reader(A), A),
    ):
        outcome = run(tmp_path, shell, body, bad=bad)
        assert outcome.result.returncode == 0
        assert outcome.calls == []
        assert outcome.result.stderr == ""
    assert not (tmp_path / "log").exists()


@pytest.mark.parametrize(
    "log", ["file/ops.log", "directory", "fifo", "to-fifo", "/dev/null"]
)
def test_a_log_that_is_no_file_never_holds_up_the_caller(tmp_path, log):
    """ops_stop_sleep reports on stderr, removes the file and returns 0.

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
            limit_sleep("-1"),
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
        body = limit_sleep("-1")
        outcome = run(tmp_path, BASH, body, bad="-1", STEWARDSHIP_OPS_LOG=log)
        assert (tmp_path / target).read_text().splitlines() == outcome.refusals


def test_a_log_write_that_is_fatal_ends_only_itself(tmp_path):
    """The write runs in a subshell: past a file size limit the system ends
    whoever writes, and the caller goes on. (The limit is on files, so here
    standard error is a pipe, with room for what is said.)"""
    body = limit_sleep("-1").replace(
        'ops_stop_sleep "$flag"\n', 'ulimit -f 0\nops_stop_sleep "$flag"\n'
    )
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
    assert not (tmp_path / "children" / "flag.sleep").exists()
    assert (tmp_path / "log" / "ops.log").read_bytes() == b""


def test_the_library_report_is_never_on_standard_output(tmp_path):
    """Inside $(...) the captured output is untouched (a caller that captures
    standard error as well gets the line; the log has it either way)."""
    body = limit_sleep("1 2").replace(
        'ops_stop_sleep "$flag"\n', '[ -z "$(ops_stop_sleep "$flag")" ]\n'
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
    shell, its /proc being a directory of the test's.
    """
    store = tmp_path / "store"
    text = function(RESTORE, "stop_conversion").replace("/proc", f"{tmp_path}/proc")
    body = function(RESTORE, "is_pid") + function(RESTORE, "refused_line") + text
    body += (
        'limited() { printf \'%s\' "${@: -1}" >"$CHILDREN/sent"; }\n'
        f"STORE_INSIDE={store} LIMIT_QUERY=1 pg=(docker)\n"
        "stop_conversion\n"
    )
    run(tmp_path, BASH, body)
    sent = (tmp_path / "children" / "sent").read_text()
    assert sent.count("is_pid") == 2 and sent.count("refused_line") == 2
    return sent


def recorded(tmp_path, **pids):
    """The store, with a convert.pid (text or bytes) per directory name."""
    for name, content in pids.items():
        directory = tmp_path / "store" / f"pk-restore-{name}"
        directory.mkdir(parents=True)
        raw = content if isinstance(content, bytes) else content.encode()
        (directory / "convert.pid").write_bytes(raw)
    return tmp_path / "store"


def process(tmp_path, pid, **files):
    """A process in the /proc stand-in, with these files (or none)."""
    directory = tmp_path / "proc" / pid
    directory.mkdir(parents=True)
    for name, content in files.items():
        (directory / name).write_bytes(content)


CONVERSION = "convert.pid in the postgres container"


@pytest.mark.parametrize("shell", SH)
@bad_files
def test_a_bad_recorded_conversion_is_refused(tmp_path, shell, bad):
    """It is reported and skipped; another conversion is still stopped. Even
    when the bad value's /proc directory would match, it is not signalled."""
    store = recorded(tmp_path, a="", b=f"{A}\n")
    process(tmp_path, A, cmdline=b"pg_restore\0--file=x\0")
    process(tmp_path, "1", cmdline=b"pg_restore\0")
    sent = conversion(tmp_path)
    body = f"printf '%s' \"$BAD\" >'{store}/pk-restore-a/convert.pid'\n" + sent
    outcome = run(tmp_path, shell, body, bad=bad)
    assert_refused(outcome, (bad, CONVERSION))
    assert outcome.kills == [f"kill {A}"]


@pytest.mark.parametrize("shell", SH)
@byte_files
@locales
def test_a_recorded_conversion_of_other_bytes_is_refused(tmp_path, shell, raw, locale):
    """As for the other PID files, though the process the digits would name
    is a conversion; another conversion is still stopped."""
    recorded(tmp_path, a=raw, b=f"{B}\n")
    for pid in (A, B, "1"):
        process(tmp_path, pid, cmdline=b"pg_restore\0")
    outcome = run(tmp_path, shell, conversion(tmp_path), LC_ALL=locale)
    assert_refused(outcome, (raw.removesuffix(b"\n"), CONVERSION))
    assert outcome.kills == [f"kill {B}"]
    said = outcome.result.stderr.splitlines()
    assert [x for x in said if "setlocale" not in x] == outcome.refusals


@pytest.mark.parametrize("shell", SH)
def test_a_recorded_conversion_that_cannot_be_read_is_skipped(tmp_path, shell):
    """It goes on to the next one, and nothing is signalled for it."""
    recorded(tmp_path, b=f"{B}\n")
    (tmp_path / "store" / "pk-restore-a" / "convert.pid").mkdir(parents=True)
    (tmp_path / "store" / "pk-restore-a" / "convert.pid" / "x").touch()
    for pid in (B, "1"):
        process(tmp_path, pid, cmdline=b"pg_restore\0")
    outcome = run(tmp_path, shell, conversion(tmp_path))
    assert outcome.result.returncode == 0
    assert outcome.kills == [f"kill {B}"]
    assert outcome.refusals == []


@pytest.mark.parametrize("shell", SH)
def test_only_a_conversion_is_stopped(tmp_path, shell):
    """Its command line must be pg_restore's; an ended or reused pid, and an
    empty convert.pid, are left alone, silently."""
    recorded(tmp_path, a=f"{A}\n", b=f"{B}\n", c=f"{C}\n", d="")
    process(tmp_path, A, cmdline=b"pg_restore\0")
    process(tmp_path, B, cmdline=b"postgres\0")
    process(tmp_path, "1")
    outcome = run(tmp_path, shell, conversion(tmp_path))
    assert outcome.result.returncode == 0
    assert outcome.kills == [f"kill {A}"]
    assert outcome.result.stderr == ""


@pytest.mark.parametrize("shell", SH)
def test_without_proc_nothing_is_signalled(tmp_path, shell):
    """A process that cannot be identified is reported, not signalled."""
    recorded(tmp_path, a=f"{A}\n", b="-1\n", c="")
    outcome = run(tmp_path, shell, conversion(tmp_path))
    assert_refused(outcome, ("-1", CONVERSION))
    assert outcome.kills == []
    assert outcome.result.stderr.splitlines()[0] == (
        f"cannot check process {A}, from {CONVERSION} (no {tmp_path}/proc); "
        "not stopped: a process may have been left running"
    )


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
