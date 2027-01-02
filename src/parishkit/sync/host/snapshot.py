"""The snapshot: a copy of Sync's database that an update makes right before it changes
anything, so that a release which fails can be undone (the host-tooling spec, The
snapshot). ``back`` has it put back: ``checked`` proves it while nothing is changed yet,
and ``restore`` has the old release's own command write it over the database.

``backup`` makes it, with Sync stopped and held (``barrier.quiesce``). Sync's own user
writes a first copy, and root makes its own of that, which nobody else can change, as
``backup DIR`` does. **Only ``snapshot.for`` makes it count**: it is written last, once
the copy is on the disk, and names the release, the copy's size and its sha256. So a
cut at any moment leaves either a whole snapshot with its name, or none. Before
root copies anything, the release that ran is asked whether it can use the copy: in
going back it would be too late to learn that it refuses its own database. It looks at
Sync's copy, which has the bytes that root's gets, so a third one is never made.

``prune`` removes the last update's, before anything is downloaded, so there is never
more than one. Nobody needs it then: the release that runs has its own database.

**A change that failed once migrations may have begun keeps its snapshot**, which is its
only way back: a run that goes on with it makes and removes none. One that failed before
that gets a new one in each such run (``again``), whether it has one or not: no
migration has touched the database then, so it still is the old release's own. The old
Sync may even have run for days since, and an older copy would lose those.

Until the change begins, whatever fails here ends with the old Sync started again.
"""

import contextlib
import hashlib
from dataclasses import replace

from parishkit.hosttools import statefiles
from parishkit.hosttools.durable import (
    Mislinked,
    NotFlushed,
    NotRemoved,
    TimedOut,
    TooLarge,
    Untrusted,
)
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.records import dumped, load
from parishkit.hosttools.supervise import status

from . import backup as copies
from . import calls, failed, paths, preflight, state

# What ``durable`` raises: each is told as a failure of the hook.
ERRORS = (OSError, Mislinked, NotFlushed, NotRemoved, TimedOut, TooLarge, Untrusted)
WHAT = "copying Sync's database"
READS = "reading the copy of Sync's database"
RESTORES = "putting Sync's database back"
LOOKS = "looking whether this Sync can use the copy of its database"
# What the release that runs says of the copy names a backup that somebody chose.
# Here nobody did: the copy is its own database.
ITS_OWN = (
    "the Sync that runs, {tag}, cannot use its own database, which a newer release "
    "used last. If the update failed, nothing could bring Sync back"
)
SAYS = (
    "Before an update, Sync looks whether it could use the copy of its database "
    "again. It says of that copy, which it calls a backup:"
)
WHAT_TO_DO = (
    "The update ends before it changes anything. Put back the release that used the "
    f"database last, or a backup made while this one ran. Help: {state.HELP}"
)
# How long each of the two copies, and reading root's again for its sha256, may take for
# the largest database, in seconds; and for an empty one (``_within``).
COPY_LIMIT, READ_LIMIT, LEAST = calls.limit("backup"), 900.0, 300.0
# The hook's limit, which a test adds up from its parts.
LIMITS = {"backup": 6600.0}
MIB = preflight.MIB
# The fields of ``snapshot.for`` that are text, beside the copy's ``size``.
FORMS = {
    "release": state.RELEASE,
    "sync_image": state.DIGEST_REF,
    "sha256": statefiles.SHA256,
}
# What a person can do about a database that is too large. Its size limit covers the
# whole database, and only its logs are ever removed to keep it.
SMALLER = (
    "Until the database is smaller, this server gets no update, not even one that "
    "closes a security hole. To make it smaller, open Settings, then Logs, on Sync's "
    "site, and set the size cap to 1,024 MB or less: Sync then deletes its oldest logs "
    "within some hours. If that does not help, something else fills the database. Ask "
    f"for help: {state.HELP}"
)


def too_large(size):
    """Why a database of ``size`` bytes is too large to update, and what to do; or
    None. Root copies no more, as in ``backup DIR``, or Sync's user could fill the
    disk."""
    if size is None or size <= copies.LARGEST:
        return None
    return (
        f"Sync's database has {size // MIB:,} MiB, and an update copies at most "
        f"{copies.LARGEST // MIB:,} MiB, which it must do before it changes anything",
        SMALLER,
    )


def again(context):
    """Whether this run goes on with a change that failed before any migration. Then
    ``barrier.quiesce`` makes the snapshot: the engine asks for no ``backup`` in such a
    run, and has written over what the record says here by the time it asks for
    ``change``."""
    record = context.record
    return (
        record is not None
        and record.get("failed") is True
        and record.get("migrations") == "none"
    )


