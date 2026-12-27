"""How full the server's disk is, as far as the web service can see (#3768).

Web mounts the reports and the uploaded files. In a standard installation the
database's files are beside the uploaded files, on the same disk, so its free
space is the database's too. Web cannot prove that: it says so when the
settings put the database or the backups elsewhere, and it cannot see a
separate disk mounted at either's own folder (operations spec, "Free disk
space"). Reading asks the filesystem for its size and opens no file. The
general worker mounts the same folders, and reads them for the alert
(``jobs.disk_health``). ``/status`` judges web's reading (``outside_status``).
"""

import logging
import shutil
from dataclasses import dataclass
from threading import Lock

from .health_probe import HealthProbe
from .observability import Event, FailureKind, class_name_of, emit

# The page's GB is 2**30 bytes, as Django's ``filesizeformat`` counts the
# backups' size and ``df -h`` its G. It is never 10**9 here.
GB = 2**30
# The mounts web may measure, by the name of their path setting.
STORES = ("reports", "media")

# The disk is low below the largest of these: a floor; a share of the disk, up
# to a bound that keeps a large one from warning with plenty left; and room
# for an update (new images, and twice the last backup, as the updater asks:
# ``host.before.DISK_NEED``). The bound also keeps a new site from starting
# with the warning: the installer accepts 20 GB free
# (``host.install_host.DISK``), and the images then take their part of it.
LOW_FLOOR = 10 * GB
LOW_PERCENT = 15
LOW_SHARE_MOST = 15 * GB
UPDATE_IMAGES = 5 * GB
UPDATE_BACKUPS = 2
# It is nearly full below this share, kept between these two.
FULL_PERCENT = 5
FULL_LEAST = 2 * GB
FULL_MOST = 5 * GB
# How far above a limit the free space ends, at once, what the limit began:
# the alert, and ``/status``'s "not ok".
CLEAR_BY = 2 * GB

# How long one page waits for a new reading, how long a reading serves every
# page, and how old the last one may be once a new one has passed that wait.
# A reading costs next to nothing, so it is short-lived: the web processes then
# soon agree, and a slow disk does not take a warning away.
WAIT_SECONDS = 1
TTL_SECONDS = 10
STALE_SECONDS = 60

# The states, which are System health's problem kinds too.
LOW, NEARLY_FULL = "disk_low", "disk_nearly_full"


def disk_state(total, free, last_backup=None):
    """``LOW``, ``NEARLY_FULL`` or None, all in bytes.

    ``free`` is what an ordinary program may use, without root's reserve.
    ``last_backup`` is the newest backup's size, None before the first.
    """
    if free < min(max(total * FULL_PERCENT // 100, FULL_LEAST), FULL_MOST):
        return NEARLY_FULL
    low = max(
        LOW_FLOOR,
        min(total * LOW_PERCENT // 100, LOW_SHARE_MOST),
        UPDATE_IMAGES + UPDATE_BACKUPS * (last_backup or 0),
    )
    return LOW if free < low else None


@dataclass(frozen=True)
class DiskSpace:
    """The disk the page speaks of: its size and free space in bytes, both
    None when they could not be read, and whether the settings put the
    database or the backups where web cannot measure (``elsewhere``)."""

    total: int | None = None
    free: int | None = None
    database_elsewhere: bool = False
    backups_elsewhere: bool = False

    @property
    def total_gb(self):
        """The size in whole GB, rounded down as the free space is."""
        return None if self.total is None else self.total // GB

    @property
    def free_gb(self):
        """The free space in whole GB, rounded down so it never promises more."""
        return None if self.free is None else self.free // GB

    def state(self, last_backup=None):
        """``disk_state`` of this disk; what could not be read is no problem."""
        if self.free is None:
            return None
        return disk_state(self.total, self.free, last_backup)


def read_disk(paths):
    """The ``(total, free)`` bytes of the disk in ``STORES`` with the least free.

    Both stores are on one disk unless a setting moved one. Raises when either
    cannot be read or reports no size, or a free space that cannot be, since
    a guess could hide a full disk or invent one.
    """
    found = []
    for name in STORES:
        usage = shutil.disk_usage(paths[name])
        if usage.total <= 0:
            raise ValueError("The filesystem reports no size.")
        if not 0 <= usage.free <= usage.total:
            raise ValueError("The filesystem reports an impossible free space.")
        found.append((usage.total, usage.free))
    return min(found, key=lambda disk: disk[1])


def elsewhere(paths, name):
    """Whether the settings put ``name`` away from all that web measures.

    It is with them when it and the uploaded files are both in the site's
    persistent folder, wherever that is, or when it and one of ``STORES`` are
    under the site's root. Any other shared parent, such as ``/mnt``, may hold
    a disk for each. Only the settings are compared: web has no mount to look
    at.
    """
    path = paths[name]
    if path.parent == paths["media"].parent == paths["persistent_root"]:
        return False
    return not (
        path.is_relative_to(paths.root)
        and any(paths[store].is_relative_to(paths.root) for store in STORES)
    )


class DiskReader:
    """One web process's reading of the disk, and what it last logged of it."""

    def __init__(self):
        """Nothing is read, or logged, until the first page asks."""
        self.probe = HealthProbe(
            timeout=WAIT_SECONDS, ttl=TTL_SECONDS, stale=STALE_SECONDS
        )
        self.unread, self.error = False, None
        self.lock = Lock()

    def read(self, paths):
        """``read_disk``'s answer, or ``(None, None)``: bounded, never an error."""
        sizes = self.probe.read(lambda: self._observe(paths), unavailable=(None, None))
        self._log(sizes[0] is None)
        return sizes

    def _observe(self, paths):
        """Read, keeping only the type of an error: its text can hold a path."""
        self.error = None
        try:
            return read_disk(paths)
        except Exception as error:
            self.error = class_name_of(error)
            raise

    def _log(self, unread):
        """One line when pages can no longer say the figures, one when they can.

        Without an ``error_class``, the reading took too long.
        """
        with self.lock:
            if unread == self.unread:
                return
            self.unread = unread
            if unread:
                emit(
                    Event.REQUEST_COMPLETED,
                    level=logging.WARNING,
                    failure_kind=FailureKind.DISK_UNREAD,
                    error_class=self.error,
                )
            else:
                emit(Event.REQUEST_COMPLETED, failure_kind=FailureKind.DISK_READ_AGAIN)
