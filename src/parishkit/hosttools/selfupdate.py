"""The shared updater replacing itself with a new release's (#3551).

The host-tooling spec's HT-R-049, the swap of HT-R-050 and the way back
of HT-R-052. A later slice's run calls the first three, in order, holding
its locks; until then nothing does:

- ``prove``: the new zipapp, already taken out of the verified image
  (by the product, from the path ``offered`` gives), is
  written beside the installed one under an atomic write's temporary
  name, held to the check the installed one passes and to the sha256 its
  verified release record gives, then run once in its self-test mode;
- ``swap``: the running updater's own file is kept as the previous copy
  (``previous_of``), and the new one renamed into place;
- ``put_back``: the previous copy is put at the installed path again.

Each raises ``Failed``, saying in plain words what failed and what was
replaced. A power cut at any point leaves a whole updater at the
installed path; what else it leaves is an atomic write's leftover of the
installed name or the previous copy's, which the run's sweep removes
(``durable.leftover_of``, R-DUR-26).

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
"""

import contextlib
import hashlib
import json
import re

from . import cosign, durable, jsondata, policy, statefiles
from .output import reason, shown
from .supervise import Call, Interrupted, Result, Unfinished, Unwatched, said, status

# The self-test mode's argument, then the number of its line's form: the
# one who asks says which it reads, so an updater that changes the form
# can go on answering the ones already installed (Proposed, HT-R-049).
SELF_TEST = "self-test"
FORM = 1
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
        _discard(store, new)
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
        _discard(store, new)
        if not isinstance(error, FAULTS):
            raise
        raise Failed(
            f"The new updater could not be put beside {installed}: {_why(error)}. "
            f"{NOTHING}"
        ) from None
    if found != sha256:
        _discard(store, new)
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
        _discard(store, new)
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


def _whole(store, path):
    """The content of the zipapp at ``path``, read through the descriptor
    that proved only root can change it."""
    fd = store.open_trusted_file(path)
    try:
        return b"".join(store.chunks_of(fd, LIMIT, READ_LIMIT, f"Reading {path}"))
    finally:
        store.close(fd)


def _discard(store, new):
    """Remove the new file, if there is one: what cannot be removed is an
    atomic write's leftover, which the next sweep removes."""
    if new is not None:
        with contextlib.suppress(OSError):
            store.remove_leftover(new)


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