def _makes(context):
    """Whether this run makes a snapshot, asked before it has a record of its own."""
    return context.record is None or again(context)


def refusals(context):
    """Why no snapshot could be made, asked while Sync still runs; or no reason."""
    if not _makes(context):
        return []
    found = too_large(preflight.database_size(context.store))
    if found is None:
        return []
    context.note(". ".join(found))  # The engine shows only a short reason.
    return [found[0]]


def needs(context, others):
    """What a snapshot and going back need free, in bytes by directory; and a margin on
    each filesystem but that of the directory ``others``, which has one.

    Two copies of the database are made. In going back the second one's room is the
    restore's copy's, and SQLite then needs as much again where the database is. Only a
    new update goes back. What a failed change's snapshot has is free by then: ``prune``
    leaves it, but the new one is made in its place."""
    if not _makes(context):
        return {}
    size = preflight.database_size(context.store) or 0
    if again(context):
        parts = {paths.STATE_DIR: 2 * size}
        with contextlib.suppress(FileNotFoundError):
            parts[paths.STATE_DIR] -= context.store.lstat(paths.SNAPSHOT).st_size
    else:
        # The data volume's directory: the engine can open no name that is not there.
        data = preflight.filesystem(context.store, preflight.VOLUME)[2]
        parts = {paths.STATE_DIR: 2 * size}
        parts[data] = parts.get(data, 0) + size
    margins = {preflight.filesystem(context.store, others)[0]}
    for at in parts:
        device = preflight.filesystem(context.store, at)[0]
        if device not in margins:
            margins.add(device)
            parts[at] += preflight.MARGIN
    return {at: max(0, need) for at, need in parts.items()}


def _within(size, longest):
    """The limit of what takes ``longest`` at most for the largest database, for one of
    ``size`` bytes, in seconds: Sync is down meanwhile, mostly for a small one."""
    if size is None:
        return longest
    return LEAST + (longest - LEAST) * min(1.0, size / copies.LARGEST)


@contextlib.contextmanager
def _place(store, what):
    """Sync's state directory, open, once it is proved to be root's alone. What fails
    in it is told as ``HookFailed``: that ``what`` failed, and why."""
    try:
        at = store.open_trusted(paths.STATE_DIR)
        try:
            yield at
        finally:
            store.close(at)
    except ERRORS as error:
        why = reason(error) if isinstance(error, OSError) else str(error)
        raise HookFailed(f"{what} failed: {why}") from None


def _removed(store, at):
    """Remove the snapshot and all that a cut left of one, its name first, so that
    nothing is ever named that is not there."""
    for path in (paths.SNAPSHOT_FOR, paths.SNAPSHOT, paths.SNAPSHOT_NEW):
        with contextlib.suppress(FileNotFoundError):
            store.unlink_at(at, path.name)
        if path == paths.SNAPSHOT_FOR:
            store.flush_open("removing the snapshot", str(path), at)
    _tidied(store, at)


def _tidied(store, at):
    """Remove the directory of Sync's own copy."""
    store.remove_tree_at(at, paths.SNAPSHOT_WORK.name)
    store.flush_open("removing Sync's own copy", str(paths.SNAPSHOT_WORK), at)


def prune(context):
    """Remove the last update's snapshot, unless a change that failed needs it; and what
    a restore that was cut left, which nobody needs."""
    if context.record is None:
        with _place(context.store, "removing the last update's snapshot") as at:
            _removed(context.store, at)
    _unstaged(context.store)


def backup(context):
    """Make the snapshot: nothing else writes the database now, and nothing of the new
    release is in place."""
    store = context.store
    with _place(store, WHAT) as at:
        _removed(store, at)  # What ``prune`` could not.
        live = _room(context, at)
        try:
            size, sha256 = _made(context, at, live)
            _named(store, context.running, size, sha256)
        except (HookFailed, *ERRORS):
            # Sync starts again next, and needs the room.
            with contextlib.suppress(*ERRORS):
                _removed(store, at)
            raise
        try:
            _tidied(store, at)
        except ERRORS as error:
            context.note(f"{error}. The update goes on without that.")
    context.note(
        f"Kept Sync's database as it is before the update: {paths.SNAPSHOT}, "
        f"{size / MIB:,.1f} MiB."
    )


