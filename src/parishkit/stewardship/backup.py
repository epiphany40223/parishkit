"""The v1 backup: a sealed database dump and a sealed copy of the runtime's files.

One run writes a dated directory under the backups path holding the
PostgreSQL custom-format dump and a tar of the configuration and credentials
trees, each sealed to the human-held recipient key (the one an Administrator
configured in the portal, or else the installed ``backup_data`` file), and a
plaintext manifest
naming sizes, digests, durations and the key, never contents. The manifest
also names the image the set was taken under and the migrations its
database had applied, so ``restore-check`` can compare a set with a target
image before anything is restored (#608). Only a completed
run records a row; the scheduler reads the newest row to alert when a backup
is overdue, and the offline upgrade commands read it as the verified-backup
evidence a configured deployment requires. Copying the sets off the host is
the operator's cron job or, when an Administrator configured a Google Drive
folder, the off-site uploader's own cron line (``uploader_commands``, #235),
as the backup runbook says; the backup itself has no route out.
The reduced scope,
and what it defers, is the v1 launch scope's.
"""

import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from parishkit.child_start import start_child
from parishkit.config import ConfigError

from .accounts.authority import AuthorityStore, _sync_directory
from .accounts.key_files import read_private
from .backup_sealing import (
    Recipient,
    SealError,
    key_check,
    parse_stored_key,
    seal,
)
from .child_stop import GRACE_SECONDS, KILL_WAIT_SECONDS, stop_children
from .observability import Event, FailureKind, emit, emit_failure
from .runtime_paths import (
    PROVISIONING_RECORD,
    RuntimeLayout,
    explicit_path,
    private_directory,
)
from .version import VERSION

# The specification's window: a successful backup is required every 24 hours,
# and the offline upgrade commands accept one no older than that.
REQUIRED_WITHIN = timedelta(hours=24)
# Retention, applied alike on the host and in the Google Drive copy (see
# ``retained``): the operations specification's 30 daily and 12 monthly sets,
# plus every set from the last week so deploy and manual backups are not lost
# at once.
RECENT_WINDOW = timedelta(days=7)
DAILY_DAYS = 30
MONTHLY_MONTHS = 12
# A floor under the date rules: the newest sets kept whatever their dates, so
# a clock that jumps forward cannot age every set out in one run.
MINIMUM_SETS = 14
# Retention pauses (see ``retention_paused``) when the newest set is this far
# after the one before it, or when a set is dated this far after ``now``.
CLOCK_GAP = timedelta(days=2)
CLOCK_SKEW = timedelta(hours=1)
# Retention skipped because an off-site copy holds the copy lock is routine
# (INFO); once this many complete sets are already past the prune point (two
# days of skipped prunes at two backups a day) it is a WARNING, so a stuck
# lock shows in the cron output before the disk fills (#235, "Retention").
PAUSED_COPY_WARN_SETS = 4
# A failed run's directory (a set name, no manifest) is removed when a later
# run starts (#2704), except the newest one while it is younger than this,
# so an operator can still look at a run that has just failed.
FAILED_SET_KEPT = timedelta(days=1)
# The archived trees are small: branding images are at most a few megabytes
# each, and the hosted-file library (#346) at most 200 MB in all. Anything
# larger is not what this backup was designed for and stops before sealing.
MAX_FILES_BYTES = 512 * 1024 * 1024
# How often one run starts again when a configuration or credential file, or
# the active version, changes under it (#3805); then the run fails.
FILES_RESTARTS = 2
# The wait before starting again. One key replacement writes its files in
# bursts, and one burst must not use up every restart.
RESTART_PAUSE_SECONDS = 15
# How long a pass waits for a setting being saved to be active both in the
# files and in the database (usually about a second), and between two looks.
VERSIONS_WAIT_SECONDS = 30
VERSIONS_POLL_SECONDS = 1
# ASCII digits only: \d also matches other scripts' digits on str, which
# strptime accepts too, so a non-ASCII name could pass as a set's time.
SET_NAME = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
# How long a scheduled run waits for the backup lock before it records a
# timeout and exits (backup_commands holds the lock; the bound lives here so
# BACKUP_RUN_MIN_OUTER_SECONDS can name it without a circular import).
SCHEDULED_LOCK_SECONDS = 1800
# pg_dump's own time limit (PS-R-012, #2671 H6): far above a parish
# database's dump time (seconds to minutes) and well inside the twelve hours
# between scheduled runs. Anything that limits a whole backup run (the
# scripted upgrade's pre-upgrade backup) must allow
# BACKUP_RUN_MIN_OUTER_SECONDS, so this stop and its timeout record come
# first (PS-R-013).
DUMP_SECONDS = 2 * 60 * 60
# The stop's ``timeout`` in the process log (observability.TIMEOUT_LIMITS)
# and its durable entry's ``what`` (audit.schemas.TIMEOUT_KINDS, 0221).
DUMP_TIMEOUT = "backup_dump"
# How long the sealer and the stderr reader get to see their pipes end once
# pg_dump has ended or been stopped.
STREAM_WAIT_SECONDS = 30
# The least an outer limit on one whole backup run may be: the scheduled lock
# wait, then the dump's limit with child_stop's grace and reap, then the two
# thread joins after a stop (the sealer's and the stderr reader's). The files
# step and the manifest come on top and have no bound of their own (the
# files are capped by MAX_FILES_BYTES, a few seconds of work; the waits, and
# every pass but the last, count against DUMP_SECONDS instead), so a caller
# adds its own margin for them; the margin is not part of this floor. A
# timed-out dump skips them, and its durable timeout entry (at most a few
# seconds: audit.timeouts' slot wait, connect and statement limits) takes
# their place inside that margin; its process-log line comes first.
BACKUP_RUN_MIN_OUTER_SECONDS = (
    SCHEDULED_LOCK_SECONDS
    + DUMP_SECONDS
    + GRACE_SECONDS
    + KILL_WAIT_SECONDS
    + 2 * STREAM_WAIT_SECONDS
)
DUMP = "database.pgdump.sealed"
FILES = "files.tar.sealed"
MANIFEST = "manifest.json"


