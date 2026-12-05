"""The tier L and S guard's own tests: its failing examples must fail.

``guard_examples.py`` holds a test per way of starting a program or
sending a signal, one that catches the refusal, and a control that does
nothing. They run here in pytest runs of their own (``nested.py``),
inside this process and under the guard's fixture and hook wrappers, so
this proves the guard as other tests meet it, teardown included; one run
wires it exactly as ``conftest.py`` does. These tests are guarded too:
the examples' calls must be recorded in their own tests, not here.
"""

import ast
import importlib.util
import os
import resource
import signal
import sys
from pathlib import Path

import pytest

from . import guard, nested, tiers

HERE = Path(__file__).parent
EXAMPLES = (HERE / "guard_examples.py").read_text(encoding="utf-8")
STACK_EXAMPLES = (HERE / "guard_stack_examples.py").read_text(encoding="utf-8")

# Each failing example, and the call its failure must name.
EXPECTED = {
    "test_popen": "subprocess.Popen",
    "test_posix_spawn": "os.posix_spawn",
    "test_exec": "os.exec",
    "test_system": "os.system",
    "test_fork": "os.fork",
    "test_forkpty": "os.forkpty",
    "test_fork_exec": "_posixsubprocess.fork_exec",
    "test_subprocess_fork_exec": "_posixsubprocess.fork_exec",
    "test_kill": "os.kill",
    "test_killpg": "os.killpg",
    "test_pthread_kill": "signal.pthread_kill",
    "test_raise_signal": "signal.raise_signal",
    "test_signal_module_raise_signal": "signal.raise_signal",
    "test_alarm": "signal.alarm",
    "test_setitimer": "signal.setitimer",
    "test_ctypes": "ctypes.dlopen",
    "test_ctypes_symbol": "ctypes.dlsym",
    # CPython 3.12 raises dlsym/handle here; later versions raise dlsym.
    "test_ctypes_variable": ("ctypes.dlsym/handle", "ctypes.dlsym"),
    "test_setrlimit": "resource.setrlimit",
    "test_caught": "os.kill",
}
if importlib.util.find_spec("cffi") is not None:
    EXPECTED["test_cffi"] = "_cffi_backend.load_library"
if hasattr(resource, "prlimit"):
    EXPECTED["test_prlimit"] = "resource.prlimit"
if hasattr(signal, "pidfd_send_signal"):
    EXPECTED["test_pidfd_send_signal"] = "signal.pidfd_send_signal"
    EXPECTED["test_signal_module_pidfd_send_signal"] = "signal.pidfd_send_signal"


def wired(excluded=None):
    """A conftest that wires the guard for its directory, as conftest.py does.

    ``excluded`` is a directory under it the guard must leave alone.
    """
    exclude = f"[Path(__file__).parent / {excluded!r}]" if excluded else "[]"
    return (
        "import sys\n"
        "from pathlib import Path\n"
        f"guard = sys.modules[{guard.__name__!r}]\n"
        f"guard.install_in(globals(), Path(__file__).parent, {exclude})\n"
    )


def depth_test(name, depth):
    """A test that asserts how many frames of the guard are armed."""
    return (
        "import sys\n"
        f"guard = sys.modules[{guard.__name__!r}]\n"
        f"def {name}():\n"
        f"    assert len(guard._armed) == {depth}\n"
    )


WIRINGS = ["plugin", "conftest"]


def run_guarded(tmp_path, monkeypatch, files, wiring, **options):
    """Run ``files`` guarded by the plugin, or wired by a conftest.

    The conftest wiring is the one tests/sync/host/conftest.py uses; the
    two must refuse and report alike.
    """
    if wiring == "conftest":
        files = {"conftest.py": wired(), **files}
    return nested.run(
        tmp_path, monkeypatch, files, guarded=wiring == "plugin", **options
    )


@pytest.mark.parametrize("wiring", WIRINGS)
def test_every_failing_example_fails_and_the_control_passes(
    tmp_path, monkeypatch, wiring
):
    status, reports = run_guarded(
        tmp_path, monkeypatch, {"examples.py": EXAMPLES}, wiring, args=["examples.py"]
    )
    tests = reports.tests
    assert status == pytest.ExitCode.TESTS_FAILED
    assert set(tests) == set(EXPECTED) | {"test_nothing"}
    for name, calls in EXPECTED.items():
        teardown = tests[name]["teardown"]
        assert teardown.failed, name
        assert "started a program or sent a signal" in teardown.longreprtext, name
        calls = calls if isinstance(calls, tuple) else (calls,)
        assert any(f"{call}(" in teardown.longreprtext for call in calls), name
        # Refused, not only recorded: the call raised before it acted.
        call_report = tests[name]["call"]
        if name == "test_caught":
            assert call_report.passed
        else:
            assert call_report.failed, name
            assert "Blocked" in call_report.longreprtext, name
    assert tests["test_nothing"]["call"].passed
    assert tests["test_nothing"]["teardown"].passed


