"""Sync's own settings on the host: its keyring, and the portal's name in
``sync.yaml``. Parts of the installer's ``setup`` hook (the host-tooling spec, The
keyring and the settings).

Each has a part that only looks (``key_needed``, ``name_differs``), which a run that
is to stop Sync asks first: what it refuses then stops nothing. ``keyring`` and
``portal_name`` look again and do the work, behind the caller's hold.

**The keyring.** No key is ever read here, and none can be shown or logged: a key
file is only looked at, by its name, kind, owner, mode and size. Without its keys the
credentials in a database or a backup cannot be read, so none is ever replaced or
removed, and a first key is made only where there can be nothing for an older one to
read: on a first install, with no key and no data volume.

**The name** is the first of ``sync.yaml``'s ``allowed_hosts``. Every other value,
and every other name there, is the administrator's. ``hosts`` in the record of the
host files (``hostfiles``) says which name Sync itself wrote, as ``subnets`` does of
the proxies: the old one and the new before the file changes, and the new alone
after. So whatever a cut leaves, the next run knows the name there as Sync's own.

Pure logic over the store and the run that the context gives.
"""

import contextlib
import errno
import re
import stat

from parishkit.hosttools import durable, records
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.names import public
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.supervise import status

from . import calls, failed, hostfiles, install_server, oneoff, paths, state

# A key's file, as Sync names it (``secrets.crypto.KEY_ID``, which a test holds this
# to); and the sizes that one may have: 32 bytes in base64, and at most what Sync
# reads, since one that somebody put back may end in another way.
KEY_FILE = re.compile(r"sync-[0-9]{8}T[0-9]{6}Z\.key")
KEY_SIZES = (44, 256)
OWNER = (paths.ACCOUNT_ID, paths.ACCOUNT_ID)
DIRECTORY_MODE, KEY_MODES = 0o700, (0o400, 0o600)
THEN = "Then run the installer again."
# What a rename of a directory says when something else has the name.
TAKEN = (errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR)

# The one call that only the installer makes, beside ``calls.CALLS``: a one-off that
# has the new directory at the keyring's name, and nothing else of Sync's.
CALLS = {
    "create key": calls.one_off_call(
        *("--keyring-dir", str(paths.KEYRING), "create-key"),
        mounts=("--volume", f"{paths.NEW_KEYRING}:{paths.KEYRING}:rw"),
    )
}
PROGRAMS = (paths.PODMAN,)
PATTERNS = tuple(map(calls.pattern, CALLS.values()))

# ``sync.yaml``'s line for the names, in the one form that is edited, as the line of
# the trusted proxies is.
HOSTS = re.compile(r"(allowed_hosts:[ \t]*\[)([^][{}#]*)(\][ \t]*(?:#.*)?)")
KEY = re.compile(r"""[ \t]*["']?allowed_hosts\b""")
ENTRY = re.compile(r"""(["']?)([^"'\s]+)\1""")
# The first ``sync.yaml``. ``trusted_proxies`` is filled in once Podman has made
# Sync's network (``hostfiles.trusted_proxies``).
NEW = """\
# What ParishKit Sync must know before it opens its database. Every other setting is
# in the portal itself.
#
# Sync's installer made this file, and what you change here stays, but for two
# values that the installer and the updater keep right themselves:
# - the first name in allowed_hosts, the portal's public name. To change it, run the
#   installer again, since the web server has to know it too;
# - the subnet of Sync's own network in trusted_proxies.
#
# After a change: sudo systemctl restart parishkit-sync.service
allowed_hosts: [{name}]
trusted_proxies: []
keyring_host_dir: {keyring}
"""


def holds(argv, store=None):
    """Whether ``argv`` is exactly one of ``CALLS``, each field of its form."""
    joined = "\0".join(argv)
    return any(each.fullmatch(joined) for each in PATTERNS)


# The keyring.


@contextlib.contextmanager
def _config(store):
    """A descriptor of the directory of Sync's settings, proved root's alone on the
    way; None if it is not there yet."""
    try:
        at = store.open_trusted(paths.CONFIG_DIR)
    except durable.Untrusted as refusal:
        if not refusal.missing:
            raise HookFailed(f"{refusal.component} {refusal.why}") from None
        at = None
    try:
        yield at
    finally:
        if at is not None:
            store.close(at)


