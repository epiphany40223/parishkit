"""The shared updater replacing itself with a new release's (#3551).

The host-tooling spec's HT-R-048 to HT-R-052. An update run (the
engine's ``Update.hand_over``, #3584) calls the first three, in order,
holding its locks, once ``chosen`` says the target's updater is the one to
update itself to:

- ``prove``: the new zipapp, already taken out of the verified image
  (by the product, from the path ``offered`` gives), is
  written beside the installed one under an atomic write's temporary
  name, held to the check the installed one passes and to the sha256 its
  verified release record gives, then run once in its self-test mode;
- ``swap``: the running updater's own file is kept as the previous copy
  (``previous_of``), and the new one renamed into place;
- ``put_back``: the previous copy is put at the installed path again.

The run then execs the installed path with ``handoff_argv``'s arguments.
``install`` is ``--install-self``'s swap (HT-R-052's way out by hand),
and ``install_units`` and ``short_limits`` are the units' part of
HT-R-048, which every run that will install makes, and ``--install-self``.

Each raises ``Failed``, saying in plain words what failed and what was
replaced. A power cut at any point leaves a whole updater at the
installed path; what else it leaves is an atomic write's leftover of the
installed name or the previous copy's, which ``sweep`` removes before the
next self-update or ``--install-self`` writes there (``durable.leftover_of``,
R-DUR-26). ``clear`` is its counterpart for a run that finds a hand-off
record left (HT-R-051): it removes only the hand-off's own new file.

``self_test`` is the other side, the new updater's own mode (``updater``
calls it), which writes nothing: no log, no status file, nothing under
``/var/lib`` or ``/run``. The zipapp's launcher has imported every module
it carries before any of this runs (``runtime.launch``), so a module that
does not import has already failed it. It reads the update policy's
file as a run would (``policy.read``, #3574), which a damaged or missing
file does not fail, since a run then uses its last good copy or the
default; only a reader that breaks does. One check HT-R-049 lists has
nothing to check yet: the zipapp's package data, of which it carries
none. It is checked here once it exists.

Nothing is imported or started here by the installed path after the
swap, from when that path is another release's.

``installed_release`` is what ``--install-self`` compares itself with,
never older: the installed updater's release, read from its file
(``stamped``) when no record names it, never by running it.
"""

import ast
import contextlib
import hashlib
import json
import math
import re
from pathlib import PurePosixPath

from . import cosign, durable, jsondata, policy, statefiles
from .layout import SYSTEMCTL, TOOLS_DIR, UNIT_DIR
from .output import reason, shown
from .releases import tag_parts
from .supervise import Call, Interrupted, Result, Unfinished, Unwatched, said, status

# The self-test mode's argument, then the number of its line's form: the
# one who asks says which it reads, so an updater that changes the form
# can go on answering the ones already installed (Proposed, HT-R-049).
SELF_TEST = "self-test"
FORM = 1
# The hand-off's arguments, ``handoff RUN_ID --locks S,I,D`` (HT-R-050
# step 6), and the way out by hand (HT-R-052).
HANDOFF, LOCKS = "handoff", "--locks"
INSTALL_SELF = "--install-self"
# The units' mode, the most bytes one may hold, and what systemd is asked
# of the service a run lives in and then told (HT-R-048): its stop timeout
# and how it stops, and to read the units again; each within ``ASK``.
UNIT_MODE = 0o644
UNIT_LIMIT = 64 * 1024
LIMITS_ASKED = ("show", "--property=TimeoutStopUSec", "--property=KillMode")
RELOAD = (str(SYSTEMCTL), "daemon-reload")
ASK, ASK_GRACE = 60, 10.0
# A systemd time span as ``systemctl show`` writes one ("1h 15min"): each
# part's number and unit, and the unit's seconds. A month is written
# "month" (systemd's ``format_timespan``; "M" is only read, never written).
SPAN = re.compile(r"([0-9]+(?:\.[0-9]+)?)(us|ms|s|min|h|d|w|month|y)")
SECONDS = {"us": 1e-6, "ms": 1e-3, "s": 1, "min": 60, "h": 3600, "d": 86400}
SECONDS |= {"w": 7 * 86400, "month": 2629800, "y": 31557600}
# The hand-off numbers this updater accepts (HT-R-050).
HANDOFFS = (statefiles.HANDOFF_FORM,)
# The installed updater's mode, root's; the most bytes a zipapp may hold
# (today's are well under one MiB); and the seconds reading one may take.
MODE = 0o755
LIMIT = 16 * 1024**2
READ_LIMIT = 60
# The self-test's limit and grace, in seconds (HT-R-049).
TRIAL_LIMIT = 60
TRIAL_GRACE = 10.0
# What every program's environment fixes (``syscalls.BASE_ENVIRONMENT``).
FIXED = ("PATH", "LC_ALL")
SHA256 = statefiles.SHA256
VERSION = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
NOTHING = "Nothing was replaced."
# What comes before the call the build stamps into a zipapp's
# ``__main__.py`` (``build.launcher``), which ``stamped`` reads.
STAMPED = (
    b'\n# Stamped in by parishkit.hosttools.build.\nif __name__ == "__main__":\n'
    b"    run("
)
# What writing, reading or flushing a file may raise.
FAULTS = (
    OSError,
    ValueError,
    durable.NotFlushed,
    durable.TimedOut,
    durable.TooLarge,
    durable.Untrusted,
)


