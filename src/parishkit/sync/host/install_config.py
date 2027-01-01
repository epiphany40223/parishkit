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
import re
import stat

from parishkit.hosttools import durable, records
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.names import public
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.supervise import said, status

from . import calls, hostfiles, install_server, oneoff, paths, state

# A key's file, as Sync names it (``secrets.crypto.KEY_ID``, which a test holds this
# to); and the sizes that one may have: 32 bytes in base64, and at most what Sync
# reads, since one that somebody put back may end in another way.
KEY_FILE = re.compile(r"sync-[0-9]{8}T[0-9]{6}Z\.key")
KEY_SIZES = (44, 256)
OWNER = (paths.ACCOUNT_ID, paths.ACCOUNT_ID)
DIRECTORY_MODE, KEY_MODES = 0o700, (0o400, 0o600)
THEN = "Then run the installer again."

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
        if keys:
            _as_it_must_be(path, found, (DIRECTORY_MODE,))
        for each in keys:
            look = store.stat_at(fd, each)
            if not stat.S_ISREG(look.st_mode):
                raise HookFailed(
                    f"{path / each} is not a plain file, as a key of Sync's must be",
                    advice=f"Look at what it is. {THEN}",
                )
            _as_it_must_be(path / each, look, KEY_MODES)
            if not KEY_SIZES[0] <= look.st_size <= KEY_SIZES[1]:
                raise HookFailed(
                    f"{path / each} is not a whole key, by its size of "
                    f"{look.st_size} bytes",
                    advice="Put the key back from the parish password manager. Remove "
                    f"nothing. {THEN}",
                )
    finally:
        store.close(fd)
    return keys, [each for each in names if each not in keys]


def _as_it_must_be(path, found, modes):
    """Refuse a keyring or a key that Sync could not use, or that somebody else
    could, with the command that puts it right: nothing is changed unasked."""
    has = (found.st_uid, found.st_gid)
    mode, todo, wrong = stat.S_IMODE(found.st_mode), [], []
    if has != OWNER:
        wrong.append(f"belongs to user {has[0]} and group {has[1]}")
        todo.append(f"sudo chown {OWNER[0]}:{OWNER[1]} {path}")
    if mode not in modes:
        wrong.append(f"has mode {mode:04o}")
        todo.append(f"sudo chmod {modes[0]:04o} {path}")
    if wrong:
        raise HookFailed(
            f"{path} {' and '.join(wrong)}, but it must belong to Sync's account "
            f"({OWNER[0]}, its group too) with mode {modes[0]:04o}",
            advice=f'Run "{" && ".join(todo)}". {THEN}',
        )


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
        raise _gone(f"Podman has Sync's data volume, {oneoff.DATA_VOLUME}")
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


def keyring(context, one_offs, image):
    """Have Sync's keyring, with its first key if ``key_needed`` says so; whether it
    made one. ``one_offs`` are the run's (``calls.OneOffs``).

    ``create-key`` runs in a container as Sync's account, over a new directory beside
    the keyring, which then takes its name whole, and only over nothing or an empty
    directory (R-DUR-23). Until then nothing can have used that key, so what a cut
    leaves is removed, and made again."""
    store, new, name = context.store, paths.NEW_KEYRING.name, paths.KEYRING.name
    if not key_needed(context):
        with _config(store) as at:
            # A killed run may have given it its name and not flushed that.
            store.flush_open("the keyring", str(paths.CONFIG_DIR), at)
        return False
    what = "making Sync's first key"
    with _config(store) as at:
        if at is None:
            raise HookFailed(f"{paths.CONFIG_DIR} is not there")
        try:
            store.remove_tree_at(at, new)
            store.close(store.make_dir_at(at, new, DIRECTORY_MODE, *OWNER))
            ended = one_offs.result(
                context.run, "create key", what, table=CALLS, image=image
            )
            if status(ended) != 0:
                raise HookFailed(f"{what} failed: {said(ended, 'podman')}")
            # Its output is not read: it has the key's fingerprint.
            found = _look(store, at, new)
            if found is None or len(found[0]) != 1 or found[1]:
                raise HookFailed(f"{what} did not leave one key, so it was removed")
            store.move_dir_at(at, new, name)
        except durable.NotRemoved as error:
            raise HookFailed(
                f"{paths.NEW_KEYRING}, which an earlier run left, could not be "
                f"removed: {error}"
            ) from None
        except BaseException:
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
    byte as it was, and the names it then has.

    One that Sync wrote (``recorded``) is replaced, and an empty list filled. Any
    other somebody wrote there by hand: it is refused, and both are named."""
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
            f'brackets, the portal\'s own first: "allowed_hosts: [{name}]". {THEN}',
        )
    names = [entry[2] for entry in bare]
    if names and names[0].lower() == name:
        return text, names
    if names and names[0].lower() not in recorded:
        raise HookFailed(
            f"{path} has {shown(names[0])} as the portal's name, which Sync did not "
            f"write there, and this run was given {name}",
            advice=f"If {shown(names[0])} is right, run the installer again and give "
            f"it that name. If {name} is right, write it in that file instead. {THEN}",
        )
    others = [
        (each, entry)
        for each, entry in zip(names[1:], entries[1:], strict=True)
        if each.lower() != name
    ]
    ending = lines[at[0]][parts.end() :]
    listed = ", ".join([name, *(entry for _, entry in others)])
    lines[at[0]] = f"{parts[1]}{listed}{parts[3]}{ending}"
    return "\n".join(lines), [name, *(each for each, _ in others)]


def _wanted(store, record, name):
    """``sync.yaml`` as it is (None if it is not there) and as it must be, and the
    names that it then has."""
    if not records.present(store, paths.SYNC_YAML):
        return None, NEW.format(name=name, keyring=paths.KEYRING), [name]
    text = hostfiles.read_yaml(store)
    return text, *_named(text, record.get("hosts", ()), name)


def name_differs(context, name):
    """Whether ``sync.yaml`` must be written for the portal to have ``name``, looking
    only. Refused if somebody wrote another name there by hand."""
    store = context.store
    text, changed, _ = _wanted(store, hostfiles.read_record(store)[0], name)
    return changed != text


def portal_name(context, one_offs, work, image, wanted):
    """Have ``sync.yaml``, with ``wanted`` as the portal's name; whether it had to be
    written. Sync's own ``image`` reads the old file and the new before the one takes
    the other's place. ``hostfiles.install`` has written the record by then.

    A file that is missing is made. On a repair that loses what somebody had changed
    in it, so that is said."""
    if not public(wanted):
        raise HookFailed(f"{shown(wanted)} is not a public name for the portal")
    store, path = context.store, paths.SYNC_YAML
    record = hostfiles.sure_record(store)
    text, changed, names = _wanted(store, record, wanted)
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
            f"Warning: {path} was missing, so it is made again with the portal's name "
            "alone. If somebody had changed other settings in it, put those back from "
            "a copy of it."
        )
    both = [*dict.fromkeys([*record.get("hosts", ()), wanted])]
    hostfiles.write_record(store, hosts=both)
    hostfiles.replace_yaml(store, text, changed)
    hostfiles.write_record(store, hosts=[wanted])
    return True
