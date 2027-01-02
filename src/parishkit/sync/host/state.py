"""Sync's state on the host: what its own tools read of ``state.json`` and
the ``changing`` record, the start hold and the pending list, and
R-DUR-26's sweep.

Each is a file under ``paths.STATE_DIR``, written by ``durable``'s atomic
write (each is in ``paths``' table of files written atomically) and read
through ``durable`` as a plain, root's, whole file:

- ``state.json`` says which release Sync's database is. The shared
  installer and updater write it (``statefiles``), and only they; here its
  ``STATE_FIELDS`` are checked (R-REF-1), and every other field is
  accepted, so a newer release's file stays readable to the release a
  rollback goes back to. A missing one on a host that holds an
  installation is refused, never taken for a first install (R-REF-2).
- ``changing`` records an unfinished update (R-DUR-14), in the shared
  form (``statefiles.read_changing``), by the shared updater alone. A first
  install has none: what marks it unfinished is in the shared installer's
  saved answers (``began``). A damaged record is refused, naming the way
  out (R-REF-3).
- ``going-back.json`` says that a person had Sync go back to an older release or
  to a backup (``read_going_back``). ``state.json`` is not written for that, so it
  names the newer release until somebody records what runs.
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
refusal is a ``Refused`` whose words are built here, so Sync's hooks and
the host command say the same; none repeats what is in the file.

The forms are the host-tooling spec's (State files), which this module
follows.
"""

import re
import stat

from parishkit.hosttools import questions, statefiles
from parishkit.hosttools.durable import leftover_of
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.records import load, present, whole

from . import paths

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

# The pending list's items, in the order they are done.
PENDING_ITEMS = ("daemon-reload", "restart")
HOLD_TEXT = b"Sync is held stopped until a change of release finishes.\n"
# Where a host held with state.json lost is sent (R-REF-2).
HELP = "https://github.com/epiphany40223/parishkit/issues/2579"
# How far going back has come (``read_going_back``).
COPIED, BEGUN, ENDED = "copied", "begun", "ended"
# The updater, as an administrator runs it.
UPDATE = "sudo parishkit-sync-update"
# What who helps needs to see. None of it holds a secret: the tools' log has
# each one taken out, and these state files have none.
COLLECT = (
    f"this message; of the files {paths.CHANGING}, {paths.STATE} and "
    f"{paths.GOING_BACK} those that are there; the end of {paths.UPDATE_LOG}; "
    f'and what "sudo ls -l {paths.STATE_DIR} {paths.ROLLBACK_DIR} '
    f'{paths.QUADLET_DIR}" and "sudo podman ps --all" print. Never send a key, '
    "a backup or the database."
)
# The mark of a first install in the shared installer's saved answers, from
# before its first change until ``state.json`` is written
# (``install_steps.MARK``, which a test holds this to).
BEGAN = "install"
# What shows a host holds an installation when state.json is missing
# (R-REF-2). Always: what a first install never makes, beside anything in
# the rollback directory (``_never_first``).
NEVER_FIRST = (paths.SNAPSHOT, paths.SNAPSHOT_FOR, paths.SNAPSHOT_NEW)
NEVER_FIRST += (paths.SNAPSHOT_WORK, paths.CHANGING, paths.FILES.handoff)
# And only without the mark of a first install that began, which makes
# them too: the hold, the pending list, the record of the host files and the
# shared tools' other files.
NOT_FIRST = (paths.HOLD, paths.PENDING, paths.FILES.answers, paths.FILES.policy)
NOT_FIRST += (paths.FILES.status, paths.FILES.notice, paths.HOST_FILES)
# The units' pattern (R-OTH-13), defined here once: the name of every
# unit a release of Sync installs in the quadlet directory, so one an
# older or newer release shipped is still Sync's (B-7).
UNIT_PREFIX = "parishkit-sync"
UNIT = re.compile(UNIT_PREFIX + r"[a-z0-9-]*\.(?:container|volume|network)")


def is_unit(name):
    """Whether ``name`` is the name of a unit of Sync's (``UNIT``)."""
    return UNIT.fullmatch(name) is not None


def service(unit):
    """The systemd service that quadlet makes of the unit named ``unit``:
    ``NAME.service`` for a container, ``NAME-volume.service`` and
    ``NAME-network.service`` for the others."""
    name, _, kind = unit.rpartition(".")
    return f"{name}.service" if kind == "container" else f"{name}-{kind}.service"