class Failed(Exception):
    """A step failed: the message says which and what was replaced, and
    ``swapped`` whether the installed path holds the new updater."""

    def __init__(self, message, swapped=False):
        super().__init__(message)
        self.swapped = swapped


def previous_of(installed):
    """Where the previous copy of the updater at ``installed`` is kept:
    beside it (Proposed, HT-R-050)."""
    return installed.with_name(f"{installed.name}.previous")


def offered(release):
    """What the verified record of ``release`` (a ``hooks.Release``) says
    of the updater its image carries, the ``target`` ``prove`` takes: its
    ``path`` in the image, ``sha256``, ``release`` and ``handoffs``
    (``releases.Record.updater``, #3582). None when it names none: a
    release without its record, or one from before the first release
    whose image carries its updater, which names no newer updater. A
    release newer than the running updater's whose record names none is
    a defect, which the hand-off refuses when it compares the releases
    (#3584)."""
    return None if release.record is None else release.record.updater


def installed_path(product):
    """Where ``product``'s updater is installed, which its timer's service
    runs (``layout.TOOLS_DIR``)."""
    return TOOLS_DIR / f"parishkit-{product}-update"


def running_file(launcher):
    """The file the updater that runs started from: the last of the
    arguments that start it again (``flow.Run``'s ``launcher``)."""
    return PurePosixPath(launcher[-1])


def identity(store, release, path):
    """An updater's identity (HT-R-051): its ``release`` and the sha256 of
    its file at ``path``, read through the descriptor that proved only
    root can change it."""
    sha256 = hashlib.sha256(_whole(store, path)).hexdigest()
    return {"release": release, "sha256": sha256}


def still_there(store, fd, path):
    """Whether ``path`` still holds the very file open at ``fd``, by device
    and inode, no link followed; False when either cannot be told. Holding
    the file open is what makes those two enough: a swap leaves the old
    file without a name, and its inode number could be given to the next
    file made, but never while it is open."""
    try:
        held, named = store.fstat(fd), store.lstat(path)
    except OSError:
        return False
    return (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino)


def stamped(data):
    """The release the build stamped into the zipapp ``data``: the fifth
    argument of the call of ``run`` that ends its ``__main__.py``
    (``build.launcher``, after ``STAMPED``), parsed as source, never run.
    The build stores every entry as it is (``ZIP_STORED``), so the call
    is in the bytes as written, and no archive is opened to read it.
    None when no such call is there."""
    start = data.rfind(STAMPED)
    if start < 0:
        return None
    # The call's own text: up to the first ")" that ends a line, which
    # ``repr``'s one-line strings and tuples inside it never do.
    text = data[start + len(STAMPED) :]
    end = text.find(b")\n")
    try:
        tree = ast.parse(b"run(" + text[: end + 1]) if end >= 0 else None
    except (SyntaxError, ValueError):
        return None
    call = tree.body[0].value if tree and tree.body else None
    if not isinstance(call, ast.Call) or len(call.args) < 5:
        return None
    release = call.args[4]
    if isinstance(release, ast.Constant) and isinstance(release.value, str):
        return release.value
    return None


