"""Backups and restores of Sync's database, and the checks where the
image's user can write.

The host-tooling spec's Backup and restore (decided by the PM on
2026-12-08), and these requirements:

- **The backup directory** (R-OTH-11): ``backup DIR`` takes an absolute,
  plain path (no ``.`` or ``..``, and no ``:`` or ``,``, which Podman's
  ``--volume`` reads as separators). DIR and every directory above it must
  be root's and writable by no group or others, a sticky one (``/tmp``)
  included: Podman resolves a ``--volume`` source by its path, after the
  walk, so if anyone else could rename the working directory there, they
  could put a link in its place and give the image's user a read-write
  mount of whatever it names. ``durable.Durable.walk_trusted`` walks to
  DIR from ``/`` one component at a time, with no link followed, checking
  each, and everything after is done through descriptors.
- **A dedicated directory** (the PM's decision of 2026-12-08, after the
  independent review): root publishes there a file whose bytes others
  can shape (the portal's forms, synced data), so DIR must never be a
  directory another program reads as root, such as a drop-in directory
  (``/etc/logrotate.d``). DIR itself must be root:root with no access for
  its group or others (0700), hold nothing but names this tool makes
  (``OWN_NAME``), and not be in Sync's state directory or a system tree
  (``DENIED``, compared with the names walked, never a string): checked
  through its descriptor once after the walk, before anything is made
  (``open_directory``).
- **The working directory**: ``.parishkit-sync-backup.PID-TOKEN`` in DIR,
  the one-off's own PID and token (``work_name``), made the image's
  user's, 0700, as it is made. Its descriptor is kept; before the one-off
  runs, and again before root reads what it wrote, the name is opened
  again from DIR's descriptor and must still be that very directory
  (device and inode), with that owner and mode (``Backup.recheck``).
- **The one-off** (R-OTH-4): no network, Sync's data volume, ``sync.yaml``
  read-only, the working directory read-write at ``paths.IMAGE_BACKUP``,
  and no keyring; it runs Sync's own ``backup PATH`` with PATH fixed
  (``paths.IMAGE_BACKUP / COPY``): no argument of the caller's reaches
  Sync (``backup_call``, the one builder of its call, which the host
  command's hold mode compares a held call with). ``backup_call`` also
  checks the working directory on the host (``work_problem``): its parent
  walked to and a dedicated directory as DIR must be, and it, opened
  there with no link followed, the image's user's 0700, so a held call
  cannot mount another directory.
- **The copy** (R-OTH-11): opened once from the working directory's
  descriptor with no link followed, it must be a regular file with one
  name, the image's user's (so root never reads, through a link the
  image's user made, a file that user could not read), and no larger
  than ``LARGEST`` (2 GiB), so root never writes more than that into
  DIR's filesystem, whose reserved blocks root may use. A database over
  2 GiB therefore cannot be backed up: a known bound, refused with the
  database's size and the limit. Its name is never used again: the image's user
  can change any name in the working directory, so only that descriptor
  is read.
- **Root's copy** (R-OTH-10, the PM's decision of 2026-12-08): what is
  published is never the image's user's file, which root cannot stop
  that user writing (an owner change revokes no descriptor or shared
  mapping opened before it), but a new file root makes in DIR through
  DIR's descriptor, 0600, with no name (``O_TMPFILE``), or, where the
  filesystem cannot make one, at ``WORK.tmp`` (``TEMPORARY``), removed on
  every path. Root copies into it the size the copy had when it was
  opened and no more, refuses it if that size changed meanwhile, checks
  SQLite's header in root's own copy (by its bytes: SQLite never opens a
  file as root on the host), and flushes it. This proves only that the
  published file is out of reach of anything the image's user held; it
  does not prove the content untampered, as the image's user may write
  the copy while root reads it. That user is the portal's, and can write
  the live database anyway, so a backup it shaped gives it nothing new.
- **Publishing** (R-DUR-21, R-DUR-22): the working directory's name in
  DIR is flushed as it is made; root's flushed copy is linked from its
  descriptor to the first free name of ``sync-STAMP.sqlite3``,
  ``sync-STAMP-2.sqlite3`` up to ``-100`` (STAMP the backup's start,
  UTC), never over anything, the new name checked to be that file
  (device and inode), its temporary name removed (one that cannot be is
  named, and counted as the file's second name), the file flushed again
  and checked to have that one name, and DIR flushed before "Backed up"
  is said. An interrupted backup leaves no file of a backup's name; a
  signal ends root's copy between its chunks.
- **Kept copies** (R-DUR-22): a failure after root's copy is flushed
  keeps it under the first free ``sync-STAMP.recovery.sqlite3`` (``-2``
  to ``-100``, ``RECOVERY``), linked from its descriptor, and names it.
  Before that (DIR's filesystem full, say: it needs about twice the
  backup's size while one runs), or if that link fails, the image's
  user's copy is left in the working directory, and said to be
  unverified: no name that user can change is ever said to hold the
  checked backup. On a full filesystem the message says to remove it
  promptly, since the portal may share that filesystem.
- **Cleanup**: the working directory is removed (its files by name, no
  link followed, then itself, then DIR flushed) once the one-off is gone;
  one the one-off may still use, or one holding the image's user's copy
  left unverified, is left and named. Other backups' working
  directories and temporary copies found in DIR are named, never
  removed.
- **The keys**: after a backup, the key IDs are listed from the keyring's
  file names, never a key's contents (R-OTH-10).
- **The restore** (R-OTH-12), which the host command never makes. It stages
  a rollback copy at ``paths.RESTORE_COPY``, in ``paths.RESTORING``
  (root's, group the image's, 0750; the copy 0440 the same way, so the
  image's user may read it but neither write nor change it, R-OTH-10),
  after checking SQLite's header, and runs ``restore_call``'s one-off
  (no network, the data volume, ``sync.yaml`` read-only, the staged copy
  read-only, no keyring), whose Sync ``restore`` checks the file is Sync's
  before it copies anything. The host command's hold mode never accepts
  that call. The updater's rollback (13.4) restores through ``calls``; its
  ``--go-back`` (14.5) will too.

Pure logic over ``durable`` and a ``run`` it is given, as ``oneoff``, so
all of it is tested against the fake host.
"""

