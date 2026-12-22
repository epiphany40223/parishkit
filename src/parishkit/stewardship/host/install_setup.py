"""Stewardship's ``setup`` hook (host-tooling spec, Stewardship, #3668 and
#3674): the runtime root, the deployment YAML, the two one-offs of the
release's image that fill the root, and the two files that a person gave,
the Google sign-in client and the backup public key. What it puts outside
the root is ``install_server``'s.

``setup`` is what the shared installer (``hosttools.install``) will call.
Each step looks before it acts, so a run that goes on from one that stopped
anywhere ends as an uninterrupted one:

- a backup key that was given is checked by the image before anything else;
- the runtime root is made, or is ours and empty, or holds what
  provisioning began;
- the YAML is written, or already has every line of ours;
- ``provision-runtime`` refuses to run once it is done, so its marker is
  read first; one cut short it finishes itself;
- ``collect-static`` refuses a tree that holds anything, so it fills a
  directory of its own, which is then renamed into place: a tree in place is
  a whole one, and of this image, since provisioning refuses any other;
- each file that was given goes where provisioning made its directory. A
  Google client replaces another one; a backup key never does.

Nothing else that is there is deleted or overwritten. A repair leaves out
the root and the one-offs, and only compares the YAML. The deployment UUID
is the install ID, which the shared run makes once and keeps (HT-R-014).

The Google client is a secret: no message, call or note has any of it.

The root and all in it belong to the images' user, so what is in it is
reached through descriptors, no link followed (``opened``).
"""

import contextlib
import json
import re
import stat

from parishkit.hosttools import jsondata, layout, records
from parishkit.hosttools.durable import Untrusted, leftover_of
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import reason, shown

from . import before, docker, install_host, install_server, paths
from .install_questions import ADMINISTRATOR, BACKUP_KEY, CLIENT, NAME, RUNBOOK

# The images' user and group (``runtime_paths``), its directories' mode, and
# its credential files'.
OWNER, PRIVATE, SECRET = (10001, 10001), 0o700, 0o600
# Where a credential is: this file, in a directory of its target's name in
# the root's ``credentials``.
CREDENTIAL, GOOGLE, BACKUP = "credential", "google_oauth", "backup_data"
# How the image's own command begins why it refuses a backup key.
REFUSAL = "ERROR: "
# The most bytes of provisioning's marker (``runtime_provisioning``).
MARKER_LIMIT = 1024 * 1024
# The limit in seconds of each one-off: a slow disk's, not a usual one.
LIMIT = 600.0
STATIC, NEXT = "static", paths.STATIC_NEXT
# The settings, in the form the site's own parser takes (``deployment``).
# Each value is JSON text, which YAML reads as the same text.
UUID, ORIGIN = "# Deployment UUID:", ("deployment", "public_origin")
SETTINGS = f"""\
# Stewardship's deployment settings, written by its installer. Its other tools
# read this file too. Keep it, and keep a copy of it away from this server.
{UUID} %s
deployment:
  schema_version: 1
  profile: "production"
  public_origin: %s
  trusted_proxy_hops: 1
  paths:
    root: %s
"""
# The settings, by how their names begin, that would move what a repair puts
# in place, or what the firewall rule is for.
PLACED = (
    "deployment.paths.credentials",
    f"deployment.secrets.{GOOGLE}",
    f"deployment.secrets.{BACKUP}",
    "deployment.runtime_network.offline",
)
# And until the site is installed, every setting that is a path, or is for the
# rule: provisioning would fail on one outside the root once it had begun.
MOVING = (
    "deployment.paths.",
    "deployment.secrets",
    "deployment.postgres.password_file",
    "deployment.postgres.download_password_file",
    "deployment.valkey.password_file",
    "deployment.runtime_network.offline",
)

# The lines of a YAML file whose place is plain without a YAML parser: a key,
# or an item of a list, with at most a value that ends on its line.
_VALUE = r'"[^"\\]*"' r"|'[^']*'|\[[\w/@., :-]*\]|[\w/.+-].*"
KEY = re.compile(rf"( *(?:- +)?)([\w-]+):(?: +(?:{_VALUE}))?(?: +#.*)?")
ITEM = re.compile(rf" *- +(?:{_VALUE})(?: +#.*)?")

