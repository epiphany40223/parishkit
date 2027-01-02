"""A release's images and host files: pulled, checked and installed.

The host files are what Sync's image ships for the host: its units, the
Caddyfile and the host command. The hooks of the installer and the updater
call, in this order:

- ``sweep``: what cut writes left, removed;
- ``pull``: each image by digest, if it is not there, and what each says it is
  held to the verified record (R-OTH-6, R-OTH-7);
- ``take``: the files, or the release's updater, or both, copied out of a
  container that is never started; what came out is untrusted until its
  names, kinds, links, sizes, owners and modes are checked; the placeholders
  are then filled in, and the quadlet generator's dry run must take every unit.
  Nothing of the host's has changed when it returns or fails;
- ``differences``: what installing them would change. It only looks, so a
  repair that changes nothing need stop nothing (R-DUR-18);
- ``install``: whenever that is true; and if it ``needs`` something, behind the
  caller's hold (R-DUR-4), with Sync stopped;
- ``trusted_proxies``: ``sync.yaml``'s one value that follows Podman's network
  (R-OTH-18), once the caller has started that network and before it starts
  Sync. ``edited`` decides the same and only looks, so a caller that is to stop
  Sync asks it first: a file that it refuses then stops nothing.

**The order of ``install``'s writes**, each flushed before the next (R-DUR-1):
the pending list; the stop of what the release no longer ships; the record of
what Sync installed, with the old and the new files together; the files, one by
one; the removals; the reload, and its item cleared; the record of the new files
alone. A cut before the files leaves the old ones, and one among them leaves
each file whole, old or new, with a pending list that says what is owed: the
next run compares again and ends the work.

**The record** (``paths.HOST_FILES``) is what tells Sync's files from anyone
else's: only a unit it names is ever removed, and a file whose sha256 it does
not name was changed by somebody else, which the run says as it replaces it.
The host-tooling spec's State files has its form.

Pure logic over the ``durable`` store and the ``run`` (``hooks.Context.run``)
it is given. ``work`` is the tool's own working directory (``WorkDir``), made
before any of this.
"""

import contextlib
import hashlib
import ipaddress
import re
import stat
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from parishkit.hosttools import durable, jsondata, records
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.supervise import Interrupted, Unfinished, said, status

from . import calls, failed, oneoff, paths, release, state

# The labels of Sync's image that name its version and the Caddy image it was
# tested with (deploy/sync/Dockerfile).
VERSION_LABEL = "org.opencontainers.image.version"
CADDY_LABEL = "io.parishkit.sync.caddy-image"
CADDY = "caddy_image"
# The units no release can do without, and what else an image must ship.
CONTAINERS = ("parishkit-sync.container", "parishkit-sync-caddy.container")
# Sync's own unit, as it is installed, and the line of a unit that names its image.
UNIT = paths.QUADLET_DIR / CONTAINERS[0]
IMAGE_LINE = re.compile(rb"^Image=(.*)$", re.MULTILINE)
REQUIRED = (*CONTAINERS, paths.CADDYFILE.name, paths.HOST_COMMAND.name)
# The most of what an image ships that is read: its files, the bytes of one, of
# the host command, of all of them, and of the updater (which the shared
# ``selfupdate`` holds to the same).
NAMES = 32
TEXT_LIMIT = 64 * 1024
COMMAND_LIMIT = 4 * 1024**2
WHOLE_LIMIT = 6 * 1024**2
UPDATER_LIMIT = 16 * 1024**2
TEXT_MODE, COMMAND_MODE = 0o644, 0o755

PLACEHOLDER = re.compile("@[A-Z_]+@")
# The portal's public name: lowercase labels, two or more.
_LABEL = "[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST = re.compile(rf"(?=.{{1,253}}\Z){_LABEL}(?:\.{_LABEL})+")
SHA256 = re.compile("[0-9a-f]{64}")
# ``sync.yaml``'s line for the trusted proxies, the one form that is edited.
PROXIES = re.compile(r"(trusted_proxies:[ \t]*\[)([^][{}#]*)(\][ \t]*(?:#.*)?)")
KEY = re.compile(r"""[ \t]*["']?trusted_proxies\b""")
ENTRY = re.compile(r"""(["']?)([0-9A-Fa-f.:]+(?:\x2f[0-9]+)?)\1""")
THEN = "Then run this again."
# For what somebody is to change in ``sync.yaml`` by hand: no tool can tell whether a
# Sync that runs has read it since.
RESTART = (
    "At the end, so that a Sync that runs reads that file again: sudo systemctl "
    "restart parishkit-sync.service"
)
# The image's own status for a file that it cannot start with (the contract). Any
# other failure is Podman's, or that of an image without the command.
REFUSED = 1
# Where the subnet of Sync's network may be: a private range of IPv4, and no
# more of it than the network that Podman itself makes first, a /16. Podman
# hands out /24s, unless its configuration names other pools.
PRIVATE = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
MOST_ADDRESSES = 2**16