def test_the_wiring_guards_its_directory_and_nothing_else(tmp_path, monkeypatch):
    # The layout conftest.py makes: a directory whose conftest wires the
    # guard, and a test beside it, run after the guarded one. This test's
    # own frame stays armed, so the one beside it calls nothing: it checks
    # that no frame of the inner run armed it, where the guarded test sees
    # one (its run's).
    depth = len(guard._armed)
    files = {
        "sub/conftest.py": wired(),
        "sub/test_inside.py": depth_test("test_inside", depth + 1),
        "test_outside.py": depth_test("test_outside", depth),
    }
    status, reports = nested.run(tmp_path, monkeypatch, files, guarded=False)
    assert list(reports.tests) == ["test_inside", "test_outside"]
    assert status == pytest.ExitCode.OK


def test_the_wiring_leaves_an_excluded_directory_alone(tmp_path, monkeypatch):
    # The process and end-to-end tests' directories: the hooks leave them
    # alone.
    depth = len(guard._armed)
    files = {
        "conftest.py": wired(excluded="process"),
        "process/test_p.py": depth_test("test_p", depth),
        "test_l.py": depth_test("test_l", depth + 1),
    }
    status, reports = nested.run(tmp_path, monkeypatch, files, guarded=False)
    assert set(reports.tests) == {"test_p", "test_l"}
    assert status == pytest.ExitCode.OK


@pytest.mark.parametrize("wiring", WIRINGS)
def test_an_expected_failure_does_not_hide_the_guards(tmp_path, monkeypatch, wiring):
    # An xfail mark turns a failing report into an expected failure; the
    # guard's failure is never expected.
    source = (
        "import os\n"
        "import pytest\n"
        "@pytest.mark.xfail\n"
        "def test_marked():\n"
        "    try:\n"
        "        os.kill(os.getpid(), 0)\n"
        "    except Exception:\n"
        "        pass\n"
    )
    status, reports = run_guarded(tmp_path, monkeypatch, {"test_x.py": source}, wiring)
    teardown = reports.tests["test_marked"]["teardown"]
    assert teardown.failed
    assert not hasattr(teardown, "wasxfail")
    assert status == pytest.ExitCode.TESTS_FAILED


@pytest.mark.parametrize("wiring", WIRINGS)
def test_code_run_while_collecting_is_guarded(tmp_path, monkeypatch, wiring):
    # A module's top-level code runs when it is imported, before any test.
    source = (
        "import os\n"
        "try:\n"
        "    os.kill(os.getpid(), 0)\n"
        "except Exception:\n"
        "    pass\n"
        "def test_never_runs():\n"
        "    pass\n"
    )
    status, reports = run_guarded(
        tmp_path, monkeypatch, {"test_top.py": source}, wiring
    )
    assert status == pytest.ExitCode.INTERRUPTED
    assert "test_never_runs" not in reports.tests
    failed = [r for r in reports.collections if r.failed]
    assert len(failed) == 1
    assert "started a program or sent a signal: os.kill" in str(failed[0].longrepr)


SIGNAL_ZERO = (
    "    try:\n        os.kill(os.getpid(), 0)\n    except Exception:\n        pass\n"
)


@pytest.mark.parametrize("wiring", WIRINGS)
@pytest.mark.parametrize("where", ["setup", "teardown"])
def test_a_wider_fixture_is_guarded(tmp_path, monkeypatch, where, wiring):
    # A module-scoped fixture is set up before the test's own fixture arms
    # it, and torn down after: the run's own frame covers both, and the
    # test that ran it fails at its teardown.
    source = (
        "import os\n"
        "import pytest\n"
        "@pytest.fixture(scope='module')\n"
        "def wide():\n"
        + (SIGNAL_ZERO if where == "setup" else "")
        + "    yield\n"
        + (SIGNAL_ZERO if where == "teardown" else "")
        + "def test_uses_it(wide):\n"
        "    pass\n"
    )
    status, reports = run_guarded(
        tmp_path, monkeypatch, {"test_wide.py": source}, wiring
    )
    report = reports.tests["test_uses_it"]
    assert status == pytest.ExitCode.TESTS_FAILED
    assert report["call"].passed
    assert report["teardown"].failed
    assert "or a fixture it used" in report["teardown"].longreprtext
    assert "sent a signal: os.kill" in report["teardown"].longreprtext


