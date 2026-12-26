"""Compare a backup set with this image before anything is restored (#608).

Every service refuses to start unless the database's applied migrations are
exactly the image's (``runtime_database.require_current_schema``), so a set
restored under the wrong image fails closed, but only after the restore,
when the services refuse to start. ``pk-stewardship restore-check`` asks the
same question first, in the target image, with no database and no secret:

* the set's applied migrations come from its plaintext manifest (sets taken
  since #608 record them) or from its decrypted dump's ``django_migrations``
  rows, read with ``pg_restore``; when both are given they must agree, or
  the manifest does not describe that dump;
* the image's are its own migration files (``upgrade_check.disk_migrations``).

The report is one JSON document: ``match`` when the two sets are equal,
otherwise ``mismatch`` with the migrations the set lacks (it would need
forward migrations) and the ones this image does not know (the wrong or an
older image). For every gap it names the set's own image
(``use_image``), which is the one to restore with.

One gap is not a mismatch: a set this same release took that lacks only
migrations among the users swap and what depends on it (#952). Its repeated
upgrade took it after its migrations stopped partway (between the users
upgrade's two migrations, or, since #3191, partway through any later
release's), and it restores that state under this image; it is reported as
``swap_pending``, and the restored deployment finishes the remaining
migrations before any service starts. Such a set is never the restore
point for going back to the previous release: that is the first run's
step-1 set, which the previous image took before any migration. A set
another release took is a mismatch even when it lacks nothing else: nearly
every later migration depends on the swap, so an ordinary older set does
(#3728). The command reads only the files it is given and changes nothing.
"""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from parishkit.config import ConfigError

from .child_stop import LimitReached, run_limited
from .observability import Event, configure_logging, emit, emit_failure
from .version import VERSION as APPLICATION_VERSION

# A manifest is a few kilobytes; the migration list adds a few more.
MAX_MANIFEST_BYTES = 1024 * 1024
# How long pg_restore may take to read the migration rows from a dump. It
# reads the dump's table of contents and seeks to that one table, so even a
# large dump takes seconds; the limit only bounds a damaged or hostile one.
DUMP_READ_SECONDS = 600
# The reviewed name of that limit in the timeout line (observability).
DUMP_READ = "restore_check_dump"
# Exit codes: the sets match; the check was refused; they differ; this
# release took the set with its own migrations half done (#952, #3191), so
# it restores under this image into that state.
MATCH, REFUSED, MISMATCH, SWAP_PENDING = 0, 2, 3, 4
# Django app labels and migration names, as this code base writes them.
APP = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
NAME = re.compile(r"^[0-9A-Za-z_]{1,255}$")
# A release version, as the backup record's own constraint admits it.
VERSION = re.compile(r"^[0-9A-Za-z.+-]{1,40}$")
# An image reference: printable, no whitespace, bounded.
IMAGE = re.compile(r"^[!-~]{1,512}$")
COPY = re.compile(r"^COPY public\.django_migrations \(([a-z_, ]+)\) FROM stdin;$")


# What to do about each refusal, by its fixed reason. A manifest problem, a
# dump problem and a mix-up between them each need a different fix, so one
# generic hint would send the operator to the wrong file.
_MANIFEST = "pass --manifest the set's own manifest.json, copied whole"
_DUMP = (
    "pass --dump the set's database.pgdump as backup-open decrypted it, copied whole"
)
ADVICE = {
    "An explicit manifest is required.": "pass --manifest the set's manifest.json",
    "The manifest is too large.": _MANIFEST,
    "The manifest is not JSON.": _MANIFEST,
    "The manifest has an unknown shape.": _MANIFEST,
    "The manifest's image is malformed.": _MANIFEST,
    "The manifest's migration list is malformed.": _MANIFEST,
    "This set's manifest lists no migrations; pass its decrypted dump.": (
        "the set is from before this check: add --dump with its decrypted "
        "database.pgdump"
    ),
    "pg_restore is not installed in this image.": (
        "run the check in the release image, which ships pg_restore"
    ),
    "Reading the dump took too long.": _DUMP,
    "pg_restore did not end after it was killed.": (
        "the stopped pg_restore is still running; restart the container "
        "before you try again"
    ),
    "The dump could not be read.": _DUMP,
    "The dump holds no migration records.": _DUMP,
    "The dump's migration records are malformed.": _DUMP,
    "The manifest does not describe this dump.": (
        "the manifest and the dump come from different sets: pass the two "
        "files from the same set directory"
    ),
}
# Any other failure (a missing or unreadable file, say) is reported without
# its text, which could name a path.
GENERIC_ADVICE = (
    "check that the files exist and that this user can read them; pass the "
    "set's manifest.json and, for a set from before this check, its "
    "decrypted database.pgdump"
)