_IMAGE_YAML, _NEXT = str(paths.IMAGE_YAML), "<root>" + paths.STATIC_NEXT_AT
_IMAGE_KEY = str(paths.IMAGE_KEY)
# The deployment runbook's two commands (Commands and generated paths), and
# the backup runbook's check of a key (Installing the public key). The
# container has a name instead of ``--rm``, so that the next run removes one
# that a stopped run left (``before.one_off``).
CALLS = {
    "remove": docker.CALLS["remove"],
    "check key": (
        *(*docker.ISOLATED, "--mount"),
        f"type=bind,source={paths.KEY_GIVEN},target={_IMAGE_KEY},readonly",
        *("<image>", "backup-key-check", "--public-key", _IMAGE_KEY),
    ),
    "provision": (
        *(*docker.ISOLATED, "--mount", "type=bind,source=<root>,target=<root>"),
        *("--mount", f"type=bind,source=<yaml>,target={_IMAGE_YAML},readonly"),
        *("<image>", "provision-runtime", "--config", _IMAGE_YAML),
        *("--image", "<image>"),
    ),
    "collect": (
        *(*docker.ISOLATED, "--mount", f"type=bind,source={_NEXT},target={_NEXT}"),
        *("<image>", "collect-static", "--destination", _NEXT),
    ),
    **install_server.CALLS,
}
PATTERNS = tuple(map(docker.pattern, CALLS.values()))


def holds(argv, store=None):
    """Whether ``argv`` is exactly one of ``CALLS`` (``Install.holds``)."""
    return docker.holds(argv, store, PATTERNS)


def settled(store):
    """The ids of the answers that a first install which did not finish has
    used for good: the public name once provisioning has begun, and the
    first Administrator once the site has recorded one."""
    used = {
        NAME: install_host.begun(store, []),
        ADMINISTRATOR: records.present(store, paths.BOOTSTRAPPED),
    }
    return {name for name in used if used[name]}


def in_place(store):
    """The ids of the file questions whose file the site has, for the
    questions' ``asked``. An empty file is none: ``setup`` asks for it."""
    at = paths.RUNTIME_ROOT / "credentials"
    files = {CLIENT: at / GOOGLE / CREDENTIAL, BACKUP_KEY: at / BACKUP / CREDENTIAL}
    there = {id for id in files if records.present(store, files[id])}
    return {id for id in there if store.lstat(files[id]).st_size}


def setup(context, answers):
    """Make the server ready for ``first_start``; return where the
    installation is, for ``state.json`` (``before.site``)."""
    name, key, client = (answers[id].value for id in (NAME, BACKUP_KEY, CLIENT))
    fields = {
        "project": install_host.PROJECT,
        "root": str(paths.RUNTIME_ROOT),
        "yaml": str(paths.DEPLOYMENT_YAML),
    }
    if key is not None:
        check_key(context, key)
    if "release" in context.state:  # A repair.
        fields = dict(zip(fields, before.site(context, *fields), strict=True))
        deployment_yaml(context, fields, name)
    else:
        first_storage(context, fields, name)
    credential(context, BACKUP, "the backup public key", key)
    given = client and client.document
    credential(context, GOOGLE, "the Google sign-in client", given)
    install_server.input_drop(context)
    install_server.status_directory(context.store)
    return fields


def check_key(context, key):
    """Have the image's own command check the backup ``key`` that was given,
    before anything of the site is written. It reads a copy, since only the
    questions knew where the person's own file is; a public key is no
    secret. The image's reason is not told: its words are for the site's
    page, where a key is pasted."""
    what = "checking the backup public key"
    try:
        context.store.write(paths.KEY_GIVEN, key, mode=0o644)
        with before.one_off(context.run):
            image = context.target.image
            ended = docker.result(
                context.run, "check key", what, LIMIT, table=CALLS, image=image
            )
            if failed := docker.why(ended):
                raise HookFailed(
                    "the backup public key that you gave is damaged, or is not one "
                    "that Stewardship can use. Copy stewardship-backup.pub again from "
                    "the computer where the pair was made, and give that file. If "
                    'this happens again, make a new pair as "Making the pair" in '
                    f"{RUNBOOK} says"
                    if REFUSAL in docker.output(ended)
                    else f"{what} failed: {failed}"
                )
    finally:
        context.store.remove(paths.KEY_GIVEN)