def _password(path):
    """Keep the SQL password in memory only, for the dump process environment."""
    value = read_private(path).removesuffix(b"\n")
    if not value or any(byte <= 32 or byte >= 127 for byte in value):
        raise ConfigError("The backup database password file is invalid.")
    return value.decode("ascii")


def _output_file(directory, name):
    """Create one owner-only output file that must not already exist."""
    descriptor = os.open(
        directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    return os.fdopen(descriptor, "wb")


def _finish(stream):
    """Make a completed output durable before the manifest names it."""
    stream.flush()
    os.fsync(stream.fileno())
    stream.close()


# Everything a replacement host needs beside the database: the authority and
# rendered documents, every credential, and the uploaded branding the restored
# database refers to.
ARCHIVED_TREES = ("config", "credentials", "media")
# The trees that must hold still from before the dump until they are archived,
# each with the category its restart is logged under. Media may change
# (``archive_files``).
STILL_TREES = {
    "config": FailureKind.BACKUP_RESTARTED_CONFIG,
    "credentials": FailureKind.BACKUP_RESTARTED_CREDENTIALS,
}


class FilesChanged(FileNotFoundError):
    """A configuration or credential file disappeared or changed (#3805).

    ``run_backup`` starts again on it. It stays a ``FileNotFoundError`` so
    that a run which gives up is reported as a missing file always was.
    ``tree`` names the tree, never the file.
    """

    def __init__(self, tree):
        super().__init__(f"The {tree} tree changed while it was backed up.")
        self.tree = tree


def tree_states(configuration):
    """What each still tree holds now: every path, and each file's identity.

    A save here writes a temporary file and renames it over the old one, so
    it shows as another inode; size and time also show an edit in place. A
    directory counts only by its presence: its time changes with any
    temporary file, even one that is gone again.
    """
    states = {}
    for name in STILL_TREES:
        state = states[name] = {}
        try:
            for path in configuration.paths[name].rglob("*"):
                found = path.lstat()
                state[path] = (
                    None
                    if stat.S_ISDIR(found.st_mode)
                    else (found.st_ino, found.st_size, found.st_mtime_ns)
                )
        except FileNotFoundError as error:
            raise FilesChanged(name) from error
    return states


def _directory(archive, name, metadata):
    """Record one owner-only directory, so extraction never widens its mode."""
    entry = tarfile.TarInfo(str(name))
    entry.type, entry.mode, entry.mtime = tarfile.DIRTYPE, 0o700, int(metadata.st_mtime)
    archive.addfile(entry)


def _file(archive, name, path, *, budget=MAX_FILES_BYTES):
    """Record one regular file from a single open descriptor; return its size.

    Opening first and then reading exactly the descriptor's size keeps a
    file replaced by rename (how branding is written) consistent, and refuses
    a symlink or special file rather than following it. The size bound is
    checked before any content is read.
    """
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode):
            raise ConfigError("The runtime trees contain a non-regular file.")
        if metadata.st_size > budget:
            raise ConfigError("The runtime trees exceed the backup bound.")
        entry = tarfile.TarInfo(str(name))
        entry.size, entry.mode, entry.mtime = (
            metadata.st_size,
            0o600,
            int(metadata.st_mtime),
        )
        archive.addfile(entry, stream)
    return metadata.st_size