class Refused(Exception):
    """A state file refused: the message says why and names the way out."""


class OwnWays(Refused):
    """``state.json`` or the record itself refused, lost or damaged: the
    message names every way out, so the installer adds none (R-REF-13).
    ``why`` and ``advice`` are its two parts, for a hook's refusal, in which the
    installer says between them that nothing was changed."""

    def __init__(self, why, advice):
        super().__init__(f"{why}. Nothing was changed. {advice}")
        self.why, self.advice = why, advice


class Unlisted(Exception):
    """A directory of ``paths``' table, or a leftover in it, that the
    sweep's first pass could not look at (``leftovers``): ``path`` and
    the ``OSError``, ``error``, so the installer names both."""

    def __init__(self, path, error):
        super().__init__(f"{path}: {reason(error)}")
        self.path, self.error = path, error


class Unswept(Exception):
    """A directory of ``paths``' table that is not one of the
    installer's own (``paths.OWN_DIRS``, ``SERVER_DIRS``), whose trust it checks first:
    the sweep lists and removes by path, which is safe only there."""

    def __init__(self, directory):
        super().__init__(str(directory))
        self.directory = directory


def _matches(pattern):
    """A check that a value is a string ``pattern`` matches whole."""
    return lambda value: isinstance(value, str) and bool(pattern.fullmatch(value))


# Each field of state.json that Sync's own tools read: (required, check).
# Any other is the shared tools' and accepted unchecked.
STATE_FIELDS = {
    "release": (True, _matches(RELEASE)),
    "version": (True, _matches(VERSION)),
    "sync_image": (True, _matches(DIGEST_REF)),
    "caddy_image": (False, _matches(DIGEST_REF)),
}


def by_digest(image):
    """Whether ``image`` names an image by its digest, in the form
    ``state.json``'s images take (R-OTH-7)."""
    return _matches(DIGEST_REF)(image)