def _room(context, at):
    """The database's size, if it is known. ``HookFailed`` unless there is room for two
    copies, and the margin. It may have grown since the update began to look, but it
    cannot any more."""
    size = preflight.database_size(context.store)
    if size is None:
        context.note(
            f"Sync's database is not at {preflight.DATABASE}, so nothing says whether "
            "its copy has room. The update goes on without that check."
        )
        return None
    if found := too_large(size):
        context.note(". ".join(found))
        raise HookFailed(found[0])
    free, need = context.store.room(at)[1], 2 * size + preflight.MARGIN
    if free is None or free < need:
        has = "an unknown room" if free is None else f"{free // MIB:,} MiB"
        raise HookFailed(
            f"{paths.STATE_DIR} has {has} free, and {WHAT} needs "
            f"{-(-need // MIB):,} MiB there"
        )
    return size


def _made(context, at, live):
    """Have Sync copy its database, of ``live`` bytes, and root copy that; root's size
    and sha256."""
    store, user = context.store, copies.IMAGE_USER
    work = store.make_dir_at(at, paths.SNAPSHOT_WORK.name, 0o700, user, user)
    try:
        limit = _within(live, COPY_LIMIT)
        made = calls.OneOffs(context.run_id)
        for name, what in (("backup", WHAT), ("snapshot check", LOOKS)):
            _asked(context, made, name, what, limit)
        source = store.open_read_at(work, copies.COPY)
        try:
            return _roots(store, at, source)
        finally:
            store.close(source)
    finally:
        store.close(work)


def _asked(context, made, name, what, limit):
    """Make the call ``name`` of the release that runs in one of the one-offs ``made``,
    or ``HookFailed`` with what it wrote."""
    ended = made.result(
        lambda call: context.run(replace(call, limit=min(call.limit, limit))),
        *(name, what),
        image=context.running.image,
    )
    if status(ended) != 0:
        newer = name == "snapshot check" and status(ended) == calls.NEWER
        if newer:
            context.note(SAYS)
        for line in failed.whole(ended):
            context.note(line)
        if newer:
            context.note(WHAT_TO_DO)
            raise HookFailed(ITS_OWN.format(tag=context.running.tag))
        raise HookFailed(f"{what} failed: {failed.words(ended, 'it')}")


def _roots(store, at, source):
    """Root's own copy of Sync's, open at ``source``, put in place; its size and
    sha256. Sync's user can change its files at any moment, so only what is open is
    read, and only root's copy is checked."""
    found = store.fstat(source)
    if not copies.is_users(found):
        raise HookFailed(f"{WHAT} left something else than a plain file of Sync's")
    size = found.st_size
    if larger := too_large(size):
        raise HookFailed(larger[0])
    copy, temporary = store.make_private_at(at, paths.SNAPSHOT_NEW.name)
    try:
        limit = _within(size, COPY_LIMIT)
        copied = store.copy_open(source, copy, size, limit, WHAT)
        if (copied, store.fstat(source).st_size) != (size, size):
            raise HookFailed(
                f"{WHAT} failed: Sync's own copy changed its size meanwhile"
            )
        store.flush_open(WHAT, str(paths.SNAPSHOT), copy)
        store.link_new(copy, at, [paths.SNAPSHOT.name])
        if temporary is not None:
            store.unlink_at(at, temporary)
        store.flush_open(WHAT, str(paths.SNAPSHOT), copy)
        store.flush_open(WHAT, str(paths.STATE_DIR), at)
    finally:
        store.close(copy)
    return size, _sha256(store, at, size)


def _sha256(store, at, size):
    """The sha256 of the snapshot, read again, if it is a whole SQLite database."""
    found, read = hashlib.sha256(), 0
    what = "reading the snapshot again"
    fd = store.open_read_at(at, paths.SNAPSHOT.name)
    try:
        header = store.pread(fd, 32, 0)
        for part in store.chunks_of(fd, size, _within(size, READ_LIMIT), what):
            found.update(part)
            read += len(part)
    finally:
        store.close(fd)
    if read != size or _size_in(header) != size:
        raise HookFailed(f"{WHAT} failed: the copy is no whole SQLite database")
    return found.hexdigest()


def _size_in(header):
    """The size in bytes that an SQLite database's first 32 bytes give it, or None: its
    page size, in which 1 stands for 65,536, times its number of pages."""
    if len(header) < 32 or not header.startswith(copies.HEADER):
        return None
    page = int.from_bytes(header[16:18], "big")
    return (65536 if page == 1 else page) * int.from_bytes(header[28:32], "big")