def archive_files(configuration, sink, *, before):
    """Tar the archived trees and the provisioning record, regular files only.

    Symlinks, devices and anything else are refused rather than followed or
    skipped silently: a tree that contains one is not the tree provisioning
    made. Members are named by tree, not by host path, so the restore moves
    each tree to wherever the deployment configures it. Online services write
    media while this runs, so a media file or directory that disappears
    before it is read is left out rather than failing the night's backup.

    The configuration and credentials trees must stay as ``before``
    (``tree_states``) says until the whole archive is written. Otherwise it
    raises ``FilesChanged`` and ``sink`` holds nothing usable: a file may
    have gone, or, unnoticed by the reads alone, the active-version file may
    name a version saved after the tree was listed.
    """
    total = 0
    with tarfile.open(fileobj=sink, mode="w", format=tarfile.PAX_FORMAT) as archive:
        record = RuntimeLayout(configuration).provisioning_record
        total += _file(archive, PROVISIONING_RECORD, record)
        # Each file is bounded by what remains, before its content is read.
        for name in ARCHIVED_TREES:
            root = configuration.paths[name]
            _directory(archive, name, root.lstat())
            for path in sorted(root.rglob("*")):
                relative = Path(name) / path.relative_to(root)
                try:
                    metadata = path.lstat()
                    if stat.S_ISDIR(metadata.st_mode):
                        _directory(archive, relative, metadata)
                        continue
                    if not stat.S_ISREG(metadata.st_mode):
                        raise ConfigError(
                            "The runtime trees contain a non-regular file."
                        )
                    total += _file(
                        archive, relative, path, budget=MAX_FILES_BYTES - total
                    )
                except OSError as error:
                    gone = isinstance(error, FileNotFoundError)
                    if name in STILL_TREES:
                        # tarfile reports a file cut short under its reader
                        # as an OSError without an errno; a real I/O error
                        # has one and is not a reason to start again.
                        if gone or error.errno is None:
                            raise FilesChanged(name) from error
                        raise
                    if not gone:
                        raise
    after = tree_states(configuration)
    for name in STILL_TREES:
        if after[name] != before[name]:
            raise FilesChanged(name)
    return total


def _dump_failed():
    """Log the ``backup_dump_failed`` category for a dump that did not complete.

    It tells the operator the database step failed, as distinct from the
    configuration refusals the backup command reports by category.
    """
    emit(
        Event.STARTUP_REJECTED,
        level=logging.ERROR,
        failure_kind=FailureKind.BACKUP_DUMP,
    )


def record_dump_timeout(limit, elapsed):
    """Record pg_dump's stop at its limit: what, the limit, the time it ran.

    PS-R-014 (#2889): ``audit.timeouts.record_timeout`` writes the
    ``task_timed_out`` line to the process log first and then a durable
    entry System logs shows, on its own short-lived connection under the
    backup login, which may append timeout entries (the lock wait's
    ``lock_timeout`` writes the same way). It never raises: on a database
    without frozen migration 0221 (a scheduled backup while a users swap is
    pending, or a pre-upgrade backup before ``migrate``) or one that cannot
    be reached, the durable write fails, the process log says so, and the
    backup's own refusal follows unchanged. Its connect and statement
    limits are seconds, so a stuck database cannot hold the refusal up.
    Imported here, not at the top, so this module loads without Django.
    """
    try:
        from .audit.timeouts import record_timeout
    except Exception as error:
        # Never let the record replace the backup's own refusal: without
        # the timeout module the stop still reaches the process log here.
        emit_failure(error, level=logging.WARNING)
        return
    record_timeout(
        Event.TASK_TIMED_OUT,
        what=DUMP_TIMEOUT,
        level="WARNING",
        limit_seconds=limit,
        elapsed_seconds=elapsed,
        bind_task=False,
    )


