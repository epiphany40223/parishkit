"""The installer, ``parishkit-sync-install-X.Y.Z.pyz``: its entry point.

``sudo python3 -IS /root/parishkit-sync-install-X.Y.Z.pyz`` installs
Sync X.Y.Z (the release stamped in), or upgrades Sync to it; with
``--rollback BACKUP`` it goes back to it from a newer release, restoring
BACKUP (the deployment spec's Installer). This module is the zipapp's
entry point: ``main`` is what ``runtime`` launches, and the only place
the real machine (``host.Host``, ``syscalls.Syscalls``) is built.
Everything else is ``run``'s flow, over a host and a supervisor it is
given, so tier L drives it against the fake host.

The run, in order (task 7.1a; 7.1b and 7.1c add the state checks,
preflight, the confirmation and the sweep before any change, and 7.2 to
7.6 the change itself):

1. Usage (``parse``): ``--host NAME``, ``--rollback BACKUP``, ``--yes``,
   or ``-h``/``--help`` alone; each at most once, as ``--opt VALUE`` or
   ``--opt=VALUE``, no abbreviation and no empty value; a value that
   starts with ``-`` only as ``--opt=VALUE``, so an option is never
   taken for the value of the one before. ``--host`` must be ASCII, is
   lowercased, and must be a public DNS name (``HOST``). A mistake exits
   with ``USAGE_STATUS`` before any lock, log line or program, and the
   help with 0. There is no ``--release`` (the installer installs only
   its own) and no test option (R-OTH-21).
2. The trust check (``trusted_zipapp``), before any lock or log line:
   root starts this file again for every held call (the lock holder's
   launcher), and Python re-reads a zipapp by its path, so the file must
   be one only root can change. Its directory is walked to from ``/``
   (``Durable.open_trusted``: no link, every directory root's and
   writable by no one else), and the file, opened there with no link
   followed, must be root's, with one name, writable by neither its
   group nor others. Any directory that passes will do; ``/root`` is the
   install guide's. Otherwise the run refuses, giving the commands that
   make a fresh copy of it in ``/root`` (``sudo install -m 0600 -o root
   -g root /dev/stdin /root/....new < FILE``: the administrator's own
   shell opens the refused file, never root), check that copy against
   ``SHA256SUMS`` (``checksum``, which checks exactly the release's
   file and fails unless it matches), rename it to the release's name
   and run it, each only if the one before succeeded (``checked_run``,
   ``untrusted``). When ``/root`` itself is what fails, no copy there
   could run, so the refusal says to put that right first.
3. The run's skeleton (``flow.Run``): the supervisor's handlers, the
   install log, then the locks (R-LCK-1 to 4): the intent lock, then the
   deployment lock, both exclusive (``locks.Locks.for_installer``),
   waiting a bounded time for a running host command.
4. Then, for now, the end: until 7.1b and 7.1c add the checks and 7.2
   on the change, the run refuses there, saying nothing was changed
   (``NOT_YET``).

Holder mode (5.5): ``hold`` arguments run ``locks.Holder`` with the
environment ``main`` reads (the only place it reads it, R-OTH-17), its
messages written to ``syscalls.REPORT``, the tool's standard error,
never to the call's output. Anyone who may run the installer may give
it ``hold`` arguments, as root, so before it starts anything
(``held_call``) it proves it was started by an installer's spawn: it
holds, through descriptor 3, the deployment lock exclusively
(``INHERITED``, ``locks.check_inherited``), which ``sudo`` never passes
on; and its program must be exactly a call the flow holds
(``flow_holds``): a restore's one-off exactly as ``backup.restore_call``
writes it, of the image the unfinished change's record goes to (B-2),
or the ``rm --force`` of a one-off by its name. Each later task adds its
own held calls there, by its own builders (B-3). A host command's
holder mode refuses all of these, and this one a host command's calls
and locks (B-4).
"""

import errno
import os
import posixpath
import re
import shlex
import sys

from . import backup, durable, flow, locks, oneoff, output, paths, state
from .host import Host, report_stream, standard_descriptors
from .supervise import Supervisor
from .syscalls import HELD as FIRST_LOCK
from .syscalls import REPORT, Syscalls

TOOL = "parishkit-sync-install"
USAGE_STATUS = flow.USAGE_STATUS

