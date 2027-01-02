"""The scheduler's life in Sync's web worker (jobs spec, How a step dies with
its supervisor, Never twice at once; #2214).

gunicorn's hooks (``gunicorn_conf``) call ``start`` once the worker has loaded
Sync, and ``stop`` as it ends. The thread itself is ``jobs/loop.py``. It is
imported only as it starts, as gunicorn's first process imports this module
before Django is ready.
"""

import fcntl
import logging
import os
import re
import sys
import threading
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from parishkit.sync import runtime

if TYPE_CHECKING:
    from parishkit.sync.jobs.loop import Live, Loop
    from parishkit.sync.jobs.models import Run

LOGGER = logging.getLogger(__name__)

# In ``data_dir``. Whoever holds its lock is the one scheduler of that directory,
# with its datasets, and of the database in it. ``sync.yaml`` can name a database
# elsewhere (``database``); two such installations that share one aren't noticed.
# While a scheduler runs it holds the kernel's boot ID, or ``NO_BOOT``, so that the
# next one can tell a crash, and a crash of Sync from a restart of the server. After
# a crash it keeps the ID from before until that crash is settled: if Sync goes down
# again first, the next start still knows whether the server restarted.
LOCK_FILE = "scheduler.lock"
# The kernel makes this up anew each time it starts. It isn't the container's own:
# Docker and Podman show the host's.
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
# Anything else, half an ID too, says nothing about the server.
BOOT_FORM = re.compile(rb"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
NO_BOOT = b"1"
# Seconds that the worker waits for the scheduler as it ends: until the last
# ends are recorded, and less than gunicorn's ``graceful_timeout``.
STOP_WAIT = 17.0
# Seconds for the log to keep why the worker refuses to start.
LAST_WORDS = 2.0
# The status with which a worker tells gunicorn that it can't start at all, so
# that gunicorn ends too (``Arbiter.WORKER_BOOT_ERROR``).
CAN_NOT_START = 3

_loop: "Loop | None" = None
# Held for as long as this process lives: the kernel drops the lock.
_lock: int | None = None
# Set as the worker ends for another reason than gunicorn's wish.
_ending = threading.Event()


def start(worker) -> None:
    """Start the scheduler in gunicorn's ``worker``.

    It runs only where everything ends with it: on Linux, below a gunicorn
    that is the container's first process. Anywhere else the portal runs
    without one. Only a scheduler that may run takes the volume's lock, and
    without that lock this doesn't return: the worker ends, and the container.
    """
    global _loop, _lock
    if sys.platform != "linux" or worker.ppid != 1:
        LOGGER.warning("No job runs here: jobs run only in Sync's own container.")
        return
    from parishkit.sync.jobs.loop import Loop

    paths = runtime.current()
    _lock = take_lock(paths.data_dir / LOCK_FILE)
    before, boot = os.pread(_lock, 64, 0), boot_id()
    crashed, known = bool(before), all(map(BOOT_FORM.fullmatch, (before, boot)))
    if crashed:
        LOGGER.warning(
            "Sync did not end in the normal way the last time: it crashed, was "
            "killed or took too long to stop, or the server went down."
        )
    else:
        note(boot)
    loop = Loop(
        paths,
        alive=lambda: worker.alive and not _ending.is_set(),
        after_a_crash=crashed,
        rebooted=before != boot if known else None,
        settled=lambda: note(boot),
    )
    loop.start()
    _loop = loop


def stop(*, normal: bool) -> None:
    """Have the scheduler end with the worker, and wait for it. It has seen a
    stop of Sync by itself long before, if requests held up the worker's end.
    After one that isn't ``normal``, the next start says so. So it does if the
    crash before this start hasn't been counted yet: the file still holds that."""
    if _loop is None:
        return
    _ending.set()
    _loop.wake()
    _loop.join(STOP_WAIT)
    if normal and not _loop.owes_a_crash():
        note(b"")


def steps() -> tuple[int, int]:
    """How many steps run, without the stuck ones, and how many are stuck:
    ``/health``'s ``steps_running`` and ``steps_stuck``, by which the updater
    stops Sync (``Loop.steps``)."""
    return (0, 0) if _loop is None else _loop.steps()


def unsure() -> int:
    """``/health``'s ``steps_unsure``: for how many seconds the scheduler hasn't
    been able to use its database (``Loop.unsure``)."""
    return 0 if _loop is None else _loop.unsure()


def silent() -> int:
    """For how many seconds the scheduler has made no pass, whether or not one
    would succeed (``Loop.silent``)."""
    return 0 if _loop is None else _loop.silent()


def drain_limit() -> int | None:
    """The limit of the drain under way, in seconds (``Loop.drain_limit``)."""
    return None if _loop is None else _loop.drain_limit()


# ---- For the pages -----------------------------------------------------------


def here() -> bool:
    """Whether a scheduler runs in this process: without one nothing would
    start a run, or stop it."""
    return _loop is not None


def wake() -> None:
    """Something was queued or turned on: have it seen now (``Loop.wake``)."""
    if _loop is not None:
        _loop.wake()


def cancel(run: "Run", actor: str, *, unstarted: bool = False) -> bool:
    """Cancel a run for a person (``Loop.cancel``), where there is a scheduler
    (``here``)."""
    return _loop.cancel(run, actor, unstarted=unstarted)


def live(step_id: int) -> "Live | None":
    """How a running step is doing now (``Loop.live``)."""
    return None if _loop is None else _loop.live(step_id)


def failing() -> bool:
    """Whether the scheduler can't use its database now (``Loop.failing``)."""
    return _loop is not None and _loop.failing()


# ---- The volume's lock -------------------------------------------------------


def take_lock(path: Path) -> int:
    """Lock this file, or end the worker, saying why. No child inherits it:
    Python opens every file so that a program it starts doesn't."""
    try:
        number = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        fcntl.flock(number, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        refuse("another Sync runs on this data volume. Stop it first.")
    except OSError as error:
        refuse(f"{path} can't be locked ({error.strerror}).")
    return number


def note(what: bytes) -> None:
    """Have the lock's file hold this alone, also if the server goes down next. It
    is never empty in between, or a crash just then would be forgotten."""
    with suppress(OSError):  # A full disk is no reason not to start.
        os.pwrite(_lock, what, 0)
        os.ftruncate(_lock, len(what))
        os.fsync(_lock)


def boot_id() -> bytes:
    """What tells this start of the server from any other, or ``NO_BOOT``."""
    try:
        found = BOOT_ID.read_bytes().strip()
    except OSError:
        return NO_BOOT
    return found if BOOT_FORM.fullmatch(found) else NO_BOOT


def refuse(why: str) -> None:
    """End a worker that can't start, and so the container."""
    from parishkit.sync import logbook

    LOGGER.critical("Sync does not start: %s", why)
    logbook.flush(LAST_WORDS)
    sys.exit(CAN_NOT_START)