def wide_fixtures(source):
    """Return the lines of ``source`` that may make a fixture outlive a module.

    A session-scoped fixture's teardown runs after the last test, outside
    any guarded run. Any call that gives a scope other than a literal
    function, class or module scope is found, wherever it is (a decorator,
    a fixture made by calling, a partial), and so is a fixture call that
    passes ``**`` arguments, whose scope can't be read here.
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            hidden = keyword.arg is None and "fixture" in ast.unparse(node.func)
            wide = keyword.arg == "scope" and not (
                isinstance(keyword.value, ast.Constant)
                and keyword.value.value in ("function", "class", "module")
            )
            if hidden or wide:
                found.append(node.lineno)
    return found


def test_no_fixture_here_outlives_a_module():
    # The process and end-to-end tests' directories are not guarded.
    gated = [HERE / directory for directory, _, _ in tiers.GATED]
    for path in HERE.rglob("*.py"):
        if any(path.is_relative_to(directory) for directory in gated):
            continue
        assert wide_fixtures(path.read_text(encoding="utf-8")) == [], path.name


@pytest.mark.parametrize(
    "source",
    [
        "@pytest.fixture(scope='session')\ndef f():\n    pass\n",
        "@pytest.fixture(scope='package')\ndef f():\n    pass\n",
        "@pytest.fixture(scope=pick_scope)\ndef f():\n    pass\n",
        "@pytest.fixture(**{'scope': 'session'})\ndef f():\n    pass\n",
        "wide = pytest.fixture(scope='session')\n",
        "f = pytest.fixture(scope='session')(g)\n",
        "wide = functools.partial(pytest.fixture, scope='session')\n",
    ],
)
def test_a_wider_scope_is_found(source):
    assert wide_fixtures(source) != []


def test_a_narrow_scope_is_not_found():
    source = "@pytest.fixture(scope='module')\ndef f():\n    pass\n"
    assert wide_fixtures(source) == []


class Breaking:
    """A plugin giving the stack examples the guard and how to break it."""

    def __init__(self, how):
        self._how = how
        self._stack = guard._armed
        self._depth = len(guard._armed)

    @pytest.fixture
    def the_guard(self):
        return guard

    @pytest.fixture
    def how(self):
        return self._how

    @pytest.fixture
    def the_stack(self):
        return self._stack

    @pytest.fixture
    def the_depth(self):
        return self._depth


@pytest.mark.parametrize("how", ["extra", "replaced", "emptied"])
def test_a_test_that_breaks_the_stack_fails_and_leaves_it_whole(
    tmp_path, monkeypatch, how
):
    # The leak an earlier draft had: a test that changed the stack left the
    # guard armed for every test after it, in and outside this directory.
    _, reports = nested.run(
        tmp_path,
        monkeypatch,
        {"stack_examples.py": STACK_EXAMPLES},
        args=["stack_examples.py"],
        plugins=[Breaking(how)],
    )
    breaker = reports.tests["test_a_breaks_the_stack"]["teardown"]
    assert breaker.failed
    assert "changed the guard's stack" in breaker.longreprtext
    assert reports.tests["test_b_finds_it_whole"]["call"].passed
    assert reports.tests["test_b_finds_it_whole"]["teardown"].passed


def test_every_wrapped_name_is_wrapped():
    # A misspelt or renamed name would be skipped by the guard silently, so
    # each must exist here, except those this platform or environment lacks.
    may_be_missing = set()
    if not hasattr(signal, "pidfd_send_signal"):
        may_be_missing |= {"signal.pidfd_send_signal", "_signal.pidfd_send_signal"}
    if importlib.util.find_spec("_cffi_backend") is None:
        may_be_missing.add("_cffi_backend.load_library")
    for dotted in guard.WRAPPED:
        module_name, name = dotted.split(".")
        call = getattr(sys.modules.get(module_name), name, None)
        if call is None:
            assert dotted in may_be_missing, dotted
        else:
            assert getattr(call, "guard_wrapped", False), dotted


def test_a_disarmed_guard_lets_calls_through():
    # With nothing armed the hook refuses nothing: tests elsewhere in the
    # same process are not this guard's. The hook is called directly, with
    # this test's own frames set aside in place (the guard checks the stack
    # is as it left it).
    saved = guard._armed[:]
    guard._armed.clear()
    try:
        assert guard._hook("os.kill", (0, 0)) is None
    finally:
        guard._armed[:] = saved


def test_a_recorded_call_never_shows_its_environment():
    # Failure messages reach public CI logs: only the first argument.
    saved = guard._armed[:]
    recorded = []
    guard._armed[:] = [*saved, recorded]
    try:
        with pytest.raises(guard.Blocked):
            guard._hook("subprocess.Popen", ("/bin/x", ["x"], None, {"TOKEN": "s"}))
    finally:
        guard._armed[:] = saved
    assert recorded == ["subprocess.Popen('/bin/x')"]


def test_only_the_guards_own_files_use_a_foreign_function_interface():
    # A ctypes or cffi function pointer resolved before the guard is armed
    # calls into C with no audit event, so no other file here may use one.
    interfaces = {"ctypes", "_ctypes", "cffi", "_cffi_backend"}
    users = set()
    for path in HERE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            if any(name.split(".")[0] in interfaces for name in names):
                users.add(path.name)
    assert users == {"guard.py", "guard_examples.py"}


def test_a_wrapped_call_never_reaches_the_real_one_while_armed():
    # The wrapper refuses before it calls through; disarmed, it calls.
    calls = []
    wrapped = guard._wrapper("example.call", lambda *args: calls.append(args))
    with guard.armed() as frame, pytest.raises(guard.Blocked):
        wrapped(1)
    assert calls == []
    assert frame.recorded == ["example.call(1)"]
    saved = guard._armed[:]
    guard._armed.clear()
    try:
        wrapped(2)
    finally:
        guard._armed[:] = saved
    assert calls == [(2,)]


class LateSignal:
    """A plugin that signals (signal 0 to itself) after a test's report."""

    def pytest_runtest_logfinish(self, nodeid, location):
        """Send signal 0 to this process, catching the refusal."""
        try:  # noqa: SIM105 (the catch is the point)
            os.kill(os.getpid(), 0)
        except Exception:
            pass