# The options (B-11): those that take a value, and the one that takes
# none. -h and --help are the help's, given alone.
VALUED = ("--host", "--rollback")
FLAGS = ("--yes",)
HELP = (["-h"], ["--help"])

# The portal's DNS name (B-12): lowercase DNS labels, at least two, the
# last starting with a letter (so not an address, nor a bare name such
# as localhost), at most 253 characters in all: stricter than
# ``state.HOSTNAME``, which any name it accepts passes.
HOST = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)

# What a holder of an installer's call inherits from the tool's spawn
# (``locks.Locks.held``, R-LCK-8): the deployment lock, exclusive, at
# ``syscalls.HELD``. The intent lock is never kept. A host command's
# holder has the deployment lock shared at 3, which this refuses (B-4).
INHERITED = ((FIRST_LOCK, paths.DEPLOYMENT_LOCK, True),)

# Where the run ends until later tasks give it the rest (7.1b, 7.1c, then
# the change, 7.2 to 7.6).
NOT_YET = (
    "This installer ends here: its checks of the host and the change "
    "itself are not written yet (#2225). Nothing was changed."
)

# An image by digest that stands in for any, to find where a restore's
# call names its image (``is_restore``).
SHAPE = "example.org/shape@sha256:" + "0" * 64

# The trust check's words for a file it could not open (B-1).
UNOPENED = {
    errno.ELOOP: "is a link, which is never followed",
    durable.NOT_REGULAR: "is not a regular file",
    errno.ENOENT: "does not exist",
}


class Refusal(Exception):
    """The run refuses: its message says why, and that nothing was changed."""


class Usage(ValueError):
    """A usage mistake: its message says which."""


def file_name(release):
    """The installer's file, as the release publishes it."""
    return f"{TOOL}-{release}.pyz"


def fresh(name):
    """The name the installer's file ``name`` is copied to in ``/root``
    until its check has passed (``checked_run``): beside the release's
    own name, never it."""
    return f"{name}.new"


def checksum(name):
    """The install guide's check of the installer's fresh copy in
    ``/root``, ``fresh(name)``, against the lines the release's
    ``SHA256SUMS`` (in the directory the command is run from) has for
    the file ``name`` (B-1): one line to paste.

    It checks exactly that copy, and fails unless it matches. ``awk``
    takes only the lines of ``SHA256SUMS`` that are a checksum and the
    file ``name`` (as text mode lists it) or ``*name`` (binary mode),
    two fields and no more, and writes each again with the fresh copy's
    name in place of the file's (in binary mode's form, ``HASH *NAME``,
    which on Linux checks as text mode's does and has no pair of spaces
    for a copied command to lose); ``sha256sum -c --strict`` checks
    those against ``/root``'s fresh copy. The copy is checked under its fresh
    name, before anything is renamed to ``name``: a copy that fails is
    never at the name the installer is run by (``checked_run``). So a
    ``SHA256SUMS`` that does not list this release's file (a stale one,
    of another release) gives it no line and it fails ("no properly
    formatted checksum lines found"), as it does with no fresh copy
    there, a copy that differs, or a first field that is not a
    checksum; a name listed twice must match both times. ``sha256sum -c
    --ignore-missing`` over the whole file is not used: it passes when
    any file it lists is in ``/root`` and matches, an older installer
    left there included, and the run joined after it with ``&&`` would
    then start from a copy nothing checked.

    ``name`` is a release's file name (``file_name``; a release is
    ``X.Y.Z``, as ``build.check`` holds a build to), so it needs no
    quoting for ``awk`` or the shell.
    """
    return (
        f"""awk 'NF == 2 && ($2 == "{name}" || $2 == "*{name}") """
        f"""{{print $1 " *{fresh(name)}"}}' SHA256SUMS | """
        f"sudo sh -c 'cd {paths.INSTALLER_DIR} && sha256sum -c --strict'"
    )


