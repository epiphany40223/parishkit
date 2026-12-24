"""Start and stop the CI quality runner's own children (#2671, rows I1-I5).

Each child the runner may have to stop runs in a session of its own, which
it leads, so its group number is its PID, recorded by ``Popen`` at the start
(PS-R-004 in docs/specs/process-safety/spec.md). A group is signalled only
while its leader is unreaped, and never if it is 1 or less or the runner's
own (PS-R-008, PS-R-009). ``Popen.send_signal`` and ``Popen.poll`` are not
used to stop a child: both reap a leader that has exited, after which its
group must not be signalled.

A stop is a first signal (TERM unless the caller says otherwise) to the
group, a grace, KILL to the group, then a bounded reap (PS-R-013,
PS-R-015). The leader is not reaped until KILL has gone to its group, so a
member that ignores TERM still gets KILL. On Linux, where CI runs, the
grace ends early once the leader has exited (``os.waitid`` with
``WNOWAIT``); macOS has no ``os.waitid``, so there the grace is waited out.

#2686's ``child_stop`` stops single processes the same way; #2671's step 10
is to make one shared helper of the two.
"""

import os
import signal
import subprocess
import sys
import time

from parishkit.child_start import start_child

# How long a stopped group has after its first signal before it gets KILL.
# Short enough to end before a GitHub Actions cancel's own KILL, about ten
# seconds after its first signal, so the runner's record comes first.
GRACE_SECONDS = 5
# How long to wait for the kernel to reap a leader after KILL. One still
# there is stuck in the kernel: it is reported and left unreaped, so its
# number cannot be reused, and never signalled again (PS-R-015).
KILL_WAIT_SECONDS = 5
# How often a grace checks whether the leader has exited.
POLL_SECONDS = 0.1


def signal_leader(process, number):
    """Send ``number`` to the child alone, while it is unreaped; True if sent."""
    if process.returncode is not None or process.pid <= 1:
        return False
    if process.pid == os.getpid():
        return False
    try:
        os.kill(process.pid, number)
    except ProcessLookupError:
        return False
    return True


def signal_group(process, number):
    """Send ``number`` to the child's own group, while it is unreaped.

    Returns True if sent. The group is the child's PID (it was started as
    a session leader); it is refused when 1 or less, or the runner's own
    PID or group. A group already gone is no error, nor is macOS refusing
    a group whose only member is its exited, unreaped leader.
    """
    group = process.pid
    if process.returncode is not None or group <= 1:
        return False
    if group in (os.getpid(), os.getpgrp()):
        return False
    try:
        os.killpg(group, number)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def leader_exited(process, seconds):
    """Wait up to ``seconds`` for the child to exit, without reaping it.

    Returns True once it has exited. Without ``os.waitid`` (macOS) it cannot
    tell without reaping, so it waits out ``seconds`` and returns False.
    """
    deadline = time.monotonic() + seconds
    if not hasattr(os, "waitid"):
        time.sleep(max(0.0, seconds))
        return False
    while True:
        try:
            options = os.WEXITED | os.WNOWAIT | os.WNOHANG
            if os.waitid(os.P_PID, process.pid, options) is not None:
                return True
        except ChildProcessError:
            # Already reaped elsewhere; returncode then refuses any signal.
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(POLL_SECONDS, remaining))


def kill_and_reap(processes):
    """KILL each child's group, then reap each within KILL_WAIT_SECONDS.

    Returns True when every child was reaped. One still there is reported
    on standard error and left unreaped (PS-R-015's exception).
    """
    for process in processes:
        signal_group(process, signal.SIGKILL)
    ended = True
    for process in processes:
        try:
            process.wait(timeout=KILL_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            ended = False
            print(
                f"process {process.pid} did not end {KILL_WAIT_SECONDS}s after "
                "KILL; left unreaped",
                file=sys.stderr,
                flush=True,
            )
    return ended


def stop_groups(processes, *, grace=GRACE_SECONDS, first=signal.SIGTERM):
    """Stop each unreaped child's group: ``first``, ``grace``, KILL, reap.

    Children already reaped are left alone. The grace is shared: it ends
    ``grace`` seconds after the first signals, or once every leader has
    exited. Returns True when every child was reaped.
    """
    running = [process for process in processes if process.returncode is None]
    for process in running:
        signal_group(process, first)
    deadline = time.monotonic() + grace
    for process in running:
        leader_exited(process, max(0.0, deadline - time.monotonic()))
    return kill_and_reap(running)


def run(
    arguments,
    *,
    timeout,
    grace=GRACE_SECONDS,
    first=signal.SIGTERM,
    on_start=None,
    **options,
):
    """Run ``arguments`` like ``subprocess.run(timeout=..., check=False)``.

    ``options`` are ``Popen``'s, plus ``capture_output``. The child gets a
    session of its own, standard input from /dev/null unless ``stdin`` is
    given, and default signal state (``start_child``, PS-R-003). Past
    ``timeout``, or on an interrupt or any other error while waiting, its
    group is stopped (``stop_groups`` with ``grace`` and ``first``) and the
    exception is raised again, ``TimeoutExpired`` for a timeout. The caller
    logs a timeout with what, the limit and the elapsed time (PS-R-014).
    ``on_start``, if given, is called with the started ``Popen``, so that a
    caller running several of these in threads can stop them all when it is
    interrupted itself.
    """
    if options.pop("capture_output", False):
        options |= {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    options.setdefault("stdin", subprocess.DEVNULL)
    process = start_child(arguments, start_new_session=True, **options)
    try:
        if on_start is not None:
            on_start(process)
        stdout, stderr = process.communicate(timeout=timeout)
    except BaseException:
        stop_groups([process], grace=grace, first=first)
        raise
    finally:
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
    return subprocess.CompletedProcess(arguments, process.returncode, stdout, stderr)