@dataclass(frozen=True)
class File:
    """A host file as a release has it on this host: root's, ``mode``."""

    path: PurePosixPath
    data: bytes
    mode: int

    @property
    def sha256(self):
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True)
class Taken:
    """What ``take`` took: the release's ``Files``, and where its updater is
    in the working directory; each None if it was not asked for."""

    files: tuple | None = None
    updater: PurePosixPath | None = None


@dataclass(frozen=True)
class Differences:
    """What installing a release's files would change, and what the run says.

    ``files`` are those to write, ``dropped`` the units to stop and remove.
    ``edited`` were changed on this server since Sync installed them, and
    ``strange`` are there, though the record has no trace of them: of both,
    those in neither list before are left. ``record`` has the record's fields,
    ``after`` what its ``files`` will be, and ``damage`` what is wrong with it,
    if anything is. ``owed`` is whether systemd has yet to read the units again
    for an earlier run.

    It is true if ``install`` has work. That may be the record's alone: one
    that is damaged, lost or behind must be written, or a unit that a later
    release drops would stay for good. Or it may be the reload alone: after a
    run that failed before it wrote a file, no file differs, and the host
    command refuses for as long as anything is pending.
    """

    files: tuple = ()
    dropped: tuple = ()
    edited: tuple = ()
    strange: tuple = ()
    record: dict | None = None
    after: dict | None = None
    damage: str = ""
    owed: bool = False

    def __bool__(self):
        # A damaged record has no files, so it is never what it is to be.
        behind = self.record["files"] != self.after
        return bool(self.files or self.dropped) or behind or self.owed

    @property
    def services(self):
        """The services of the units that are to go."""
        return tuple(state.service(path.name) for path in self.dropped)

    @property
    def needs(self):
        """The pending items of this change (R-DUR-19), for which Sync must be
        stopped. The host command, the record and a reload that is owed need
        none: nothing that runs has read the first two, and a reload stops
        nothing."""
        changed = {file.path for file in self.files} | {*self.dropped}
        if any(path.parent == paths.QUADLET_DIR for path in changed):
            return state.PENDING_ITEMS
        return ("restart",) if paths.CADDYFILE in changed else ()

    def words(self):
        """What the run says, a line each, before it changes anything."""
        if self.damage:
            yield (
                f"{paths.HOST_FILES}, the record of the files that Sync installed, "
                f"cannot be used: {self.damage}. So no unit is removed, and this "
                "run cannot tell which files were changed on this server. The "
                "record is written again."
            )
        written = {file.path for file in self.files}
        for path in self.edited:
            ending = (
                "this release's file replaces it"
                if path in written
                else "it is removed, since this release does not ship it"
            )
            yield f"{path} had been changed on this server: {ending}."
        for path in self.strange:
            if path not in written:
                yield (
                    f"{path} is not a file that Sync's record names, and this "
                    "release does not ship it. It is left as it is: if nobody "
                    "needs it, remove it."
                )
            elif not self.damage:
                yield (
                    f"{path} was here already, though not from Sync as its record "
                    "has it: this release's file replaces it."
                )


def answer(run, name, what, /, **fields):
    """What the call ``name`` wrote; ``HookFailed`` unless it ended with 0."""
    ended = calls.result(run, name, what, **fields)
    if status(ended) != 0:
        program = PurePosixPath(calls.CALLS[name][0]).name
        raise HookFailed(f"{what} failed: {said(ended, program)}")
    return ended.output or b""


def parsed(data, what):
    """Podman's answer, JSON, read strictly."""
    try:
        return jsondata.parsed(data, lambda found: None)
    except ValueError as error:
        raise HookFailed(f"{what} gave no answer that can be used: {error}") from None


def sweep(context):
    """Remove what a power cut left of Sync's and the shared tools' atomic writes
    (R-DUR-26), before the run's first write of Sync's own. The caller has proved
    that only root can change ``paths.OWN_DIRS``."""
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


# The images.


def pull(run, target, architecture, references):
    """Have each of ``references``, ``target``'s images by digest, on this host,
    and hold what it says it is to the verified record (R-OTH-6).

    ``target`` is a ``hooks.Release``, ``architecture`` the image's name for
    this machine's (``release.pin``). Each is pulled only if it is not there,
    and looked at once, whether it was or not. The Caddy image that Sync's own
    names is compared only when Caddy's is asked for too: an updater that will
    hand over reads nothing else of a newer release."""
    for reference in references:
        try:
            there = oneoff.image_exists(run, reference)
        except oneoff.OneOffError as error:
            raise HookFailed(str(error)) from None
        if not there:
            answer(run, "pull", f"pulling {reference}", pinned=reference)
        check_image(run, target, architecture, reference, references)