import contextlib
import errno
import posixpath
import re
import stat

from parishkit.hosttools import output
from parishkit.hosttools.durable import ROOT, Mislinked, NotFlushed, TimedOut, Untrusted

from . import oneoff, paths

# The image's user and group (deploy/sync/Dockerfile's USER), who writes a
# backup's copy and reads a restore's.
IMAGE_USER = paths.ACCOUNT_ID

# A backup's working directory in DIR: this prefix, then the one-off's
# process ID and token. The dot keeps the name from ever being one run of
# 43 URL-safe characters, which the messages would scrub as a setup code
# (``paths.SETUP_CODE``).
WORK_PREFIX = ".parishkit-sync-backup."
# The copy's name in the working directory, and in the restore's.
COPY = paths.DATABASE
# How many names a backup tries: sync-STAMP.sqlite3, then -2 to -100.
NAMES = 100
# The first bytes of every SQLite database file.
HEADER = b"SQLite format 3\x00"
# The suffix of the names a backup keeps a copy under when it could not
# publish it: sync-STAMP.recovery.sqlite3, then -2 to -100.
RECOVERY = ".recovery"
# Root's copy's temporary name, after the working directory's, where the
# filesystem cannot make a file with no name (O_TMPFILE). It starts with
# WORK_PREFIX, so a later backup names one a power cut left.
TEMPORARY = ".tmp"
# What a full filesystem or quota says.
FULL = frozenset({errno.ENOSPC, errno.EDQUOT})
# What Podman's --volume reads as separators in a source.
SEPARATORS = (":", ",")
# What making a directory for another owner fails with on a filesystem
# that keeps no Linux owners (vfat, exFAT, CIFS, root-squashed NFS).
OWNERLESS = frozenset({errno.EPERM, errno.EINVAL, errno.EOPNOTSUPP, errno.EACCES})

# The limits of a backup's and a restore's one-off, and of the restore's
# copy into place, in seconds.
LIMIT = 1800.0

# What a backup directory may hold: only the names this tool makes there,
# so it is a directory of backups and nothing else, never a drop-in
# directory another program reads as root. A backup or a kept copy
# (``names``: sync-STAMP[-N][.recovery].sqlite3), a working directory
# (``work_name``) and root's temporary copy beside it (``TEMPORARY``).
OWN_NAME = re.compile(
    r"sync-[0-9]{8}T[0-9]{6}Z(-[1-9][0-9]*)?"
    + f"({re.escape(RECOVERY)})?"
    + r"\.sqlite3"
    + f"|{re.escape(WORK_PREFIX)}"
    + r"[1-9][0-9]*-[0-9a-f]{16}"
    + f"({re.escape(TEMPORARY)})?"
)
# Where a backup directory may never be, as the names walked below "/"
# (``Durable.walk_trusted``), each with everything under it: Sync's own
# state directory (a restore stages its copy there, and names a backup
# left would block the installer's rollback), and, as belt and braces,
# the system's trees, where other programs read files as root.
DENIED = (
    paths.STATE_DIR.parts[1:],
    *(("etc",), ("usr",), ("boot",), ("proc",), ("sys",), ("dev",), ("run",)),
    ("var", "spool"),
)
# The mode bits a backup directory itself may not have: none for its
# group or others (0700, root:root).
SHARED = 0o077
# The example of a dedicated backup directory that refusals suggest.
EXAMPLE = paths.BACKUP_EXAMPLE
# The command that makes it, as every refusal that suggests it gives it
# (``HOW``).
MAKE_EXAMPLE = f"sudo install -d -m 0700 {EXAMPLE}"

