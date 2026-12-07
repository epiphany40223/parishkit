"""The process tests' harness: no signal to a target this run did not start.

These tests start real children and send real signals, in a PID namespace
of their own (their CI job's container), so a wrong target can only be a
process in the sandbox. The harness narrows that further (R-PROC-16):

- it records every PID ``os.posix_spawn`` returns;
- an audit hook refuses, before the call, any ``os.kill`` or ``os.killpg``
  whose target is not one of them (``kill(0)``, ``kill(-1)`` and the run's
  own PID and group included), and every ``signal.pthread_kill``;
- ``os.pidfd_open`` and ``signal.pidfd_send_signal`` raise no audit event,
  so they are replaced: a pidfd only for a PID this run started, and no
  ``pidfd_send_signal`` at all (nothing here uses one).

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
REFUSED = []


def _refuse(what):
    REFUSED.append(what)
    raise RuntimeError(f"refused: {what}, a target not started here")


_posix_spawn = _os.posix_spawn
_pidfd_open = _os.pidfd_open


def _recording_spawn(*args, **kwargs):
    pid = _posix_spawn(*args, **kwargs)
    STARTED.add(pid)
    return pid


def _checked_pidfd_open(pid, *args, **kwargs):
    if pid not in STARTED:
        _refuse(f"os.pidfd_open({pid})")
    return _pidfd_open(pid, *args, **kwargs)


def _no_pidfd_send_signal(*args, **kwargs):
    _refuse(f"signal.pidfd_send_signal{args[:2]}")


REPLACED = (
    (_os, "posix_spawn", _recording_spawn),
    (_os, "pidfd_open", _checked_pidfd_open),
    (_signal, "pidfd_send_signal", _no_pidfd_send_signal),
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
