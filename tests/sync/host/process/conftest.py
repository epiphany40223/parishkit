"""Fixtures for the process tests, and the harness armed for all of them.

``harness.HARNESS`` is run here, at import, before any test of the session
runs (pytest collects first, and audit hooks are process-wide), so every
``kill`` and ``killpg`` of the session is held to it. Its replacements of
``os.posix_spawn``, ``os.pidfd_open`` and ``signal.pidfd_send_signal`` go
in for each process test only (``replaced``), never for the tier L tests
the same session runs.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import signal  # noqa: E402
import tempfile  # noqa: E402

import pytest  # noqa: E402

from parishkit.sync.host import supervise, syscalls  # noqa: E402

from . import harness  # noqa: E402

ARMED = {"_REPLACE": False}
exec(compile(harness.HARNESS, "harness", "exec"), ARMED)  # noqa: S102


@pytest.fixture(autouse=True)
def replaced(monkeypatch):
    """The harness's replacements, for this process test only."""
    for module, name, replacement in ARMED["REPLACED"]:
        monkeypatch.setattr(module, name, replacement)


@pytest.fixture
def machine():
    """A prepared Supervisor over the real Syscalls, and its reports.

    The handlers ``prepare`` installs only count, so pytest's own handlers
    and the wakeup descriptor are put back afterwards.
    """
    saved = {signum: signal.getsignal(signum) for signum in supervise.INTERRUPTS}
    real = syscalls.Syscalls()
    reports = []
    supervisor = supervise.Supervisor(real, reports.append)
    supervisor.prepare()
    try:
        yield supervisor, reports
    finally:
        real.close()
        for signum, handler in saved.items():
            signal.signal(signum, handler)


@pytest.fixture
def output():
    """An unlinked temporary file for a call's output, as the host gives."""
    with tempfile.TemporaryFile() as file:
        yield file
