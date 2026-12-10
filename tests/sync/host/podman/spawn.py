"""What the Podman fact's test files share: the pinned image, Podman's
path, and one bounded way to start a program.

Not a test module: ``test_helpers.py`` and ``test_installer_facts.py``
import it. Like every module here it refuses to load anywhere but its CI
job (tests/sync/host/tiers.py).
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PODMAN_TESTS")

import os  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402
from typing import NamedTuple  # noqa: E402

PODMAN = "/usr/bin/podman"
# The image sync-process runs in, through the registry mirror (#892).
IMAGE = (
    "mirror.gcr.io/library/ubuntu:24.04"
    "@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391"
)


class Ran(NamedTuple):
    """How a program ended: its exit status, its output (with its error
    output too unless read apart), its error output read apart ("" if
    not), and its PID, which is its process group's ID."""

    status: int
    output: str
    errors: str
    pid: int


def wait(pid, what, seconds):
    """Wait, bounded, for a child to end; return its exit status. Nothing
    stops it at the bound (no signal may be sent): the test fails, and the
    job's own limit ends the rest."""
    deadline = time.monotonic() + seconds
    while True:
        done, status = os.waitpid(pid, os.WNOHANG)
        if done:
            return os.waitstatus_to_exitcode(status)
        assert time.monotonic() < deadline, f"{what} hung"
        time.sleep(0.1)


def run(program, *arguments, environment, seconds, apart=False):
    """Run a program by absolute path in a process group of its own, in
    ``environment``, with no input, bounded by ``seconds``. Its standard
    error goes with its standard output, or, with ``apart``, is read on
    its own."""
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        pid = os.posix_spawn(
            program,
            [program, *arguments],
            dict(environment),
            file_actions=[
                (os.POSIX_SPAWN_OPEN, 0, "/dev/null", os.O_RDONLY, 0),
                (os.POSIX_SPAWN_DUP2, output.fileno(), 1),
                (os.POSIX_SPAWN_DUP2, (errors if apart else output).fileno(), 2),
            ],
            setpgroup=0,
        )
        what = " ".join([os.path.basename(program), *arguments[:2]])
        status = wait(pid, what, seconds)
        output.seek(0)
        errors.seek(0)
        return Ran(
            status,
            output.read().decode(errors="replace"),
            errors.read().decode(errors="replace"),
            pid,
        )
