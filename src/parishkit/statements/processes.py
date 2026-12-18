"""Run a program with a time limit, as the process-safety rules require.

Statements starts few programs: the app starts the desktop's opener
(``open`` or ``xdg-open``) to show a result, and the build starts git,
PyInstaller and ditto. Each goes through run(), which meets the rules in
docs/specs/process-safety/spec.md as docs/specs/statements/spec.md
("Processes") says:

- an argument vector, never a shell (PS-R-001);
- no child while a signal is blocked or ignored (PS-R-003): a desktop app
  or a CI job starts with none, so run() refuses rather than wrapping the
  call, as parishkit.child_start does (its wrapper would start a built app
  again, and it does not run on Windows);
- a group of its own (PS-R-004), standard input from /dev/null and its
  output read to the end (PS-R-005);
- a time limit (PS-R-012); past it, TERM to the group, a grace without
  reaping the leader, KILL to the group, then a wait (PS-R-013, PS-R-009,
  PS-R-015), and a report on standard error (PS-R-014's exception);
- an interrupt stops the call the same way before it is raised again
  (PS-R-016).

Windows has neither signals nor process groups that can be signalled: there
the program is terminated, which ends it at once.
"""

import contextlib
import os
import signal
import subprocess
import sys
import time

# How long a stopped program has to end after TERM, before KILL.
GRACE = 5


class Refused(Exception):
    """No program can be started safely now (PS-R-003)."""


class TimedOut(Exception):
    """A program was stopped at its time limit."""


def leaked_signals():
    """The signals a child started now would inherit blocked or ignored,
    other than the two Popen puts back (``restore_signals``)."""
    if sys.platform == "win32":
        return []
    restored = {signal.SIGPIPE, signal.SIGXFSZ}
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, ())
    ignored = [
        number
        for number in signal.valid_signals()
        if number not in restored and signal.getsignal(number) == signal.SIG_IGN
    ]
    return sorted({*blocked, *ignored})


def start(argv):
    """Start argv in a group of its own, its input from /dev/null and its
    output, both streams, to a pipe."""
    leaked = leaked_signals()
    if leaked:
        names = ", ".join(signal.Signals(number).name for number in leaked)
        raise Refused(f"Not starting {argv[0]}: {names} blocked or ignored")
    group = {}
    if sys.platform == "win32":
        group["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        group["start_new_session"] = True
    return subprocess.Popen(
        [str(arg) for arg in argv],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **group,
    )


def stop(process):
    """Stop a running process and its group (PS-R-013): TERM, a grace
    without reaping, KILL, then a wait that reaps it. A process already
    reaped is never signalled (PS-R-009)."""
    if process.returncode is not None:
        pass
    elif sys.platform == "win32":
        process.kill()
    else:
        # Not reaped until after KILL, so the group's number stays its own.
        signal_group(process.pid, signal.SIGTERM)
        time.sleep(GRACE)
        signal_group(process.pid, signal.SIGKILL)
    return process.communicate()[0]


def signal_group(group, number):
    """Send a signal to a group this module started, if it still has a
    process."""
    # The group's leader is unreaped, so the number is a group this module
    # made, never 0, 1 or -1 (PS-R-008).
    if group > 1:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(group, number)


def run(argv, limit):
    """Run argv for at most limit seconds; return its exit status and its
    output (as text, its standard error included).

    Raises TimedOut, after stopping it, if it runs past the limit, and
    Refused if it cannot be started safely.
    """
    process = start(argv)
    began = time.monotonic()
    try:
        output = process.communicate(timeout=limit)[0]
    except subprocess.TimeoutExpired:
        output = stop(process)
        elapsed = time.monotonic() - began
        message = f"Stopped {argv[0]} at its limit of {limit}s, after {elapsed:.0f}s"
        print(message, file=sys.stderr)
        raise TimedOut(message, decode(output)) from None
    except BaseException:
        # An interrupt, or an error reading the output.
        stop(process)
        raise
    return process.returncode, decode(output)


def decode(output):
    """A program's output as text, whatever its encoding."""
    return (output or b"").decode("utf-8", errors="replace")


class Interrupted(BaseException):
    """HUP, INT or TERM arrived; the signal's number is its argument."""


# The interrupts caught since catch_interrupts().
_caught = []


def on_interrupt(number, _frame):
    """Raise Interrupted for the first interrupt; count the later ones, so
    that they do not cut the cleanup short (PS-R-016)."""
    _caught.append(number)
    if len(_caught) == 1:
        raise Interrupted(number)


# The signals that interrupt (PS-R-016).
INTERRUPTS = ("SIGHUP", "SIGINT", "SIGTERM")


def catch_interrupts(handler=on_interrupt):
    """Have handler take HUP, INT and TERM, also if they were ignored or
    blocked when this process started (PS-R-016). The default raises
    Interrupted, so that run() stops the call in progress: for a command
    line tool's main thread. Windows has none of them to catch."""
    if sys.platform == "win32":
        return
    numbers = [getattr(signal, name) for name in INTERRUPTS]
    for number in numbers:
        signal.signal(number, handler)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, numbers)


def end_by(number):
    """End this process by the signal number, its handler reset first, so
    that its caller sees it end by that signal (PS-R-016)."""
    signal.signal(number, signal.SIG_DFL)
    signal.raise_signal(number)
    sys.exit(128 + number)
