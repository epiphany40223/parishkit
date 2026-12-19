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

import os  # noqa: E402
import shutil  # noqa: E402
import signal  # noqa: E402
import tempfile  # noqa: E402
from pathlib import PurePosixPath  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import supervise, syscalls  # noqa: E402
from parishkit.sync.host import paths  # noqa: E402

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
    # Sync's held program (cosign), as its tools' entry points give it.
    supervisor = supervise.Supervisor(
        real, reports.append, held=paths.LAYOUT.held_programs
    )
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


@pytest.fixture
def trusted():
    """A scratch directory in ``/``, root's and 0755, removed afterwards.

    ``tmp_path`` will not do: it is under ``/tmp``, which the walk refuses
    (sticky, world-writable). ``/`` itself must be root's and not writable
    by others, as it is in the tier P job's container.
    """
    assert os.geteuid() == 0, "tier P runs as root, as its CI job's container does"
    found = os.stat("/")
    assert (found.st_uid, found.st_mode & 0o022) == (0, 0), "/ must be trusted"
    made = tempfile.mkdtemp(prefix="parishkit-sync-tierp-", dir="/")
    os.chmod(made, 0o755)
    try:
        yield PurePosixPath(made)
    finally:
        shutil.rmtree(made)