def check_image(run, target, architecture, reference, references):
    """Hold what the image ``reference`` says of itself to ``target``."""
    what = f"reading what {reference} is"
    found = parsed(answer(run, "inspect", what, pinned=reference), what)
    try:
        (image,) = found
        machine, labels = image["Architecture"], image["Config"].get("Labels") or {}
        labels.get(VERSION_LABEL)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise HookFailed(f"{what} gave no architecture and labels") from None
    wanted = [("is for the architecture", machine, architecture)]
    if reference == target.image:
        version = labels.get(VERSION_LABEL)
        wanted.append(("says that it is version", version, target.version))
        caddy = target.paired.get(CADDY)
        if caddy in references:
            named = labels.get(CADDY_LABEL)
            wanted.append(("names the Caddy image", named, caddy))
    for words, has, expected in wanted:
        if has != expected:
            raise HookFailed(
                f"The image {reference} {words} {shown(str(has))}, but "
                f"{target.tag} is {expected}. Nothing of it is used"
            )


def with_caddy(run, target):
    """``target`` with the Caddy image that its own image names, if it has none: a
    record of a change names Sync's alone. Sync's was verified when it was installed."""
    if target.paired.get(CADDY):
        return target
    what = f"reading which Caddy image {target.tag} has"
    found = parsed(answer(run, "inspect", what, pinned=target.image), what)
    try:
        caddy = found[0]["Config"]["Labels"][CADDY_LABEL]
    except (LookupError, TypeError):
        raise HookFailed(f"{target.image} names no Caddy image") from None
    return replace(target, paired={CADDY: caddy})


# What an image ships.


def is_host(name):
    """Whether ``name`` can be the portal's public name."""
    return isinstance(name, str) and HOST.fullmatch(name) is not None


def take(run, store, work, target, host=None, updater=None):
    """Take what ``target``'s image, which ``pull`` checked, ships for the
    host; return it (``Taken``).

    With the portal's name, ``host``, its host files, filled in and proved by
    the generator's dry run; with ``updater``, the updater its record names
    (``releases.Record.updater``), at its path in ``work`` and with the sha256
    the record gives. Both come out of one container."""
    copied, place = work / calls.COPIED, work / calls.UPDATER
    clear(store, place)
    what, files = f"the image of {target.tag}", None
    if host is not None:
        if not is_host(host):
            raise HookFailed(f"{shown(host)} is not a public name for the portal")
        clear(store, copied, make=True)
    if updater is not None and not re.fullmatch(
        calls.FIELDS["zipapp"], updater["path"]
    ):
        where = shown(updater["path"])
        raise HookFailed(f"The record of {target.tag} names its updater at {where}")
    with extraction(run, target.image, what):
        if host is not None:
            saying = f"copying the host files of {what}"
            answer(run, "copy files", saying, copied=str(copied))
        if updater is not None:
            saying, path = f"copying the updater of {what}", updater["path"]
            answer(run, "copy updater", saying, zipapp=path, updater=str(place))
    if host is not None:
        files = taken(store, work, target, host)
        dry_run(run, store, work, files)
    if updater is None:
        return Taken(files)
    prove_updater(store, place, updater["sha256"], target.tag)
    return Taken(files, place)


def taken(store, work, target, host):
    """The host files that ``take`` copied into ``work``, checked and filled in: a
    later hook of the same run reads them again, so that no two share anything."""
    return filled(shipped(store, work / calls.COPIED), target, host)


@contextlib.contextmanager
def extraction(run, image, what):
    """The one container that files are copied out of, around the copies: one
    that a killed run left is removed first, and this one at the end, also when
    a copy failed. After a signal nothing more is started, so it then stays for
    the next run (R-PROC-11)."""
    discard(run, "removing an earlier extraction container")
    try:
        answer(run, "create", f"opening {what}", image=image)
        yield
    except (Interrupted, Unfinished):
        raise
    except Exception:
        with contextlib.suppress(HookFailed):
            discard(run, "removing the extraction container")
        raise
    discard(run, "removing the extraction container")


def discard(run, what):
    """Remove the extraction container by its exact name, if it is there."""
    ended = calls.result(run, "discard", what)
    if status(ended) not in (0, oneoff.ABSENT):
        raise HookFailed(
            f"{what} failed: {said(ended, 'podman')}",
            advice=f'Run "sudo podman rm --force {calls.EXTRACT}". {THEN}',
        )


def clear(store, where, make=False):
    """Remove whatever an earlier try left at ``where`` in the working directory,
    every directory above which is proved root's alone on the way; and with
    ``make``, make it anew as a directory, root's alone too."""
    try:
        at = store.open_trusted(where.parent)
    except durable.Untrusted as refusal:
        raise HookFailed(f"{refusal.component} {refusal.why}") from None
    try:
        store.remove_tree_at(at, where.name)
        if make:
            store.close(store.make_dir_at(at, where.name, 0o700, 0, 0))
    except durable.NotRemoved as error:
        raise HookFailed(f"{where} could not be emptied: {error}") from None
    finally:
        store.close(at)