def checked_run(source, name):
    """The install guide's commands, one line to paste: copy the
    installer ``source`` (as the shell is given it) into ``/root``,
    check that copy against ``SHA256SUMS`` (``checksum``), give it the
    release's file name ``name`` and run it. They are joined with
    ``&&``, so each runs only if the one before succeeded.

    The copy: ``sudo install -m 0600 -o root -g root /dev/stdin
    /root/NAME.new < SOURCE``. The shell that runs ``sudo``, the
    administrator's own, opens ``source``; root reads only that open
    file, as its standard input, and never looks ``source``'s name up.
    The path is often one the trust check just refused because another
    account can change its directory: were root to open it (``install
    SOURCE ...``), that account could put a link to a file only root
    may read (``/etc/shadow``) there and have root copy it into
    ``/root``. A source the administrator's account cannot read makes
    the shell's redirect fail, so nothing is run at all. GNU
    ``install`` (coreutils, Ubuntu's) removes an existing destination
    and makes a new file, which it writes from what it reads: the copy
    is a new file with one name, root's, mode 0600 (only root reads
    it), whatever was at that name before.

    The check comes before the rename: until it passes, the copy is
    only at its fresh name (``fresh``), and ``/root/NAME`` is whatever
    it was. So a copy that fails its check is left as ``/root/NAME.new``
    (where the next run of these commands replaces it), and is never
    at the name the guide and the usage run, where the trust check
    would pass it.

    The refusal gives this for the refused path and its own release
    (``untrusted``), and the host-tooling spec's Delivery and the
    install guide's task (10.1) for ``X.Y.Z``, the source the file by
    its name in the download directory; a test holds them to it.
    """
    copy = paths.INSTALLER_DIR / name
    unchecked = paths.INSTALLER_DIR / fresh(name)
    return " && ".join(
        [
            "sudo install -m 0600 -o root -g root "
            f"{paths.STANDARD_INPUT} {unchecked} < {source}",
            checksum(name),
            f"sudo mv -f {unchecked} {copy}",
            f"sudo python3 -IS {copy}",
        ]
    )


def usage(release):
    """The usage, naming the release this installer installs."""
    name = paths.INSTALLER_DIR / file_name(release)
    return (
        f"usage: sudo python3 -IS {name} [--host NAME] [--yes]\n"
        f"       sudo python3 -IS {name} --rollback BACKUP [--host NAME] [--yes]\n"
        f"Installs Sync {release} on this Ubuntu 24.04 host, or upgrades it "
        f"to {release}; with --rollback, goes back to {release} from a newer "
        "release.\n"
        "  --host NAME        the portal's public DNS name, which must already "
        "point at this host (asked for when not given; a run again keeps the "
        "installed one)\n"
        "  --rollback BACKUP  restore BACKUP, a backup of the database taken "
        f"while {release} ran (sudo parishkit-sync backup DIR)\n"
        "  --yes              change the host without asking first\n"
        "  -h, --help         show this help\n"
        f"({TOOL} {release})"
    )


def main(release):
    """The zipapp's entry point; return the exit status.

    Standard input, output and error are made sure of first, before
    anything opens a file. Arguments starting with ``locks.HOLD`` make
    this a lock holder; any others are an installer's run.
    """
    standard_descriptors()
    arguments = sys.argv[1:]
    if arguments[:1] == [locks.HOLD]:
        # The environment is read here, and only here: it is the one the
        # tool built for the held program (R-PROC-21, R-OTH-17).
        return hold(
            arguments,
            Syscalls(),
            Host().durable(),
            dict(os.environ),
            lambda: report_stream(REPORT),
        )
    supervisor = Supervisor(Syscalls(), None)
    return run(arguments, Host(supervisor), supervisor, sys.argv[0], release)


def run(arguments, host, supervisor, zipapp, release, terminal=None, errors=None):
    """Run the installer over ``host`` and a supervisor not yet prepared;
    return the exit status.

    ``zipapp`` is the path this zipapp was started by (``sys.argv[0]``),
    which the trust check proves and the lock holder's launcher names.
    ``terminal`` and ``errors`` are standard output and error unless a
    test gives others.
    """
    out = output.Output(host.now, terminal=terminal, errors=errors)
    if arguments in HELP:
        out.say(usage(release))
        return 0
    try:
        options = parse(arguments)
    except Usage as mistake:
        out.say(f"{mistake}\n{usage(release)}")
        return USAGE_STATUS
    try:
        path = trusted_zipapp(host.durable(), zipapp)
    except durable.Untrusted as refusal:
        out.say(untrusted(refusal, release))
        return 1
    installer = Installer(host, supervisor, launcher(path), terminal, errors)
    return installer.perform(options)


