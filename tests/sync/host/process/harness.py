"""The process tests' harness: no signal to a target this run did not start.

These tests start real children and send real signals, in a PID namespace
of their own (their CI job's container), so a wrong target can only be a
process in the sandbox. The harness narrows that further (R-PROC-16):

- it records every PID ``os.posix_spawn`` returns;
- an audit hook refuses, before the call, any ``os.kill`` or ``os.killpg``
  whose target is not one of them (``kill(0)``, ``kill(-1)`` and the run's
  own PID and group included), and every ``signal.pthread_kill``;
- ``os.pidfd_open`` and ``signal.pidfd_send_signal`` raise no audit event,
  so they are replaced: a pidfd only for a PID this run started, and
  ``pidfd_send_signal`` only through a pidfd opened that way (a lock
  holder signals its program so, R-LCK-9). A descriptor's number is
  reused once it is closed, so the send also checks, from
  ``/proc/self/fdinfo``, that the descriptor is still a pidfd of the PID
  it was opened for (or of a process already reaped, which no signal
  reaches). A PID's number is reused once it is reaped, too, so
  ``os.waitid`` is replaced to note each PID it reaps, and a pidfd is
  never opened for one of those (until ``posix_spawn`` returns it again).

It is source, run with ``exec``. Every tool a test starts runs it before
anything else, so the tool's own signals are held to it too, in its own
process, replacements and all. The test process runs it with
``_REPLACE=False`` when the conftest is imported, which adds the audit
hook for the whole session; the conftest puts the replacements in for each
process test only, since the same session runs the tier L tests, whose
guard's own wrapper of ``signal.pidfd_send_signal`` must stay theirs.
``signal.raise_signal`` (a process signalling itself) is left alone: one
test uses it to deliver an interrupt mid-start.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

HARNESS = """
import os as _os
import signal as _signal
import sys as _sys

STARTED = set()
REAPED = set()
PIDFDS = {}
REFUSED = []


def _refuse(what):
    REFUSED.append(what)
    raise RuntimeError(f"refused: {what}, a target not started here")


_posix_spawn = _os.posix_spawn
_pidfd_open = _os.pidfd_open
_pidfd_send_signal = _signal.pidfd_send_signal
_waitid = _os.waitid


def _recording_spawn(*args, **kwargs):
    pid = _posix_spawn(*args, **kwargs)
    STARTED.add(pid)
    REAPED.discard(pid)
    return pid


# A waitid that reaps (no WNOWAIT) notes the PID it reaped.
def _noting_waitid(idtype, ident, options, *args, **kwargs):
    result = _waitid(idtype, ident, options, *args, **kwargs)
    if result is not None and not options & _os.WNOWAIT:
        REAPED.add(result.si_pid)
    return result


def _checked_pidfd_open(pid, *args, **kwargs):
    if pid not in STARTED or pid in REAPED:
        _refuse(f"os.pidfd_open({pid})")
    pidfd = _pidfd_open(pid, *args, **kwargs)
    PIDFDS[pidfd] = pid
    return pidfd


# The PID a pidfd refers to now, from its fdinfo (-1 once reaped); None
# for a descriptor that is no pidfd, or not open.
def _pidfd_target(pidfd):
    try:
        with open(f"/proc/self/fdinfo/{pidfd}") as info:
            for line in info:
                if line.startswith("Pid:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return None


def _checked_pidfd_send_signal(pidfd, *args, **kwargs):
    if PIDFDS.get(pidfd) is None or _pidfd_target(pidfd) not in (PIDFDS[pidfd], -1):
        _refuse(f"signal.pidfd_send_signal({pidfd}, ...)")
    return _pidfd_send_signal(pidfd, *args, **kwargs)


REPLACED = (
    (_os, "posix_spawn", _recording_spawn),
    (_os, "waitid", _noting_waitid),
    (_os, "pidfd_open", _checked_pidfd_open),
    (_signal, "pidfd_send_signal", _checked_pidfd_send_signal),
)
if globals().get("_REPLACE", True):
    for _module, _name, _replacement in REPLACED:
        setattr(_module, _name, _replacement)


def _hook(event, args):
    if event == "signal.pthread_kill":
        _refuse(f"{event}{args[:2]}")
    if event in ("os.kill", "os.killpg") and abs(args[0]) not in STARTED:
        _refuse(f"{event}{args[:2]}")


_sys.addaudithook(_hook)
"""