def shipped(store, where):
    """The files the image ships, by name, as the copy in ``where`` has them,
    each checked and read whole. Any other name than a host file's is refused
    (R-OTH-13), and so is an image without one that Sync needs."""
    at = store.open_trusted(where)
    try:
        names = sorted(store.list_dir(at))
        if len(names) > NAMES:
            raise HookFailed(f"The image ships {len(names)} host files, over {NAMES}")
        found, left = {}, WHOLE_LIMIT
        for name in names:
            if name not in REQUIRED and not state.is_unit(name):
                raise HookFailed(
                    f"The image ships {shown(name)}, which is no unit's name and no "
                    "other host file's"
                )
            command = name == paths.HOST_COMMAND.name
            limit = COMMAND_LIMIT if command else TEXT_LIMIT
            found[name] = content(store, at, name, min(limit, left))
            left -= len(found[name])
    finally:
        store.close(at)
    if missing := [name for name in REQUIRED if name not in found]:
        raise HookFailed(f"The image does not ship {' or '.join(missing)}")
    return found


def content(store, at, name, limit):
    """The whole of the file ``name`` in the directory open at ``at``, as an
    image may ship it: a regular file with one name, root's, writable by nobody
    else, with something in it and at most ``limit`` bytes."""
    whose = f"{shown(name)}, which the image ships,"
    try:
        fd = store.open_read_at(at, name)
    except OSError as error:
        raise HookFailed(f"{whose} is not a plain file ({reason(error)})") from None
    try:
        found = store.fstat(fd)
        if found.st_nlink != 1:
            raise HookFailed(f"{whose} has another name too")
        if (found.st_uid, found.st_gid) != (0, 0) or found.st_mode & 0o022:
            raise HookFailed(f"{whose} is not root's alone to change")
        data = store.read_capped(fd, limit)
    finally:
        store.close(fd)
    if not 0 < len(data) <= limit:
        raise HookFailed(f"{whose} is empty or too large (over {limit} bytes)")
    return data


def prove_updater(store, place, sha256, tag):
    """See that the file at ``place`` is the updater the record names."""
    at = store.open_trusted(place.parent)
    try:
        data = content(store, at, place.name, UPDATER_LIMIT)
    finally:
        store.close(at)
    found = hashlib.sha256(data).hexdigest()
    if found != sha256:
        raise HookFailed(
            f"The updater in the image of {tag} is not the one that its release "
            f"record names: its sha256 is {found}"
        )


def filled(found, target, host):
    """The ``File``s of what an image ships (``found``, by name), for
    ``target`` and ``host``: each unit's placeholders filled in, none left, and
    each container's image one of the release's two, by digest (R-OTH-7)."""
    caddy = target.paired.get(CADDY)
    for image, form in (
        (target.image, release.SYNC_IMAGE),
        (caddy, release.CADDY_IMAGE),
    ):
        if not isinstance(image, str) or not form.fullmatch(image):
            raise HookFailed(f"{shown(str(image))} is no image of Sync's, by digest")
    values = {"@SYNC_IMAGE@": target.image, "@CADDY_IMAGE@": caddy, "@SYNC_HOST@": host}
    files = []
    for name, data in found.items():
        if name == paths.HOST_COMMAND.name:
            files.append(File(paths.HOST_COMMAND, data, COMMAND_MODE))
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise HookFailed(f"{name}, which the image ships, is not text") from None
        unit = name != paths.CADDYFILE.name
        if unit:
            for placeholder, value in values.items():
                text = text.replace(placeholder, value)
        if left := PLACEHOLDER.search(text):
            raise HookFailed(
                f"{name}, which the image ships, has the placeholder {left[0]}, "
                "which this tool does not know"
            )
        if name.endswith(".container"):
            images = re.findall(r"^[ \t]*Image[ \t]*=(.*)$", text, re.MULTILINE)
            if images not in ([target.image], [caddy]):
                raise HookFailed(f"{name} does not run one of the release's images")
        where = paths.QUADLET_DIR / name if unit else paths.CADDYFILE
        files.append(File(where, text.encode(), TEXT_MODE))
    return tuple(files)