def parse(arguments):
    """The options ``arguments`` give, as a dict of those given (``host``,
    ``rollback``, ``yes``); ``Usage`` names the first mistake (B-11).

    Each option at most once, by its whole name, a value given as the
    next argument or after ``=``, never empty. A next argument that
    starts with ``-`` is never taken as a value (``--rollback --yes``
    would otherwise restore a backup named ``--yes``, unasked): the
    option is refused as needing one, and ``--opt=VALUE`` is how such a
    value is given.

    ``--host`` must be ASCII, then is lowercased and must be a public
    DNS name (``HOST``). The ASCII check comes before any change to the
    text: ``str.lower`` folds some other characters to ASCII letters
    (U+212A, the Kelvin sign, to ``k``), so a name that is not the one
    typed would pass. It is checked only for its form here: whether it
    resolves, and what a run without it uses, are the flow's (B-12).
    """
    found = {}
    left = list(arguments)
    while left:
        argument = left.pop(0)
        name, equals, value = argument.partition("=")
        if name in VALUED:
            if not equals:
                if not left:
                    raise Usage(f"{name} needs a value.")
                if left[0].startswith("-"):
                    # An option, or a slip: never this option's value.
                    raise Usage(
                        f"{name} needs a value. One that starts with - is "
                        f"given as {name}=VALUE."
                    )
                value = left.pop(0)
            if not value:
                raise Usage(f"{name} needs a value that is not empty.")
        elif name in FLAGS:
            if equals:
                raise Usage(f"{name} takes no value.")
            value = True
        else:
            raise Usage(f"{TOOL} takes no {output.shown(argument)}.")
        key = name[2:]
        if key in found:
            raise Usage(f"{name} is given more than once.")
        found[key] = value
    if "host" in found:
        given = found["host"]
        # ASCII first, as given: lowercasing must not be what makes a
        # name pass.
        if not given.isascii() or not HOST.fullmatch(given.lower()):
            raise Usage(
                "--host takes the portal's public DNS name, such as "
                f"sync.example.org, not {output.shown(given)}."
            )
        found["host"] = given.lower()
    return found


def trusted_zipapp(store, zipapp):
    """This zipapp's absolute path, once it is proved a file only root can
    change; ``durable.Untrusted`` names what is wrong (B-1).

    ``zipapp`` is the path Python was started by and imports from. It
    must hold no ``..`` (a link before one would reach elsewhere than its
    text says); made absolute against the working directory, its
    directory is walked to from ``/`` (``Durable.open_trusted``: no link
    at any component, each root's and writable by no one else), so the
    path has no link in it and names the file the lock holder's launcher
    starts. The file is opened in that directory with no link followed,
    and must be root's, with one name (another could be in a directory
    someone else can change), writable by neither its group nor others.
    Only root can then change what this run reads again.
    """
    if not zipapp or ".." in zipapp.split(str(paths.ROOT)):
        raise durable.Untrusted(zipapp, zipapp, "is not a plain path to a file")
    try:
        path = paths.ROOT / posixpath.abspath(zipapp)
    except OSError as error:
        # A relative path, and a working directory that was removed (or
        # cannot be read): what the path names cannot be known.
        raise durable.Untrusted(
            zipapp,
            zipapp,
            f"cannot be found: its working directory is gone ({error.strerror})",
        ) from None
    if path == paths.ROOT:
        raise durable.Untrusted(path, path, "is not a file")
    try:
        directory = store.open_trusted(path.parent)
    except durable.Untrusted as refusal:
        # Said of the zipapp, naming the directory on the way that fails.
        raise durable.Untrusted(path, refusal.component, refusal.why) from None
    try:
        try:
            fd = store.open_read_at(directory, path.name)
        except OSError as error:
            why = UNOPENED.get(error.errno, f"cannot be opened ({error.strerror})")
            raise durable.Untrusted(path, path, why) from None
        try:
            found = store.fstat(fd)
        finally:
            store.close(fd)
    finally:
        store.close(directory)
    if found.st_uid != durable.ROOT:
        raise durable.Untrusted(path, path, f"belongs to user {found.st_uid}, not root")
    if found.st_nlink != 1:
        raise durable.Untrusted(path, path, "has another name too")
    if found.st_mode & durable.OTHERS_WRITE:
        mode = found.st_mode & 0o7777
        raise durable.Untrusted(
            path, path, f"is writable by others than root (mode {mode:04o})"
        )
    return path


