"""Start a child with every signal at its default and an empty mask (#2671).

PS-R-003 in the process-safety rules (#2638): a child starts with an empty
signal mask and every catchable signal at its default, and a tool sets
``SIGCHLD`` to its default before it starts any child. A blocked or ignored
signal survives ``exec``, so a child that inherited an ignored TERM or INT
could not be stopped by it; an ignored ``SIGCHLD`` makes the kernel reap
children by itself, so a recorded PID could be reused.

``subprocess.Popen`` resets only ``SIGPIPE`` and ``SIGXFSZ``
(``restore_signals``), the two that Python itself ignores. The other ways
to do more were weighed:

- ``preexec_fn`` runs Python in the child between fork and exec. It is not
  safe in a parent with threads, and the per-request helpers start from
  gunicorn's gthread workers and from the runtime services' threads. It
  also forces ``fork`` where Popen would use the cheaper ``vfork``.
- Popen's own ``posix_spawn`` path is taken only in narrow cases (no
  ``process_group``, ``start_new_session``, ``cwd`` or ``pass_fds``, among
  others), and even then it resets only ``SIGPIPE`` and ``SIGXFSZ`` and
  never the mask.
- ``os.posix_spawn`` with ``setsigdef`` and ``setsigmask`` would be exact,
  but it gives up Popen's pipes, waits and timeouts, which every call site
  uses.

So :func:`start_child` keeps Popen and checks the calling thread's signal
state first, which costs one system call and a table lookup per signal. In
the normal case (a service started by Docker or systemd, an operator's
shell) nothing is blocked and nothing but ``SIGPIPE`` and ``SIGXFSZ`` is
ignored, so the command starts exactly as before, with no extra process.
Only when something would leak does the command start through a tiny
wrapper: the same interpreter, isolated, runs a fixed script that sets
every signal to its default, empties the mask, then executes the
command in its place. The wrapper is the child itself (same PID, group and streams), so
callers see no difference except about 10 ms of interpreter startup and
two corners: a command that cannot be executed then ends with status 127
instead of Popen raising ``OSError``, and when the child's environment
names no locale, the wrapper interpreter's C-locale coercion adds
``LC_CTYPE=C.UTF-8`` (on macOS also ``__CF_USER_TEXT_ENCODING``) before
the exec.

The check uses Python's own record of each signal's disposition, which
holds every disposition inherited at startup and every change made through
``signal.signal``. A disposition set by C code behind Python's back is not
seen; nothing in ParishKit does that.
"""

import os
import signal
import subprocess
import sys
import threading

# The wrapper's script. Each catchable signal goes to its default first, so
# a signal that was blocked and is pending is acted on by default once the
# mask is emptied. SIGKILL and SIGSTOP (and any signal the C library keeps
# for itself) refuse a change, which is skipped. A command that cannot be
# executed ends the wrapper with 127, as a shell does.
_RESET = """\
import os, signal, sys
for number in signal.valid_signals():
    try:
        signal.signal(number, signal.SIG_DFL)
    except (OSError, ValueError):
        pass
signal.pthread_sigmask(signal.SIG_SETMASK, ())
try:
    os.execvp(sys.argv[1], sys.argv[1:])
except OSError:
    os._exit(127)
"""

# Python ignores these two itself, and Popen's restore_signals (on by
# default) puts them back to their defaults in the child.
_RESTORED = {signal.SIGPIPE, signal.SIGXFSZ}


def default_sigchld():
    """Put an ignored ``SIGCHLD`` back to its default before any child starts.

    Only the main thread can change a disposition in Python; elsewhere an
    ignored ``SIGCHLD`` is refused, since children would then be reaped by
    the kernel and their PIDs could be reused (PS-R-003). So a process that
    starts children from its threads calls this once on its main thread.
    """
    if signal.getsignal(signal.SIGCHLD) != signal.SIG_IGN:
        return
    if threading.current_thread() is not threading.main_thread():
        raise ChildProcessError("SIGCHLD is ignored; no child can be started.")
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)


def _leaks(restore_signals):
    """True when a child started now would inherit a blocked or ignored signal."""
    if signal.pthread_sigmask(signal.SIG_BLOCK, ()):
        return True
    restored = _RESTORED if restore_signals else set()
    return any(
        signal.getsignal(number) == signal.SIG_IGN
        for number in signal.valid_signals()
        if number not in restored
    )


def start_child(args, **options):
    """Start ``args`` like ``subprocess.Popen``, with default signal state.

    ``options`` are Popen's, except ``shell`` and ``executable``, which the
    wrapper cannot carry and no caller needs. Returns the Popen. Callers
    adopt this as they are touched (#2671, H10).
    """
    if options.get("shell") or options.get("executable") is not None:
        raise ValueError("start_child takes an argument list, not a shell.")
    default_sigchld()
    # A lone string or path names the program, as it does for Popen.
    args = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args)
    if not args:
        raise ValueError("start_child needs a program to run.")
    if _leaks(options.get("restore_signals", True)):
        args = [sys.executable, "-I", "-S", "-c", _RESET, *args]
    return subprocess.Popen(args, **options)