def installed_release(store, installed, own, named):
    """The release of the updater at ``installed``, which ``--install-self``
    may not replace with an older one (HT-R-052), found without running
    any of it, since it may be the broken one: None when nothing is
    there; else, by its sha256, this updater's own release (``own``, its
    identity) or that of whichever of ``named`` (the identities the
    host's records give: the hand-off record's two and ``state.json``'s,
    which a run cut short may have left stale) is it; else the release
    the build stamped into it (``stamped``). ``Failed`` says that it
    cannot be read, or that nothing tells its release."""
    try:
        store.lstat(installed)
    except FileNotFoundError:
        return None
    except OSError:
        pass  # said by the read below, in its words
    try:
        data = _whole(store, installed)
    except FAULTS as error:
        raise Failed(
            f"The installed updater, {installed}, cannot be read: {_why(error)}."
        ) from None
    sha256 = hashlib.sha256(data).hexdigest()
    for identity in (own, *named):
        if identity.get("sha256") == sha256:
            return identity["release"]
    if found := stamped(data):
        return found
    raise Failed(
        f"The installed updater, {installed} (sha256 {sha256}), is not one this "
        "host's records name, and its release cannot be read from it, so it "
        "cannot be told whether this one is older. Move it aside by hand first."
    )


def chosen(release, target, own):
    """What the verified record of ``target`` offers when the run is to
    update itself to it first (HT-R-048), or None when it is not: the
    target is no newer than ``release``, the one that runs, whose sha256
    ``own()`` gives, asked only when the two releases are the same.
    ``Failed`` refuses, before anything is copied, a newer
    target whose record names no updater (a defect: the running one may
    not run it), one whose updater does not take this one's hand-off
    number (HT-R-050), and a target of this updater's own release whose
    record names another updater (a release published twice, or a
    handed-over run asked to update itself again: "Once per run"). A
    release given without its record (a test's) offers nothing."""
    if target.record is None:
        return None
    offer = offered(target)
    ours, theirs = tag_parts(release), tag_parts(target.tag)
    if ours is None or theirs is None:
        raise Failed(
            f"{shown(target.tag)} cannot be compared with this updater's release, "
            f"{shown(release)}. {NOTHING}"
        )
    if theirs < ours:
        # Never older: this updater runs it itself (HT-R-047's guard).
        return None
    if theirs == ours:
        if offer is not None and offer["sha256"] != (sha256 := own()):
            raise Failed(
                f"{target.tag}'s release record names another updater of this "
                f"release (sha256 {shown(offer['sha256'])}) than the one that runs "
                f"({sha256}). {NOTHING}"
            )
        return None
    if offer is None:
        raise Failed(
            f"{target.tag} is newer than this updater ({release}), but "
            f"its release record names no updater to update itself to. {NOTHING}"
        )
    if statefiles.HANDOFF_FORM not in offer["handoffs"]:
        raise Failed(
            f"{target.tag}'s updater does not accept this one's hand-off number, "
            f"{statefiles.HANDOFF_FORM}. {NOTHING}"
        )
    return offer


def handoff_argv(launcher, installed, run_id, fds):
    """The exec's arguments (HT-R-050 step 6): the interpreter and options
    this updater was started with (``launcher`` without the file), the
    installed path, and ``handoff RUN_ID --locks S,I,D``, the three lock
    descriptors' numbers ``fds`` in that order."""
    numbers = ",".join(str(fd) for fd in fds)
    return (*launcher, str(installed), HANDOFF, run_id, LOCKS, numbers)


