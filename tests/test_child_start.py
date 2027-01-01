"""A child starts with every signal at its default and an empty mask.

PS-R-003 (a known signal mask), proposed in #2638, for the shared
``parishkit.child_start.start_child`` (#2671, H10). The end-to-end cases
change signal state only inside a driver process the test starts, never in
pytest's own process (PS-R-017); nothing is signalled. The rest stub the
signal state the helper reads.
"""

import ast
import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from parishkit import child_start

# The driver stands in for a tool that inherited a bad signal state: INT and
# HUP ignored, SIGCHLD ignored, TERM and USR1 blocked. It starts a reporter
# through plain Popen (the control, which must show the leak) and through
# start_child, and prints what each reporter saw. On Linux the reporter is
# ``cat /proc/self/status``, which reads the kernel's own record; elsewhere
# it is an isolated Python that reports its mask and Python's record of
# its dispositions, less SIGPIPE and SIGXFSZ, which Python ignores itself.
DRIVER = r"""
import json, signal, subprocess, sys, threading
from parishkit.child_start import start_child

PYTHON_REPORT = '''
import json, signal
own = {signal.SIGPIPE, signal.SIGXFSZ}
print(json.dumps({
    "blocked": sorted(signal.pthread_sigmask(signal.SIG_BLOCK, ())),
    "ignored": sorted(
        n for n in signal.valid_signals()
        if n not in own and signal.getsignal(n) == signal.SIG_IGN
    ),
}))
'''


def numbers(mask):
    return sorted(n for n in range(1, 65) if int(mask, 16) >> (n - 1) & 1)


def report(start):
    if sys.platform.startswith("linux"):
        command = ["cat", "/proc/self/status"]
    else:
        command = [sys.executable, "-I", "-S", "-c", PYTHON_REPORT]
    process = start(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    output = process.communicate(timeout=60)[0].decode()
    if not sys.platform.startswith("linux"):
        return json.loads(output)
    fields = dict(line.split(":\t", 1) for line in output.splitlines())
    return {
        "blocked": numbers(fields["SigBlk"]),
        "ignored": numbers(fields["SigIgn"]),
    }


def in_thread(work):
    result = {}

    def run():
        try:
            result["value"] = work()
        except Exception as error:
            result["value"] = type(error).__name__

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(60)
    return result["value"]


for number in (signal.SIGINT, signal.SIGHUP, signal.SIGCHLD):
    signal.signal(number, signal.SIG_IGN)
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM, signal.SIGUSR1})
result = {"control": report(subprocess.Popen)}
if sys.argv[1] == "thread":
    # Off the main thread an ignored SIGCHLD cannot be reset: refused.
    result["refused"] = in_thread(lambda: report(start_child))
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    result["child"] = in_thread(lambda: report(start_child))
else:
    result["child"] = report(start_child)
    result["sigchld"] = signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL
    # With SIGCHLD back at its default the real exit status is seen.
    exit3 = [sys.executable, "-I", "-S", "-c", "raise SystemExit(3)"]
    result["status"] = start_child(exit3).wait(timeout=60)
print(json.dumps(result))
"""