def dry_run(run, store, work, files):
    """Have Podman's own generator read the units, in a directory of their own,
    before one of them is installed.

    It ends with 1 if it cannot turn one into a service: an unknown key or
    value, or a container with no image. Its words are not read, but for the
    refusal, since another version may say more. But a file that it passes over
    costs it no status, so each unit's service must be in what it printed."""
    where = work / calls.UNITS
    clear(store, where, make=True)
    names = [file.path.name for file in files if file.path.parent == paths.QUADLET_DIR]
    at = store.open_trusted(where)
    try:
        for file in files:
            if file.path.name in names:
                store.write_at(at, file.path.name, file.data, TEXT_MODE, 0, 0)
    finally:
        store.close(at)
    ended = calls.result(run, "dry run", "trying the units", units=str(where))
    lines = (ended.output or b"").decode("utf-8", "replace").splitlines()
    if status(ended) != 0:
        why = [line for line in lines if "Loading source unit file" not in line]
        why = shown(" ".join(why)) if why else said(ended, "the generator")
        raise HookFailed(f"Podman cannot use this release's units: {why}")
    for name in names:
        if f"---{state.service(name)}---" not in lines:
            raise HookFailed(
                f"Podman named no service for this release's {name}",
                advice="Nothing was changed. If Podman was updated on this server, "
                "it may now word its answer in a way that this tool does not know, "
                "with nothing wrong in Sync's files. Report it, with the version "
                f'that "podman --version" says, at {release.REPORT}.',
            )


# The record of what Sync installed.