def untrusted(refusal, release):
    """The trust check's refusal (B-1), and the commands that make a copy
    that passes, check it against ``SHA256SUMS``, and run it
    (``checked_run``), so the run never starts from an unchecked copy.

    The copy is ``/root``'s, by the release's file name (which
    ``SHA256SUMS`` lists), made from the refused file's own path, which
    the administrator's shell opens, not root: always a fresh copy
    beside that name, checked there and only then renamed over it. That
    is a new file, root's 0600 with one name, whatever was wrong with
    an old one, and never an install of a file onto itself, however the
    refused path spells ``/root``'s copy: by a link on the way,
    ``//root``, or anything else that is not the copy's own text. (Only
    a run of the fresh name itself, ``/root/....pyz.new``, would be told
    to copy that file to itself; ``install`` refuses that or copies the
    open file to a new one, and either way the check decides what
    follows.) A path the message cannot show as it is (``output.shown``
    escaped or cut it) is given as ``FILE``, never as a different path.

    The refused file must be one the administrator's account can read
    (a download is): if it is not (``/root``'s own copy, with ``/root``
    0700), the shell cannot open it, the first command fails and none
    runs. The same commands from root's own shell, or with a fresh
    download, do. The refusal says where a copy that fails its check is
    left and how to remove it (``sudo rm -f``): as advice in its words,
    not as an ``||`` step of the commands, whose exit status so still
    says which step failed.

    When what fails is ``/root`` itself, or a directory above it
    (``blocks_copy``), a copy there would be refused the same way, so no
    such commands are given: the refusal says that directory must be
    put right first.
    """
    name = file_name(release)
    given = str(refusal.path)
    found = f"{output.shown(str(refusal.component))} {refusal.why}"
    said = (
        f"The installer refuses to run from {output.shown(given)}: {found}. "
        "Root starts this file again while it runs, so it must be a file "
        "only root can change. Nothing was changed."
    )
    if blocks_copy(refusal):
        return (
            f"{said} A copy in {paths.INSTALLER_DIR} would be refused the "
            f"same way, so put {output.shown(str(refusal.component))} right "
            "first: it must be a directory, not a link, that belongs to root "
            "and that neither its group nor others can write to. Then run "
            "the installer again."
        )
    source = shlex.quote(given) if output.shown(given) == given else "FILE"
    unchecked = paths.INSTALLER_DIR / fresh(name)
    return (
        f"{said} Make a fresh copy of it in root's own directory, check that "
        "copy against SHA256SUMS (in the directory you run this from), and "
        "run that copy, with the commands below. If the check fails, the "
        f"unchecked copy stays at {unchecked} and is not run: remove it "
        f"(sudo rm -f {unchecked}). The commands: "
        f"{checked_run(source, name)}"
    )


def blocks_copy(refusal):
    """Whether the trust check refused a directory that ``/root``'s copy
    is reached through too: ``/root`` itself or one above it, found
    wanting on the way to the file (not the file's own path, which a
    run of ``/root`` or ``/`` as the installer gives). A copy in
    ``/root`` would then be refused for the same directory, and the
    advice to make one would send the administrator round in a loop.
    """
    if refusal.component == refusal.path:
        return False
    above = (paths.INSTALLER_DIR, *paths.INSTALLER_DIR.parents)
    return paths.ROOT / str(refusal.component) in above


def launcher(path):
    """The arguments that start this zipapp again, as a lock holder: the
    host's own Python, isolated (``-I``: the holder's environment is its
    program's, and none of it may change how the holder starts) and
    without site (``-S``), as the zipapp's first line runs it, and
    ``path``, which the trust check proved has no link in it and names a
    file only root can change (``trusted_zipapp``)."""
    return (str(paths.PYTHON), "-IS", str(path))


class Installer(flow.Run):
    """One installer's run (``flow.Run``): the locks it holds."""

    REFUSALS = (Refusal, *flow.Run.REFUSALS)

    def go(self, options):
        """Take the locks, then (for now) end, nothing changed; later
        tasks add the checks and the change before that end."""
        self.step = "taking the locks"
        self.held = self.locks.for_installer()
        raise Refusal(NOT_YET)

    def holder_keeps(self):
        """The locks a held call's holder keeps: the deployment lock alone,
        chosen by its path; the intent lock is never kept
        (``locks.Locks.held``)."""
        return tuple(
            lock for lock in self.held if lock.path == self.locks.files.deployment
        )