class RestoreCheckRefused(ConfigError):
    """The inputs cannot be compared; the reason is a fixed sentence in
    ``ADVICE``, which says what to do about it."""


def _migration_set(value):
    """A manifest's ``migrations`` list as a set of ``(app, name)`` pairs."""
    if type(value) is not list or not value:
        raise RestoreCheckRefused("The manifest's migration list is malformed.")
    pairs = set()
    for item in value:
        if (
            type(item) is not list
            or len(item) != 2
            or not all(type(part) is str for part in item)
            or not APP.match(item[0])
            or not NAME.match(item[1])
        ):
            raise RestoreCheckRefused("The manifest's migration list is malformed.")
        pairs.add((item[0], item[1]))
    if len(pairs) != len(value):
        raise RestoreCheckRefused("The manifest's migration list is malformed.")
    return frozenset(pairs)


def read_manifest(path):
    """The facts a manifest records about what its set needs.

    Returns ``application_version``, ``image`` (None for a set taken before
    #608) and ``migrations`` (a set of pairs, or None likewise). Anything
    else in the manifest is the backup's own business and is not checked.
    """
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise RestoreCheckRefused("The manifest is too large.")
    try:
        manifest = json.loads(raw)
    except ValueError:
        raise RestoreCheckRefused("The manifest is not JSON.") from None
    if type(manifest) is not dict or manifest.get("version") != 1:
        raise RestoreCheckRefused("The manifest has an unknown shape.")
    version = manifest.get("application_version")
    if type(version) is not str or not VERSION.match(version):
        raise RestoreCheckRefused("The manifest has an unknown shape.")
    image = manifest.get("image")
    if image is not None and (type(image) is not str or not IMAGE.match(image)):
        raise RestoreCheckRefused("The manifest's image is malformed.")
    migrations = manifest.get("migrations")
    return {
        "application_version": version,
        "image": image,
        "migrations": None if migrations is None else _migration_set(migrations),
    }


def dump_migrations(path, *, seconds=DUMP_READ_SECONDS):
    """The ``(app, name)`` rows of a decrypted dump's ``django_migrations``.

    ``pg_restore`` writes that one table's data as SQL to its standard
    output, with no database; the rows are read from its ``COPY`` block.
    At ``seconds`` it is stopped (TERM, a grace, then KILL: PS-R-013, see
    ``child_stop``), and the stop is logged with that limit and the time it
    ran (the timeout rule, PS-R-014). This command has no database, so that
    line on standard error is the record, kept by its caller's log
    (``pk-restore``'s run log). Its own messages are discarded: they can
    quote the dump.
    """
    binary = shutil.which("pg_restore")
    if binary is None:
        raise RestoreCheckRefused("pg_restore is not installed in this image.")
    command = [
        binary,
        "--data-only",
        "--table=django_migrations",
        "--file=-",
        str(Path(path)),
    ]

    def timed_out(elapsed):
        """Log the stop with its limit and the time it ran (PS-R-014)."""
        emit(
            Event.TASK_TIMED_OUT,
            level=logging.WARNING,
            timeout=DUMP_READ,
            limit_seconds=int(seconds),
            elapsed_seconds=int(elapsed),
        )

    try:
        completed = run_limited(
            command,
            seconds=seconds,
            record=timed_out,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )
    except LimitReached as stopped:
        # pg_restore has been stopped (and reaped, unless ``ended`` is
        # False) and the stop logged.
        if not stopped.ended:
            # Left unreaped, stuck in the kernel (PS-R-015): say so.
            raise RestoreCheckRefused(
                "pg_restore did not end after it was killed."
            ) from None
        raise RestoreCheckRefused("Reading the dump took too long.") from None
    if completed.returncode != 0:
        raise RestoreCheckRefused("The dump could not be read.")
    return _copied_rows(completed.stdout.decode("utf-8", "replace").splitlines())


def _copied_rows(lines):
    """Parse the one ``COPY public.django_migrations`` block into pairs.

    The columns are found by name in the block's header, so a column order
    other than Django's own still reads correctly. A dump with no such block,
    an unterminated one, or a row this code base could not have written is
    refused rather than guessed at.
    """
    found = [
        (index, header)
        for index, line in enumerate(lines)
        if (header := COPY.match(line))
    ]
    if len(found) != 1:
        raise RestoreCheckRefused("The dump holds no migration records.")
    [(index, header)] = found
    columns = [column.strip() for column in header[1].split(",")]
    if "app" not in columns or "name" not in columns:
        raise RestoreCheckRefused("The dump's migration records are malformed.")
    app, name = columns.index("app"), columns.index("name")
    pairs = set()
    for line in lines[index + 1 :]:
        if line == "\\.":
            break
        fields = line.split("\t")
        if (
            len(fields) != len(columns)
            or not APP.match(fields[app])
            or not NAME.match(fields[name])
        ):
            raise RestoreCheckRefused("The dump's migration records are malformed.")
        pairs.add((fields[app], fields[name]))
    else:
        raise RestoreCheckRefused("The dump's migration records are malformed.")
    if not pairs:
        raise RestoreCheckRefused("The dump holds no migration records.")
    return frozenset(pairs)