def first_storage(context, fields, name):
    """The root, the YAML and what the image puts in the root, or what an
    earlier run left of them, finished."""
    try:
        # Around the looks too: a container that outlived its run is gone first.
        with before.one_off(context.run):
            begun = runtime_root(context.store)
            deployment_yaml(context, fields, name, begun)
            provision(context, fields, name)
        with before.one_off(context.run):
            static_files(context, fields)
    except Untrusted as error:
        raise HookFailed(f"{error}, so nothing was put there") from None


@contextlib.contextmanager
def opened(store, *names):
    """The runtime root open, or the directory ``names`` lead to from it."""
    fd = store.open_trusted(paths.RUNTIME_ROOT.parent)
    try:
        for name in (paths.RUNTIME_ROOT.name, *names):
            outer, fd = fd, store.open_dir_at(fd, name)
            store.close(outer)
        yield fd
    finally:
        store.close(fd)


def runtime_root(store):
    """Have the runtime root, the images' user's alone; return whether
    provisioning has begun in it. Only an empty directory is replaced."""
    root = paths.RUNTIME_ROOT
    own = f"{OWNER[0]}:{OWNER[1]}"
    put_right = (
        f'Run these two commands: "sudo chown {own} {root}" and "sudo chmod 700 {root}"'
    )
    at = store.open_trusted(root.parent)
    try:
        if records.present(store, root):
            found = store.stat_at(at, root.name)
            if not stat.S_ISDIR(found.st_mode):
                raise HookFailed(
                    f"{root} is a link or a file, but Stewardship keeps its data in a "
                    "folder of that name. If you know what it is, move it to another "
                    "place; if not, ask for help"
                )
            with opened(store) as fd:
                inside = store.list_dir(fd)
            begun = not set(install_host.MARKERS).isdisjoint(inside)
            ours = (found.st_uid, found.st_gid) == OWNER
            ours = ours and found.st_mode & 0o7777 == PRIVATE
            if inside and not begun:
                raise HookFailed(
                    f"{root} must be empty, because Stewardship keeps its data there, "
                    f"but it holds {install_host.named(inside)}, which this installer "
                    "did not put there. If you know what that is, move it to another "
                    "place. If not, leave it and ask for help"
                )
            if inside and not ours:
                raise HookFailed(
                    f"{root} holds this site's data, but its owner or its mode was "
                    f"changed. Remove nothing. {put_right}"
                )
            if ours:
                return begun
            try:
                store.remove_dir_at(at, root.name)
            except OSError as error:  # Most likely a disk of its own.
                raise HookFailed(
                    f"{root} is empty but has the wrong owner or mode, and could not "
                    f"be replaced ({reason(error)}). {put_right}"
                ) from None
        made = f"the new directory {root}"
        new = store.make_dir_at(at, root.name, PRIVATE, *OWNER)
        try:
            store.flush_open(made, root, new)  # Its owner too, before any data.
        finally:
            store.close(new)
        store.flush_open(made, root.parent, at)
        return False
    finally:
        store.close(at)


def deployment_yaml(context, fields, name, begun=True):
    """Have the deployment YAML say what the answers give; a repair only
    looks. Settings that somebody added are kept, and told. One in which a
    line of ours is missing, different or there twice is refused. But before
    provisioning has ``begun``, the public name is changed in a file that is
    otherwise exactly what this installer wrote."""
    store, path = context.store, layout.ROOT / fields["yaml"]
    (uuid,) = before.site(context, "install_id")
    text = SETTINGS % (uuid, json.dumps(f"https://{name}"), json.dumps(fields["root"]))
    try:
        there = records.whole(store, path).decode("utf-8", "replace")
    except FileNotFoundError:
        if "release" in context.state:
            raise HookFailed(
                f"{path} is missing, and Stewardship's other tools need it. Put it "
                "back from the copy you keep away from this server, "
                f"{install_host.ASK}"
            ) from None
    except ValueError as error:
        raise HookFailed(
            f"{path} cannot be used: {error}. Stewardship's other tools need it, so "
            "do not remove it. If you do not know how to put it right, ask for help"
        ) from None
    else:
        ours, theirs = settings(path, text), settings(path, there)
        was = theirs.get(ORIGIN, [""])[0]
        if begun or there != text.replace(ours[ORIGIN][0], was) or there == text:
            compare(context, path, ours, theirs)
            return
    directory = paths.DEPLOYMENT_YAML.parent
    if not records.present(store, directory):
        store.make_dir(directory, 0o755)
    store.close(store.open_trusted(directory))
    # The images' user reads it.
    store.write(paths.DEPLOYMENT_YAML, text.encode(), mode=0o644)


