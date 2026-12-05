"""The tier L and S guard: these tests start no program and send no signal.

An audit hook (``sys.addaudithook``) sees every process start and every
signal the interpreter raises an audit event for, however the function
was reached: an alias, ``getattr`` or a library. The calls without an
audit event in CPython 3.12 are replaced by wrappers that do the same,
in each module that exports them (``WRAPPED``). While armed, the guard
records each such call and refuses it (the call raises ``Blocked`` before
it acts), and the test then fails, even if its code caught the error.

``install_in`` wires it into a conftest for the tests under one
directory, and only those, through ``Plugin``'s hook wrappers: it is
armed while a module there is imported and collected (a refusal fails
the collection), and for each test's whole run, its fixtures of every
scope included (a refusal fails the test's teardown report). pytest
calls some of these hooks for every test in the session, so each checks
the path first: the guard never arms anything outside its directory.
When a run is interrupted (Ctrl-C, ``pytest.exit``), pytest tears the
test's fixtures down at the session's end instead; the guard is armed
for that too. Session-scoped fixtures, whose teardown runs after every
test, are not allowed in a guarded directory (``test_guard.py``
checks). Those of other conftests and plugins are set up during the
session's first test and torn down during its last, so when that test
is a guarded one they run under the guard too: one that starts a
program fails there, loudly, rather than anything getting through.

The guard is the second line of defence; the first is the fail-closed
list of files allowed off Linux (``tiers.py``) and the structural rules
over the host package. What it cannot see (the spec's Tiers section
lists the same): a call through a ctypes function pointer opened before
it was armed (CPython raises ``ctypes.call_function`` only from private
helpers, not for an ordinary call), or through any cffi library opened
by a compiled or out-of-line cffi module, armed or not (no file here but
the guard's own imports either), a C extension calling kill(2) or
fork(2) itself, a signal this process sends itself through
``faulthandler``, the SIGWINCH a terminal sends its foreground group
when a test resizes it (``fcntl.ioctl``, ``termios.tcsetwinsize``), a
reference to a wrapped call bound before this module was imported by
code other than the host package and its tests, code that deliberately
empties the stack before a call, a run with ``--noconftest`` (or a
``--confcutdir`` below this directory), which loads neither guard nor
gate, and work a test leaves behind to run after it (a thread, an atexit
handler, a finaliser). The stack is process-wide, so a thread an earlier
test left running is refused too, and charged to the guarded test. This
directory's ``__init__.py`` and conftest, and the modules the conftest
imports (only this one and ``tiers``, which a test checks), run before
anything can be armed.

The hook can't be removed once added, so it is added once per import of
this module and does nothing unless something has armed it. Arming is a
stack of frames: a guarded test that runs guarded tests itself (the
guard's and the gate's own tests do) sees only its own calls, and every
frame is put back exactly as it was, whatever the code inside did, so
the guard never outlives what armed it.
"""

import contextlib

# Imported here, before anything is armed (conftest.py imports this module
# while pytest loads it): importing ctypes opens a library, a ctypes.dlopen
# event, which an armed import of the failing examples would refuse.
import ctypes  # noqa: F401
import functools
import sys
from pathlib import Path

import pytest

from . import words

# CPython 3.12's audit events for starting a program or signalling
# (docs.python.org/3.12/library/audit_events.html). ctypes is here because
# it can call kill(2) or fork(2) directly; resource's because a CPU or
# file-size limit makes the kernel signal a process (prlimit, any one).
EVENTS = frozenset(
    words(
        "ctypes.call_function ctypes.dlopen ctypes.dlsym ctypes.dlsym/handle "
        "os.exec os.fork os.forkpty os.kill os.killpg os.posix_spawn os.spawn "
        "os.system pty.spawn resource.prlimit resource.setrlimit "
        "signal.pthread_kill subprocess.Popen"
    )
)

# Calls that start a program or send a signal (to this process too) with
# no audit event, as module.name, in every module that exports them:
# signal re-exports _signal's; subprocess binds _posixsubprocess.fork_exec
# (what subprocess and multiprocessing start programs with) as _fork_exec;
# os.abort is posix.abort; cffi opens a library with
# _cffi_backend.load_library (no event), and calls into it with none.
WRAPPED = words(
    "signal.pidfd_send_signal _signal.pidfd_send_signal "
    "signal.raise_signal _signal.raise_signal signal.alarm _signal.alarm "
    "signal.setitimer _signal.setitimer _posixsubprocess.fork_exec "
    "subprocess._fork_exec os.abort posix.abort _cffi_backend.load_library"
)