def problem(fields):
    """What is wrong with ``snapshot.for``'s fields, or None."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    for name, form in FORMS.items():
        if not (isinstance(fields.get(name), str) and form.fullmatch(fields[name])):
            return f"{name} is not valid"
    size = fields.get("size")
    if type(size) is not int or not 0 < size <= copies.LARGEST:
        return "size is not valid"
    return None


def _named(store, release, size, sha256):
    """Say whose database the snapshot is, which makes it count."""
    fields = {"release": release.tag, "sync_image": release.image}
    fields |= {"size": size, "sha256": sha256}
    store.write(paths.SNAPSHOT_FOR, dumped(fields, problem))


# Going back.


def keep_mark(store, flag, mark):
    """Have ``snapshot.for`` say too which maintenance flag is up, at the path ``flag``
    in Sync's image, by its ``mark`` (``barrier.mark``), before the new release first
    starts. Going back then sees whether it ever came down. Without a snapshot there is
    nothing to say it in, and ``change.way_back`` refuses."""
    try:
        fields = load(store, paths.SNAPSHOT_FOR, problem)
    except FileNotFoundError:
        return
    except ValueError as error:
        raise HookFailed(f"{paths.SNAPSHOT_FOR} cannot be used: {error}") from None
    fields["flag"] = {"path": str(flag), "mark": mark}
    store.write(paths.SNAPSHOT_FOR, dumped(fields, problem))


def kept_mark(store):
    """The path and the mark that ``keep_mark`` wrote, or ``HookFailed``."""
    try:
        found = load(store, paths.SNAPSHOT_FOR, problem).get("flag")
        return found["path"], found["mark"]
    except (*ERRORS, ValueError, TypeError, KeyError):
        raise HookFailed(
            "this update did not write down which maintenance flag was up"
        ) from None


def checked(context):
    """The size of the snapshot, once it is proved to be the one of the release that ran
    (R-DUR-9). It only reads."""
    store, old = context.store, context.running
    try:
        fields = load(store, paths.SNAPSHOT_FOR, problem)
    except FileNotFoundError:
        raise HookFailed("There is no copy of Sync's database to put back") from None
    except ValueError as error:
        raise HookFailed(f"{paths.SNAPSHOT_FOR} cannot be used: {error}") from None
    if (fields["release"], fields["sync_image"]) != (old.tag, old.image):
        raise HookFailed(
            f"{paths.SNAPSHOT} is the database of {shown(fields['release'], 40)}, not "
            f"of {shown(old.tag, 40)}"
        )
    size = fields["size"]
    with _place(store, READS) as at:
        # Which also refuses a copy of another size.
        if _sha256(store, at, size) != fields["sha256"]:
            raise HookFailed(
                f"{paths.SNAPSHOT} is not as this update made it, so it is not used"
            )
    return size


def restore(context, made, size):
    """Have the database be the snapshot's again, which ``checked`` found to have
    ``size`` bytes, by the old release's own command in one of the one-offs ``made``,
    with Sync held and down.

    The command reads a copy, as it runs as Sync's user, who must not reach root's own
    (R-OTH-12). That copy goes again: Sync needs the room."""
    store = context.store
    context.note("Putting Sync's database back. This can take some minutes.")
    try:
        try:
            copies.stage_restore(store, paths.SNAPSHOT, _within(size, COPY_LIMIT))
        except copies.RestoreError as error:
            raise HookFailed(str(error)) from None
        except ERRORS as error:
            why = reason(error) if isinstance(error, OSError) else str(error)
            raise HookFailed(f"{RESTORES} failed: {why}") from None
        ended = made.result(
            context.run, "restore", RESTORES, image=context.running.image
        )
        if status(ended) != 0:
            for line in failed.whole(ended):
                context.note(line)
            context.note(
                "If the file of Sync's database is damaged or missing, going on to the "
                f"new release may fail too. {paths.SNAPSHOT} is a whole copy of the "
                "database from right before the change. Do not remove it, and tell "
                "whoever helps you of it."
            )
            raise HookFailed(f"{RESTORES} failed: {failed.words(ended, 'it')}")
    except HookFailed:
        with contextlib.suppress(HookFailed):
            _unstaged(store)
        raise
    try:
        _unstaged(store)
    except HookFailed as error:
        context.note(f"{error}. Going back goes on without that.")


def _unstaged(store):
    """Remove the restore's own copy, if there is one."""
    try:
        copies.clear_restoring(store)
    except copies.RestoreError as error:
        raise HookFailed(str(error)) from None
    except ERRORS as error:
        why = reason(error) if isinstance(error, OSError) else str(error)
        raise HookFailed(f"removing {paths.RESTORING} failed: {why}") from None