# The largest copy root makes, in bytes (2 GiB, as the refusal says): the
# disk budget's 1 GB for the portal's database (the deployment spec's
# Disk budget), with as much again as margin. The image's user writes the
# file root copies, so without a cap a huge one (sparse, say) would have
# root write until DIR's filesystem filled, its reserved blocks included.
# This alone bounds what root writes: a sparse file is not refused, as
# its blocks (st_blocks) are no sure sign (ZFS counts a write's blocks
# only seconds later, when its transaction group commits, and fsync does
# not hasten that; btrfs or ZFS compression can shrink a real copy as
# far). A larger database cannot be backed up: a known bound (the spec).
LARGEST = 2 * 1024**3
# Of a working directory that is left: Sync's first copy, with its sessions, may be
# in it still (``parishkit.sync.dbcopy``).
SIGNED_IN = (
    "It may hold who is signed in, so delete it once no backup runs, and copy it "
    "nowhere."
)

HOW = (
    "A backup is written there as Sync's own user, then copied and published "
    "by root, so DIR must be a directory of backups alone: root:root with "
    "mode 0700, holding nothing but this command's backups, outside the "
    "system's directories and Sync's own, and every directory above it "
    "root's and writable by no one else (not a shared one, such as the "
    "system's temporary directory), with no link on the way. "
    f"Make one, for example: {MAKE_EXAMPLE}"
)


class BackupError(Exception):
    """A backup that cannot go on: its message says why and what was
    made, if anything."""


class RestoreError(Exception):
    """A restore that cannot go on: its message says why."""


class Unusable(Exception):
    """A backup directory refused (``open_directory``): ``where`` is the
    directory found wanting (DIR, or one on the way to it), ``why`` what
    is wrong with it."""

    def __init__(self, where, why):
        super().__init__(f"{where} {why}")
        self.where = where
        self.why = why


def work_name(one_off):
    """The working directory's name for the one-off ``one_off``: the same
    process ID and token, so the two go together (hold mode ties the
    mount to the one-off it names)."""
    if not oneoff.is_name(one_off):
        raise ValueError(f"not a one-off's name: {one_off!r}")
    return WORK_PREFIX + one_off[len(oneoff.PREFIX) :]


def form_problem(directory):
    """Why ``directory`` (as given) cannot name a backup directory, or
    None: it must be absolute and plain (no ``.``, ``..`` or empty
    component but a trailing ``/``), with no ``:`` or ``,``."""
    root = str(paths.ROOT)
    if not directory.startswith(root) or directory.startswith(root * 2):
        return "is not an absolute path"
    trimmed = directory.rstrip(root) or root
    if posixpath.normpath(trimmed) != trimmed:
        return "has a '.' or '..' or an empty part in it"
    if any(separator in directory for separator in SEPARATORS):
        return "has a ':' or ',' in it, which Podman's --volume cannot take"
    return None


def open_directory(store, directory):
    """Walk to the backup directory ``directory`` from ``/``
    (``durable.Durable.walk_trusted``) and return its descriptor and the
    names in it, sorted; raise ``Unusable`` unless every directory on the
    way may be trusted and it is a dedicated backup directory
    (``_dedicated``)."""
    try:
        fd, walked = store.walk_trusted(paths.ROOT / directory)
    except Untrusted as refusal:
        raise Unusable(refusal.component, refusal.why) from None
    try:
        return fd, _dedicated(store, fd, directory, walked)
    except BaseException:
        store.close(fd)
        raise


def _dedicated(store, fd, directory, walked):
    """The names in the backup directory open at ``fd``, reached by the
    names ``walked``, sorted; raise ``Unusable`` unless it is a directory
    of backups alone: not in Sync's state directory or a system tree
    (``DENIED``), root:root with no access for its group or others
    (``SHARED``), and holding nothing but names this tool makes
    (``OWN_NAME``), the first other one named. Listed through its
    descriptor, so it is the directory the walk checked."""
    for denied in DENIED:
        if walked[: len(denied)] == denied:
            where = str(paths.ROOT) + str(paths.ROOT).join(denied)
            raise Unusable(
                directory,
                f"is in {where}, which is the system's or Sync's own; a backup "
                "directory must be one of its own",
            )
    found = store.fstat(fd)
    if found.st_gid != ROOT or found.st_mode & SHARED:
        raise Unusable(
            directory,
            f"is {found.st_uid}:{found.st_gid} with mode "
            f"{found.st_mode & 0o7777:04o}, not root:root with no access for "
            "its group or others (0700)",
        )
    try:
        listed = store.list_dir(fd)
    except OSError as error:
        raise Unusable(
            directory, f"could not be listed ({error.strerror or error})"
        ) from None
    for name in listed:
        if not OWN_NAME.fullmatch(name):
            raise Unusable(
                directory,
                f"holds {output.shown(name)}, which is not a backup's; a backup "
                "directory holds nothing else",
            )
    return listed


def names(stamp, suffix=""):
    """The names a backup started at ``stamp`` tries, in order; with
    ``suffix`` (``RECOVERY``), those it keeps a copy under that it could
    not publish."""
    return [f"sync-{stamp}{suffix}.sqlite3"] + [
        f"sync-{stamp}-{n}{suffix}.sqlite3" for n in range(2, NAMES + 1)
    ]


