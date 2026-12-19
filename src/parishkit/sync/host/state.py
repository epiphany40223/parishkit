"""Sync's state on the host: ``state.json``, the record of an unfinished
change, the start hold and the pending list, and R-DUR-26's sweep.

Each is a file under ``paths.STATE_DIR``, written by ``durable``'s atomic
write (each is in ``paths``' table of files written atomically) and read
through ``durable`` as a plain, root's, whole file:

- ``state.json`` says which release Sync's database is: a JSON object,
  each field once, ``STATE_FIELDS`` checked (R-REF-1). A field this
  release does not know is kept and accepted, so a newer release's file
  stays readable to the release a rollback goes back to. A missing one on
  a host that holds an installation is refused, never taken for a first
  install (R-REF-2).
- ``changing`` records an unfinished change of release (R-DUR-14): a JSON
  object of ``RECORD_FIELDS``, the release, version and image it goes
  from (all null on a first install) and to, and for a rollback its
  backup. It is removed only once ``state.json`` names the release the
  change ends on and the hold is gone (``finish_change``). A damaged one
  is refused, naming the way out (R-REF-3).
- the hold: while it exists, systemd does not start Sync (its unit's
  ``ConditionPathExists=!``). Only its presence counts: anything at its
  name, a link or a directory included, holds Sync.
- ``pending`` lists the reload and restarts a change still needs
  (R-DUR-19), one item a line, each line ending in a newline: a list
  with no items is never written (the file is removed instead), so an
  empty file, like any other that cannot be read, means everything is
  pending (R-DUR-3).

An empty or cut-short file is damaged, never "none" (R-DUR-3): every file
is written with a final newline, which a cut-short one lacks. Every
refusal is a ``Refused`` whose words are built here, so the installer and
the host command say the same; none repeats what is in the file.

The forms are the host-tooling spec's (Durability, State files), which
this module follows; the code is not their only definition. The spec
names the bash branch (``pr/sync-install-script``, never merged) "the
reference for behaviour" (Why Python), not for these forms: no release
shipped its files, so none of its forms is read here, and a host
installed from it needs a fresh install.
"""

import json
import math
import re
import stat

from parishkit.hosttools.durable import leftover_of
from parishkit.hosttools.output import reason

from . import paths

# The most any of these files holds; a larger one is not the tools'.
LIMIT = 64 * 1024