def prove(store, run, installed, source, target, launcher, environment):
    """Prove the new updater at ``source``, taken out of the verified
    image, genuine and able to start (HT-R-049); return the name it now
    has beside ``installed``, ready for ``swap``, and whether the
    installed cosign is its pin.

    ``target`` is what the verified release record says of it: its
    ``release`` (the tag) and ``sha256``. ``run`` runs a call unheld
    (``flow.Run.plain_run``): no lock reaches the self-test (R-LCK-11).
    The product's check of every call, which it makes first, must let
    this one by; one that refuses it fails the step.
    ``launcher`` is the interpreter and its options and ``environment``
    the mapping the exec will use. Whatever ends it early, an interrupt
    included, the new file is removed."""
    new = _placed(store, installed, source, target["sha256"])
    try:
        return new, _tried(run, new, target["release"], launcher, environment)
    except BaseException:
        discard(store, new)
        raise


def _placed(store, installed, source, sha256):
    """Write the zipapp at ``source`` beside ``installed``, flushed, and
    check what was written: only root can change it, as the installed one
    is checked, and its sha256. Return its name."""
    new = None
    try:
        data = store.read(source, LIMIT)
        new = store.write_beside(installed, data, mode=MODE)
        found = hashlib.sha256(_whole(store, new)).hexdigest()
    except BaseException as error:
        discard(store, new)
        if not isinstance(error, FAULTS):
            raise
        raise Failed(
            f"The new updater could not be put beside {installed}: {_why(error)}. "
            f"{NOTHING}"
        ) from None
    if found != sha256:
        discard(store, new)
        raise Failed(
            f"The new updater is not the one its release names: its sha256 is "
            f"{found}, not {shown(sha256)}. {NOTHING}"
        )
    return new


def _tried(run, new, release, launcher, environment):
    """Run the updater at ``new`` once in its self-test mode, and hold its
    answer to ``release`` and this updater's hand-off number; return
    whether the installed cosign is its pin."""
    call = Call(
        "the new updater's self-test",
        (*launcher, str(new), SELF_TEST, str(FORM)),
        TRIAL_LIMIT,
        TRIAL_GRACE,
        env=_variables(environment),
    )
    try:
        result = run(call)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:
        # Of any class: a product's check refuses a call in one of its own.
        raise Failed(
            f"The new updater could not be tried: {shown(_why(error))}. {NOTHING}"
        ) from None
    if status(result) != 0:
        # Its last line alone: where a traceback, or ``self_test``, says why.
        last = b"".join((result.output or b"").strip().splitlines()[-1:])
        why = said(Result(result.ended, last), "it")
        raise Failed(f"The new updater failed its self-test: {why}. {NOTHING}")
    try:
        fields = read_line(result.output)
    except ValueError as error:
        raise Failed(
            f"The new updater's self-test gave no answer this updater reads: "
            f"{error}. {NOTHING}"
        ) from None
    if fields["release"] != release:
        raise Failed(
            f"The new updater says it is {shown(fields['release'])}, not "
            f"{shown(release)}. {NOTHING}"
        )
    if statefiles.HANDOFF_FORM not in fields["handoffs"]:
        raise Failed(
            f"The new updater does not accept this one's hand-off number, "
            f"{statefiles.HANDOFF_FORM}. {NOTHING}"
        )
    return fields["cosign_pinned"]


def is_trial(argv, launcher, installed):
    """Whether ``argv`` is the self-test ``prove`` runs (``_tried``) with
    ``launcher``, the interpreter and its options: of a new file an
    atomic write made beside ``installed``, in this updater's form. A
    product's check of every call lets this one by (HT-R-049)."""
    size = len(launcher)
    if len(argv) != size + 3 or tuple(argv[:size]) != tuple(launcher):
        return False
    file = PurePosixPath(argv[size])
    named = durable.leftover_of(file.name) == installed.name
    beside = file.parent == installed.parent and named
    return beside and tuple(argv[size + 1 :]) == (SELF_TEST, str(FORM))


def _variables(environment):
    """An environment as a call's ``env`` holds it: without what every
    program's fixes, and names a shell can export but a call cannot hold
    (bash's functions)."""
    return tuple(
        (name, value)
        for name, value in sorted(environment.items())
        if name not in FIXED and name.isidentifier()
    )