def backup_options(work):
    """A backup's one-off options: no network, Sync's data volume,
    ``sync.yaml`` read-only, and the working directory ``work`` read-write
    where Sync writes the copy; no keyring (R-OTH-4)."""
    return (
        *("--network", "none"),
        *("--volume", f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}"),
        *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
        *("--volume", f"{work}:{paths.IMAGE_BACKUP}"),
    )


def backup_call(what, one_off, image, work, store, limit=LIMIT):
    """The call that runs Sync's ``backup`` in the one-off ``one_off`` of
    ``image``, writing ``paths.IMAGE_BACKUP / COPY`` in the working
    directory ``work``: the flow's only builder of it, and the shape hold
    mode accepts. ``work`` must be absolute and plain, with no separator
    Podman reads, and named for this one-off (``work_name``), and be a
    backup's working directory on the host ``store`` reaches
    (``work_problem``); otherwise ``ValueError``."""
    work = str(work)
    # A trailing "/" fails the last test too: its basename is empty.
    if form_problem(work) or posixpath.basename(work) != work_name(one_off):
        raise ValueError(f"{what}: not this backup's working directory: {work!r}")
    problem = work_problem(store, work)
    if problem:
        raise ValueError(
            f"{what}: not this backup's working directory: {work!r} ({problem})"
        )
    copy = str(paths.IMAGE_BACKUP / COPY)
    return oneoff.run_call(
        what, one_off, image, backup_options(work), ("backup", copy), limit
    )


def work_problem(store, work):
    """Why ``work``, a working directory's path of a checked form, is not
    one a backup made, or None (R-OTH-11): its parent must be a dedicated
    backup directory, walked to as DIR is (``open_directory``), and
    ``work``, opened from that directory's descriptor with no link
    followed, a directory owned by the image's user with mode 0700, looked
    at through its own descriptor. So a held call (hold mode) cannot
    mount a directory anywhere else, or one anyone but root could have
    swapped, whatever its name."""
    path = paths.ROOT / work
    # An OSError of a look through a descriptor (fstat) is a refusal like
    # any other, never an exception out of hold mode (a traceback).
    try:
        fd, _ = open_directory(store, path.parent)
    except Unusable as refusal:
        return f"{refusal.where} {refusal.why}"
    except OSError as error:
        return f"{path.parent} could not be looked at ({error.strerror or error})"
    try:
        try:
            held = store.open_dir_at(fd, path.name)
        except OSError as error:
            return f"it could not be opened ({error.strerror or error})"
        try:
            found = store.fstat(held)
        except OSError as error:
            return f"it could not be looked at ({error.strerror or error})"
        finally:
            store.close(held)
    finally:
        store.close(fd)
    if (found.st_uid, found.st_gid) != (IMAGE_USER, IMAGE_USER):
        return f"it belongs to {found.st_uid}:{found.st_gid}, not Sync's own user"
    if found.st_mode & 0o7777 != 0o700:
        return f"its mode is {found.st_mode & 0o7777:04o}, not 0700"
    return None


def mounted_work(podman):
    """The working directory a ``run``'s arguments (Podman's, after the
    program) mount at ``paths.IMAGE_BACKUP``, or None: what hold mode
    gives ``backup_call`` to build the call it compares with."""
    suffix = f":{paths.IMAGE_BACKUP}"
    for at, argument in enumerate(podman[:-1]):
        value = podman[at + 1]
        if argument == "--volume" and value.endswith(suffix):
            return value[: -len(suffix)]
    return None


def restore_options():
    """The restore one-off's options: no network, Sync's data volume,
    ``sync.yaml`` read-only and the staged copy's directory read-only; no
    keyring (R-OTH-4)."""
    return (
        *("--network", "none"),
        *("--volume", f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}"),
        *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
        *("--volume", f"{paths.RESTORING}:{paths.IMAGE_RESTORE}:ro"),
    )


def restore_call(what, one_off, image, limit=LIMIT):
    """The call that runs Sync's ``restore`` of the staged copy in the
    one-off ``one_off`` of ``image``: the installer's (R-OTH-12), which the
    host command's hold mode never accepts."""
    copy = str(paths.IMAGE_RESTORE / COPY)
    return oneoff.run_call(
        what, one_off, image, restore_options(), ("restore", copy), limit
    )


def is_users(found):
    """Whether ``found`` is a plain file with one name, Sync's own user's: root must
    not read, through a link that user left, a file that the user could not read
    itself (R-OTH-11)."""
    plain = stat.S_ISREG(found.st_mode) and found.st_nlink == 1
    return plain and found.st_uid == IMAGE_USER