# What a release of Sync is named by, before its version: its git tag's
# prefix, as the release tools have it (tools/release_tags.py's
# SYNC_TAG_PREFIX, which a test holds this to), so also the last part of
# its release page's address.
TAG = "sync-v"
# A version, X.Y.Z, and a release, its tag and version: each part at
# most nine digits, more than any release will reach. A damaged file's
# longer one is refused in this module's words: unbounded, a part of
# over 4,300 digits made the installer's int() raise mid-run instead.
VERSION = re.compile(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}")
RELEASE = re.compile(re.escape(TAG) + f"({VERSION.pattern})")
# An image named by its digest, ``REGISTRY/NAME[:TAG]@sha256:HEX``, in the
# image-reference grammar's lowercase form. The registry is lowercase DNS
# labels, told from a name's first component as the grammar tells it: it
# has a dot or a port, or is ``localhost`` (Podman would look a bare
# ``NAME`` up through its short-name aliases). Then come one or more name
# components, none empty, each starting and ending with a letter or digit,
# and an optional tag: deploy/sync/caddy-image, which the image's label
# and release.json's caddy_image carry as they are, names Caddy by a tag
# and a digest both. Each component follows a slash, written ``\x2f`` so
# the structural tests, which refuse a host path in this module, do not
# take the pattern for one.
_LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
_PORT = r":[0-9]+"
_REGISTRY = rf"(?:{_LABEL}(?:\.{_LABEL})+(?:{_PORT})?|{_LABEL}{_PORT}|localhost)"
_COMPONENT = r"\x2f[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_TAG = r":[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
DIGEST_REF = re.compile(
    rf"{_REGISTRY}(?:{_COMPONENT})+(?:{_TAG})?@sha256:[0-9a-f]{{64}}"
)
# The host name Sync is served at: lowercase DNS labels.
HOSTNAME = re.compile(
    r"(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)
# The release a rehearsal installs, which has no version of its own.
REHEARSAL = "rehearsal"
VERIFIERS = ("keyless", "test-key")

# The pending list's items, in the order they are done.
PENDING_ITEMS = ("daemon-reload", "restart")
HOLD_TEXT = b"Sync is held stopped until a change of release finishes.\n"
# Where a host held with state.json lost is sent (R-REF-2).
HELP = "https://github.com/epiphany40223/parishkit/issues/2579"
# What shows a host holds an installation when state.json is missing
# (R-REF-2), as the bash branch's lost_evidence has it: what a first install
# never makes, always; what one makes before it writes state.json (its
# record, the pending list, and the units later tasks pass as ``marks``)
# only when no unfinished first install's record is there. The bash
# branch also counted the snapshot's ``.new`` copy, its ``.for`` file and
# the swap marker, which only an upgrade or rollback makes; task 7.4, which
# adds their paths, adds them here too.
NEVER_FIRST = (paths.SNAPSHOT,)
# The units' pattern (R-OTH-13), defined here once: the name of every
# unit a release of Sync installs in the quadlet directory, so one an
# older or newer release shipped is still Sync's (B-7).
UNIT_PREFIX = "parishkit-sync"
UNIT = re.compile(UNIT_PREFIX + r"[a-z0-9-]*\.(?:container|volume|network)")
NOT_FIRST = (paths.CHANGING, paths.PENDING)


class Refused(Exception):
    """A state file refused: the message says why and names the way out."""


class OwnWays(Refused):
    """``state.json`` or the record itself refused, lost or damaged: the
    message names every way out, so the installer adds none (R-REF-13)."""


class Unlisted(Exception):
    """A directory of ``paths``' table, or a leftover in it, that the
    sweep's first pass could not look at (``leftovers``): ``path`` and
    the ``OSError``, ``error``, so the installer names both."""

    def __init__(self, path, error):
        super().__init__(f"{path}: {reason(error)}")
        self.path, self.error = path, error


class Unswept(Exception):
    """A directory of ``paths``' table that is not one of the
    installer's own (``paths.OWN_DIRS``), whose trust it checks first:
    the sweep lists and removes by path, which is safe only there."""

    def __init__(self, directory):
        super().__init__(str(directory))
        self.directory = directory


class _Damaged(ValueError):
    """What the strict JSON parse finds wrong, in words built here."""


def _matches(pattern):
    """A check that a value is a string ``pattern`` matches whole."""
    return lambda value: isinstance(value, str) and bool(pattern.fullmatch(value))


def _release(value):
    """Whether a value names a release: ``sync-vX.Y.Z`` or a rehearsal."""
    return value == REHEARSAL or _matches(RELEASE)(value)


def _text(value):
    """Whether a value is a string that is not empty."""
    return isinstance(value, str) and value != ""


def _flag(value):
    """Whether a value is true or false (and not a number)."""
    return type(value) is bool


def _names(value):
    """Whether a value is a list of strings that are not empty."""
    return isinstance(value, list) and all(_text(item) for item in value)


def _or_null(check):
    """A check that also takes null (on a first install, nothing before)."""
    return lambda value: value is None or check(value)


# Each field: (required, check). Any other field is accepted unchecked, so
# a release that adds a record field the run finishing a change must honour
# also makes the record one an older release refuses (State files).
STATE_FIELDS = {
    "release": (True, _release),
    "version": (True, _matches(VERSION)),
    "sync_image": (True, _matches(DIGEST_REF)),
    "caddy_image": (False, _matches(DIGEST_REF)),
    "host": (True, _matches(HOSTNAME)),
    "verified_by": (True, lambda value: value in VERIFIERS),
    "install_id": (False, _text),
    "installed_at": (False, _text),
    "cosign": (False, lambda value: isinstance(value, dict)),
    "units": (False, _names),
    "https_verified": (False, _flag),
    "rehearsal": (False, _flag),
    "rollback_from": (False, _release),
    "rollback_backup": (False, _text),
}
RECORD_FIELDS = {
    "from_release": (True, _or_null(_release)),
    "from_version": (True, _or_null(_matches(VERSION))),
    "from_image": (True, _or_null(_matches(DIGEST_REF))),
    "to_release": (True, _release),
    "to_version": (True, _matches(VERSION)),
    "to_image": (True, _matches(DIGEST_REF)),
    "rollback_from": (False, _release),
    "rollback_backup": (False, _text),
    "restored": (False, _flag),
}


# A rollback's fields, which a first install's record never holds.
ROLLBACK_ONLY = frozenset(("rollback_from", "rollback_backup"))


def _problem(fields, table):
    """What is wrong with ``fields`` against a table of fields, or None."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    for name, (required, check) in table.items():
        if name not in fields:
            if required:
                return f"{name} is missing"
        elif not check(fields[name]):
            return f"{name} is not valid"
    return None


def _mismatch(release, version):
    """Whether a release does not name its version (a rehearsal names
    none)."""
    return release != REHEARSAL and release != f"{TAG}{version}"


def by_digest(image):
    """Whether ``image`` names an image by its digest, in the form
    ``state.json``'s images take (R-OTH-7)."""
    return _matches(DIGEST_REF)(image)


def state_problem(fields):
    """What is wrong with ``state.json``'s fields (R-REF-1), or None."""
    found = _problem(fields, STATE_FIELDS)
    if found is None and _mismatch(fields["release"], fields["version"]):
        return "release does not match version"
    return found


def record_problem(fields):
    """What is wrong with a change's record (R-DUR-14), or None: the
    release it goes from is all null (a first install) or all given, and
    each release matches its version. A first install is no rollback, so
    its record holds neither ``rollback_from`` nor ``rollback_backup``:
    a run could neither finish such a change nor go back from it."""
    found = _problem(fields, RECORD_FIELDS)
    if found is not None:
        return found
    before = [fields[name] for name in ("from_release", "from_version", "from_image")]
    if any(value is None for value in before) and any(before):
        return "the release it goes from is only partly given"
    if before[0] is None and fields.keys() & ROLLBACK_ONLY:
        return "it is a first install's, yet names a rollback"
    if before[0] is not None and _mismatch(before[0], before[1]):
        return "from_release does not match from_version"
    if _mismatch(fields["to_release"], fields["to_version"]):
        return "to_release does not match to_version"
    return None


def _once(pairs):
    """A JSON object's fields, each name at most once."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise _Damaged("a field appears more than once")
    return fields


def _no_constant(name):
    """Refuse NaN and the infinities, which JSON does not have."""
    raise _Damaged("it holds a value JSON does not allow")


def _finite(text):
    """A JSON number with a fraction or exponent, refused unless finite:
    ``1e999`` would otherwise be read as infinity."""
    value = float(text)
    if not math.isfinite(value):
        _no_constant(text)
    return value


def _whole(store, path):
    """The content of a plain, root's, whole file at ``path``.

    Raises ``FileNotFoundError`` if nothing is there, and ``ValueError``
    saying why if what is there is not such a file: not a regular file,
    one with another name, not root's or writable by others, empty, cut
    short (no final newline), too large, or one that cannot be looked at
    or read.
    """
    try:
        found = store.lstat(path)
    except FileNotFoundError:
        raise
    except OSError as error:
        # EACCES, EIO, ENOTDIR (the directory replaced by a file): there may
        # be something, so it is damaged, never "none".
        raise ValueError(f"it cannot be looked at ({reason(error)})") from None
    if not stat.S_ISREG(found.st_mode):
        raise ValueError("it is not a plain file")
    if found.st_nlink != 1:
        raise ValueError("it has another name too")
    if found.st_uid != 0:
        raise ValueError("it is not root's")
    if found.st_mode & 0o022:
        raise ValueError("users other than root may change it")
    try:
        data = store.read(path, LIMIT)
    except ValueError:
        raise ValueError("it is larger than any file the tools write") from None
    except OSError as error:
        raise ValueError(f"it cannot be read ({reason(error)})") from None
    if not data:
        raise ValueError("it is empty")
    if not data.endswith(b"\n"):
        raise ValueError("it is cut short")
    return data


def parsed(data, checked):
    """A JSON file's fields from its content, parsed strictly and checked
    by ``checked`` (None, or what is wrong); ``ValueError`` says, in
    words built here, what is wrong. Strictly: UTF-8, each name of an
    object once, no NaN or infinity (nor a number too large to be
    finite), nesting and numbers bounded. Any
    module reading JSON it did not write (``release``) reads it so."""
    try:
        fields = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_once,
            parse_constant=_no_constant,
            parse_float=_finite,
        )
    except UnicodeDecodeError:
        raise ValueError("it is not UTF-8 text") from None
    except json.JSONDecodeError as error:
        raise ValueError(
            f"it is not whole JSON (line {error.lineno}, column {error.colno})"
        ) from None
    except _Damaged:
        raise
    except RecursionError:
        raise ValueError("it is nested too deeply") from None
    except ValueError:
        # Python's limit on an integer's digits: its own words would name it.
        raise ValueError("it holds a number too long") from None
    found = checked(fields)
    if found is not None:
        raise ValueError(found)
    return fields


def _load(store, path, checked):
    """A JSON file's fields, as ``_whole`` reads it and ``parsed`` checks
    it; ``ValueError`` says what is wrong."""
    return parsed(_whole(store, path), checked)


def _dumped(fields, checked):
    """A JSON file's content, as the tools write it: ASCII, a newline last.

    It is read back as the readers read it (size and ``checked`` too), so
    nothing is written that a later run would refuse: a NaN or an
    infinity in a field no table checks, a value too large or nested too
    deeply. ``ValueError`` says why, also for what JSON cannot hold (a
    set, bytes, keys that are not all text), which ``json`` itself raises
    as ``TypeError``, and for nesting too deep for it (``RecursionError``).
    """
    try:
        text = json.dumps(fields, indent=2, sort_keys=True, ensure_ascii=True)
    except RecursionError:
        raise ValueError("it is nested too deeply") from None
    except TypeError:
        raise ValueError("it holds a value JSON cannot hold") from None
    data = (text + "\n").encode("ascii")
    if len(data) > LIMIT:
        raise ValueError("it is larger than any file the tools write")
    parsed(data, checked)
    return data


def present(store, path):
    """Whether anything, a link included, is at ``path``. What cannot be
    looked at counts as there."""
    try:
        store.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def read_state(store):
    """``state.json``'s fields, checked (R-REF-1).

    Raises ``FileNotFoundError`` if it is missing (``installed_state``
    decides what that means) and ``Refused`` if it is damaged.
    """
    try:
        return _load(store, paths.STATE, state_problem)
    except ValueError as error:
        raise OwnWays(
            f"{paths.STATE} cannot be used: {error}. It says which release "
            "Sync's database is, so nothing was changed. Put back the copy "
            "of it you keep with your backups (root's, mode 0600), then run "
            "this again."
        ) from None


def installed_units(store):
    """Sync's units on this host, as paths: every entry of the quadlet
    directory whose name matches ``UNIT``, whatever it is (B-7); none if
    the directory is not there. A directory that cannot be listed (a
    link, a file, one that cannot be read) is given itself, so it counts
    as a mark of an installation, never as none (R-REF-2)."""
    try:
        names = store.entries(paths.QUADLET_DIR)
    except FileNotFoundError:
        return []
    except OSError:
        return [paths.QUADLET_DIR]
    return [paths.QUADLET_DIR / name for name in names if UNIT.fullmatch(name)]


def installed_state(store, marks=(), found=()):
    """``state.json``'s fields, or None on a host with no installation.

    None includes a first install that never finished: its record (the
    release it goes from all null) is there, the hold and the pending list
    perhaps too, and nothing a first install never makes; while it is not
    held, also nothing the caller counts (below). The way on is
    that installer, run again; ``read_record`` gives the record, and
    R-REF-4 decides what may go on. A first install writes its record
    before it places the hold (State files), so the hold without a record
    is never a first install's.

    Otherwise a missing ``state.json`` on a host that holds an
    installation is refused, never taken for a first install (R-REF-2):
    one held (the hold is there) says to stop and ask for help (#2579),
    since no file there says for certain which release the database is;
    any other mark says to put the backed-up copy back. The marks are the
    bash branch's: the snapshot and anything in the rollback directory
    (the directory itself, if it cannot be listed), and, unless the record
    is a first install's, the record, ``marks`` the caller adds (the
    units) and the pending list, which the bash branch does not count: a
    first install writes it only while its record is there, so without
    that record only an installed host has one. A first install's record
    beside a mark a first install never makes is no first install's: the
    two disagree, so a held host says to ask for help here too.

    ``marks`` are paths: the installer's are Sync's units and its data
    volume's directory. ``found`` names marks the caller found by a
    lookup of its own (the data volume, as Podman answers for it, B-5):
    each counts as ``marks``' do, as it is given.

    Beside a first install's record, ``marks`` and ``found`` count
    unless the host is held (B-6). A first install places the hold
    before it makes any unit or the volume, and lifts it only once
    ``state.json`` names the release, so an unfinished one that has
    either is held. Not held, the record beside either is a finished
    first install's, cut between the hold's lifting and the record's
    removal: the database is live, and the lost ``state.json`` is to be
    put back, never installed over. The record alone, not held, is a
    first install cut before its hold, with nothing made yet.

    A damaged record is refused first (R-REF-3), in words for a host with
    ``state.json`` lost (``_lost_with_damaged_record``).
    """
    try:
        return read_state(store)
    except FileNotFoundError:
        pass
    try:
        record = _load_record(store)
    except ValueError as error:
        raise _lost_with_damaged_record(store, error, marks) from None
    never = _never_first(store)
    first = record is not None and record["from_release"] is None and not never
    stopped = held(store)
    if stopped and not first:
        raise OwnWays(
            f"{paths.STATE} is missing while Sync is held stopped "
            f"({paths.HOLD} exists), so nothing on this host says for certain "
            "which release its database is. Nothing was changed. Stop here "
            f"and ask for help: {HELP}"
        )
    listed = never
    if not (first and stopped):
        # Its own record and pending list are no marks against a first
        # install; the caller's are, unless it is held (see above).
        own = () if first else NOT_FIRST
        there = [p for p in (*own, *marks) if present(store, p)]
        listed = [*never, *there, *found]
    if listed:
        raise OwnWays(
            f"{paths.STATE} is missing, but this host holds an installation "
            f"of Sync ({', '.join(map(str, listed))}), so this is not a first install. "
            "Nothing was changed. Put back the copy of it you keep with your "
            "backups (root's, mode 0600), then run this again."
        )
    return None


def _never_first(store):
    """The marks on this host that a first install never makes (see
    ``installed_state``): the snapshot, and anything in the rollback
    directory, or the directory itself if it cannot be listed."""
    found = [path for path in NEVER_FIRST if present(store, path)]
    try:
        found += [paths.ROLLBACK_DIR / n for n in store.entries(paths.ROLLBACK_DIR)]
    except FileNotFoundError:
        pass
    except OSError:
        found.append(paths.ROLLBACK_DIR)  # a link, a file: not a first install's
    return found


def _lost_with_damaged_record(store, error, marks):
    """The refusal of a damaged record on a host with ``state.json``
    missing (R-REF-2, R-REF-3), as the bash branch's check_record words it.

    R-REF-3's usual way out, moving the record aside, would here remove a
    mark of the installation and leave nothing to say which release the
    database is. So, when anything else marks an installation (the hold
    included), ``state.json`` goes back first: the run after that meets
    the record with ``state.json`` there and gives the usual way out. When
    the record is the host's only mark, it is a first install that never
    finished, and that installer is run again with the record moved aside
    (``changing.bad`` is no mark: nothing else is on the host, so the run
    is a first install whatever the record said).
    """
    others = _never_first(store)
    others += [p for p in (paths.HOLD, paths.PENDING, *marks) if present(store, p)]
    if others:
        listed = ", ".join(str(path) for path in others)
        return OwnWays(
            f"{paths.CHANGING} cannot be used: {error}, and {paths.STATE} is "
            f"missing while this host holds an installation of Sync ({listed}). "
            "Nothing was changed. Put back the copy of state.json you keep with "
            "your backups (root's, mode 0600) first, then run this again. If "
            f"you have none, stop here and ask for help: {HELP}"
        )
    return OwnWays(
        f"{paths.CHANGING} cannot be used: {error}, and {paths.STATE} is "
        "missing. Nothing else on this host shows an installation, so a first "
        "install never finished. Nothing was changed. To go on: move it aside "
        f"(sudo mv {paths.CHANGING} {paths.CHANGING}.bad), then run that "
        "installer again."
    )


def write_state(store, fields):
    """Write ``state.json`` atomically; fields that would be refused when
    read raise ``ValueError`` before anything is written."""
    try:
        data = _dumped(fields, state_problem)
    except ValueError as error:
        raise ValueError(f"state.json would be refused: {error}") from None
    store.write(paths.STATE, data)


def read_record(store):
    """The unfinished change's record, or None if there is none; a
    damaged one is refused, naming the way out (R-REF-3).

    The way out moves the record aside and runs the command that stopped
    again. That run no longer knows the change was unfinished, so it may
    replace the snapshot R-DUR-11 keeps for it: when there is one, the
    words say to keep a copy first.
    """
    try:
        return _load_record(store)
    except ValueError as error:
        kept = ""
        if present(store, paths.SNAPSHOT):
            kept = (
                "first keep the snapshot, which that run may replace "
                f"(sudo cp -p {paths.SNAPSHOT} {paths.SNAPSHOT}.kept); then "
            )
        raise OwnWays(
            f"{paths.CHANGING} cannot be used: {error}. It records a change "
            "of release that did not finish, so nothing was changed. To go "
            f"on: {kept}move it aside (sudo mv {paths.CHANGING} "
            f"{paths.CHANGING}.bad), then run again the command that stopped, "
            f"which {paths.INSTALL_LOG} names."
        ) from None


def _load_record(store):
    """The record's fields, or None if there is none; ``ValueError`` says
    what is wrong with a damaged one."""
    try:
        return _load(store, paths.CHANGING, record_problem)
    except FileNotFoundError:
        return None


def write_record(store, record):
    """Record a change before it first touches the database (R-DUR-14);
    a record that would be refused raises ``ValueError`` first."""
    try:
        data = _dumped(record, record_problem)
    except ValueError as error:
        raise ValueError(f"the change's record would be refused: {error}") from None
    store.write(paths.CHANGING, data)


def finish_change(store):
    """Remove the change's record, only once ``state.json`` names the
    release and image it ends on and the hold is gone (R-DUR-14).

    Anything else raises ``ValueError`` and keeps the record: that is a
    programming error by a flow (it called this before the change ended),
    not a refusal, so its words are not for the user. A missing
    ``state.json`` raises ``FileNotFoundError``, as ``read_state`` does; a
    damaged record or ``state.json`` is refused as when read. Returns
    whether there was a record to remove.

    With no record, the directory is flushed still when it is there, as
    ``durable.remove`` does: an earlier call may have removed the record
    and then failed to flush, and a power cut would bring it back.
    """
    record = read_record(store)
    if record is None:
        if present(store, paths.STATE_DIR):
            store.remove(paths.CHANGING)
        return False
    current = read_state(store)
    if held(store):
        raise ValueError("the change is not finished: the hold is still there")
    if (current["release"], current["sync_image"]) != (
        record["to_release"],
        record["to_image"],
    ):
        raise ValueError(
            "the change is not finished: state.json does not name its release"
        )
    store.remove(paths.CHANGING)
    return True


def _hold_is_a_directory(store):
    """Refuse a directory at the hold's name, which neither placing nor
    lifting the hold can replace or remove; it still holds Sync."""
    try:
        found = store.lstat(paths.HOLD)
    except OSError:
        return  # nothing there, or what writing or removing will report
    if stat.S_ISDIR(found.st_mode):
        raise Refused(
            f"{paths.HOLD} is a directory, which the tools never make, so the "
            "start hold cannot be placed or lifted. Nothing was changed. Look "
            "at what is in it and remove it, then run this again."
        )


def place_hold(store):
    """Place the start hold, atomically: written again if already there,
    so it and its directory are flushed either way (R-DUR-4). A directory
    at its name is refused."""
    _hold_is_a_directory(store)
    store.write(paths.HOLD, HOLD_TEXT)


def held(store):
    """Whether Sync is held: anything at the hold's name."""
    return present(store, paths.HOLD)


def lift_hold(store):
    """Remove the start hold, and flush its directory. A directory at its
    name is refused."""
    _hold_is_a_directory(store)
    store.remove(paths.HOLD)


def read_pending(store):
    """The pending reload and restarts, in the order they are done.

    None pending if there is no list. A list that cannot be read, empty
    included, is everything pending (R-DUR-3, R-DUR-19): an item missed
    would leave a unit running the old release.
    """
    try:
        data = _whole(store, paths.PENDING)
    except FileNotFoundError:
        return ()
    except (OSError, ValueError):
        return PENDING_ITEMS
    try:
        items = data.decode("ascii").split("\n")[:-1]
    except UnicodeDecodeError:
        return PENDING_ITEMS
    if len(set(items)) != len(items) or not set(items) <= set(PENDING_ITEMS):
        return PENDING_ITEMS
    return tuple(item for item in PENDING_ITEMS if item in items)


def record_pending(store, items):
    """Record the reload and restarts a change needs before it is
    installed (R-DUR-19); with none, the list is removed, never written
    empty. An unknown item raises ``ValueError``."""
    items = tuple(items)  # read more than once
    unknown = set(items) - set(PENDING_ITEMS)
    if unknown:
        raise ValueError(f"not a pending item: {sorted(unknown)}")
    if not items:
        store.remove(paths.PENDING)
        return
    lines = "".join(f"{item}\n" for item in PENDING_ITEMS if item in items)
    store.write(paths.PENDING, lines.encode("ascii"))


def clear_pending(store, item):
    """Clear one item once it has succeeded (R-DUR-19); the list goes
    with its last item. A list that could not be read was everything
    pending, so the rest of everything is written whole. An unknown item
    raises ``ValueError``: a misspelt one would otherwise seem cleared."""
    if item not in PENDING_ITEMS:
        raise ValueError(f"not a pending item: {item!r}")
    record_pending(
        store, tuple(other for other in read_pending(store) if other != item)
    )


def leftovers(store, table=None):
    """The sweep's first pass (R-DUR-26, B-24): the leftovers of atomic
    writes a power cut may have left, found and looked at, none removed;
    returned as two sorted lists of paths, the regular files and what
    else is at such a name (a link, a directory, a FIFO), which is never
    removed. ``Installer.sweep``, holding the deployment lock
    exclusively, removes the regular ones (a host command, which holds
    it shared, never does); ``table`` is ``paths``' unless a test over a
    real disk gives its own.

    It lists and looks by path, and the installer removes by path, which
    is safe only in a directory no other account can change: so each
    directory of ``paths``' table must be one of ``paths.OWN_DIRS``,
    which the installer proved root's alone before reading anything
    (``preflight.trusted_paths``), or ``Unswept`` names it, before any
    listing (S-1). A later task that writes a file atomically elsewhere
    must add its directory there first.

    Each directory of ``table`` is listed once (several of its names
    share the state directory), in sorted order, and each name of the
    exact form ``.NAME.TOKEN.tmp``, NAME one of the table's in that
    directory, is looked at with no link followed. A missing directory
    has none, and a leftover gone by its look is passed over the same
    way. Any other ``OSError``, the listing's or a look's (``ELOOP``,
    ``ENOTDIR``, ``EACCES``, ``EIO``), raises ``Unlisted`` naming the
    path: since nothing is removed until every directory is listed, the
    installer's refusal then truly says nothing was changed.
    """
    if table is None:
        table = paths.WRITTEN_ATOMICALLY
        for directory in sorted({path.parent for path in table}):
            if directory not in paths.OWN_DIRS:
                raise Unswept(directory)
    names = {}
    for path in table:
        names.setdefault(path.parent, set()).add(path.name)
    regular, other = [], []
    for directory in sorted(names):
        try:
            entries = store.entries(directory)
        except FileNotFoundError:
            continue
        except OSError as error:
            raise Unlisted(directory, error) from None
        for name in entries:
            if leftover_of(name) not in names[directory]:
                continue
            leftover = directory / name
            try:
                found = store.lstat(leftover)
            except FileNotFoundError:
                continue
            except OSError as error:
                raise Unlisted(leftover, error) from None
            (regular if stat.S_ISREG(found.st_mode) else other).append(leftover)
    return regular, other