def line(release, pinned):
    """The self-test's one line: a JSON object with the ``FORM`` it has,
    the updater's ``release``, the hand-off numbers it accepts and
    whether the installed cosign is its pin."""
    fields = {"self_test": FORM, "release": release}
    return json.dumps({**fields, "handoffs": list(HANDOFFS), "cosign_pinned": pinned})


def read_line(output):
    """The fields of a self-test's output: ``line``'s one line and nothing
    before or after it. A field this updater does not know is accepted;
    anything else is a ``ValueError`` saying what is wrong."""
    if not output.endswith(b"\n") or output.count(b"\n") != 1:
        raise ValueError(
            f"it is not one line: {shown(output.decode(errors='replace'))}"
        )
    return jsondata.parsed(output, _line_problem)


def _line_problem(fields):
    """What is wrong with a self-test's line, or None."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    if type(fields.get("self_test")) is not int or fields["self_test"] != FORM:
        return f"its form's number is not {FORM}"
    if not isinstance(fields.get("release"), str):
        return "it names no release"
    numbers = fields.get("handoffs")
    if not isinstance(numbers, list) or any(type(n) is not int for n in numbers):
        return "its hand-off numbers are not a list of whole numbers"
    if not isinstance(fields.get("cosign_pinned"), bool):
        return "it does not say whether cosign is its pin"
    return None


def swap(store, installed, new, running, check):
    """Put ``new``, which ``prove`` returned, at ``installed``, keeping the
    updater that runs, the file ``running``, as the previous copy: a copy
    written atomically, never a second name, which the start check
    refuses. Run from the previous copy itself, it leaves that as it is.
    ``check`` is the supervisor's, which raises for a signal counted by
    now: one before the rename ends the run (HT-R-050). That, or a failure
    before the rename, removes ``new``."""
    previous = previous_of(installed)
    try:
        if running != previous:
            store.write(previous, _whole(store, running), mode=MODE)
        check()
    except BaseException as error:
        discard(store, new)
        if not isinstance(error, FAULTS):
            raise
        raise Failed(
            f"The running updater could not be kept at {previous}: {_why(error)}. "
            f"{installed} was not replaced; {previous} is as it was, or a copy "
            f"of {running}."
        ) from None
    try:
        store.put_in_place(new, installed)
    except durable.NotFlushed as error:
        raise Failed(
            f"{installed} is now the new updater, but a power cut could undo "
            f"that: {_why(error)}. The one before it is {previous}.",
            swapped=True,
        ) from None
    except OSError as error:
        raise Failed(
            f"The new updater could not be put at {installed}: {_why(error)}. "
            f"{installed} was not replaced; {previous} is a copy of the updater "
            "that runs."
        ) from None


def put_back(store, installed):
    """Put the previous copy back at ``installed`` after a ``swap``
    (HT-R-052), by an atomic write that leaves the copy where it is. A
    run that a signal stopped calls it from its cleanup, where signals
    are only counted (``Supervisor.cleanup``): anywhere else the read
    would stop at the same signal, the new updater still in place."""
    previous = previous_of(installed)
    try:
        store.write(installed, _whole(store, previous), mode=MODE)
    except FAULTS as error:
        if isinstance(error, durable.NotFlushed) and error.failed == installed.parent:
            # The directory's flush, which comes after the rename.
            raise Failed(
                f"{previous} was put back at {installed}, but a power cut could "
                f"undo that: {_why(error)}."
            ) from None
        raise Failed(
            f"{previous} could not be put back at {installed}: {_why(error)}. "
            f"{installed} is still the new updater.",
            swapped=True,
        ) from None


def install(store, installed, source, sha256, check):
    """``--install-self``'s change (HT-R-052): the updater at ``source``,
    the one that runs, put at ``installed`` once what was written beside
    it has the sha256 its verified record names; the updater installed
    before is kept as the previous copy, as ``swap`` keeps it (a server
    with none yet keeps nothing). ``Failed`` says what failed and what
    was replaced."""
    new = _placed(store, installed, source, sha256)
    try:
        store.lstat(installed)
    except FileNotFoundError:
        try:
            store.put_in_place(new, installed)
        except OSError as error:
            discard(store, new)
            raise Failed(
                f"The updater could not be put at {installed}: {_why(error)}."
            ) from None
        return
    swap(store, installed, new, installed, check)


def install_units(store, units):
    """Write each of ``units`` (by file name, as text) whose file in
    ``layout.UNIT_DIR`` holds anything else, or nothing; return the names
    written, for a ``daemon-reload`` when there are any."""
    written = []
    for name, text in sorted(units.items()):
        path, data = UNIT_DIR / name, text.encode()
        try:
            if store.read(path, UNIT_LIMIT) == data:
                continue
        except (FileNotFoundError, ValueError):
            pass  # missing, or too large to be one of ours
        store.write(path, data, mode=UNIT_MODE)
        written.append(name)
    return written


def service(product):
    """The timer's service unit of ``product``'s updater, by file name."""
    return f"parishkit-{product}-update.service"


def unit_calls(product):
    """The two calls of systemd the units' part makes, by whole argument
    list, which a product's check of every call allows as they are: the
    limits of ``product``'s service asked, and the units read again."""
    return frozenset({(str(SYSTEMCTL), *LIMITS_ASKED, service(product)), RELOAD})


