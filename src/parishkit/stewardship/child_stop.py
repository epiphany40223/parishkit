"""Stop a command-line tool's own children at a time limit (#2671 step 8).

The offline restore commands (``restore-check``, ``restore-compare``) run
``pg_restore`` and ``pg_dump`` with a time limit. A call past its limit is
sent TERM, given a grace, then KILL if it is still running, and reaped
(PS-R-013, PS-R-015 in the proposed process-safety rules, #2638). Signals
go through ``Popen``, which sends nothing once it has reaped the child
(PS-R-009). These children start no children of their own, so each is
stopped as one process rather than as a group (the operations spec records
this as an exception to PS-R-004 and PS-R-013).

The caller supplies the timeout record (what, the limit, the elapsed
time), which is written right after the reap. A further Ctrl-C while
children are being stopped is held (PS-R-016), so the KILL, the reap and
that record always happen.
"""

import signal
import subprocess
import threading
from contextlib import contextmanager, suppress
from time import monotonic

from parishkit.child_start import start_child

# How long a child has to end after TERM before it gets KILL.
GRACE_SECONDS = 10
# How long to wait for the operating system to reap a child after KILL. A
# child still there then is stuck in the kernel: it is left unreaped and
# reported (PS-R-015's exception), never signalled again.
KILL_WAIT_SECONDS = 5


class LimitReached(Exception):
    """A child ran past its limit and was stopped.

    ``elapsed`` is the time from its start until the stop ended, and
    ``ended`` is False when it could not be reaped even after KILL.
    """

    def __init__(self, elapsed, ended):
        """Keep the facts the caller's timeout record needs."""
        super().__init__("A child ran past its time limit.")
        self.elapsed = elapsed
        self.ended = ended


@contextmanager
def signals_held(signals=(signal.SIGINT,)):
    """Hold ``signals`` while the block runs (main thread only).

    Yields a list that gets one signal number per signal caught meanwhile;
    the caller decides what a caught one means once the block ends. The
    handler only counts: a signal is never set to "ignore", which a child
    started meanwhile would inherit and keep (PS-R-003, PS-R-016). The
    previous handlers are put back at the end. Outside the main thread
    (where Python cannot set handlers) nothing is held.
    """
    caught = []
    if threading.current_thread() is not threading.main_thread():
        yield caught
        return

    def count(signum, frame):
        """Note the signal; the caller acts on it once the block ends."""
        caught.append(signum)

    previous = {number: signal.signal(number, count) for number in signals}
    try:
        yield caught
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _reaped(processes, seconds):
    """Wait up to ``seconds`` in all for every process; True when all ended."""
    deadline = monotonic() + seconds
    for process in processes:
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=max(0.0, deadline - monotonic()))
    return all(process.returncode is not None for process in processes)


def _stop(processes, grace):
    """TERM, ``grace``, KILL to the ones still running, a bounded reap."""
    for process in processes:
        process.terminate()
    if _reaped(processes, grace):
        return True
    for process in processes:
        if process.returncode is None:
            process.kill()
    return _reaped(processes, KILL_WAIT_SECONDS)


def stop_children(processes, *, grace=GRACE_SECONDS, then=None):
    """TERM every process, wait ``grace``, KILL the ones still running, reap.

    Returns True when every process was reaped, False when one survived
    KILL for ``KILL_WAIT_SECONDS`` (left unreaped so its PID cannot be
    reused). Waiting here does not read the children's pipes: a child that
    blocks writing to a full pipe still ends on TERM, and one that ignores
    TERM gets KILL. ``then``, if given, is called after the reap: the
    caller's timeout record (PS-R-014).

    Ctrl-C is held for the whole stop and ``then``: a second one during the
    grace would otherwise skip the KILL, the reap and the record. A Ctrl-C
    held here is dropped once the stop ends, as a later signal (PS-R-016):
    the call is already being stopped, and the run then ends with the
    interrupt that started the stop or with the timeout's refusal.
    """
    with signals_held():
        ended = _stop(processes, grace)
        if then is not None:
            then()
    return ended


def run_limited(command, *, seconds, record, grace=GRACE_SECONDS, **options):
    """Run ``command`` like ``subprocess.run``, stopped at ``seconds``.

    ``options`` are ``Popen``'s; the child starts with every signal at its
    default and an empty mask (:func:`parishkit.child_start.start_child`,
    PS-R-003). Past the limit the child is stopped with
    :func:`stop_children`, ``record`` is called with the elapsed seconds to
    write the timeout record (still inside the stop's hold of Ctrl-C), and
    :class:`LimitReached` is raised; an interrupt (or any other error)
    while waiting stops it the same way, with no record, and is re-raised.
    Returns a ``CompletedProcess`` with what the child wrote to any pipes
    asked for.
    """
    started = monotonic()
    process = start_child(command, **options)
    stopped = False
    try:
        stdout, stderr = process.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        ended = stop_children(
            [process], grace=grace, then=lambda: record(monotonic() - started)
        )
        stopped = True
        raise LimitReached(monotonic() - started, ended) from None
    finally:
        # Every other way out leaves the child running: an interrupt or
        # error while waiting, or a Ctrl-C that lands in the handler above
        # before the stop holds it (raised there, a sibling ``except`` would
        # never see it). Stop it here, with no record. A child already
        # stopped (even one stuck after KILL) is not signalled again.
        if not stopped and process.returncode is None:
            stop_children([process], grace=grace)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