def _problem(fields):
    """What is wrong with the record's fields, or None."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    files, subnets = fields.get("files"), fields.get("subnets")
    if not isinstance(files, dict) or not all(
        re.fullmatch(paths.PLAIN, path)
        and isinstance(sums, list)
        and sums
        and all(isinstance(each, str) and SHA256.fullmatch(each) for each in sums)
        for path, sums in files.items()
    ):
        return "files is not valid"
    if not isinstance(subnets, list) or not all(map(_network, subnets)):
        return "subnets is not valid"
    hosts = fields.get("hosts", [])  # ``install_config`` writes it after the others.
    if not isinstance(hosts, list) or not all(isinstance(each, str) for each in hosts):
        return "hosts is not valid"
    return None


def _network(text):
    """The network that ``text`` names, as ``sync.yaml``'s reader takes it, or
    None."""
    try:
        return (
            ipaddress.ip_network(text, strict=False) if isinstance(text, str) else None
        )
    except ValueError:
        return None


class _Reading:
    """The store, for a reader that takes any failure for damage
    (``records.whole``): an error of the system refuses the run instead, since
    the next may read the file well."""

    def __init__(self, store):
        self.store = store

    def lstat(self, path):
        return self.tried(self.store.lstat, path)

    def read(self, path, limit):
        return self.tried(self.store.read, path, limit)

    def tried(self, look, path, *more):
        """What ``look`` gives for ``path``."""
        try:
            return look(path, *more)
        except FileNotFoundError:
            raise
        except OSError as error:
            raise HookFailed(
                f"{path}, the record of the files that Sync installed, could not be "
                f"read ({reason(error)})",
                advice=f"Put that right, if it stays. {THEN}",
            ) from None


def read_record(store):
    """The record's fields, and what is wrong with it, if anything is: a missing
    one is empty, and so is a damaged one, which never fails a run. But one that
    the system cannot read now is refused (``HookFailed``)."""
    try:
        return records.load(_Reading(store), paths.HOST_FILES, _problem), ""
    except FileNotFoundError:
        return {"files": {}, "subnets": []}, ""
    except ValueError as error:
        return {"files": {}, "subnets": []}, str(error)


def write_record(store, **fields):
    """Give the record ``fields``, and keep every other that it has, also one
    that only a newer release knows; written only if it then differs."""
    there, damage = read_record(store)
    new = {**there, **fields}
    if damage or new != there or not records.present(store, paths.HOST_FILES):
        store.write(paths.HOST_FILES, records.dumped(new, _problem))
    else:  # What a killed run wrote may not be on the disk, and a file is next.
        store.flush(str(paths.HOST_FILES), [paths.HOST_FILES.parent])


def sure_record(store):
    """The record's fields, for a change of ``sync.yaml``: one that is damaged or
    missing is refused, since to write it here would make it a good one that names
    no file. ``install`` writes it first."""
    record, damage = read_record(store)
    if damage or not records.present(store, paths.HOST_FILES):
        raise HookFailed(
            f"{paths.HOST_FILES}, the record of the files that Sync installed, "
            f"cannot be used: {damage or 'it is not there'}",
            advice="Run this again: installing the files writes the record again.",
        )
    return record


# Installing them.


def _found(store, path):
    """What is at ``path``: its sha256 (None for what is no plain file of a
    host file's size), and its mode and owner; or None for nothing."""
    try:
        found = store.lstat(path)
    except FileNotFoundError:
        return None
    meta = (stat.S_IMODE(found.st_mode), found.st_uid, found.st_gid)
    if stat.S_ISDIR(found.st_mode):
        raise HookFailed(
            f"{path} is a directory, where Sync keeps a file",
            advice=f"Look at what is in it, and move it away. {THEN}",
        )
    if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1:
        return None, meta
    try:
        return hashlib.sha256(store.read(path, COMMAND_LIMIT)).hexdigest(), meta
    except ValueError:  # Larger than any that Sync installs.
        return None, meta


def _ours(path):
    """Whether this code knows ``path`` as a host file's: a later release may
    record others, which are then not for this one to remove."""
    unit = path.parent == paths.QUADLET_DIR and state.is_unit(path.name)
    return unit or path in (paths.CADDYFILE, paths.HOST_COMMAND)


def differences(store, files):
    """What installing ``files`` (``Taken.files``) would change, looking only
    (``Differences``)."""
    record, damage = read_record(store)
    known = {PurePosixPath(path): sums for path, sums in record["files"].items()}
    write, edited, strange = [], [], []
    for file in files:
        found = _found(store, file.path)
        if found == (file.sha256, (file.mode, 0, 0)):
            continue
        write.append(file)
        if found is None or found[0] == file.sha256:
            continue
        if file.path not in known:
            strange.append(file.path)
        elif found[0] not in known[file.path]:
            edited.append(file.path)
    shipping = {file.path for file in files}
    dropped = []
    for path, sums in known.items():
        if path in shipping or not _ours(path):
            continue
        found = _found(store, path)
        if found is not None:
            dropped.append(path)
            if found[0] not in sums:
                edited.append(path)
    for path in state.installed_units(store):
        if path == paths.QUADLET_DIR:
            raise HookFailed(f"{path} cannot be read, or is no directory")
        if path not in shipping and path not in known:
            strange.append(path)
    after = {str(path): sums for path, sums in known.items() if not _ours(path)}
    after.update({str(file.path): [file.sha256] for file in files})
    return Differences(
        *(tuple(write), tuple(dropped), tuple(edited), tuple(strange)),
        *(record, after, damage),
        owed="daemon-reload" in state.read_pending(store),
    )


def install(store, run, files, stop, note):
    """Install ``files`` (``Taken.files``), with the caller's hold in place
    and Sync stopped if ``differences`` ``needs`` anything; return what differed
    (``Differences``).

    The module's docstring has the order of the writes. ``stop`` is given the
    services of the units that go, if any, and returns once they are stopped.
    It comes before any file is written: if it fails, or passes its limit, its
    failure ends this with every file as it was, and the pending list asks for a
    reload and a restart that do no harm. ``note`` says a line to the
    administrator and the log.

    To go back, 13.4 gives it the old release's files: the units that the new
    release dropped are written again, and those it added are removed."""
    found = differences(store, files)
    for line in found.words():
        note(line)
    if found.needs:
        state.record_pending(store, {*state.read_pending(store), *found.needs})
    if found.services:
        stop(found.services)
    known, both = found.record["files"], {}
    for file in files:
        name, there = str(file.path), _found(store, file.path)
        old = [there[0]] if there and there[0] in known.get(name, ()) else []
        both[name] = [*dict.fromkeys([*old, file.sha256])]
    if found.files or found.dropped:
        write_record(store, files={**known, **both})
    for file in found.files:
        store.write(file.path, file.data, mode=file.mode)
    for path in found.dropped:
        store.remove(path)
    # Also what an earlier run, killed before its flush, put in place
    # (R-DUR-6).
    places = [file.path for file in files]
    store.flush("the host files", [*places, *dict.fromkeys(p.parent for p in places)])
    if "daemon-reload" in state.read_pending(store):
        answer(run, "reload", "having systemd read the units again")
        state.clear_pending(store, "daemon-reload")
    write_record(store, files=found.after)
    return found


def unit_images(store, unit):
    """The images that an installed unit of Sync's names."""
    try:
        found = IMAGE_LINE.findall(store.read(unit, TEXT_LIMIT))
    except OSError as error:
        raise HookFailed(f"{unit} cannot be read ({reason(error)})") from None
    return [image.decode("utf-8", "replace").strip() for image in found]


def unit_image(store):
    """The one image that Sync's own unit, as it is installed, names."""
    found = unit_images(store, UNIT)
    if len(found) != 1:
        raise HookFailed(f"{UNIT} does not name one image")
    return found[0]


# The one value of sync.yaml that is not the administrator's.


def subnet(run):
    """The one subnet of Sync's network, as Podman has it now. Whoever is in it
    is believed about a visitor's address, so it must be private and small."""
    what = f"reading the network {oneoff.NETWORK}"
    found = parsed(answer(run, "network", what), what)
    try:
        (network,) = found
        (only,) = network["subnets"]
        found = ipaddress.ip_network(only["subnet"])
        private = any(found.subnet_of(ipaddress.ip_network(each)) for each in PRIVATE)
        if not private or found.num_addresses > MOST_ADDRESSES:
            raise ValueError(found)
    except (ValueError, TypeError, KeyError):
        raise HookFailed(
            f"Podman's network {oneoff.NETWORK} does not have one private IPv4 "
            f"subnet, of at most {MOST_ADDRESSES} addresses, and no other",
            advice="Sync's unit has Podman choose one. If somebody changed that "
            "network, its unit or the subnets that Podman hands out, undo the "
            f"change. {THEN}",
        ) from None
    return str(found)


def _holds(net, wanted):
    """Whether the network ``net`` has all of ``wanted``, so that Sync, which
    asks whether an address is in any of its networks, trusts it already."""
    return net.version == wanted.version and wanted.subnet_of(net)


def edited(text, recorded, new):
    """``sync.yaml``'s ``text`` with the subnet ``new`` among its trusted
    proxies, every other byte as it was; and the entries it then has.

    The entry that Sync wrote before (``recorded``) is replaced, and an empty
    list filled. Every other is an administrator's and is kept. Without Sync's
    entry the list stays as it is if one of its entries has all of ``new``, and
    is refused if none has."""
    lines = text.split("\n")
    at = [number for number, line in enumerate(lines) if KEY.match(line)]
    parts = PROXIES.fullmatch(lines[at[0]].removesuffix("\r")) if len(at) == 1 else None
    entries = [entry.strip() for entry in parts[2].split(",")] if parts else []
    if entries and not entries[-1]:  # An empty list, or YAML's last comma.
        entries.pop()
    bare = [ENTRY.fullmatch(entry) for entry in entries]
    nets = [_network(entry[2]) if entry else None for entry in bare]
    if parts is None or None in nets:
        raise HookFailed(
            f"{paths.SYNC_YAML} has no line for trusted_proxies that this tool can "
            "change",
            advice="Write that setting once, on one line, as a list of networks in "
            f'brackets: "trusted_proxies: [{new}]". {THEN} {RESTART}',
        )
    ours, wanted = {_network(each) for each in recorded}, _network(new)
    trusted = any(_holds(net, wanted) for net in nets)
    if nets and not trusted and ours.isdisjoint(nets):
        raise HookFailed(
            f"{paths.SYNC_YAML} has trusted_proxies, but none that has the subnet of "
            f"Sync's network, {new}, and none that Sync's record names as its own, so "
            "this tool cannot tell whether to replace one",
            advice=f"Add {new} to that list, and "
            "take out any earlier subnet of that network: leave only the proxies "
            f"that you put there yourself. {THEN} {RESTART}",
        )
    kept = {} if nets else {wanted: new}
    for net, entry in zip(nets, entries, strict=True):
        if net in ours and net != wanted:
            net, entry = wanted, new
        kept.setdefault(net, entry)
    if list(kept) != nets:
        ending = lines[at[0]][parts.end() :]
        lines[at[0]] = f"{parts[1]}{', '.join(kept.values())}{parts[3]}{ending}"
    return "\n".join(lines), [str(net) for net in kept]


def read_bootstrap(run, one_offs, image, where, what):
    """The bootstrap file ``where``, as the release ``image`` itself reads it:
    each key's value (the deployment spec's "The image's commands for the
    host"). ``HookFailed`` if Sync would not start with it, or, in other words,
    if the image gave no answer, which says nothing of the file."""
    ended = one_offs.result(run, "bootstrap", what, image=image, yaml=str(where))
    # Python ends with that status too, for an error that Sync did not foresee.
    traced = failed.traced(ended)
    if status(ended) not in (0, REFUSED) or traced:
        why = (failed.words if traced else said)(ended, "podman")
        raise HookFailed(
            f"Sync's image could not be asked to read {paths.SYNC_YAML}: {why}. This "
            "says nothing of that file",
            advice=f"Put that right. {THEN}",
        )
    if status(ended) == REFUSED:
        raise HookFailed(
            f"Sync cannot read {paths.SYNC_YAML}: {said(ended, 'podman')}",
            advice=f"Put that file right. {THEN} {RESTART}",
        )
    found = parsed(ended.output or b"", what)
    if not isinstance(found, dict) or not isinstance(found.get("bootstrap"), dict):
        raise HookFailed(f"{what} gave no bootstrap file")
    return found["bootstrap"]


def readable_yaml(store, note):
    """Have ``sync.yaml``, if it is there, with the mode that lets Sync's container,
    which is not root, read it; say so if it had another.

    Only for a file that root alone can have written. One of another account's, or
    that others may change, is refused with the commands: somebody must look at what
    is in it. Anything else that is wrong is ``read_yaml``'s to refuse."""
    path = paths.SYNC_YAML
    try:
        found = store.lstat(path)
    except OSError:
        return
    if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1:
        return
    mode = stat.S_IMODE(found.st_mode)
    wrong, commands = [], []
    if found.st_uid != 0:
        wrong.append(f"belongs to user {found.st_uid}, not to root")
        commands.append(f"sudo chown root:root {path}")
    if mode & 0o022:
        wrong.append(f"has mode {mode:04o}, with which others may change it")
    if wrong:
        commands.append(f"sudo chmod {TEXT_MODE:04o} {path}")
        raise HookFailed(
            f"{path} {' and '.join(wrong)}, so another account may have written it",
            advice="Look at whether what is in it is right. If it is, run "
            f'"{" && ".join(commands)}". {THEN}',
        )
    if (mode, found.st_gid) == (TEXT_MODE, 0):
        return
    store.write(paths.SYNC_YAML, read_yaml(store).encode(), mode=TEXT_MODE)
    note(
        f"{path} had mode {mode:04o} and group {found.st_gid}. It is root's with mode "
        f"{TEXT_MODE:04o} again, so that Sync can read it. Its content is the same."
    )


def read_yaml(store):
    """``sync.yaml``'s text."""
    try:
        return records.whole(store, paths.SYNC_YAML).decode("utf-8")
    except (OSError, ValueError) as error:
        why = reason(error) if isinstance(error, OSError) else str(error)
        raise HookFailed(
            f"{paths.SYNC_YAML} cannot be used: {why}",
            advice=f"Put that file right. {THEN}",
        ) from None


def trusted_proxies(store, run, one_offs, work, image, note):
    """Have ``sync.yaml`` trust the subnet that Sync's network has now, and say
    whether it had to be written (R-OTH-18).

    Before the new file is put in place, Sync's own ``image``, which will read
    it, reads the old and the new: every other key must have the value that it
    had. What Sync wrote is then recorded as the files are: the old and the new
    before, and the new alone after. ``install`` has written the record by then;
    one that is damaged or lost since is refused, since to write it here would
    make it a good one that names no file."""
    new = subnet(run)
    path = paths.SYNC_YAML
    text = read_yaml(store)
    recorded = sure_record(store)["subnets"]
    changed, entries = edited(text, recorded, new)
    others, mine = [net for net in entries if net != new], [new]
    if new not in entries:
        # Left as it is, so the record keeps what Sync itself wrote last.
        wide = [net for net in others if _holds(_network(net), _network(new))]
        others, mine = [net for net in others if net not in wide], recorded
        note(
            f"{path} trusts {', '.join(wide)}, which has the subnet of Sync's network, "
            f"{new}, and more. It is left as it is. To trust that subnet alone, "
            "write it there instead."
        )
    if others and (changed != text or new not in recorded):
        note(
            f"{path} also trusts {', '.join(others)}, which Sync's record does not "
            "name as its own. If one of them is an earlier subnet of Sync's "
            "network, take it out."
        )
    meta = _found(store, path)[1]
    if changed == text and meta == (TEXT_MODE, 0, 0):
        # A killed run may have put it there and not flushed it: a power cut would
        # bring back what the record then no longer names.
        store.flush(str(path), [path.parent])
        write_record(store, subnets=mine)
        return False
    if changed != text:
        prove_yaml(
            *(store, run, one_offs, work, image),
            *(text, changed, "trusted_proxies", entries),
        )
    write_record(store, subnets=[*dict.fromkeys([*recorded, *mine])])
    replace_yaml(store, text, changed)
    write_record(store, subnets=mine)
    return True


def prove_yaml(store, run, one_offs, work, image, text, changed, key, wanted):
    """Have Sync's own ``image`` read ``sync.yaml`` as it is, if it is there
    (``text``), and as ``changed``: then ``key`` must be ``wanted``, and every other
    value the same in both."""
    path, fixed = paths.SYNC_YAML, work / calls.YAML
    store.write(fixed, changed.encode(), mode=TEXT_MODE)
    what = f"reading {path} with Sync's own rules"
    was = read_bootstrap(run, one_offs, image, path, what) if text is not None else None
    now = read_bootstrap(run, one_offs, image, fixed, what)
    if now.pop(key, None) != wanted:
        raise HookFailed(f"{path}, as changed, would not give Sync the right {key}")
    if was is None:
        return
    was.pop(key, None)
    if now != was:
        raise HookFailed(
            f"Changing {key} in {path} would change another setting",
            advice=f'Write that setting on one line of its own: "{key}: '
            f'[{", ".join(wanted)}]". {THEN}',
        )


def replace_yaml(store, text, changed):
    """Put ``changed`` in ``sync.yaml``'s place, for which Sync must start again. It
    must still have ``text`` (None for no file), or somebody saved it meanwhile."""
    path = paths.SYNC_YAML
    state.record_pending(store, {*state.read_pending(store), "restart"})
    if (read_yaml(store) if records.present(store, path) else None) != text:
        raise HookFailed(
            f"{path} was changed by somebody while this run was changing it, so it "
            "was left as it is now",
            advice="When nobody is changing it any more, run this again.",
        )
    store.write(paths.SYNC_YAML, changed.encode(), mode=TEXT_MODE)