def hold(arguments, syscalls, store, environment, stream, errors=None):
    """Run a lock holder for the call ``arguments`` name, once hold mode's
    checks pass (``held_call``); return its exit status, or
    ``USAGE_STATUS`` for a refusal said on standard error, with nothing
    run (``flow.hold``)."""
    return flow.hold(
        f"{TOOL} {locks.HOLD} is for the installer's own use",
        held_call,
        arguments,
        syscalls,
        store,
        environment,
        stream,
        errors,
    )


def held_call(arguments, syscalls, store):
    """The call a holder mode's ``arguments`` name, once it is proved one
    an installer's flow holds (``flow.held_call``): its lock
    (``INHERITED``), its arguments, its program and the call itself
    (``flow_holds``); raise ``locks.NotHeld``, or ``ValueError``, naming
    the first check that fails."""
    return flow.held_call(arguments, syscalls, store, INHERITED, flow_holds)


def flow_holds(argv, store):
    """Whether ``argv``, Podman's program and arguments, is exactly a call
    an installer's flow holds (B-3: exact shapes, each built by the
    flow's own builder, so none can drift from what the flow writes);
    ``ValueError`` if the record cannot pin a restore's image.

    In 7.1a: ``oneoff.removal``'s ``rm --force`` of a one-off's name, or
    a restore's one-off exactly as ``backup.restore_call`` writes it for
    the one-off it names and the image the unfinished change's record
    goes to (``rollback_image``, B-2), with nothing after it. Only a call
    of a restore's shape (``is_restore``) has the record read: any other
    is not held, whatever the record says. A host
    command's calls (``command.command_call``, ``backup.backup_call``)
    are never one (B-4). Later tasks add theirs here: apt-get and
    systemctl, with their programs, and the ``create-key``, ``migrate``
    and ``collectstatic`` one-offs.
    """
    if oneoff.is_removal(argv):
        return True
    one_off = oneoff.named(argv)
    if one_off is None or not is_restore(argv, one_off):
        # Not a restore's shape: not held, whatever the record says. Only
        # a restore's shape reaches the record's checks.
        return False
    return argv == backup.restore_call(TOOL, one_off, rollback_image(store)).argv


def is_restore(argv, one_off):
    """Whether ``argv`` is ``backup.restore_call``'s call for the one-off
    ``one_off`` of some image named by its digest: the restore's shape,
    before the record pins which image (``rollback_image``). The image is
    read at its place in the shape, from ``argv`` itself."""
    shape = backup.restore_call(TOOL, one_off, SHAPE).argv
    if len(argv) != len(shape):
        return False
    image = argv[shape.index(SHAPE)]
    if not state.by_digest(image):
        return False
    return tuple(argv) == backup.restore_call(TOOL, one_off, image).argv


def rollback_image(store):
    """The image a held restore may run: the record of the unfinished
    change (``state.read_record``, a read, which changes nothing; holder
    mode has proved it holds the deployment lock exclusively, so no other
    run changes it meanwhile), which must be a rollback's (it has
    ``rollback_backup``), and its ``to_image``. A rollback restores before
    the older release's ``migrate``, while ``state.json`` still names the
    newer release, so ``state.json``'s image is never the pin (B-2). 7.4's
    held ``migrate`` and ``collectstatic`` one-offs are pinned the same
    way, to the record's ``to_image``. ``ValueError`` if there is no such
    record, or it cannot be read. ``state.read_record`` refuses a
    record it cannot look at or read as a damaged one (``Refused``); an
    ``OSError`` is taken the same way here, so that if the read ever
    lets one out, holder mode still refuses in its one line, like any
    other call it does not hold, and never ends with a traceback.
    """
    try:
        record = state.read_record(store)
    except (state.Refused, OSError):
        raise ValueError(f"{paths.CHANGING} cannot be read for the image") from None
    if record is None or "rollback_backup" not in record:
        raise ValueError(f"{paths.CHANGING} records no rollback, so no restore")
    return record["to_image"]