def dump_database(configuration, sink, *, recipient, seconds=DUMP_SECONDS):
    """Run pg_dump into the sealer; return the plaintext size and digest.

    The password reaches pg_dump through its environment, never its arguments,
    and its standard input is ``/dev/null`` (PS-R-005). A failed dump leaves
    the sealed output unusable and is reported as one generic refusal plus
    the ``backup_dump_failed`` failure category in the process log; pg_dump's
    own stderr is drained and discarded.

    pg_dump has ``seconds`` in all (PS-R-012, #2671 H6). The sealer reads its
    output in a worker thread, so this thread keeps the limit even while the
    sealer is blocked on a stalled dump. Past the limit pg_dump is stopped
    with ``child_stop.stop_children`` (TERM, a grace, KILL, a bounded reap:
    PS-R-013, PS-R-015) and the stop is recorded with what, the limit and
    the elapsed time (``backup_dump``, PS-R-014), in the process log and
    durably (``record_dump_timeout``). A sealer failure, an interrupt or
    any other error stops pg_dump the same way, with no timeout record, and
    the original error is raised. pg_dump's custom format without
    ``--jobs`` starts no children, so it is stopped by its ``Popen`` handle,
    not as a group (the operations spec's restore-commands exception).
    """
    binary = shutil.which("pg_dump")
    if binary is None:
        raise ConfigError("pg_dump is not installed in this image.")
    db = configuration.postgres
    # Owners and privileges are kept: every definer function's REVOKE from
    # PUBLIC and every runtime grant live only in the ACLs, so a dump without
    # them restores a database the services' own admission refuses. The same
    # role names exist wherever the deployment's roles were provisioned.
    command = [
        binary,
        "--format=custom",
        "--host",
        db.host,
        "--port",
        str(db.port),
        "--username",
        db.user,
        "--dbname",
        db.name,
    ]
    environment = {
        "PGPASSWORD": _password(db.password_file),
        "PGCONNECT_TIMEOUT": str(db.connect_timeout),
        "PGSSLMODE": "disable",
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    }

    def drain(stream):
        """Read and discard pg_dump's diagnostics, so a chatty dump cannot stall.

        Its text can name hosts, roles and paths, and the log formatter drops
        free text anyway; the failure is reported by a reviewed event instead.
        """
        while stream.read(65536):
            pass

    started = time.monotonic()
    # Default signal state and an empty mask, whatever the service inherited
    # (PS-R-003, #2671 H10).
    process = start_child(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
    )
    # From here on the ``try`` below owns the process, so a failure or an
    # interrupt while the threads start still stops pg_dump.
    sealed = {}
    stopped = False

    def seal_output():
        """Seal pg_dump's output as it arrives; keep the result or the error."""
        try:
            sealed["result"] = seal(
                process.stdout, sink, recipient=recipient, kind="database"
            )
        except BaseException as error:  # re-raised by the calling thread
            sealed["error"] = error

    reader = threading.Thread(target=drain, args=(process.stderr,), daemon=True)
    sealer = threading.Thread(target=seal_output, daemon=True)
    try:
        reader.start()
        sealer.start()
        sealer.join(seconds)
        if sealer.is_alive():
            raise subprocess.TimeoutExpired(command, seconds)
        if "error" not in sealed:
            # The output has ended; pg_dump's exit is under the same limit.
            process.wait(timeout=max(0.0, started + seconds - time.monotonic()))
    except subprocess.TimeoutExpired:
        # The timeout record comes right after the reap, still inside the
        # stop's hold of Ctrl-C. A pg_dump that survives KILL is left
        # unreaped (PS-R-015); the record and the refusal still say the
        # dump did not finish.
        stop_children(
            [process],
            then=lambda: record_dump_timeout(seconds, time.monotonic() - started),
        )
        # Set only after the stop ran, as child_stop.run_limited does, so an
        # interrupt landing before it still reaches the stop in ``finally``.
        stopped = True
        sealer.join(STREAM_WAIT_SECONDS)
        _dump_failed()
        raise ConfigError("The database dump took too long.") from None
    finally:
        # Every other way out (a sealer failure, an interrupt, any error)
        # leaves pg_dump running: stop it here, with no timeout record.
        if not stopped and process.returncode is None:
            stop_children([process])
        # A thread that never started (its start failed) cannot be joined.
        if reader.ident is not None:
            reader.join(timeout=STREAM_WAIT_SECONDS)
        # A pipe is closed only once its reader is done with it.
        for thread, stream in ((sealer, process.stdout), (reader, process.stderr)):
            if not thread.is_alive():
                stream.close()
    if "error" in sealed:
        raise sealed["error"]
    count, digest = sealed["result"]
    if process.returncode != 0 or count == 0:
        _dump_failed()
        raise ConfigError("The database dump did not complete.")
    return count, digest