def state_problem(fields):
    """What is wrong with ``state.json``'s fields (R-REF-1), or None."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    for name, (required, check) in STATE_FIELDS.items():
        if name not in fields:
            if required:
                return f"{name} is missing"
        elif not check(fields[name]):
            return f"{name} is not valid"
    if fields["release"] != f"{TAG}{fields['version']}":
        return "release does not match version"
    return None


def read_state(store):
    """``state.json``'s fields, checked (R-REF-1).

    Raises ``FileNotFoundError`` if it is missing (``installed_state``
    decides what that means) and ``Refused`` if it is damaged.
    """
    try:
        return load(store, paths.STATE, state_problem)
    except ValueError as error:
        raise OwnWays(
            f"{paths.STATE} cannot be used: {error}. It says which release "
            "Sync's database is",
            "Put back the copy of it you keep with your backups (root's, mode "
            "0600), then run this again.",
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


def _reason(refused):
    """Why the shared installer cannot use its saved answers (``questions.load``),
    without its ways on, which are not those here."""
    return str(refused).partition(f". {questions.UNCHANGED}")[0]


def began(store):
    """Whether a first install began here and is not recorded yet: the
    shared installer's mark in its saved answers, which it takes out once
    ``state.json`` is written. Answers that it cannot use are refused."""
    try:
        saved = questions.load(store, paths.FILES)
    except questions.Refused as refused:
        raise OwnWays(
            f"{_reason(refused)}, and {paths.STATE} is missing, so nothing on this "
            "host says whether Sync's installation finished",
            f"Stop here and ask for help: {HELP}",
        ) from None
    return saved is not None and BEGAN in saved


def installed_state(store, marks=(), found=()):
    """``state.json``'s fields, or None on a host with no installation.

    None includes a first install that began and never finished
    (``began``), which that installer, run again, goes on with: the units,
    the volume, the hold and the pending list are its own work.
    Otherwise a missing ``state.json`` on a host that holds an
    installation is refused (``lost``).
    """
    try:
        return read_state(store)
    except FileNotFoundError:
        pass
    if found := lost(store, marks, found):
        raise OwnWays(*found)
    return None


def few(texts, most=3):
    """The first ``most`` of some texts for a message, and how many more there
    are: a refusal that names them all could push its own advice out."""
    texts = list(texts)
    more = f" and {len(texts) - most} more" if len(texts) > most else ""
    return f"{', '.join(texts[:most])}{more}"


def lost(store, marks=(), found=()):
    """Why a host with no ``state.json`` is not one for a first install, since
    it holds an installation, and what to do; None if it holds none (R-REF-2).

    The shared installer refuses what it knows of itself
    (``install.Installer.unrecorded``). A host
    held (the hold is there) is told to stop and ask for help (#2579), since no
    file there says for certain which release the database is; any other
    mark says to put the backed-up copy back. Neither ever says to stop or
    remove anything: it may be the only copy. The marks are
    ``NEVER_FIRST`` and anything in the rollback directory (the directory
    itself, if it cannot be listed) and, unless a first install began,
    ``NOT_FIRST``, the ``marks`` and the ``found`` of the caller. A
    ``changing`` record counts whatever is in it: only an update writes one.

    ``marks`` are paths: the installer's are Sync's units and its data
    volume's directory. ``found`` names marks the caller found by a
    lookup of its own (the data volume, as Podman answers for it, B-5):
    each counts as ``marks``' do, as it is given.
    """
    listed = _never_first(store)
    if not began(store):
        listed += [path for path in (*NOT_FIRST, *marks) if present(store, path)]
        listed += found
    if not listed:
        return None
    if held(store):
        return (
            f"{paths.STATE} is missing while Sync is held stopped "
            f"({paths.HOLD} exists), so nothing on this host says for certain "
            "which release its database is",
            f"Stop here and ask for help: {HELP}",
        )
    named = few(shown(each, 100) for each in listed)
    return (
        f"{paths.STATE} is missing, but this host holds an installation "
        f"of Sync ({named}), so this is not a first install",
        "Put back the copy of it you keep with your "
        "backups (root's, mode 0600), then run this again. With no copy, stop here "
        f"and ask for help: {HELP}",
    )


def _never_first(store):
    """The marks on this host that a first install never makes (see
    ``installed_state``): ``NEVER_FIRST``, and anything in the rollback
    directory, or the directory itself if it cannot be listed."""
    found = [path for path in NEVER_FIRST if present(store, path)]
    try:
        found += [paths.ROLLBACK_DIR / n for n in store.entries(paths.ROLLBACK_DIR)]
    except FileNotFoundError:
        pass
    except OSError:
        found.append(paths.ROLLBACK_DIR)  # a link, a file: not a first install's
    return found


def unfinished(store):
    """What a host is told that an install, a repair or an update left
    unfinished, or None: what is unfinished, and the command that ends it
    (R-REF-11, R-REF-13). The hooks and the host command both take it from here.

    It goes by what is there, the first that applies. A ``state.json`` that is
    lost or damaged, and a damaged record, are refused (``Refused``) in their own
    words. A record says so also with no hold and nothing pending: an update
    starts the new release, on its new database, before ``state.json`` names it.
    """
    installed = installed_state(store)
    if installed is None:
        if not began(store):
            return None
        return (
            "Sync's installation on this host has not finished",
            "Run the installer again.",
        )
    record, release = read_record(store), installed["release"]
    if back := going_back(store):
        return back
    if record is not None:
        change = f"{paths.CHANGING} records an update to {record['to_release']} that"
        if record["failed"] and record["to_release"] != release:
            return f"{change} failed", f"Go on with it: {UPDATE} --resume."
        # As the shared installer says it (``install.Installer.look``): ``--to``
        # the installed release, so that it goes on to no other.
        return (
            f"{change} was cut short",
            "The updater's next run ends it, or says what to do. To run it now: "
            f"{UPDATE} --now --to {release}.",
        )
    if held(store):
        what = f"Sync is held stopped ({paths.HOLD})"
    elif read_pending(store):
        what = "a restart of Sync is still pending"
    else:
        return None
    what = f"An install or repair has not finished: {what}"
    # No other release's installer repairs this one, nor does it without the
    # saved answers (``install.Installer.look``).
    if why := _unusable_answers(store):
        return what, (
            f"The installer cannot repair this host: {why}. "
            f"With no copy of that file, stop here and ask for help: {HELP}. With "
            "one, put it back (root's, mode 0600), and run the installer of "
            f"{release} again."
        )
    return what, f"Run the installer of {release} again."


def going_back(store):
    """What a host is told of a going back that is not finished or not recorded, as
    ``unfinished`` says it, or None. The installer refuses for it too: see
    ``install_host.going_back``.

    An update that was cut short comes first, whatever the step: ``--go-back``
    refuses beside its record until that one is ended or marked failed."""
    back, record = read_going_back(store), read_record(store)
    if back is None or (record is not None and not record["failed"]):
        return None
    to, step = back["to_release"], back["step"]
    installed = installed_state(store)
    # A failed update that was gone back from leaves its own record instead.
    undone = record is not None and record["from_release"] == to
    settled = not undone and installed is not None and installed["release"] == to
    if step == ENDED and settled:
        return None
    # While only the backup's copy is made, Sync runs on as it did. And a Sync that
    # is held cannot be recorded: what it went back to is started again first.
    if step == BEGUN or held(store):
        return (
            f"Going back to {to} has not finished ({paths.GOING_BACK})",
            f"Go on with it: {UPDATE} --go-back.",
        )
    if step == COPIED:
        return None
    return (
        f"Sync went back to {to}, which is not recorded yet",
        f"Record what runs, once Sync is well: {UPDATE} --record-running.",
    )


def _unusable_answers(store):
    """Why the shared installer cannot use its saved answers, or nothing."""
    try:
        found = questions.load(store, paths.FILES)
    except questions.Refused as refused:
        return _reason(refused)
    return f"{paths.FILES.answers} is not there" if found is None else ""


def going_back_problem(fields):
    """What is wrong with ``going-back.json``'s fields, or None."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    if type(fields.get("format")) is not int or fields["format"] != 1:
        return "format is not 1"
    if fields.get("step") not in (COPIED, BEGUN, ENDED):
        return f"step is not one of {COPIED}, {BEGUN}, {ENDED}"
    if not _matches(RELEASE)(fields.get("to_release")):
        return "to_release is not valid"
    return None


def read_going_back(store):
    """What ``going-back.json`` says, or None if nobody had Sync go back.

    A later updater writes it, and after going back it is an older release's host
    command that reads it. So its three fields are a contract: ``format``;
    ``to_release``, which Sync goes back to; and ``step``: ``COPIED`` while nothing
    of Sync's is changed yet, ``BEGUN`` from before the database is, and ``ENDED``
    once that release runs. Any other field is accepted. A damaged one is refused:
    the database may be the older release's."""
    try:
        return load(store, paths.GOING_BACK, going_back_problem)
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise OwnWays(
            f"{paths.GOING_BACK} cannot be used: {error}. It records that Sync goes "
            f"back to an older release, so {paths.STATE} may not name the release "
            "that Sync's database is for",
            f"Do not move or remove that file. Stop here and ask for help: {HELP}. "
            f"Have ready: {COLLECT}",
        ) from None


def read_record(store):
    """The unfinished update's record, in the shared form, or None if there
    is none; a damaged one is refused, and nothing goes on from it (R-REF-3).

    Never have anybody move it aside. What then is left, the hold and
    ``state.json``, looks like a repair cut short, and a repair would start the
    release that ``state.json`` names, the older one, maybe on a database that
    the newer one has migrated.
    """
    try:
        return statefiles.read_changing(store, paths.FILES)
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise OwnWays(
            f"{paths.CHANGING} cannot be used: {error}. It records a change "
            "of release that did not finish, so Sync's database may be the newer "
            f"release's already, though {paths.STATE} names the older",
            "Do not move or remove that file: without it the older release "
            "could be started on the newer database. Stop here and ask for help: "
            f"{HELP}. Have ready: {COLLECT}",
        ) from None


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
        data = whole(store, paths.PENDING)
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
    removed. Sync's hooks, whose run holds the deployment lock
    exclusively, remove the regular ones (a host command, which holds
    it shared, never does); ``table`` is ``paths``', the shared tools'
    files included, unless a test over a real disk gives its own.

    It lists and looks by path, and the hooks remove by path, which
    is safe only in a directory no other account can change: so each
    directory of ``paths``' table must be one of ``paths.OWN_DIRS``,
    which the installer proved root's alone before reading anything
    (``preflight.trusted_paths``), or one on the way to them
    (``paths.SERVER_DIRS``), or ``Unswept`` names it, before any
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
            if directory not in paths.OWN_DIRS + paths.SERVER_DIRS:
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