class Blocked(RuntimeError):
    """A guarded test tried to start a program or send a signal."""


# One list of recorded calls per armed frame, innermost last.
_armed = []


def _refuse(event, args):
    """Record a call in the innermost armed frame, and stop it.

    Only the call and its first argument are recorded: other arguments
    can hold an environment, and failure messages reach public CI logs.
    """
    try:
        first = repr(args[0])[:80] if args else ""
    except Exception:  # a failing repr must not keep the call unrecorded
        first = "<unprintable>"
    _armed[-1].append(f"{event}({first})")
    raise Blocked(f"{event}: a tier L or S test may not start or signal anything")


def _hook(event, args, events=EVENTS, refuse=_refuse):
    """The audit hook: refuse watched events while armed.

    The events and the refusal are bound when the hook is made, so code
    that rebinds this module's names cannot turn it off; only the stack
    is read as it is.
    """
    if _armed and event in events:
        refuse(event, args)


def _wrapper(name, real):
    """Return ``real`` refusing, as the hook does, while armed."""
    refuse = _refuse  # bound now, as the hook's is

    @functools.wraps(real)
    def guarded(*args, **kwargs):
        if _armed:
            refuse(name, args)
        return real(*args, **kwargs)

    guarded.guard_wrapped = True
    return guarded


def _install():
    """Add the hook, and wrap each call in ``WRAPPED``.

    One wrapper per function, named after the first name listed for it,
    so the same call reached through either module is reported alike. A
    name missing here (pidfd_send_signal is Linux's; cffi may not be
    installed) is skipped. A second import of this module wraps the first
    one's wrappers again, so each import's stack is consulted.
    """
    sys.addaudithook(_hook)
    wrappers = {}
    for dotted in WRAPPED:
        module_name, name = dotted.split(".")
        try:
            module = sys.modules.get(module_name) or __import__(module_name)
        except ImportError:
            continue
        real = getattr(module, name, None)
        if real is None:
            continue
        if id(real) not in wrappers:
            wrappers[id(real)] = (real, _wrapper(dotted, real))
        setattr(module, name, wrappers[id(real)][1])


_install()


class Frame:
    """What one armed frame recorded, and the stack it was armed on."""

    def __init__(self, stack, before):
        self.recorded = []
        self.stack = stack
        self.before = before
        self.was_intact = True  # set again when the frame ends

    def intact(self):
        """Whether the stack is as this frame left it: its own frame on top."""
        return (
            _armed is self.stack
            and len(self.stack) == len(self.before) + 1
            and all(
                a is b
                for a, b in zip(self.stack, [*self.before, self.recorded], strict=True)
            )
        )


@contextlib.contextmanager
def armed():
    """Arm the guard for a block; yield its ``Frame``.

    On the way out the stack is put back as it was (the same list, the
    same frames), whatever the block did to it: no block can leave the
    guard armed for code after it, which may start programs and is not
    this guard's. The hook wrappers that arm it always nest.
    """
    global _armed
    stack = _armed  # kept, so a block that rebinds _armed changes nothing
    frame = Frame(stack, list(stack))
    stack.append(frame.recorded)
    try:
        yield frame
    finally:
        frame.was_intact = frame.intact()
        _armed = stack
        stack[:] = frame.before


def complaint(what, recorded, intact=True):
    """Say what an armed frame caught, or None if it caught nothing."""
    problems = []
    if not intact:
        problems.append("changed the guard's stack (it is put back as it was)")
    if recorded:
        problems.append("started a program or sent a signal: " + "; ".join(recorded))
    if not problems:
        return None
    return f"{what} " + ", and ".join(problems) + "."


def _failed(report, message):
    """Fail a report with ``message``, keeping any failure it already has.

    A report an xfail mark turned into an expected failure is failed
    outright: the guard's failures are never expected.
    """
    if hasattr(report, "wasxfail"):
        del report.wasxfail
    if report.failed and report.longrepr:
        report.longrepr = f"{report.longrepr}\n\n{message}"
    else:
        report.outcome = "failed"
        report.longrepr = message