def set_started(name):
    """The UTC start time a set's name encodes, or None if it names no set.

    A set is named by its run's ``started_at`` in UTC, so names sort in time
    order. A name that matches the pattern but is not a real time is not
    treated as a set, so retention never removes it.
    """
    if not SET_NAME.fullmatch(name):
        return None
    try:
        return datetime.strptime(name, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def retained(names, now):
    """The set names retention keeps out of ``names``, as of ``now`` (UTC).

    ``names`` are complete sets only; the rules are keyed on each set's UTC
    start date, never on why it was taken (the manifest does not record
    whether a run was scheduled, a pre-upgrade or a manual one):

    - every set started within ``RECENT_WINDOW`` of ``now``, so a day of
      deploy or manual backups is not thinned at once;
    - the newest set of each of the last ``DAILY_DAYS`` UTC days, today
      included (the daily anchors);
    - the newest set of each of the last ``MONTHLY_MONTHS`` UTC months, this
      month included (the monthly anchors);
    - the newest ``MINIMUM_SETS`` sets, whatever their age, so retention
      never leaves too few sets behind (in particular, the newest set).

    An anchor is the newest set of a day or month that has ended, so it
    never changes once kept: a set pruned today is never one a later day's
    rules would have wanted.
    """
    times = {name: set_started(name) for name in names}
    keep = set(sorted(names)[-MINIMUM_SETS:])
    first_day = now.date() - timedelta(days=DAILY_DAYS - 1)
    first_month = now.year * 12 + now.month - MONTHLY_MONTHS
    daily, monthly = {}, {}
    # Oldest first, so each day's and month's entry ends as its newest set.
    for name in sorted(names):
        started = times[name]
        if started >= now - RECENT_WINDOW:
            keep.add(name)
        if started.date() >= first_day:
            daily[started.date()] = name
        if started.year * 12 + started.month > first_month:
            monthly[started.year, started.month] = name
    return keep | set(daily.values()) | set(monthly.values())


def retention_paused(names, now):
    """True, after logging a WARNING, when the clock looks wrong for pruning.

    Host and Drive retention share one clock, so a clock that jumped would
    thin both copies in the same run. Pruning is skipped when any set is
    dated more than ``CLOCK_SKEW`` after ``now`` (the clock went back), or
    when the newest set is more than ``CLOCK_GAP`` after the one before it
    (the clock jumped forward, or backups stopped for days). Either way the
    next run prunes normally once its own set is close to the last one, and
    ``MINIMUM_SETS`` still bounds what a persistent jump can remove.
    """
    times = sorted(set_started(name) for name in names)
    if times and times[-1] > now + CLOCK_SKEW:
        reason = FailureKind.BACKUP_RETENTION_FUTURE
    elif len(times) > 1 and times[-1] - times[-2] > CLOCK_GAP:
        reason = FailureKind.BACKUP_RETENTION_GAP
    else:
        return False
    # The category names which check fired, so the operator knows whether
    # to look for future-dated sets or at a jump (or a stop) in backups.
    emit(Event.TASK_FAILED, level=logging.WARNING, failure_kind=reason)
    return True


@contextmanager
def copy_lock_free(backups):
    """Hold the host's off-site copy lock if it is free; yield whether it was.

    The copy lock is an exclusive flock on the backups directory itself
    (``backup_offsite._copy_lock``, #235), which the off-site uploader holds
    for a whole copy. Retention only tries it, never waits, and holds it
    while it prunes, so it can never remove a set mid-upload and no copy
    starts on a set it is removing. No link is followed.
    """
    descriptor = os.open(backups, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(descriptor)


@contextmanager
def upgrade_lock_free(configuration):
    """Hold the upgrade lock shared unless an upgrade holds it; yield which.

    The upgrade lock (#3622) is a flock on the deployment's configuration
    directory. The upgrade's host half (``tools/stewardship-upgrade-host.sh``)
    holds it exclusively from just after its own step-1 backup to the end
    of its run, the offline work included. Every backup run takes it shared
    without waiting, before the startup interlock, and keeps it until it has
    let the interlock go, so once the host half holds it no backup holds the
    interlock or can take it: the offline commands' exclusive lease, which
    never waits (``startup_interlock``), cannot meet one. Backups share it
    with each other. Opened like the copy lock, so no link is followed and
    the backup profile's read-only mount of the directory is enough. A
    directory that cannot be opened is a refusal, never "free".
    """
    config = configuration.paths["config"]
    try:
        descriptor = os.open(config, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise ConfigError("The upgrade lock is unavailable.") from None
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        os.close(descriptor)


def _prune(backups, now):
    """Remove complete local sets that ``retained`` does not keep.

    A failed run's directory has no manifest: retention leaves it alone and
    never counts it, so a run of failures cannot evict good sets; a later
    run removes it when it starts (``_remove_failed_sets``). Nothing is
    removed while ``retention_paused`` says the clock looks wrong, or while
    an off-site copy holds the copy lock (``copy_lock_free``): that skip is
    an INFO line, or a WARNING once ``PAUSED_COPY_WARN_SETS`` complete sets
    are already past the prune point; the next backup prunes again.
    """
    with copy_lock_free(backups) as free:
        _prune_locked(backups, now, free=free)


def _prune_locked(backups, now, *, free):
    """``_prune``'s body, run with the copy lock held when ``free``."""
    sets = [
        path
        for path in backups.iterdir()
        if path.is_dir()
        and not path.is_symlink()
        and set_started(path.name)
        and (path / MANIFEST).is_file()
    ]
    names = [path.name for path in sets]
    if not free:
        past = len(set(names) - retained(names, now))
        emit(
            Event.TASK_FAILED,
            level=logging.WARNING if past >= PAUSED_COPY_WARN_SETS else logging.INFO,
            failure_kind=FailureKind.BACKUP_RETENTION_PAUSED_COPY,
        )
        return
    if retention_paused(names, now):
        return
    keep = retained(names, now)
    for path in sets:
        if path.name not in keep:
            shutil.rmtree(path)


def _has_manifest(directory):
    """Whether ``directory`` holds an entry named ``manifest.json``.

    Any entry counts, a link or a dangling one included, and so does a
    check that fails for any reason but the entry's absence: when unsure,
    the directory is treated as a set and kept.
    """
    try:
        os.lstat(os.path.join(directory, MANIFEST))
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def failed_sets(backups, current):
    """The directories failed runs left in ``backups``, oldest first (#2704).

    A run that fails before it writes its manifest leaves its directory (and
    perhaps a partial sealed dump) behind; nothing trusts it, since the
    manifest is the set's commit marker. Listed here are only real
    directories (a link, to a directory or not, is never listed or
    followed) whose name is a set's (``set_started`` reads a time from it),
    whose time is strictly before ``current``'s (the running set's name, so
    neither it nor a set dated after it is listed), and that hold no
    ``manifest.json`` (``_has_manifest``).
    """
    limit = set_started(current)
    found = []
    with os.scandir(backups) as entries:
        for entry in entries:
            started = set_started(entry.name)
            if (
                started is not None
                and started < limit
                and entry.is_dir(follow_symlinks=False)
                and not _has_manifest(entry.path)
            ):
                found.append((started, Path(entry.path)))
    return [path for _, path in sorted(found)]


def _remove_failed_sets(backups, current):
    """Remove the directories failed runs left, logging each one (#2704).

    ``run_backup`` calls this as it starts, with ``current`` its own set's
    name, under the backup lock its caller holds: no other run is writing a
    set, and only a run writes a manifest, so a directory listed by
    ``failed_sets`` stays without one. The newest is kept while it is
    younger than ``FAILED_SET_KEPT``, so a run that has just failed can be
    inspected. The off-site copy and ``restore-check`` read only sets with a
    manifest, so no copy lock is needed. Each removal is an INFO
    ``task_failed`` line (``backup_failed_set_removed``; the process log
    takes no set names). A directory that cannot be removed is a WARNING
    line and is tried again by the next run; the backup goes on either way.
    """
    failed = failed_sets(backups, current)
    if failed and (
        set_started(failed[-1].name) > set_started(current) - FAILED_SET_KEPT
    ):
        failed.pop()
    for path in failed:
        try:
            # rmtree refuses a link and does not follow links inside the
            # directory (shutil.rmtree.avoids_symlink_attacks on this host).
            shutil.rmtree(path)
        except OSError as error:
            emit_failure(error, level=logging.WARNING)
            continue
        emit(
            Event.TASK_FAILED,
            level=logging.INFO,
            failure_kind=FailureKind.BACKUP_FAILED_SET_REMOVED,
        )


class BackupKeyUnusable(ConfigError):
    """The key a backup would seal to is not an admitted key (#2548).

    A missing ``backup_data`` file, a one-line X25519 key, a key of another
    algorithm or a damaged configured value: the backup refuses before it
    writes anything, with its own process-log category and best-effort
    CRITICAL entry (``backup_commands.record_key_unusable``).
    """

    failure_kind = FailureKind.BACKUP_KEY_UNUSABLE


def recipient_from(document):
    """The backup key configured in one canonical configuration document, or None.

    An Administrator sets it on the portal's **Backup encryption key** page
    (#198) as the only setting of the key-less ``backup_key`` integration.
    A stored key that is not an admitted one refuses the backup rather
    than silently falling back to the installed file (no older form is
    admitted, #2548).
    """
    for record in document["sections"].get("integrations", []):
        if record["values"]["kind"] == "backup_key":
            try:
                return parse_stored_key(record["values"]["settings"]["public_key"])
            except SealError:
                raise BackupKeyUnusable(
                    "The configured backup key is not an admitted key."
                ) from None
    return None


def installed_recipient(configuration):
    """The installed ``backup_data`` file's key, admitted by the one parser."""
    try:
        return Recipient.load(RuntimeLayout(configuration).credential("backup_data"))
    except SealError:
        raise BackupKeyUnusable(
            "The installed backup key is missing or not an admitted key."
        ) from None


def configured_recipient():
    """The configured backup key from the active configuration, or None.

    The backup command reads it before the run starts, so a key applied
    before a backup's recorded start is the key that backup seals to.
    """
    from .accounts.runtime_models import SystemConfiguration

    runtime = (
        SystemConfiguration.objects.select_related("active_configuration")
        .only("active_configuration__canonical_document")
        .first()
    )
    if runtime is None or runtime.active_configuration is None:
        return None
    return recipient_from(runtime.active_configuration.canonical_document)


def recorded_image(configuration):
    """The image reference the provisioning record names.

    ``retarget-image`` rewrites the record whenever the deployment moves to
    another image, so it names the image the backup runs under: the complete
    ``…@sha256:`` reference in Production.
    """
    from .runtime_retarget import read_provisioning_record

    image = read_provisioning_record(RuntimeLayout(configuration).provisioning_record)[
        "image"
    ]
    if not isinstance(image, str) or not image:
        raise ConfigError("The provisioning record names no image.")
    return image


def database_version():
    """The ID of the configuration version active in the database, or None.

    The backup login reads it as it reads everything it dumps.
    """
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT active_configuration_id "
            "FROM public.stewardship_system_configuration"
        )
        row = cursor.fetchone()
    return None if row is None else row[0]


def active_versions(configuration):
    """The active configuration version's ID in the files and in the database.

    A manifest that cannot be read counts as naming none: such a site can
    still be backed up.
    """
    store = AuthorityStore(configuration.paths["authority"], None)
    try:
        reference = store.manifest_reference()
    except ConfigError:
        reference = None
    selected = None if reference is None else reference[0]
    return selected, database_version()


def _settled_versions(configuration):
    """``active_versions`` once both agree, or as they are after a bounded wait.

    A save selects its version in the files and then, about a second later,
    activates it in the database. A dump made in between, with the files as
    they are, is a set a restored site refuses. Some sites disagree for good
    (initial setup, a save that was interrupted, damage): those are backed
    up as they are, after the wait.
    """
    began = time.monotonic()
    while True:
        versions = active_versions(configuration)
        if (
            versions[0] == versions[1]
            or time.monotonic() - began >= VERSIONS_WAIT_SECONDS
        ):
            return versions
        time.sleep(VERSIONS_POLL_SECONDS)


def _write_pass(configuration, directory, recipient, *, seconds, versions):
    """Dump, then archive, once; return each output's size, digest and time.

    The configuration and credentials trees, and the active ``versions``,
    must not change from before the dump to the end of the archive. The
    archive is built in an unnamed temporary file and sealed into the set
    only once it is whole, so ``FilesChanged`` leaves at most the sealed
    dump in ``directory``.
    """
    before = tree_states(configuration)
    clock = time.monotonic()
    with _output_file(directory, DUMP) as sink:
        database = dump_database(
            configuration, sink, recipient=recipient, seconds=seconds
        )
        _finish(sink)
    database_seconds = round(time.monotonic() - clock, 3)
    clock = time.monotonic()
    with tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024) as spool:
        archive_files(configuration, spool, before=before)
        # The files can hold still while a save that waited longer than
        # _settled_versions does is activated in the database; and one could
        # be selected between that look and ``before``.
        if active_versions(configuration) != versions:
            raise FilesChanged("config")
        spool.seek(0)
        with _output_file(directory, FILES) as sink:
            files = seal(spool, sink, recipient=recipient, kind="files")
            _finish(sink)
    files_seconds = round(time.monotonic() - clock, 3)
    return (*database, database_seconds), (*files, files_seconds)


def _write_outputs(configuration, directory, recipient):
    """``_write_pass``, started again while files change under it (#3805).

    The dump is made again too. It is older than the archive, so an archive
    repeated alone would hold the very change that interrupted it, beside a
    database that does not know it: a selected configuration version that is
    not the database's active one, which a restored site refuses, or a
    credential file newer than its request.

    At most ``FILES_RESTARTS`` restarts, each after a short pause and only
    when what is left would fit another pass as long as the last.
    Everything before the last archive, the waits included, shares the one
    ``DUMP_SECONDS``, so the run's outer floor holds.
    """
    began = time.monotonic()
    restarts = 0
    while True:
        versions = _settled_versions(configuration)
        started = time.monotonic()
        try:
            return _write_pass(
                configuration,
                directory,
                recipient,
                seconds=int(DUMP_SECONDS - (started - began)),
                versions=versions,
            )
        except FilesChanged as error:
            now = time.monotonic()
            left = DUMP_SECONDS - (now - began)
            left -= RESTART_PAUSE_SECONDS + VERSIONS_WAIT_SECONDS
            if restarts == FILES_RESTARTS or left < max(now - started, 1):
                raise
            tree = error.tree
        restarts += 1
        emit(Event.TASK_FAILED, level=logging.INFO, failure_kind=STILL_TREES[tree])
        (directory / DUMP).unlink(missing_ok=True)
        time.sleep(RESTART_PAUSE_SECONDS)


def run_backup(configuration, *, record, migrations, recipient=None):
    """Write one sealed backup set and record it; return the manifest.

    `record` persists the completed run's facts (the caller owns the database
    session) and runs only after every output is durable, so a row never
    names a set that does not exist. Retention runs after the record.
    `recipient` is the Administrator-configured key, when there is one;
    otherwise the set is sealed to the installed ``backup_data`` file, and
    a file without an admitted key refuses (``BackupKeyUnusable``) before
    anything is written.
    `migrations` is the database's applied ``(app, name)`` set, which the
    caller reads in the backup's session; the shared startup lease keeps
    ``migrate`` from changing it during the dump.
    """
    # An authority moved outside the archived trees would be silently left out
    # of every set. Refuse here, at run time, not when topologies render: the
    # override stays a supported deployment, it just cannot be backed up.
    if not any(
        configuration.paths[name] == configuration.paths["authority"]
        or configuration.paths[name] in configuration.paths["authority"].parents
        for name in ARCHIVED_TREES
    ):
        raise ConfigError("The authority store must live inside an archived tree.")
    if recipient is None:
        recipient = installed_recipient(configuration)
    image = recorded_image(configuration)
    applied = sorted([str(app), str(name)] for app, name in migrations)
    if not applied:
        raise ConfigError("A backup needs the database's applied migrations.")
    backups = private_directory(explicit_path(configuration.paths["backups"]))
    started = datetime.now(UTC)
    directory = private_directory(
        backups / started.strftime("%Y%m%dT%H%M%SZ"), create=True
    )
    if any(directory.iterdir()):
        raise ConfigError("A backup set with this name already exists.")
    # Before the dump, so the space failed runs held is free for this one.
    _remove_failed_sets(backups, directory.name)
    (
        (database_bytes, database_digest, database_seconds),
        (files_bytes, files_digest, files_seconds),
    ) = _write_outputs(configuration, directory, recipient)
    check, check_code = key_check(recipient)
    manifest = {
        "version": 1,
        "application_version": VERSION,
        # What a restore needs (#608): the image this set was taken under and
        # the migrations its database had applied. Sets from earlier
        # releases lack both keys; restore-check then reads the dump.
        "image": image,
        "migrations": applied,
        "started_at": started.isoformat(),
        "completed_at": datetime.now(UTC).isoformat(),
        "recipient_fingerprint": recipient.fingerprint,
        # Decapsulating ``key_check`` with a kept private key prints
        # ``key_check_code``, so any kept copy of the key can be checked
        # against this set without Docker (operations "Manifest key check").
        # The documented command reads one member per line, as this
        # manifest is written. The manifest keeps version 1: its readers
        # ignore members they do not use.
        "key_check": check,
        "key_check_code": check_code,
        "database": {
            "file": DUMP,
            "plaintext_bytes": database_bytes,
            "plaintext_sha256": database_digest,
            "sealed_sha256": _sha256(directory / DUMP),
            "seconds": database_seconds,
        },
        "files": {
            "file": FILES,
            "plaintext_bytes": files_bytes,
            "plaintext_sha256": files_digest,
            "sealed_sha256": _sha256(directory / FILES),
            "seconds": files_seconds,
        },
    }
    encoded = json.dumps(manifest, indent=2, sort_keys=True).encode() + b"\n"
    with _output_file(directory, MANIFEST) as sink:
        sink.write(encoded)
        _finish(sink)
    _sync_directory(directory)
    _sync_directory(backups)
    record(
        started_at=started,
        database_bytes=database_bytes,
        files_bytes=files_bytes,
        manifest_digest=hashlib.sha256(encoded).hexdigest(),
        recipient_fingerprint=recipient.fingerprint,
        application_version=VERSION,
    )
    _prune(backups, datetime.now(UTC))
    return manifest


def _sha256(path):
    """Digest one sealed output for the manifest."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


class RecentBackupRequired(ConfigError):
    """A configured deployment asked to change without a backup in the window.

    The operator commands report every refusal with one generic line; this
    one also logs the ``upgrade_backup_required`` failure category, since the
    remedy is always the same.
    """


def require_recent_backup(cursor):
    """Refuse a configured change unless a backup is recorded in the window."""
    if not recent_backup_recorded(cursor):
        raise RecentBackupRequired(
            "Configured upgrades require upgrade admission: a backup recorded "
            "within 24 hours."
        )


def recent_backup_recorded(cursor):
    """True when a completed backup is recorded within the required window.

    The offline upgrade commands call this on a configured deployment before
    changing its schema or grants: the row is the evidence, the clock is the
    database's, and a missing table (a database older than this feature) is
    the same as no backup.
    """
    cursor.execute("SELECT to_regclass('public.stewardship_backup_run')")
    if cursor.fetchone()[0] is None:
        return False
    cursor.execute(
        "SELECT EXISTS(SELECT 1 FROM public.stewardship_backup_run "
        "WHERE completed_at>=clock_timestamp()-%s)",
        [REQUIRED_WITHIN],
    )
    return cursor.fetchone()[0]
