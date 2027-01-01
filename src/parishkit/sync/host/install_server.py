"""What Sync's installer changes on the server itself, beside Sync's own files:
parts of its ``setup`` hook (the host-tooling spec, The server itself).

- ``sweep``: what a power cut left of an atomic write (R-DUR-26), before Sync's
  own first write;
- ``volume``: a first install's last look for Sync's data, with the Podman that
  this run may have installed. It refuses, and changes nothing;
- ``account``, ``directories``: what Sync's containers run as, and where its files
  go;
- ``swap``: a swapfile, for a server that has no swap;
- ``multipathd``: off, on a first install, where nothing uses it.

Each takes the hook's ``hooks.Context``, touches nothing that runs, and is safe to
repeat: it looks at what is there, never at how far an earlier run got. None of it
is undone when a run fails.

``CALLS`` is every call they make, each whole, and ``holds`` takes no other. The
installer joins it to ``calls``' own; the updater, which needs none of this, does
not. Pure logic over the store and the run that the context gives.
"""

import stat

from parishkit.hosttools import durable
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.records import present
from parishkit.hosttools.supervise import Call, said, status

from . import install_host, oneoff, paths, preflight, state

_ID = str(paths.ACCOUNT_ID)
_SWAPFILE = str(paths.SWAPFILE)
# What turns multipathd on, before the service that it would start again.
MULTIPATHD = ("multipathd.socket", "multipathd.service")
_SHOWN = "--property=LoadState,ActiveState,UnitFileState"

CALLS = {
    "volume": (str(paths.PODMAN), "volume", "exists", oneoff.DATA_VOLUME),
    # The lookups of ``preflight.account``.
    **{
        f"look up {database} {key}".rstrip(): (
            *(str(paths.GETENT), database),
            *([key] if key else []),
        )
        for database in ("passwd", "group")
        for key in (_ID, paths.ACCOUNT, "")
    },
    "add group": (str(paths.GROUPADD), "--system", "--gid", _ID, paths.ACCOUNT),
    # No home and no login: only Sync's containers use it, by its number.
    "add account": (
        *(str(paths.USERADD), "--system", "--uid", _ID, "--gid", _ID),
        *("--no-create-home", "--home-dir", str(paths.NO_HOME)),
        *("--shell", str(paths.NO_LOGIN), "--comment", "ParishKit Sync"),
        paths.ACCOUNT,
    ),
    "allocate": (
        *(str(paths.FALLOCATE), "--length", str(preflight.SWAPFILE_SIZE)),
        _SWAPFILE,
    ),
    "attributes": (
        *(str(paths.LSATTR), "-d"),
        *(str(paths.FSTAB.parent), str(paths.FSTAB)),
    ),
    "make swap": (str(paths.MKSWAP), _SWAPFILE),
    "swap on": (str(paths.SWAPON), _SWAPFILE),
    **{
        f"show {unit}": (str(paths.SYSTEMCTL), "show", _SHOWN, unit)
        for unit in MULTIPATHD
    },
    **{
        f"disable {unit}": (
            *(str(paths.SYSTEMCTL), "--no-block", "disable", "--now"),
            unit,
        )
        for unit in MULTIPATHD
    },
}
PROGRAMS = (paths.PODMAN, paths.GETENT, paths.GROUPADD, paths.USERADD)
PROGRAMS += (paths.FALLOCATE, paths.MKSWAP, paths.SWAPON, paths.SYSTEMCTL)
PROGRAMS += (paths.LSATTR,)

# The swapfile's line in fstab(5). With ``nofail`` a boot does not wait for it, and
# goes on without it if it is missing or is no swap.
LINE = f"{_SWAPFILE} none swap nofail 0 0\n".encode()
# The most of /etc/fstab that is read. A server's has some ten lines.
FSTAB_LIMIT = 256 * 1024
# What a program says of a full disk: each one runs with ``LC_ALL=C.UTF-8``.
NO_ROOM = "No space left on device"
AGAIN = "Then run the installer again."


def holds(argv, store=None):
    """Whether ``argv`` is exactly one of ``CALLS``."""
    return tuple(argv) in CALLS.values()