@pytest.mark.parametrize("wiring", WIRINGS)
def test_a_call_after_the_last_report_fails_the_session(
    tmp_path, monkeypatch, capsys, wiring
):
    status, reports = run_guarded(
        tmp_path,
        monkeypatch,
        {"test_late.py": "def test_late():\n    pass\n"},
        wiring,
        plugins=[LateSignal()],
    )
    assert all(report.passed for report in reports.tests["test_late"].values())
    assert status == pytest.ExitCode.TESTS_FAILED
    assert "sent a signal: os.kill" in capsys.readouterr().out


def test_the_conftest_imports_only_the_guard_and_the_gate():
    # It runs, with all it imports, before anything can be armed; and so
    # does this package's __init__.py, which imports nothing and only
    # defines functions.
    tree = ast.parse((HERE / "conftest.py").read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {f"{'.' * node.level}{node.module or ''}"}
            imported |= {alias.name for alias in node.names}
    assert imported == {".", "guard", "tiers"}
    package = ast.parse((HERE / "__init__.py").read_text(encoding="utf-8"))
    for node in package.body:
        docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        assert docstring or isinstance(node, ast.FunctionDef), ast.dump(node)[:80]


def test_this_test_is_armed():
    # conftest.py wires the guard for this directory: its run's frame.
    assert len(guard._armed) == 1


INTERRUPTED = (
    "import os\n"
    "import pytest\n"
    "@pytest.fixture\n"
    "def cleanup():\n"
    "    yield\n"
    "    try:\n"
    "        os.kill(os.getpid(), 0)\n"
    "    except Exception:\n"
    "        pass\n"
    "def test_stops(cleanup):\n"
    "    pytest.exit('stopped')\n"
)


@pytest.mark.parametrize("wiring", WIRINGS)
def test_teardown_after_an_interrupted_run_is_guarded(
    tmp_path, monkeypatch, capsys, wiring
):
    # A Ctrl-C or pytest.exit defers a test's fixture teardown to the end
    # of the session: the guard is armed there too, and says what it saw.
    status, _ = run_guarded(
        tmp_path, monkeypatch, {"test_stop.py": INTERRUPTED}, wiring
    )
    assert status == pytest.ExitCode.INTERRUPTED
    out = capsys.readouterr().out
    assert "The teardown after an interrupted run started a program" in out
    assert "sent a signal: os.kill" in out