# Each guarded test's run: its frame, how many of its calls its teardown
# report carried, and whether it reported the stack changed.
RUN = pytest.StashKey[list]()


class Plugin:
    """The guard's hook wrappers for the tests under one directory.

    ``exclude`` are directories under it the guard leaves alone (the
    process and end-to-end tests', which start programs by design).
    """

    def __init__(self, root, exclude=()):
        self.root = Path(root)
        self.exclude = tuple(Path(path) for path in exclude)
        self.unreported = []
        self.interrupted = False

    def _ours(self, node):
        """Whether a node is under the root and in no excluded directory."""
        path = Path(node.path)
        return path.is_relative_to(self.root) and not any(
            path.is_relative_to(excluded) for excluded in self.exclude
        )

    @pytest.hookimpl(wrapper=True)
    def pytest_make_collect_report(self, collector):
        """Arm the guard while a module here is imported and collected."""
        if not self._ours(collector):
            return (yield)
        with armed() as frame:
            report = yield
        message = complaint(
            f"Collecting {collector.nodeid}", frame.recorded, frame.was_intact
        )
        if message:
            _failed(report, message)
        return report

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item, nextitem):
        """Arm the guard for a test's whole run, its fixtures included.

        What it catches fails the test's teardown report. Anything found
        after that report fails the session. An interrupted run is noted,
        so its fixtures' teardown at the session's end is armed too.
        """
        if not self._ours(item):
            return (yield)
        with armed() as frame:
            item.stash[RUN] = state = [frame, 0, False]
            try:
                return (yield)
            except BaseException:
                self.interrupted = True
                raise
            finally:
                message = complaint(
                    f"The run of {item.nodeid}",
                    frame.recorded[state[1] :],
                    frame.intact() or state[2],
                )
                if message:
                    self.unreported.append(message)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        """Fail a test's teardown report with what its run's frame caught."""
        report = yield
        state = item.stash.get(RUN, None)
        if call.when == "teardown" and state is not None and self._ours(item):
            frame, intact = state[0], state[0].intact()
            message = complaint(
                "This tier L or S test, or a fixture it used,",
                frame.recorded,
                intact,
            )
            if message:
                _failed(report, message)
            state[1], state[2] = len(frame.recorded), not intact
        return report

    @pytest.hookimpl(wrapper=True)
    def pytest_sessionfinish(self, session, exitstatus):
        """Arm the teardown an interrupted run defers; report what is left.

        Anything no test's report could carry fails the session, unless it
        has already failed or been interrupted.
        """
        if self.interrupted:
            with armed() as frame:
                result = yield
            message = complaint(
                "The teardown after an interrupted run",
                frame.recorded,
                frame.was_intact,
            )
            if message:
                self.unreported.append(message)
        else:
            result = yield
        if self.unreported:
            if session.exitstatus == pytest.ExitCode.OK:
                session.exitstatus = pytest.ExitCode.TESTS_FAILED
            reporter = session.config.pluginmanager.get_plugin("terminalreporter")
            if reporter is not None:
                for message in self.unreported:
                    reporter.write_line(message)
        return result


def install_in(namespace, root, exclude=()):
    """Wire the guard into a conftest's namespace for the tests under root.

    The hook functions delegate to a ``Plugin`` for ``root`` and
    ``exclude``, which checks each node's path; it is also put in the
    namespace as ``GUARD``. Returns the plugin.
    """
    plugin = Plugin(root, exclude)

    @pytest.hookimpl(wrapper=True)
    def pytest_make_collect_report(collector):
        return (yield from plugin.pytest_make_collect_report(collector))

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(item, nextitem):
        return (yield from plugin.pytest_runtest_protocol(item, nextitem))

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(item, call):
        return (yield from plugin.pytest_runtest_makereport(item, call))

    @pytest.hookimpl(wrapper=True)
    def pytest_sessionfinish(session, exitstatus):
        return (yield from plugin.pytest_sessionfinish(session, exitstatus))

    namespace.update(
        GUARD=plugin,
        pytest_make_collect_report=pytest_make_collect_report,
        pytest_runtest_protocol=pytest_runtest_protocol,
        pytest_runtest_makereport=pytest_runtest_makereport,
        pytest_sessionfinish=pytest_sessionfinish,
    )
    return plugin