def compare(context, path, ours, theirs):
    """Refuse a YAML file without exactly our line for each key of ``ours``,
    or that the images' user cannot read; tell which settings were added."""
    for key, (line,) in ours.items():
        found = theirs.get(key, [])
        if found != [line]:
            has = " and ".join(f'"{shown(each)}"' for each in found[:2]) or "nothing"
            raise HookFailed(
                f"{path} has {has} for {'.'.join(key)}, where this installation has "
                f'"{shown(line)}". Put only that right, and keep every other '
                "line. If you do not know why it differs, ask for help"
            )
    if not context.store.lstat(path).st_mode & stat.S_IROTH:
        raise HookFailed(
            f"{path} cannot be read by Stewardship, which does not run as root. Run "
            f'"sudo chmod 0644 {path}"'
        )
    added = [".".join(key) for key in theirs if key not in ours]
    refused = PLACED if "release" in context.state else MOVING
    if moving := [key for key in added if key.startswith(refused)]:
        raise HookFailed(
            f"{path} contains {install_host.named(moving)}. This installer works "
            "only with the usual folders and the usual backup network. If "
            "Stewardship has already run on this server, change nothing and ask for "
            "help. If it has not, remove that setting from the file"
        )
    # A setting with others under it is told alone.
    added = [key for key in added if key.rpartition(".")[0] not in added]
    if added:
        context.note(
            f"{path} has settings that this installer did not write. They are kept: "
            f"{install_host.named(added)}."
        )


def settings(path, text):
    """The lines of a YAML file by the keys that lead to each, comments and
    blank lines aside but for the UUID's. A line whose place only a YAML
    parser could tell, such as a text of several lines, is refused."""
    found, way = {}, []
    for number, line in enumerate(text.splitlines(), 1):
        said = line.strip()
        if said.startswith(UUID):
            found.setdefault(("the deployment UUID",), []).append(said)
        elif said and not said.startswith("#"):
            if key := KEY.fullmatch(line):
                indent = len(key[1])
                way = [each for each in way if each[0] < indent] + [(indent, key[2])]
                found.setdefault(tuple(name for _, name in way), []).append(said)
            elif not ITEM.fullmatch(line):
                raise HookFailed(
                    f"{path} is written in a way that this installer cannot check: "
                    f'line {number} is "{shown(said)}". Write that setting with its '
                    "name and value on one line, or as a list with one item on each "
                    f"line, {install_host.ASK}"
                )
    return found


def provision(context, fields, name):
    """``provision-runtime``, unless its marker says that it is done, for
    this name, this root and this image. One that says another is refused."""
    store, image, root = context.store, context.target.image, fields["root"]
    with opened(store) as at:
        if install_host.MARKERS[1] not in store.list_dir(at):
            one_off(context, "provision", "preparing the site's data", fields)
            return
        fd = store.open_read_at(at, install_host.MARKERS[1])
        try:
            data = store.read_capped(fd, MARKER_LIMIT)
        finally:
            store.close(fd)
    wanted = (f"https://{name}", root, image)
    try:
        record = jsondata.parsed(data, lambda found: None)
        site = record["deployment"]["deployment"]
        found = (site["public_origin"], site["paths"]["root"], record["image"])
    except (ValueError, KeyError, TypeError):
        differs = "Its record cannot be read"
    else:
        if found == wanted:
            return
        pairs = [pair for pair in zip(found, wanted, strict=True) if pair[0] != pair[1]]
        was, this = (", ".join(map(shown, side)) for side in zip(*pairs, strict=True))
        differs = f"Its record says {was}, and this installer has {this}"
    raise HookFailed(
        f"{root} was prepared for another site or release than this one. {differs}. "
        "Remove nothing: it may be a site's data. Ask for help"
    )