def span(text):
    """The seconds of a systemd time span as ``systemctl show`` writes it
    ("1h 15min", "infinity", "0"), or None for anything else."""
    parts = text.split()
    if parts == ["infinity"]:
        return math.inf
    if parts == ["0"]:
        return 0
    found = [SPAN.fullmatch(part) for part in parts]
    if not found or None in found:
        return None
    return sum(float(each[1]) * SECONDS[each[2]] for each in found)


def short_limits(units, product, answer):
    """Why the service a timer's run lives in, as ``systemctl show``
    answered (``answer``), gives less than ``units`` declare, or None
    (HT-R-048, The old unit's limits): a shorter stop timeout, or another
    way of stopping. An answer it cannot read gives less."""
    declared = units[service(product)]
    timeout = re.search(r"^TimeoutStopSec=([0-9]+)$", declared, re.MULTILINE)
    mode = re.search(r"^KillMode=(\S+)$", declared, re.MULTILINE)
    found = dict(line.partition("=")[::2] for line in answer.splitlines())
    seconds = span(found.get("TimeoutStopUSec", ""))
    if timeout and (seconds is None or seconds < int(timeout[1])):
        said = shown(found.get("TimeoutStopUSec", "none"))
        return f"its stop timeout ({said}) is shorter than {timeout[1]} s"
    if mode and found.get("KillMode") != mode[1]:
        return f"it stops as {shown(found.get('KillMode', 'nothing'))}, not {mode[1]}"
    return None


def _whole(store, path):
    """The content of the zipapp at ``path``, read through the descriptor
    that proved only root can change it."""
    fd = store.open_trusted_file(path)
    try:
        return b"".join(store.chunks_of(fd, LIMIT, READ_LIMIT, f"Reading {path}"))
    finally:
        store.close(fd)


def discard(store, new):
    """Remove the new file, if there is one: what cannot be removed is an
    atomic write's leftover, which the next sweep removes. The engine's
    undo of a failed self-update uses it too (HT-R-052)."""
    if new is not None:
        with contextlib.suppress(OSError):
            store.remove_leftover(new)


def sweep(store, installed):
    """Remove what atomic writes of the installed updater and of its
    previous copy left beside them (R-DUR-26): a run cut short in
    ``prove``, ``swap`` or ``install``, or a removal that failed, leaves
    one. Return the names removed; one that cannot be removed is left for
    the next sweep."""
    names = (installed.name, previous_of(installed).name)
    try:
        found = store.entries(installed.parent)
    except OSError:
        return []
    removed = []
    for name in found:
        if durable.leftover_of(name) in names:
            with contextlib.suppress(OSError):
                if store.remove_leftover(installed.parent / name):
                    removed.append(name)
    return removed