def _look(store, at, name):
    """What the directory ``name`` in the one open at ``at`` has: the names of its
    keys, sorted, and every other name. None if there is no directory."""
    path = paths.CONFIG_DIR / name
    try:
        found = store.stat_at(at, name)
        if not stat.S_ISDIR(found.st_mode):
            raise HookFailed(
                f"{path}, where Sync's keys are kept, is not a directory",
                advice=f"Look at what it is, and put the keys back there. {THEN}",
            )
        fd = store.open_dir_at(at, name)
    except FileNotFoundError:
        return None
    try:
        names = sorted(store.list_dir(fd))
        keys = [each for each in names if KEY_FILE.fullmatch(each)]
        wrong = _wrong(path, found, (DIRECTORY_MODE,)) if keys else []
        for each in keys:
            look = store.stat_at(fd, each)
            if not stat.S_ISREG(look.st_mode):
                raise HookFailed(
                    f"{path / each} is not a plain file, as a key of Sync's must be",
                    advice=f"Look at what it is. {THEN}",
                )
            wrong += _wrong(path / each, look, KEY_MODES)
            if not KEY_SIZES[0] <= look.st_size <= KEY_SIZES[1]:
                raise HookFailed(
                    f"{path / each} is not a whole key, by its size of "
                    f"{look.st_size} bytes",
                    advice="Put the key back from the parish password manager. Remove "
                    f"nothing. {THEN}",
                )
    finally:
        store.close(fd)
    if wrong:
        # All at once, with every command: nothing is changed unasked.
        says, commands = zip(*wrong, strict=True)
        raise HookFailed(
            f"{'; '.join(says)}. The keyring and its keys must belong to Sync's "
            f"account ({OWNER[0]}, its group too), with mode {DIRECTORY_MODE:04o} for "
            f"the directory and {KEY_MODES[0]:04o} for a key",
            advice=f'Run "{" && ".join(commands)}". {THEN}',
        )
    return keys, [each for each in names if each not in keys]


def _wrong(path, found, modes):
    """What is wrong with the owner or mode of the keyring or a key, which Sync could
    then not use, or somebody else could, and the commands that put it right: one
    pair, or none."""
    has = (found.st_uid, found.st_gid)
    mode, todo, wrong = stat.S_IMODE(found.st_mode), [], []
    if has != OWNER:
        wrong.append(f"belongs to user {has[0]} and group {has[1]}")
        todo.append(f"sudo chown {OWNER[0]}:{OWNER[1]} {path}")
    if mode not in modes:
        wrong.append(f"has mode {mode:04o}")
        todo.append(f"sudo chmod {modes[0]:04o} {path}")
    return [(f"{path} {' and '.join(wrong)}", " && ".join(todo))] if wrong else []


def key_needed(context):
    """Whether Sync's first key is to be made, looking only. Refused where a key is
    missing that something may have been encrypted with."""
    store = context.store
    try:
        with _config(store) as at:
            found = None if at is None else _look(store, at, paths.KEYRING.name)
    except OSError as error:
        raise HookFailed(
            f"{paths.KEYRING}, where Sync's keys are kept, could not be looked at "
            f"({reason(error)})"
        ) from None
    keys, others = found or ((), ())
    if keys:
        return False
    if not install_server.first(context):
        raise _gone("Sync is installed")
    if others:
        raise HookFailed(
            f"{paths.KEYRING} has no key of Sync's, but it has "
            f"{state.few([shown(each) for each in others])}",
            advice="Look at what that is. If it is a key, give its file the name that "
            f"the parish password manager has for it. If not, move it away. {THEN}",
        )
    try:
        there = oneoff.volume_exists(context.run, oneoff.DATA_VOLUME)
    except oneoff.OneOffError as error:
        raise HookFailed(str(error)) from None
    if there:
        raise _gone(
            f"Podman has Sync's data volume, {oneoff.DATA_VOLUME}, perhaps from a Sync "
            "that was removed from this server"
        )
    return True


def _gone(why):
    """The refusal to go on without the keys that there were."""
    return HookFailed(
        f"{why}, but {paths.KEYRING} holds no key. Without its keys the credentials "
        "that Sync stored cannot be read, and a new key cannot read them",
        advice="Put every key back from the parish password manager, each in a file "
        f"of its name there, which belongs to {OWNER[0]}:{OWNER[1]} and has mode "
        f"{KEY_MODES[0]:04o}. {THEN} With no copy of them, ask for help: {state.HELP}",
    )