def _ask(context, name, what):
    """Make the call ``name``, called ``what`` in messages; how it ended."""
    return context.run(Call(what, CALLS[name], oneoff.CALL_LIMIT, oneoff.GRACE))


def first(context):
    """Whether this is a first install: ``state.json`` names no release."""
    return "release" not in context.state


def sweep(context):
    """Remove what a power cut left of Sync's and the shared tools' atomic writes."""
    store = context.store
    try:
        regular, other = state.leftovers(store)
    except state.Unlisted as error:
        raise HookFailed(
            f"Could not look for unfinished files at {error.path}: "
            f"{reason(error.error)}"
        ) from None
    for path in regular:
        store.remove_leftover(path)
    for path in other:
        context.note(
            f"{shown(str(path))} has the name of an unfinished file of Sync's, but is "
            "no plain file. It is left as it is."
        )


def volume(context):
    """Refuse a first install on a server whose Podman has Sync's data already
    (R-REF-2, B-5).

    ``host_checks`` could not ask while Podman was not there, and by now a new and
    an unfinished install look the same. But Sync's own ``setup`` places the hold,
    and then writes its record of the files, before anything makes that volume: with
    neither there, this installation did not make it."""
    store = context.store
    if not first(context) or state.held(store) or present(store, paths.HOST_FILES):
        return
    try:
        there = oneoff.volume_exists(context.run, oneoff.DATA_VOLUME)
    except oneoff.OneOffError as error:
        raise HookFailed(str(error)) from None
    if there:
        raise HookFailed(
            f"Podman has the volume {oneoff.DATA_VOLUME} already, so this host holds "
            f"Sync's data. But {paths.STATE}, which says which release that data is, "
            "is missing",
            advice="Remove nothing. Put back the copy of that file you keep with your "
            "backups (root's, mode 0600), then run this again. With no copy, stop "
            f"here and ask for help: {state.HELP}",
        )


def account(context):
    """Have Sync's account and its group, with the one number that its image runs as
    (R-REF-14).

    Looked at again first, since ``host_checks`` may be an hour old, and once more
    after a change. A group without its account, which a cut leaves, passes that
    look. One that is there is never changed."""
    preflight.account(context.run)
    missing = [
        (name, kind)
        for database, name, kind in (
            ("group", "add group", "group"),
            ("passwd", "add account", "account"),
        )
        if preflight.entry(context.run, database, paths.ACCOUNT) is None
    ]
    for name, kind in missing:
        what = f"adding the {kind} {paths.ACCOUNT}"
        ended = _ask(context, name, what)
        if status(ended) != 0:
            program = CALLS[name][0].rpartition(str(paths.ROOT))[2]
            raise HookFailed(f"{what} failed: {said(ended, program)}")
    if missing:
        preflight.account(context.run)
        for database in ("group", "passwd"):
            if preflight.entry(context.run, database, paths.ACCOUNT) is None:
                raise HookFailed(
                    f"{paths.ACCOUNT} was added, but {database} does not have it"
                )


def directories(context):
    """Have the directories that Sync's files go to, root's and 0755. One that is
    there is left as it is: the checks proved that only root can change it. All are
    flushed each time, since a run that was killed may not have."""
    store = context.store
    for path in paths.MADE_DIRS:
        if not present(store, path):
            store.make_dir(path, 0o755)
    store.flush(
        "Sync's directories",
        dict.fromkeys(at for path in paths.MADE_DIRS for at in (path, path.parent)),
    )


# Swap.