def clear(store, installed, sha256):
    """Settle the installed updater's directory after a hand-off cut short
    (HT-R-051, *Proposed, #3635*), before its record goes; return the names
    removed. Given the new updater's ``sha256`` (it was never swapped in),
    the new file goes: an atomic write's leftover of the installed name,
    only root's to change, that holds exactly those bytes. Any other
    leftover proves nothing, so it is left for ``sweep`` at the next
    self-update. The directory is flushed in every case: a kill between
    the swap's rename and its flush leaves a new updater that a power cut
    could still undo once nothing says so."""
    removed = []
    for name in store.entries(installed.parent) if sha256 else ():
        if durable.leftover_of(name) != installed.name:
            continue
        path = installed.parent / name
        try:
            found = hashlib.sha256(_whole(store, path)).hexdigest()
        except FAULTS:
            continue
        if found == sha256 and store.remove_leftover(path):
            removed.append(name)
    store.flush("clearing a hand-off cut short", [installed.parent])
    return removed


def _why(error):
    """Why a step failed, for a message that ends the sentence itself."""
    if isinstance(error, OSError):
        return reason(error)
    return (str(error) or type(error).__name__).removesuffix(".")


def self_test(parts, host, supervisor, out):
    """The new updater's self-test (HT-R-049), given its parts
    (``updater.Parts``) and the real machine: say its line on standard
    output and return 0, or say what failed on standard error and return
    another status. It writes nothing; a child's output is not kept, as
    that would need a file in ``/run``."""
    supervisor.report = out.error
    supervisor.prepare()
    store = host.durable(supervisor.check)
    try:
        _read_files(store, parts.module.files)
        _read_policy(store, parts)
        pinned = _cosign_starts(parts, host, supervisor, store)
    except (Failed, cosign.Refused, Interrupted, Unwatched, Unfinished) as error:
        out.error(f"The updater's self-test failed: {_why(error)}.")
        return supervisor.exit_status(1)
    out.say(line(parts.updater["release"], pinned))
    return supervisor.exit_status(0)


def _read_files(store, files):
    """Read each of the updater's files as a run would: ``state.json``,
    and the ``changing`` and hand-off records, if there."""
    for read, path in (
        (statefiles.read_state, files.state),
        (statefiles.read_changing, files.changing),
        (statefiles.read_handoff, files.handoff),
    ):
        try:
            read(store, files)
        except FileNotFoundError:
            if path == files.state:
                raise Failed(f"{path} is missing") from None
        except ValueError as error:
            raise Failed(f"{path} cannot be used: {error}") from None


def _read_policy(store, parts):
    """Read the update policy's file as a run would (``policy.read``),
    for a product that has one: what the file holds fails nothing, since a
    run then uses the last good copy or the default and says why; a
    reader that breaks on it fails the self-test."""
    if parts.policy is None:
        return
    try:
        policy.read(store, parts.policy, parts.module.files)
    except Interrupted:
        raise
    except Exception as error:
        raise Failed(f"{parts.policy.path} could not be read ({_why(error)})") from None


def _cosign_starts(parts, host, supervisor, store):
    """Check that the updater's own cosign pin is well formed and that the
    installed cosign starts; return whether that one is the pin. One that
    is not is the running updater's, and no failure: the new updater
    installs its own as it takes over."""
    pinned = parts.pinned
    if pinned is None or parts.pin is None:
        raise Failed("this updater pins no cosign")
    _, sha256 = parts.pin(host.machine())
    if not VERSION.fullmatch(pinned.version) or not SHA256.fullmatch(sha256):
        raise Failed("this updater's cosign pin is not a version and a sha256")
    fd, is_pin = cosign.installed(pinned, store, sha256)
    try:
        call = cosign.start_call(pinned, fd)
        host.call_check(call)
        result = Result(supervisor.run(call), None)
    except OSError as error:
        raise Failed(f"{pinned.path} could not be started: {reason(error)}") from None
    finally:
        store.close(fd)
    if status(result) != 0:
        why = said(result, "it")
        if result.ended.timed_out:
            # Here too, as the one that asks shows only this line.
            why += f" ({call.limit} s; stopped after {result.ended.elapsed:.1f} s)"
        raise Failed(f"{pinned.path} does not start: {why}")
    return is_pin