def static_files(context, fields):
    """``collect-static``, unless the tree is in place. What a stopped run
    left half made is moved aside, never deleted."""
    store = context.store
    with opened(store, "cache") as at:
        names = store.list_dir(at)
        if STATIC in names:
            with opened(store, "cache", STATIC) as fd:
                if store.list_dir(fd):
                    return
        if NEXT in names:
            aside = (
                paths.RUNTIME_ROOT / "cache" / f"{STATIC}.unfinished-{context.run_id}"
            )
            store.move_dir_at(at, NEXT, aside.name)
            context.note(
                "An earlier run stopped while it collected the site's static files. "
                f"Those files are now in {aside}. Nothing uses them, so you may "
                "delete that folder once Stewardship works."
            )
        store.close(store.make_dir_at(at, NEXT, PRIVATE, *OWNER))
        one_off(context, "collect", "collecting the site's static files", fields)
        store.move_dir_at(at, NEXT, STATIC)


def credential(context, target, what, given):
    """Have the credential file of ``target``, called ``what``, as the site
    demands it: ``given``'s content or, with none given, what is there. Only
    a backup key is never replaced by another."""
    store, path = context.store, paths.RUNTIME_ROOT / "credentials" / target
    try:
        with opened(store, "credentials", target) as at:
            path /= CREDENTIAL
            names = store.list_dir(at)
            for name in names:
                # The site refuses a directory with a stopped write's leftover.
                if leftover_of(name) == CREDENTIAL:
                    store.unlink_at(at, name)
            there, right = held(store, at, names, given)
            if given is None and there is None:
                raise HookFailed(
                    f"{what} is missing on this server ({path} is not there, or is "
                    "empty). When the installer asks for it, give the full path of "
                    "your copy"
                )
            if target == BACKUP and None not in (given, there):
                # The same key may have come with other line ends.
                if b"".join(given.split()) != b"".join(there.split()):
                    raise HookFailed(
                        f"this server already has another backup public key ({path}) "
                        "than the one you gave. It is kept, because a backup may "
                        "have been made with it. Give the first key's file instead, "
                        "or a copy of the file that is there. To change the key, "
                        "finish the installation first, then follow "
                        f'"Replacing the key" in {RUNBOOK}'
                    )
                given = there
            if None not in (given, there) and given != there:
                context.note(
                    f"You gave another file for {what} than the one this server has "
                    f"({path}). Yours now replaces it."
                )
            if not right or given not in (None, there):
                data = there if given is None else given
                store.write_at(at, CREDENTIAL, data, SECRET, *OWNER)
    except (Untrusted, OSError) as error:
        why = reason(error) if isinstance(error, OSError) else error
        raise HookFailed(
            f"{what} cannot be read or written at {path}: {why}. This folder holds "
            "the site's data, so do not delete or create anything in it. If the data "
            "is on a separate disk, check that the disk is connected. If not, ask "
            "for help"
        ) from None


def held(store, at, names, given):
    """The content of the credential file among the ``names`` in the
    directory open at ``at``, None for none or an empty one; and whether its
    owner, its mode and its one name are what the site demands. With none
    ``given``, one with a second name is refused: a link may bring in any
    file of the server, which would then be handed to the images' user."""
    if CREDENTIAL not in names:
        return None, False
    fd = store.open_read_at(at, CREDENTIAL)
    try:
        found, data = store.fstat(fd), store.read_capped(fd, records.LIMIT)
    finally:
        store.close(fd)
    if len(data) > records.LIMIT:
        raise Untrusted(CREDENTIAL, CREDENTIAL, "holds too much for a credential")
    if given is None and found.st_nlink != 1:
        raise Untrusted(CREDENTIAL, CREDENTIAL, "has a second name on this server")
    right = (found.st_uid, found.st_gid) == OWNER and found.st_nlink == 1
    return data or None, right and found.st_mode & 0o7777 == SECRET


def one_off(context, name, what, fields):
    """Run the call ``name`` of ``CALLS`` in the verified image. What the
    image itself says of a failure may be read as advice to empty the root."""
    given = {**fields, "image": context.target.image, "limit": LIMIT}
    try:
        docker.answer(context.run, name, what, table=CALLS, **given)
    except HookFailed as error:
        raise HookFailed(
            f"{error}. Do not empty or remove {fields['root']}, even if the message "
            "above seems to say so. Nothing is lost: running the installer again goes "
            "on from here"
        ) from None