def _clear(store, at):
    """Remove the directory in which an earlier run was making the first key. That key
    never had the keyring's name, so nothing was encrypted with it."""
    try:
        store.remove_tree_at(at, paths.NEW_KEYRING.name)
    except durable.NotRemoved as error:
        raise HookFailed(
            f"{paths.NEW_KEYRING}, which an earlier run left, could not be removed: "
            f"{error}",
            advice=f"Look at what is in it: it is no keyring of Sync's. {THEN}",
        ) from None


def keyring(context, one_offs, image):
    """Have Sync's keyring, with its first key if ``key_needed`` says so; whether it
    made one. ``one_offs`` are the run's (``calls.OneOffs``).

    ``create-key`` runs in a container as Sync's account, over a new directory beside
    the keyring, which then takes its name whole, and only over nothing or an empty
    directory (R-DUR-23). Until then nothing can have used that key, so what a cut or a
    signal leaves is removed, also where the next run finds older keys put back."""
    store, new, name = context.store, paths.NEW_KEYRING.name, paths.KEYRING.name
    if not key_needed(context):
        with _config(store) as at:
            _clear(store, at)
            # A killed run may have given it its name and not flushed that.
            store.flush_open("the keyring", str(paths.CONFIG_DIR), at)
        return False
    what = "making Sync's first key"
    with _config(store) as at:
        if at is None:
            raise HookFailed(f"{paths.CONFIG_DIR} is not there")
        _clear(store, at)
        try:
            store.close(store.make_dir_at(at, new, DIRECTORY_MODE, *OWNER))
            ended = one_offs.result(
                context.run, "create key", what, table=CALLS, image=image
            )
            if status(ended) != 0:
                raise HookFailed(f"{what} failed: {failed.words(ended, 'podman')}")
            # Its output is not read: it has the key's fingerprint.
            found = _look(store, at, new)
            if found is None or len(found[0]) != 1 or found[1]:
                raise HookFailed(f"{what} did not leave one key, so it was removed")
            try:
                store.move_dir_at(at, new, name)
            except OSError as error:
                if error.errno not in TAKEN:
                    raise
                raise HookFailed(
                    f"Something was put at {paths.KEYRING} while this run was {what}, "
                    "so it was left as it is, and the new key was removed",
                    advice="When nobody is changing it any more, run the installer "
                    "again.",
                ) from None
        except BaseException:
            # After a signal the store stops here too: the next run's ``_clear``.
            with contextlib.suppress(OSError, durable.NotRemoved):
                store.remove_tree_at(at, new)
            raise
    context.note(
        f"Made Sync's first key, in {paths.KEYRING}. The portal's setup says how to "
        "copy it into the parish password manager: a backup is useless without it."
    )
    return True


# The portal's name.


def _named(text, recorded, name):
    """``sync.yaml``'s ``text`` with ``name`` as the first of its names, every other
    name and every other line as it was; the names it then has; and the first that it
    had, if any.

    One that Sync wrote (``recorded``; None if there is no record of it) is replaced,
    and so is ``name`` itself in capitals, which the updater would not take. An empty
    list is filled. Any other name is refused, and both are named."""
    path = paths.SYNC_YAML
    lines = text.split("\n")
    at = [number for number, line in enumerate(lines) if KEY.match(line)]
    parts = HOSTS.fullmatch(lines[at[0]].removesuffix("\r")) if len(at) == 1 else None
    entries = [entry.strip() for entry in parts[2].split(",")] if parts else []
    if entries and not entries[-1]:  # An empty list, or YAML's last comma.
        entries.pop()
    bare = [ENTRY.fullmatch(entry) for entry in entries]
    if parts is None or None in bare:
        raise HookFailed(
            f"{path} has no line for allowed_hosts that this tool can change",
            advice="Write that setting once, on one line, as a list of names in "
            f'brackets, the portal\'s own first: "allowed_hosts: [{name}]". {THEN} '
            f"{hostfiles.RESTART}",
        )
    names = [entry[2] for entry in bare]
    was = names[0] if names else ""
    if was == name:
        return text, names, was
    first = was.lower() or name
    if first != name and first not in (recorded or ()):
        whose = (
            "and there is no record of the name that Sync wrote there"
            if recorded is None
            else "which Sync did not write there"
        )
        right = (
            f"If {first} is right, run the installer again and give it that name. If "
            f"{name} is right, write it in that file instead."
            if public(first)
            else f"That cannot be the portal's own name. Write {name} before it in "
            "that list."
        )
        raise HookFailed(
            f"{path} has {shown(was)} as the portal's name, {whose}, and this run was "
            f"given {name}",
            advice=f"{right} {THEN} {hostfiles.RESTART}",
        )
    others = [
        (each, entry)
        for each, entry in zip(names[1:], entries[1:], strict=True)
        if each.lower() != name
    ]
    ending = lines[at[0]][parts.end() :]
    listed = ", ".join([name, *(entry for _, entry in others)])
    lines[at[0]] = f"{parts[1]}{listed}{parts[3]}{ending}"
    return "\n".join(lines), [name, *(each for each, _ in others)], was