class Backup:
    """One ``backup DIR``: DIR's descriptor from the walk, the working
    directory's (with its device and inode as made), and whether the
    copy in it is kept. ``say`` says a message (the flow's)."""

    def __init__(self, store, say, directory):
        self.store = store
        self.say = say
        self.given = directory
        self.directory = None
        self.dir_fd = None
        self.work = None
        self.work_fd = None
        self.made = None
        # Whether the image's user's copy is left in the working directory
        # (R-DUR-22): only ``_unverified`` sets it, with the words that say
        # so, so no copy is ever left unsaid.
        self.kept = False
        # Root's copy's name in DIR, while it has one (``TEMPORARY``).
        self.temporary = None

    def prepare(self, one_off):
        """Walk to DIR and check it is a dedicated backup directory
        (``open_directory``), name other backups' working directories
        there, and make this one's, the image's user's 0700, noting its
        device and inode; return its path. ``recheck`` checks it before
        anything uses it."""
        problem = form_problem(self.given)
        if problem:
            raise BackupError(
                f"The backup directory {output.shown(self.given)} {problem}; "
                "nothing was backed up."
            )
        self.directory = paths.ROOT / self.given
        try:
            self.dir_fd, found = open_directory(self.store, self.directory)
        except Unusable as refusal:
            raise BackupError(
                f"The backup directory {output.shown(self.given)} cannot be used: "
                f"{output.shown(str(refusal.where))} {refusal.why}. {HOW}. "
                "Nothing was backed up."
            ) from None
        others = [n for n in found if n.startswith(WORK_PREFIX)]
        if others:
            listed = ", ".join(output.shown(str(self.directory / n)) for n in others)
            self.say(
                f"Note: {listed} is another backup's working directory or "
                "temporary copy (one killed outright, or one that runs now); "
                f"it is left as it is. {SIGNED_IN}"
            )
        self.work = work_name(one_off)
        try:
            self.work_fd = self.store.make_dir_at(
                self.dir_fd, self.work, 0o700, IMAGE_USER, IMAGE_USER
            )
        except OSError as error:
            self.work = None
            hint = ""
            if error.errno in OWNERLESS:
                hint = (
                    ": it must be on a local Linux filesystem that keeps owners "
                    "and hard links (not vfat or exFAT, a CIFS share or a "
                    "root-squashed NFS export); back up to such a directory, "
                    "then copy the file where it should go"
                )
            raise BackupError(
                f"Could not make a working directory in {output.shown(self.given)} "
                f"for Sync's own user ({error.strerror or error}){hint}. "
                "Nothing was backed up."
            ) from None
        found = self.store.fstat(self.work_fd)
        self.made = (found.st_dev, found.st_ino)
        # The working directory's name on the disk before anything is
        # kept in it: a copy kept there after a later failure must
        # survive a power cut along with its directory (R-DUR-21,
        # R-DUR-22).
        try:
            self.store.flush_open("the backup", str(self.directory), self.dir_fd)
        except NotFlushed as error:
            raise BackupError(
                f"Could not flush {output.shown(self.given)} to the disk "
                f"({error.error}); nothing was backed up."
            ) from None
        return self.directory / self.work

    def _as_made(self, found):
        """Refuse unless ``found`` is a directory the image's user's, 0700,
        at the device and inode made (in DIR, so on DIR's filesystem)."""
        if (
            not stat.S_ISDIR(found.st_mode)
            or (found.st_uid, found.st_gid) != (IMAGE_USER, IMAGE_USER)
            or found.st_mode & 0o7777 != 0o700
            or (found.st_dev, found.st_ino) != self.made
        ):
            raise BackupError(
                f"The backup's working directory {self._shown_work()} is not the "
                "one that was made (its owner, mode or file changed); nothing "
                "was backed up."
            )

    def recheck(self):
        """The working directory is still the one made (R-OTH-11): its
        name, opened again from DIR's descriptor with no link followed and
        looked at through that descriptor, is the directory made (its
        device and inode), with the owner and mode it was made with. Being
        that inode, it is the kept descriptor's directory too. Before the
        one-off runs, and before root reads what it wrote."""
        try:
            fd = self.store.open_dir_at(self.dir_fd, self.work)
        except OSError as error:
            raise BackupError(
                f"The backup's working directory {self._shown_work()} is not the "
                f"one that was made ({error.strerror or error}); nothing was "
                "backed up."
            ) from None
        try:
            found = self.store.fstat(fd)
        finally:
            self.store.close(fd)
        self._as_made(found)

    def publish(self, stamp):
        """Copy the backup the one-off wrote into a new file of root's,
        check and flush that, link it to the first free backup name in DIR
        and flush DIR; return the name (R-DUR-21, R-DUR-22, R-OTH-10).

        The working directory is the image's user's, so any process of
        that user may change its names, or write the copy, at any moment
        (R-OTH-11). The copy's name is therefore opened once, with no link
        followed, and only that descriptor is read; what is published is
        root's own file (``_root_copy``), which nothing the image's user
        opened can reach."""
        self.recheck()
        where = self._shown_work(COPY)
        try:
            source = self.store.open_read_at(self.work_fd, COPY)
        except OSError as error:
            raise BackupError(
                f"The backup {where} is not a plain file ({error.strerror or error}); "
                "nothing was backed up."
            ) from None
        try:
            size = self._checked(source, where)
            copy = self._root_copy(source, size, where)
            try:
                return self._link(copy, stamp, where)
            finally:
                self.store.close(copy)
        finally:
            left = self._drop_temporary()
            if left is not None:
                self.say(
                    f"Note: root's temporary copy "
                    f"{output.shown(str(self.directory / self.temporary))} could "
                    f"not be removed ({left.strerror or left}); remove it."
                )
            self.store.close(source)

    def _checked(self, source, where):
        """The size of the copy open at ``source``, refused unless it is a
        regular file with one name, the image's user's (``is_users``).
        It must also be no larger than
        ``LARGEST``: root copies that many bytes into DIR's filesystem, so
        a larger database cannot be backed up (a known bound)."""
        found = self.store.fstat(source)
        if not is_users(found):
            raise BackupError(
                f"The backup {where} is not a plain file with one name that "
                "Sync's own user wrote; nothing was backed up."
            )
        size = found.st_size
        if size > LARGEST:
            raise BackupError(
                f"The database is {size} bytes (its copy {where}); backups are "
                f"limited to 2 GiB ({LARGEST} bytes), so it cannot be backed up "
                "with this command. Nothing was backed up."
            )
        return size

    def _root_copy(self, source, size, where):
        """Make root's copy in DIR (``durable.Durable.make_private_at``:
        0600, with no name, or at the working directory's name with
        ``TEMPORARY`` after it), fill, check and flush it (``_fill``), and
        return its descriptor (R-OTH-10)."""
        try:
            copy, self.temporary = self.store.make_private_at(
                self.dir_fd, self.work + TEMPORARY
            )
        except OSError as error:
            raise BackupError(
                f"Could not make root's copy of the backup in "
                f"{output.shown(self.given)} ({self._why(error, size)}), so nothing "
                f"was published; {self._unverified(where)}.{self._full(error, where)}"
            ) from None
        try:
            self._fill(source, copy, size, where)
        except BaseException:
            with contextlib.suppress(OSError):
                self.store.close(copy)
            raise
        return copy

    def _fill(self, source, copy, size, where):
        """Copy into root's copy, open at ``copy``, the ``size`` bytes the
        image's user's copy had when it was opened, and no more; refuse it
        (nothing backed up) if that file's size changed meanwhile, or if
        root's own copy, read back, does not start with SQLite's header;
        then flush it (R-DUR-21).

        What this proves is only that root's copy is out of reach of
        anything the image's user held; the bytes are whatever that user's
        file held as root read them (see the module's docstring)."""
        try:
            copied = self.store.copy_open(
                source, copy, size, LIMIT, "root's copy of the backup"
            )
            after = self.store.fstat(source).st_size
            header = self.store.pread(copy, len(HEADER), 0)
        except OSError as error:
            raise BackupError(
                f"Could not copy the backup into root's copy "
                f"({self._why(error, size)}), so nothing was published; "
                f"{self._unverified(where)}.{self._full(error, where)}"
            ) from None
        except TimedOut as error:
            raise BackupError(
                f"{error}, so nothing was published; {self._unverified(where)}."
            ) from None
        if (copied, after) != (size, size):
            raise BackupError(
                f"The backup {where} changed size while root copied it ({size} "
                f"bytes when it was opened, {copied} read, {after} after): Sync's "
                "own user was still writing it, so nothing was backed up."
            )
        if header != HEADER:
            raise BackupError(
                f"The backup {where} is not an SQLite database; nothing was backed up."
            )
        try:
            self.store.flush_open("the backup", "root's copy of the backup", copy)
        except NotFlushed as error:
            raise BackupError(
                f"Could not flush root's copy of the backup to the disk "
                f"({self._why(error.error, size)}), so nothing was published; "
                f"{self._unverified(where)}.{self._full(error.error, where)}"
            ) from None

    def _link(self, copy, stamp, where):
        """Link root's flushed copy, open at ``copy``, to the first free
        backup name in DIR, remove its temporary name if it has one, check
        that it has that one name, and flush DIR (R-DUR-21, R-DUR-22). A
        failure keeps a copy and says where (``_kept``)."""
        stamped = names(stamp)
        given = output.shown(self.given)
        try:
            if self.temporary is not None:
                # The temporary's name on the disk before the link (R-DUR-21).
                self.store.flush_open("the backup", given, self.dir_fd)
            name = self.store.link_new(copy, self.dir_fd, stamped)
        except FileExistsError:
            raise BackupError(
                f"Every backup name from {stamped[0]} to {stamped[-1]} in "
                f"{given} is taken; {self._kept(copy, stamp, where)}."
            ) from None
        except Mislinked as wrong:
            named = output.shown(str(self.directory / wrong.name))
            fate = (
                "it was removed"
                if wrong.removed
                else "it could not be removed: remove it and never use it"
            )
            raise BackupError(
                f"The new backup name {named} did not reach root's copy of the "
                f"backup, so {fate}; nothing was published, and "
                f"{self._kept(copy, stamp, where)}."
            ) from None
        except (OSError, NotFlushed) as error:
            why = error.error if isinstance(error, NotFlushed) else error
            raise BackupError(
                f"Could not publish the backup in {given} "
                f"({why.strerror or why}); {self._kept(copy, stamp, where)}."
            ) from None
        published = output.shown(str(self.directory / name))
        left = self._drop_temporary()
        # Root made the file with no other name, in a directory only root
        # can change: one name more is something nothing here did. A
        # temporary name that could not be removed is the one expected.
        expected = 1 if left is None else 2
        links = self.store.fstat(copy).st_nlink
        if links != expected:
            raise BackupError(
                f"Root's copy of the backup had {links} names once linked to "
                f"{published}, not {'one' if expected == 1 else 'two'}, so that name "
                f"{self._unpublish(name)}; nothing was published, and "
                f"{self._unverified(where)}."
            )
        try:
            # Root's copy again, then DIR: the link's change to the file
            # (its link count) is on the disk on any filesystem, not only
            # on those whose directory flush carries it (ext4, XFS).
            self.store.flush_open("publishing the backup", published, copy)
            self.store.flush_open("publishing the backup", given, self.dir_fd)
        except NotFlushed as error:
            # Root's copy is the one named; the image's user's goes.
            raise BackupError(
                f"The backup is at {published}, but {error.failed} could not be "
                f"flushed to the disk ({error.error}), so a power cut may still "
                "lose it: do not rely on it, make another."
            ) from None
        if left is not None:
            self.say(f"Note: {self._left_temporary(left, published)}.")
            self.temporary = None
        return name

    def _kept(self, copy, stamp, where):
        """Keep root's flushed copy, open at ``copy``, under the first free
        recovery name in DIR (``RECOVERY``), linked from its descriptor and
        DIR flushed, and say where; if it cannot be linked, leave the image's
        user's copy instead (``_unverified``). Every name said is root's
        (R-DUR-22)."""
        try:
            name = self.store.link_new(copy, self.dir_fd, names(stamp, RECOVERY))
        except (OSError, Mislinked):
            return self._unverified(where)
        kept = output.shown(str(self.directory / name))
        left = self._drop_temporary()
        also = ""
        if left is not None:
            also = f"; {self._left_temporary(left, kept)}"
            self.temporary = None
        try:
            # Root's copy again after the link, then DIR (as ``_link``).
            self.store.flush_open("keeping the backup", kept, copy)
            self.store.flush_open("keeping the backup", kept, self.dir_fd)
        except NotFlushed as error:
            return (
                f"root's checked copy is at {kept} (root's, 0600), but it could "
                f"not be flushed to the disk ({error.error}), so a power cut may "
                f"lose it, and {self._unverified(where)}{also}"
            )
        return f"root's checked copy is kept at {kept} (root's, 0600){also}"

    def _unverified(self, where):
        """Leave the image's user's copy in the working directory, and say
        so plainly: that user can change the file and its name at any
        moment, so whatever is there may not be the backup (R-DUR-22).
        These are the only words a kept file the image's user can write
        ever gets."""
        self.kept = True
        return (
            f"Sync's own user's copy is left at {where}, unverified: Sync's own "
            "user can change that file and its name, so it may not be this "
            "backup; check it before relying on it"
        )

    def _why(self, error, size):
        """``error`` in words; a full filesystem or quota (``FULL``) also
        says how much room a backup needs."""
        said = error.strerror or str(error)
        if error.errno in FULL:
            said += (
                f"; {output.shown(self.given)}'s filesystem needs about twice the "
                "backup's size free while a backup runs, as root copies it beside "
                f"Sync's own user's copy; this backup is {size} bytes"
            )
        return said

    def _full(self, error, where):
        """For a full filesystem or quota (``FULL``), a sentence after the
        message saying to remove the image's user's copy left at ``where``
        promptly; otherwise nothing. Left there it keeps DIR's filesystem
        full, and if Sync's data is on that filesystem too, the portal
        cannot write meanwhile."""
        if error.errno not in FULL:
            return ""
        return (
            f" Remove {where} promptly once you have looked at it: while it is "
            f"there, {output.shown(self.given)}'s filesystem stays full, and if "
            "Sync's data is on that filesystem too, the portal cannot write."
        )

    def _unpublish(self, name):
        """Remove the name ``name`` root just linked in DIR and flush DIR;
        say what came of it."""
        try:
            self.store.unlink_at(self.dir_fd, name)
            self.store.flush_open("removing the backup", name, self.dir_fd)
        except (OSError, NotFlushed):
            return "could not be removed: remove it and never use it"
        return "was removed"

    def _drop_temporary(self):
        """Remove root's copy's temporary name, if it has one; return the
        ``OSError`` if that fails, the name then kept in ``temporary``, or
        None. Never raised: the caller says it (``_left_temporary``), as a
        failure's error is the one that led here. A name left, or brought
        back by a power cut, a later backup names too."""
        if self.temporary is None:
            return None
        try:
            self.store.unlink_at(self.dir_fd, self.temporary)
        except OSError as error:
            return error
        self.temporary = None
        return None

    def _left_temporary(self, error, named):
        """Words saying that root's copy's temporary name, which could not
        be removed (``error``), is left as a second name of the file
        ``named`` (R-DUR-22: every copy kept is named)."""
        left = output.shown(str(self.directory / self.temporary))
        return (
            f"root's temporary name {left} could not be removed "
            f"({error.strerror or error}); it is a second name of {named}, "
            "root's, 0600: remove that name"
        )

    def tidy(self, one_off_gone):
        """Cleanup: remove the working directory, unless the one-off may
        still use it or it holds a kept copy (either is said, naming it),
        then close the descriptors. Only the copy's files are removed, by
        name, no link followed; anything else left is named."""
        try:
            if self.work_fd is not None:
                if not one_off_gone:
                    self.say(
                        f"Left the backup's working directory {self._shown_work()}, "
                        "as its one-off container may still use it: wait until that "
                        f"is gone. {SIGNED_IN}"
                    )
                elif not self.kept:
                    self._remove_work()
        finally:
            for fd in (self.work_fd, self.dir_fd):
                if fd is not None:
                    self.store.close(fd)
            self.work_fd = self.dir_fd = None

    def _remove_work(self):
        """Remove what is in the working directory (anything but a
        directory, by name), then the directory itself, if its name is
        still the one made; say what is left."""
        left = []
        for name in self.store.list_dir(self.work_fd):
            try:
                self.store.unlink_at(self.work_fd, name)
            except OSError:
                left.append(name)
        try:
            fd = self.store.open_dir_at(self.dir_fd, self.work)
            try:
                found = self.store.fstat(fd)
            finally:
                self.store.close(fd)
            if left or (found.st_dev, found.st_ino) != self.made:
                raise OSError(errno.ENOTEMPTY, "not empty, or not the one made")
            self.store.remove_dir_at(self.dir_fd, self.work)
        except OSError as error:
            self.say(
                f"Left the backup's working directory {self._shown_work()} "
                f"({error.strerror or error}). {SIGNED_IN}"
            )
            return
        # The removal on the disk, so a power cut cannot bring the working
        # directory back for every later backup to name.
        try:
            self.store.flush_open(
                "removing the backup's working directory",
                output.shown(self.given),
                self.dir_fd,
            )
        except NotFlushed as error:
            self.say(
                f"Note: {output.shown(self.given)} could not be flushed after the "
                f"backup's working directory was removed ({error.error}); after a "
                f"power cut, {self._shown_work()} may be back. {SIGNED_IN}"
            )

    def _shown_work(self, *more):
        """The working directory (or a name in it), shown bounded."""
        return output.shown(str(self.directory.joinpath(self.work, *more)))


