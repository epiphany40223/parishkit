"""The Podman fact's harness: no signal at all, armed at import.

The fact needs Podman, so it runs on the CI runner itself rather than in
a PID namespace of its own: the one named departure from R-PROC-16 (the
host-tooling spec, Tiers). The test process starts Podman and reads
/proc; it never needs to signal anything, so an audit hook refuses,
before the call, every ``os.kill``, ``os.killpg`` and
``signal.pthread_kill`` it makes, and ``signal.pidfd_send_signal`` and
``signal.raise_signal``, which raise no audit event, are replaced by
refusals. (Podman's own signals are Podman's: ``podman rm --force``
kills its container.) It is armed here, at import, for the whole
session; ``test_helpers.py`` has a failing example for each refused call
that proves it armed in the job.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PODMAN_TESTS")

import signal  # noqa: E402
import sys  # noqa: E402

REFUSED = []


def refuse(what):
    """Record and refuse a signal."""
    REFUSED.append(what)
    raise RuntimeError(f"refused: {what}; the Podman fact sends no signal")


def hook(event, args):
    """Refuse every signal a process sends through ``os`` or ``signal``."""
    if event in ("os.kill", "os.killpg", "signal.pthread_kill"):
        refuse(f"{event}{args[:2]}")


def no_signal(name):
    """A replacement for a signal call that raises no audit event."""

    def refused(*args, **kwargs):
        refuse(f"signal.{name}{args[:2]}")

    return refused


signal.pidfd_send_signal = no_signal("pidfd_send_signal")
signal.raise_signal = no_signal("raise_signal")
sys.addaudithook(hook)