def swap(context):
    """Have swap: a swapfile, and its line in ``/etc/fstab``, if this server uses
    none (R-OTH-14).

    The line comes last, once the kernel has taken the file. Everything that could
    refuse is read before anything is written. A swapfile that is not in use is made
    again whole, whatever it is, which also ends what a cut left. If this filesystem
    cannot hold one, that is only said: Sync runs without."""
    store = context.store
    using = preflight.swaps(install_host.table(store, paths.SWAPS))
    if using is None:
        context.note("This server's kernel has no swap, so no swapfile is made.")
        return
    if using and _SWAPFILE.encode() not in [name for name, *_ in using]:
        return  # Somebody else's swap.
    preflight.swapfile(store)
    found = fstab(store)
    listed = _listed(found[0])
    if not listed:
        _writable(context)
    if not using:
        if why := _make(context):
            full = NO_ROOM in why
            context.note(
                f"Warning: this server cannot use a swapfile at {paths.SWAPFILE}"
                f"{', since its disk is full' if full else ''}: "
                f"{why}. Sync works without one, but a server with little memory may "
                "stop a program of Sync's when it runs out. "
                + (
                    "Free more than 1 GB, then run the installer again."
                    if full
                    else "If you can, add swap in the way that this server's "
                    "filesystem needs."
                )
            )
            return
        context.note(f"Made a swapfile of 1 GB, {paths.SWAPFILE}, and turned it on.")
    if listed:
        # The line may be a killed run's, whose rename is not on the disk yet.
        store.flush(str(paths.FSTAB), [paths.FSTAB.parent])
    else:
        _add_line(store, *found)


def _make(context):
    """Make the swapfile and have the kernel use it; why it cannot, if so, and then
    nothing of it is left."""
    store = context.store
    # Root's alone from the start: it will hold what was in memory.
    store.write(paths.SWAPFILE, b"", mode=0o600)
    for name, what, program in (
        ("allocate", "making the swapfile", "fallocate"),
        ("make swap", "preparing the swapfile", "mkswap"),
        ("swap on", "turning the swapfile on", "swapon"),
    ):
        if name == "swap on":
            store.flush("the swapfile", [paths.SWAPFILE])
        ended = _ask(context, name, what)
        # Neither says anything of the filesystem: the next run starts again.
        if status(ended) is None:
            raise HookFailed(f"{what} failed: {said(ended, program)}")
        if status(ended) < 0:
            raise HookFailed(
                f"{what} failed: {program} was ended by signal {-status(ended)}"
            )
        if status(ended) != 0:
            store.remove(paths.SWAPFILE)
            return said(ended, program)
    return ""


def fstab(store):
    """``/etc/fstab``: its content, mode and group; an empty one if it is missing.
    Refused unless it is a plain file that only root can change, a link included."""
    path = paths.FSTAB
    if not present(store, path):
        return b"", 0o644, 0
    try:
        fd = store.open_trusted_file(path)
    except durable.Untrusted as refusal:
        raise _unusable(f"{refusal.component} {refusal.why}") from None
    try:
        found, data = store.fstat(fd), store.read_capped(fd, FSTAB_LIMIT)
    except OSError as error:
        raise _unusable(f"it cannot be read ({reason(error)})") from None
    finally:
        store.close(fd)
    if len(data) > FSTAB_LIMIT:
        raise _unusable(f"it is larger than {FSTAB_LIMIT // 1024} KiB")
    return data, stat.S_IMODE(found.st_mode), found.st_gid


def _writable(context):
    """Refuse if ``/etc/fstab`` or ``/etc`` has a mark of ``chattr`` against any
    change, by lsattr's first field: ``i`` or ``a``. A filesystem that knows no such
    marks gives no answer, and then the write itself tells."""
    what = f"looking at the attributes of {paths.FSTAB}"
    try:
        ended = _ask(context, "attributes", what)
    except OSError:
        return  # A server without lsattr.
    for line in (ended.output or b"").decode("utf-8", "replace").splitlines():
        marks, _, name = line.partition(" ")
        if name in (str(paths.FSTAB), str(paths.FSTAB.parent)) and {*marks} & {*"ia"}:
            raise _locked(f"{name} is marked as not to be changed ({marks})", name)


def _locked(why, name=paths.FSTAB):
    """The failure of a write of ``/etc/fstab`` that the server does not allow."""
    return HookFailed(
        f"The swapfile's line cannot be added to {paths.FSTAB}: {why}",
        advice=f"Look with `lsattr -d {name}`: an i or an a among the first letters "
        f"means that somebody forbade any change, which `sudo chattr -ia {name}` "
        f"ends. {AGAIN}",
    )