def key_ids(store):
    """The key IDs in the keyring, from its file names (``ID.key``) only,
    never a key's contents (R-OTH-10); None if it cannot be listed."""
    try:
        found = store.entries(paths.KEYRING)
    except OSError:
        return None
    return [name[: -len(".key")] for name in found if name.endswith(".key")]


def stage_restore(store, source, limit=LIMIT):
    """Put a copy of ``source`` (the installer's rollback copy) where the
    restore one-off reads it (``paths.RESTORE_COPY``), refusing a file that
    is not an SQLite database before copying (R-OTH-12): the directory
    root's with the image's group, 0750, the copy 0440 so, made with that
    owner and mode, flushed with its directory, within ``limit`` (R-DUR-20).
    What an earlier restore left is removed first (``clear_restoring``)."""
    reader = store.open_read(source)
    try:
        header = store.read_open(reader, len(HEADER))
    finally:
        store.close(reader)
    if header != HEADER:
        raise RestoreError(
            f"{output.shown(str(source))} is not an SQLite database; nothing was "
            "restored."
        )
    clear_restoring(store)
    store.make_dir(paths.RESTORING, 0o750, 0, IMAGE_USER)
    store.copy_bounded(
        source,
        paths.RESTORE_COPY,
        limit,
        f"copying {source} for the restore",
        mode=0o440,
        gid=IMAGE_USER,
    )
    # copy_bounded flushes the copy; its name is its directory's.
    store.flush(f"copying {source} for the restore", [paths.RESTORING])


def clear_restoring(store):
    """Remove what a restore left (R-PROC-11): ``paths.RESTORE_COPY`` and
    ``paths.RESTORING``, by those names only. Anything else in it is
    refused, naming it: nothing else is ever put there."""
    try:
        found = store.entries(paths.RESTORING)
    except FileNotFoundError:
        return
    except OSError as error:
        # A link or file there (ELOOP, ENOTDIR): nothing a restore makes.
        raise RestoreError(
            f"{paths.RESTORING} is not the directory a restore makes "
            f"({error.strerror or error}); nothing was restored. Look at it, "
            "remove it, then run this again."
        ) from None
    others = [name for name in found if name != COPY]
    if others:
        raise RestoreError(
            f"{paths.RESTORING} holds {output.shown(', '.join(others))}, which no "
            "restore put there; nothing was restored. Look at it, remove it, "
            "then run this again."
        )
    store.remove(paths.RESTORE_COPY)
    fd = store.open_trusted(paths.STATE_DIR)
    try:
        store.remove_dir_at(fd, paths.RESTORING.name)
        store.flush_open("removing the restore's copy", str(paths.STATE_DIR), fd)
    finally:
        store.close(fd)