def _wanted(store, record, name):
    """``sync.yaml`` as it is (None if it is not there) and as it must be, the names
    that it then has, and the first that it has now, if any."""
    if not records.present(store, paths.SYNC_YAML):
        return None, NEW.format(name=name, keyring=paths.KEYRING), [name], ""
    text = hostfiles.read_yaml(store)
    return text, *_named(text, record.get("hosts"), name)


def missing(context):
    """The warning for the summary if a repair is to make ``sync.yaml`` again, or None.
    It names first what would do the most harm: with the defaults, Sync makes a new,
    empty database beside one that the old file had put elsewhere."""
    path = paths.SYNC_YAML
    if install_server.first(context) or records.present(context.store, path):
        return None
    return (
        f"Warning: {path} is missing, so this run makes it again with the portal's "
        "name alone. If the old file set database or data_dir, Sync would then make a "
        "new, empty database, and the portal would look new while the old data is "
        "still there. A bind address, other names and other proxies in it are lost "
        "too. If there is a copy of that file, stop here, put the copy back, and run "
        "the installer again."
    )


def name_differs(context, name):
    """Whether ``sync.yaml`` must be written for the portal to have ``name``, looking
    only. Refused if somebody wrote another name there by hand."""
    store = context.store
    text, changed, *_ = _wanted(store, hostfiles.read_record(store)[0], name)
    return changed != text


def prove_name(context, one_offs, work, image, name):
    """Have Sync's own ``image`` read ``sync.yaml`` as it is, if it is there, and as
    ``portal_name`` will write it. So what it refuses is refused before Sync stops."""
    store = context.store
    text, changed, names, _ = _wanted(store, hostfiles.read_record(store)[0], name)
    hostfiles.prove_yaml(
        *(store, context.run, one_offs, work, image),
        *(text, changed, "allowed_hosts", names),
    )


def portal_name(context, one_offs, work, image, wanted):
    """Have ``sync.yaml``, with ``wanted`` as the portal's name; whether it had to be
    written. Sync's own ``image`` reads the old file and the new before the one takes
    the other's place. ``hostfiles.install`` has written the record by then.

    A file that is missing is made. On a repair that loses what somebody had changed
    in it, so that is said; ``missing`` has the whole warning, for the summary."""
    if not public(wanted):
        raise HookFailed(f"{shown(wanted)} is not a public name for the portal")
    store, path = context.store, paths.SYNC_YAML
    record = hostfiles.sure_record(store)
    text, changed, names, was = _wanted(store, record, wanted)
    if changed == text:
        # As in ``hostfiles.trusted_proxies``: a killed run's rename, perhaps.
        store.flush(str(path), [path.parent])
        hostfiles.write_record(store, hosts=[wanted])
        return False
    hostfiles.prove_yaml(
        *(store, context.run, one_offs, work, image),
        *(text, changed, "allowed_hosts", names),
    )
    if text is None and not install_server.first(context):
        context.note(
            f"{path} was missing, so it is made again with the portal's name alone."
        )
    elif was.lower() == wanted:
        context.note(
            f"Wrote the portal's name in {path} in lowercase: {wanted}, not "
            f"{shown(was)}."
        )
    both = [*dict.fromkeys([*record.get("hosts", ()), wanted])]
    hostfiles.write_record(store, hosts=both)
    hostfiles.replace_yaml(store, text, changed)
    hostfiles.write_record(store, hosts=[wanted])
    return True
