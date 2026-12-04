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

from parishkit import __version__
from parishkit.config import ConfigError

from .accounts.authority import _sync_directory
from .accounts.key_files import read_private
from .backup_sealing import (
    Recipient,
    SealError,
    key_check,
    parse_stored_key,
    seal,
)
from .observability import Event, FailureKind, emit
from .runtime_paths import (
    PROVISIONING_RECORD,
    RuntimeLayout,
    explicit_path,
    private_directory,
)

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
# The archived trees are small: branding images are at most a few megabytes
# each, and the hosted-file library (#346) at most 200 MB in all. Anything
# larger is not what this backup was designed for and stops before sealing.
MAX_FILES_BYTES = 512 * 1024 * 1024
# ASCII digits only: \d also matches other scripts' digits on str, which
# strptime accepts too, so a non-ASCII name could pass as a set's time.
SET_NAME = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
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


def archive_files(configuration, sink):
    """Tar the archived trees and the provisioning record, regular files only.

    Symlinks, devices and anything else are refused rather than followed or
    skipped silently: a tree that contains one is not the tree provisioning
    made. Members are named by tree, not by host path, so the restore moves
    each tree to wherever the deployment configures it. Online services write
    media while this runs, so a media file or directory that disappears
    before it is read is left out rather than failing the night's backup.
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
                except FileNotFoundError:
                    if name != "media":
                        raise
                    continue
    return total


def dump_database(configuration, sink, *, recipient):
    """Run pg_dump into the sealer; return the plaintext size and digest.

    The password reaches pg_dump through its environment, never its arguments.
    A failed dump leaves the sealed output unusable and is reported as one
    generic refusal plus the ``backup_dump_failed`` failure category in the
    process log; pg_dump's own stderr is drained and discarded.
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

    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment
    ) as process:
        reader = threading.Thread(target=drain, args=(process.stderr,), daemon=True)
        reader.start()
        count, digest = seal(process.stdout, sink, recipient=recipient, kind="database")
        # No time limit: a dump that never finishes is reported by the
        # backup_rpo_breach overdue alert, not by this command.
        process.wait()
        reader.join(timeout=30)
    if process.returncode != 0 or count == 0:
        # Tell the operator the database step failed, as distinct from the
        # configuration refusals the backup command reports by category.
        emit(
            Event.STARTUP_REJECTED,
            level=logging.ERROR,
            failure_kind=FailureKind.BACKUP_DUMP,
        )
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


def _prune(backups, now):
    """Remove complete local sets that ``retained`` does not keep.

    A failed run's directory has no manifest: it is left for inspection and
    never counts toward retention, so a run of failures cannot evict good
    sets. The operator removes failed directories by hand. Nothing is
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
    clock = time.monotonic()
    with _output_file(directory, DUMP) as sink:
        database_bytes, database_digest = dump_database(
            configuration, sink, recipient=recipient
        )
        _finish(sink)
    database_seconds = round(time.monotonic() - clock, 3)
    clock = time.monotonic()
    with tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024) as spool:
        archive_files(configuration, spool)
        spool.seek(0)
        with _output_file(directory, FILES) as sink:
            files_bytes, files_digest = seal(
                spool, sink, recipient=recipient, kind="files"
            )
            _finish(sink)
    files_seconds = round(time.monotonic() - clock, 3)
    check, check_code = key_check(recipient)
    manifest = {
        "version": 1,
        "application_version": __version__,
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
        application_version=__version__,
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