def _unusable(why):
    """The refusal of an ``/etc/fstab`` that is not to be written."""
    return HookFailed(
        f"{paths.FSTAB}, which says what this server mounts as it starts, is not one "
        f"to add a line to: {shown(why, 300)}. It is left as it is",
        advice=f"Make it a plain file that only root can change. {AGAIN}",
    )


def _listed(text):
    """Whether ``/etc/fstab`` has a line for the swapfile, whatever it says: it may
    be somebody's own."""
    return any(line.split()[:1] == [_SWAPFILE.encode()] for line in text.splitlines())


def _add_line(store, text, mode, gid):
    """Add the swapfile's line to ``/etc/fstab``, every byte of it kept, and its mode
    and group: this file can keep a server from starting. The new file is read back,
    and the old one once more, before the one takes the other's place."""
    new = text + (b"\n" if text and not text.endswith(b"\n") else b"") + LINE
    try:
        temp = store.write_beside(paths.FSTAB, new, mode=mode, gid=gid)
    except OSError as error:
        raise _locked(reason(error)) from None
    try:
        made = store.lstat(temp)
        kept = (stat.S_IMODE(made.st_mode), made.st_uid, made.st_gid) == (mode, 0, gid)
        if not kept or store.read(temp, 2 * FSTAB_LIMIT) != new:
            raise HookFailed(f"The new {paths.FSTAB} did not read back as written")
        if fstab(store) != (text, mode, gid):
            raise HookFailed(
                f"{paths.FSTAB} was changed by somebody while this run was adding a "
                "line to it, so it was left as it is now",
                advice=f"When nobody is changing it any more: {AGAIN}",
            )
    except BaseException:
        store.remove(temp)
        raise
    try:
        store.put_in_place(temp, paths.FSTAB)
    except OSError as error:
        raise _locked(reason(error)) from None


# multipathd.


def multipathd(context):
    """Turn multipathd off on a first install: a server with one disk has no use for
    it, and it takes memory. Not where a disk has more than one path, or had one once
    (its storage may be out of reach just now, and a later boot need it), or where
    that cannot be told; and no failure of it stops the installation."""
    if not first(context):
        return
    off = []
    for unit in MULTIPATHD:
        ended = _ask(context, f"show {unit}", f"looking at {unit}")
        if status(ended) != 0:
            context.note(f"{unit} is left as it is: {said(ended, 'systemctl')}.")
            return
        lines = (ended.output or b"").decode("utf-8", "replace").split()
        on = {"ActiveState=active", "UnitFileState=enabled"} & {*lines}
        if "LoadState=loaded" in lines and on:
            off.append(unit)
    if not off:
        return
    if why := _multipath(context.store):
        context.note(f"multipathd is left on: {why}.")
        return
    for unit in off:
        ended = _ask(context, f"disable {unit}", f"turning {unit} off")
        if status(ended) != 0:
            context.note(
                f"{unit} could not be turned off: {said(ended, 'systemctl')}. Sync "
                "works all the same."
            )
            return
    context.note(
        "Turned multipathd off: no disk of this server uses it. To turn it on again: "
        f"sudo systemctl enable --now {' '.join(off)}"
    )


def _multipath(store):
    """Why this server may need multipathd, or "" if it does not."""
    for path, look in (
        (paths.DISK_IDS, _active),
        (paths.MULTIPATH_IDS, _known),
    ):
        try:
            if why := look(store, path):
                return why
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            why = reason(error) if isinstance(error, OSError) else "it is too large"
            return f"{path}, which shows if a disk needs it, cannot be read ({why})"
    return ""


def _active(store, path):
    """Whether a disk has more than one path now."""
    names = store.entries(path)
    used = any(name.startswith("dm-uuid-") and "mpath-" in name for name in names)
    return "a disk of this server uses it" if used else ""


def _known(store, path):
    """Whether multipathd was told of a disk of its own, by a line that is no
    comment."""
    lines = [line.strip() for line in store.read(path, FSTAB_LIMIT).splitlines()]
    known = any(line and not line.startswith(b"#") for line in lines)
    return f"{path} names a disk that it is for" if known else ""