def _pairs(values):
    """Sorted ``[app, name]`` lists, as the report prints them."""
    return [list(pair) for pair in sorted(values)]


def image_swap_closure():
    """The users swap and its dependents among this image's migration files."""
    from django.db.migrations.loader import MigrationLoader

    from .runtime_database import users_swap_closure

    graph = MigrationLoader(None, ignore_no_migrations=True).graph
    return frozenset(users_swap_closure(graph))


def check(manifest, *, dump=None, image_migrations=None, swap_closure=None):
    """Compare one set with this image; return (exit code, report).

    ``image_migrations`` and ``swap_closure`` stand in for the image's own
    set and its users swap closure in tests; by default both are read from
    this image's migration files. A set this release took whose only gap is
    part of that closure (and that has nothing this image does not know) is
    ``swap_pending``: the services refuse it, as they refuse any pending
    migration, until the remaining migrations (the users upgrade, or the
    rest of a later release's, #3191) finish on the restored database.

    The release is told by the manifest's ``application_version``, which a
    backup takes from the image it runs in, so the set's own image always
    recognizes its half-done set. Two builds between releases share one
    version; ``use_image`` tells those apart.
    """
    facts = read_manifest(manifest)
    recorded = facts["migrations"]
    dumped = None if dump is None else dump_migrations(dump)
    if recorded is not None and dumped is not None and recorded != dumped:
        raise RestoreCheckRefused("The manifest does not describe this dump.")
    applied = recorded if recorded is not None else dumped
    if applied is None:
        raise RestoreCheckRefused(
            "This set's manifest lists no migrations; pass its decrypted dump."
        )
    if image_migrations is None:
        from .upgrade_check import code_settings, disk_migrations

        code_settings()
        image_migrations = disk_migrations()
        swap_closure = image_swap_closure()
    image = frozenset(tuple(pair) for pair in image_migrations)
    not_in_backup = image - applied
    unknown_to_image = applied - image
    matched = not not_in_backup and not unknown_to_image
    pending = (
        not matched
        and facts["application_version"] == APPLICATION_VERSION
        and not unknown_to_image
        and not_in_backup <= frozenset(swap_closure or ())
    )
    result = "match" if matched else "swap_pending" if pending else "mismatch"
    report = {
        "result": result,
        "backup": {
            "application_version": facts["application_version"],
            "image": facts["image"],
            "migrations_from": "dump" if recorded is None else "manifest",
        },
        "this_image": {"application_version": APPLICATION_VERSION},
        # Migrations this image has and the set lacks: restored here, the
        # set would need forward migrations, which a restore never runs.
        "not_in_backup": _pairs(not_in_backup),
        # Migrations the set has and this image does not know: this is the
        # wrong image, usually an older release than the set's.
        "unknown_to_image": _pairs(unknown_to_image),
    }
    if not matched:
        # The set's own image is the one to restore it with; for a half-done
        # set that is this image (#3728). A set from before
        # #608 does not name it; the operators' notes record it.
        report["use_image"] = facts["image"]
    return {"match": MATCH, "swap_pending": SWAP_PENDING}.get(result, MISMATCH), report


def execute_restore_check(args):
    """``restore-check --manifest PATH [--dump PATH]``: print the report.

    Exits 0 on a match, 3 on a mismatch, 4 for a set this release took with
    its migrations half done (``check``), and 2 with one fixed line when the
    inputs cannot be compared: this module's own reason and its advice from
    ``ADVICE``, or ``GENERIC_ADVICE`` (the process log names only the
    reviewed failure category, never a path or file content).
    """
    configure_logging()
    try:
        if args.manifest is None:
            raise RestoreCheckRefused("An explicit manifest is required.")
        code, report = check(args.manifest, dump=args.dump)
    except Exception as error:
        emit_failure(error, event=Event.STARTUP_REJECTED)
        # A refusal of this module's own is one of its fixed sentences, which
        # name no path and quote no file, with its own advice; anything else
        # stays generic.
        if type(error) is RestoreCheckRefused and str(error) in ADVICE:
            line = f"{str(error).rstrip('.')}; {ADVICE[str(error)]}"
        else:
            line = GENERIC_ADVICE
        print(f"ERROR: restore check refused: {line}", file=sys.stderr)
        return REFUSED
    print(json.dumps(report, sort_keys=True))
    return code