def drive(mode):
    """Run the driver in ``mode`` ("main" or "thread"); return its report."""
    completed = subprocess.run(
        [sys.executable, "-c", DRIVER, mode],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


LEAKED_BLOCKED = {signal.SIGTERM, signal.SIGUSR1}
LEAKED_IGNORED = {signal.SIGINT, signal.SIGHUP, signal.SIGCHLD}


@pytest.mark.parametrize("mode", ["main", "thread"])
def test_child_starts_with_defaults_and_an_empty_mask(mode):
    """A child sees no blocked or ignored signal though its parent had them."""
    result = drive(mode)
    # The control proves the check would see a leak.
    assert set(result["control"]["blocked"]) >= LEAKED_BLOCKED
    assert set(result["control"]["ignored"]) >= LEAKED_IGNORED
    assert result["child"] == {"blocked": [], "ignored": []}
    if mode == "main":
        assert result["sigchld"] is True
        assert result["status"] == 3
    else:
        assert result["refused"] == "ChildProcessError"


class Started(Exception):
    """Raised by the stand-in Popen to hand back what it was given."""


@pytest.fixture
def state(monkeypatch):
    """Stub the signal state the helper reads and the Popen it calls.

    Returns a dict: put signal numbers in ``blocked`` and ``ignored``; a
    start raises :class:`Started` with the arguments and options given.
    """
    current = {"blocked": set(), "ignored": set()}

    def popen(args, **options):
        raise Started(args, options)

    monkeypatch.setattr(
        child_start.signal,
        "pthread_sigmask",
        lambda how, numbers: set(current["blocked"]),
    )
    monkeypatch.setattr(
        child_start.signal,
        "getsignal",
        lambda number: (
            signal.SIG_IGN if number in current["ignored"] else signal.SIG_DFL
        ),
    )
    monkeypatch.setattr(child_start.subprocess, "Popen", popen)
    return current


def started(*args, **options):
    """Call start_child and return what reached Popen."""
    with pytest.raises(Started) as caught:
        child_start.start_child(*args, **options)
    return caught.value.args


def wrapped(args):
    """The wrapper command ``start_child`` builds around ``args``."""
    return [sys.executable, "-I", "-S", "-c", child_start._RESET, *args]


def test_clean_state_starts_the_command_as_given(state):
    """Nothing blocked, only Python's own two ignored: no wrapper."""
    state["ignored"] = {signal.SIGPIPE, signal.SIGXFSZ}
    assert started(("prog", "-x"), cwd="/") == (["prog", "-x"], {"cwd": "/"})
    assert started("prog") == (["prog"], {})


@pytest.mark.parametrize(
    ("blocked", "ignored", "options"),
    [
        ({signal.SIGTERM}, set(), {}),
        (set(), {signal.SIGINT}, {}),
        (set(), {signal.SIGPIPE}, {"restore_signals": False}),
    ],
)
def test_a_leak_starts_the_command_through_the_wrapper(
    state, blocked, ignored, options
):
    """A blocked signal or an ignored one Popen would not reset is wrapped."""
    state["blocked"], state["ignored"] = blocked, ignored
    assert started(["prog", "-x"], **options) == (wrapped(["prog", "-x"]), options)


@pytest.mark.parametrize("ignored", [False, True])
def test_default_sigchld_resets_only_an_ignored_one(state, monkeypatch, ignored):
    """PS-R-003: a process calls it on its main thread before its other
    threads, which cannot reset the signal, start children."""
    changes = []
    monkeypatch.setattr(
        child_start.signal, "signal", lambda *args: changes.append(args)
    )
    state["ignored"] = {signal.SIGCHLD} if ignored else set()
    child_start.default_sigchld()
    assert changes == ([(signal.SIGCHLD, signal.SIG_DFL)] if ignored else [])


@pytest.mark.parametrize("options", [{"shell": True}, {"executable": "/bin/sh"}])
def test_shell_and_executable_are_refused(state, options):
    """The wrapper cannot carry them, so they are refused before any start."""
    with pytest.raises(ValueError):
        child_start.start_child(["prog"], **options)


def test_wrapper_ends_with_127_when_the_command_cannot_run(monkeypatch):
    """A real wrapper run: the exec failure is status 127, not an OSError."""
    monkeypatch.setattr(child_start, "_leaks", lambda restore_signals: True)
    process = child_start.start_child(
        ["/nonexistent/parishkit-child-start"], stderr=subprocess.DEVNULL
    )
    assert process.args[:4] == [sys.executable, "-I", "-S", "-c"]
    assert process.wait(timeout=60) == 127


# Package code outside the host packages starts every child through
# start_child (#2671, H10). Sync and the shared host tools (hosttools,
# #3521) follow the host-tooling rules instead (posix_spawn, #2672):
# their structural tests (tests/sync/host/test_structure.py) hold every
# module of both but syscalls to starting nothing.
PACKAGE = Path(__file__).resolve().parents[1] / "src" / "parishkit"
# Statements starts every child through its own runner, which a desktop app
# needs (docs/specs/statements/spec.md, "Processes"; #3413): its other
# modules are scanned like the rest.
EXEMPT = {
    PACKAGE / "child_start.py",
    PACKAGE / "sync",
    PACKAGE / "hosttools",
    PACKAGE / "statements" / "processes.py",
}
SPAWNS = {
    "subprocess": {
        "Popen",
        "run",
        "call",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
    },
    "os": {"system", "popen", "posix_spawn", "posix_spawnp", "fork", "forkpty"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
    "pty": {"spawn", "fork"},
    "multiprocessing": {"Process", "Pool", "get_context"},
}
SPAWNS["os"] |= {f"spawn{x}" for x in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}
# Sites not yet adopted (none once every one is).
NOT_YET = set()


def direct_spawns(path):
    """Each import or use of a SPAWNS ``module.name`` in ``path``.

    A use is any reference, called or not (``runner=subprocess.run`` counts),
    under the module's own name or an ``import module as alias``. Other names
    from those modules (``from subprocess import TimeoutExpired``) are fine,
    and so is a type annotation (``process: subprocess.Popen``).
    """
    tree = ast.parse(path.read_text(), str(path))
    # Each local name an ``import`` binds to one of the modules.
    modules = {
        alias.asname or alias.name: alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name in SPAWNS
    }
    # Every node inside an argument, variable or return annotation.
    annotations = {
        id(inner)
        for node in ast.walk(tree)
        for note in (getattr(node, "annotation", None), getattr(node, "returns", None))
        if isinstance(note, ast.AST)
        for inner in ast.walk(note)
    }
    found = []
    for node in ast.walk(tree):
        if id(node) in annotations:
            continue
        if isinstance(node, ast.ImportFrom) and node.module in SPAWNS:
            found += [
                f"{node.module}.{alias.name}:{node.lineno}"
                for alias in node.names
                if alias.name in SPAWNS[node.module]
            ]
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            module = modules.get(node.value.id)
            if node.attr in SPAWNS.get(module, ()):
                found.append(f"{module}.{node.attr}:{node.lineno}")
    return found


def test_package_code_starts_children_only_through_start_child():
    """PS-R-003: no Popen, run, os.system or other direct start in package
    code outside the host packages and child_start itself, so every child
    gets default signal state whatever its parent inherited."""
    found = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        if path in EXEMPT or any(parent in EXEMPT for parent in path.parents):
            continue
        spawns = direct_spawns(path)
        if spawns:
            found[path.relative_to(PACKAGE).as_posix()] = spawns
    assert set(found) == NOT_YET, found


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess\nsubprocess.Popen(['x'])\n",
        "import subprocess\nsubprocess.run(['x'])\n",
        "from subprocess import check_output\n",
        "import os\nos.system('x')\n",
        "import os\nos.posix_spawn('x', ['x'], {})\n",
        "import subprocess as sp\nsp.check_call(['x'])\n",
        "import subprocess\nrunner = subprocess.run\n",
        "from subprocess import run as start\n",
        "import asyncio\nasyncio.create_subprocess_exec('x')\n",
        "import pty\npty.spawn('x')\n",
        "import pty\npty.fork()\n",
        "import multiprocessing as mp\nmp.Process(target=print).start()\n",
    ],
)
def test_the_scan_finds_each_direct_start(tmp_path, source):
    """The structural scan above is not vacuous."""
    path = tmp_path / "module.py"
    path.write_text(source)
    assert direct_spawns(path)


@pytest.mark.parametrize(
    "source",
    [
        "from subprocess import TimeoutExpired, PIPE\n",
        "import subprocess\nexcept_ = subprocess.CalledProcessError\n",
        "import os\nos.environ.get('X')\n",
        "import asyncio\nasyncio.run(None)\n",
        "import subprocess\ndef f(p: subprocess.Popen) -> subprocess.Popen: ...\n",
        "import subprocess\nx: list[subprocess.Popen] = []\n",
    ],
)
def test_the_scan_leaves_other_names_alone(tmp_path, source):
    """Names from those modules that start nothing are not flagged."""
    path = tmp_path / "module.py"
    path.write_text(source)
    assert direct_spawns(path) == []
