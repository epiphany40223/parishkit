"""The installer, ``parishkit-sync-install-X.Y.Z.pyz``: its entry point.

``sudo python3 -IS /root/parishkit-sync-install-X.Y.Z.pyz`` installs
Sync X.Y.Z (the release stamped in), or upgrades Sync to it; with
``--rollback BACKUP`` it goes back to it from a newer release, restoring
BACKUP (the deployment spec's Installer). This module is the zipapp's
entry point: ``main`` is what ``runtime`` launches, and the only place
the real machine (``host.Host``, ``syscalls.Syscalls``) is built.
Everything else is ``run``'s flow, over a host and a supervisor it is
given, so tier L drives it against the fake host.

The run, in order (tasks 7.1a to 7.2d2; the rest of 7.2 to 7.6 add
the change itself):

1. Usage (``parse``): ``--host NAME``, ``--rollback BACKUP``, ``--yes``,
   or ``-h``/``--help`` alone; each at most once, as ``--opt VALUE`` or
   ``--opt=VALUE``, no abbreviation and no empty value; a value that
   starts with ``-`` only as ``--opt=VALUE``, so an option is never
   taken for the value of the one before. ``--host`` must be ASCII, is
   lowercased, and must be a public DNS name (``public``). A mistake exits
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
   could run, so the refusal says to put that right first. Nothing
   comes between usage and this check: whatever ran before it would run
   from a file not yet proved.
3. The system (``preflight.supported``, B-17): Ubuntu 24.04 on x86_64
   (aarch64 once an arm64 image ships, #2958), or the run refuses,
   naming what it found, before the install log is opened: an
   unsupported host gets no log directory.
4. The run's skeleton (``flow.Run``): the supervisor's handlers, the
   install log, then the locks (R-LCK-1 to 4): the intent lock, then the
   deployment lock, both exclusive (``locks.Locks.for_installer``),
   waiting a bounded time for a running host command.
5. The installer's own directories (``preflight.trusted_paths``, B-18),
   first under the locks: Sync's state and configuration directories,
   the quadlet directory and the host command's, each walked from ``/``
   as far as it exists. It comes before ``state.json`` or the record is
   read, since what is read there decides the whole run. The state
   directory is walked first: its refusal adds no ways out
   (``Installer.note``), which would be read from the very directory
   in question. R-REF-13 is of failures under the locks (before them
   nothing is known of the hold), and this is its one exception there.
6. The host's state, under the locks (``Installer.read_state``):
   ``state.json`` (R-REF-1) and the unfinished change's record
   (R-REF-3), read as the host command reads them. A missing
   ``state.json`` on a host that holds an installation is refused, never
   taken for a first install (R-REF-2, ``state.installed_state``), and
   only then do the installer's own marks count: every unit in
   the quadlet directory (``state.installed_units``, B-7) and Sync's
   data volume, by its directory where Podman keeps volumes and, when
   Podman is installed, by ``podman volume exists`` (either one counts;
   a lookup that fails refuses, B-5). A first install's record beside
   units and the volume is still a first install while Sync is held
   (B-6): on a first install, 7.4's record and hold come before any of
   7.3's units or the volume, so an interrupted one always has its
   record and its hold, and that installer is run again. Not held, the
   marks count: that first install finished, and ``state.json`` is lost.
7. The one-offs' first look (R-LCK-12, ``Installer.check_one_offs``):
   while any exists the run refuses, naming each one's removal. Without
   Podman there is none, and nothing is run.
8. The unfinished change and the release order
   (``Installer.check_change``). While a change is unfinished, only the
   run that finishes it goes on (``unfinished``, R-REF-4, B-8: its
   release is the record's ``to_release``, and a rollback whose backup
   is not restored yet needs ``--rollback`` with that backup again), or
   an allowed ``--rollback`` (``rollback_during``, B-23). Otherwise no
   release older than the installed one installs without ``--rollback``,
   and ``--rollback`` only goes back from a newer release
   (``release_order``, R-REF-5); versions are compared as numbers.
   Whether the image is the record's ``to_image`` is step 19's to check,
   once ``release.json`` is read: that is after the confirmation and
   apt, so its refusal says "nothing of the portal's was changed", not
   "nothing was changed" (R-REF-12).
9. ``--rollback``'s backup (``rollback_file``, R-REF-6's checks, B-22):
   an absolute, plain path, its directory walked to from ``/``
   (``Durable.open_trusted``), the file opened there with no link
   followed, a regular file that starts with SQLite's header, root's
   and writable by neither its group nor others (the restore reads it
   by its path later); its size is kept for the disk check. The retry's
   kept copy is 7.6's.
10. systemd (``preflight.systemd``: a host without ``systemctl`` is
    refused) and its jobs (``preflight.wait_for_jobs``, R-PROC-20,
    B-15): a job queued or running for Sync's units is waited for,
    bounded, lookups included, then refused, naming it.
11. The account (``preflight.account``, R-REF-14): uid and gid 10001
    free, or ``parishkit-sync``'s, the account's primary gid included,
    its group without members, and no other account or group the
    host lists with either number, nor a range of subordinate IDs
    (``preflight.subordinate``) with 10001 in it.
12. Ports 80 and 443 (``preflight.ports``, B-19, B-15): nothing may
    listen on either but Sync's own Caddy, by the kernel's tables of
    TCP sockets (``Host.sockets``) and, only when one is taken,
    ``systemctl is-active`` of Caddy's unit.
13. Disk (``preflight.disk``, B-21): each filesystem the run writes to
    must have room for what it writes there (the images, the swapfile,
    the snapshot and, for a rollback, the backup's copies and the
    restore) and a margin, or the run refuses, naming each short one.
14. The portal's DNS name (``Installer.name``, B-12): ``--host``'s,
    else the installed one, else asked for at the terminal, once
    (``Installer.ask``, the run's first wait there); then it must
    resolve from this host (``preflight.resolves``).
15. The confirmation (``Installer.confirm``, R-REF-15, B-14): for
    ``--rollback`` its banner, then a summary of the run (its kind, the
    name, the portal's move, the host's changes), then, unless
    ``--yes``, one question; only ``y`` or ``yes`` confirms.
16. systemd's jobs once more (``preflight.jobs_again``, R-PROC-20): a
    job that came while the question waited refuses, with no wait.
17. The sweep (``Installer.sweep``, R-DUR-26, B-24), the run's first
    change: every leftover of an interrupted atomic write found first,
    then each regular one removed.
18. Acquisition (``Installer.acquire``, task 7.2b on): the packages Sync
    needs (``packages``), those dpkg says are missing installed with
    apt, held (7.2-Q10, 7.2-Q12).
19. ``release.json`` (``Installer.fetch_release``, task 7.2c2): the
    working directory, ``/run/parishkit-sync-install``, made fresh,
    root's 0700, anything an earlier run left at its name removed first
    (``Durable.remove_tree_at``, R-PROC-11); ``release.json`` downloaded
    into it and checked (``release.fetched``), then its Sync image
    compared, by release, with the record's ``to_image`` and
    ``state.json``'s (``release.compare``). Cleanup removes the working
    directory, only if it is still the one this run made.
20. cosign (``Installer.cosign``, task 7.2d2): the pinned one kept if
    the file there hashes to its pin; otherwise downloaded, unheld,
    into the temporary file ``Durable.write_by`` makes in
    ``paths.LIB_DIR`` (made, 0755, if missing), hashed against the pin
    and only then renamed into place (``release.install_cosign``).
21. Then, for now, the end: until the rest of 7.2 on add the change,
    the run ends there with status 1, saying nothing of the portal's
    was changed (``NOT_YET``) and naming what the run did.

The checks after the state's go from what only the host can put right
to what the administrator answers: jobs, the account, then ports
(7.1d) and disk (7.1d2b), and the DNS name last (7.1e1), so that
nothing is asked at the terminal of a host that would be refused
anyway. The answer itself is the host's (``Host.answer``, B-13, B-14).

Every refusal up to the sweep's first removal comes before any change
of the run's own, and says "nothing was changed" (R-REF-12); the
install log and the lock files are no change (B-9). Whatever ends the
run from that removal, or from acquisition's start if none was made,
says instead that nothing of the portal's was changed, and names what
the run did (``Installer.note``, 7.2-Q11).
While Sync is held, whatever ends the run failing also names the ways
out (``ways_out``, R-REF-13, B-29), but for the refusals of
``state.json`` or the record themselves (``state.OwnWays``), which name
their own; any other ``state.Refused`` gets them.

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
or the ``rm --force`` of a one-off by its name; or apt-get's calls,
exactly as ``packages.apt_call`` writes them (``packages.holds``). Each
later task adds its own held calls there, by its own builders (B-3). A
host command's holder mode refuses all of these, and this one a host
command's calls and locks (B-4).
"""

import errno
import os
import posixpath
import re
import shlex
import stat
import sys

from parishkit.hosttools import durable, flow, locks, output
from parishkit.hosttools.host import Host, report_stream, standard_descriptors
from parishkit.hosttools.supervise import (
    BadAnswer,
    NoTerminal,
    Supervisor,
    Unanswered,
    Unfinished,
    Unwatched,
)
from parishkit.hosttools.syscalls import HELD as FIRST_LOCK
from parishkit.hosttools.syscalls import REPORT, Syscalls

from . import backup, oneoff, packages, paths, preflight, state
from . import release as release_json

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
# Special-use top-level names (RFC 6761, 6762, 7686, 9476, ICANN's
# .internal), and arpa, the infrastructure domain (RFC 3172; home.arpa,
# RFC 8375, is under it), are refused (``public``): no public
# certificate names them, so Caddy either uses its own CA (localhost,
# .local, .internal, home.arpa) or its public request fails.
SPECIAL_USE = frozenset(
    ("localhost", "local", "internal", "test", "example", "invalid")
    + ("onion", "alt", "arpa")
)
# The rule a portal's name is held to, in the words every refusal of
# one gives: --host's, a typed one's and an installed one's.
RULE = (
    "two labels or more, the last starting with a letter, and not a "
    "special-use name such as .local, .internal or .arpa"
)

# What a holder of an installer's call inherits from the tool's spawn
# (``locks.Locks.held``, R-LCK-8): the deployment lock, exclusive, at
# ``syscalls.HELD``. The intent lock is never kept. A host command's
# holder has the deployment lock shared at 3, which this refuses (B-4).
INHERITED = ((FIRST_LOCK, paths.DEPLOYMENT_LOCK, True),)
# The programs an installer's holder mode runs (``flow.held_call``), each
# only in the exact shapes ``flow_holds`` accepts; each later task adds
# the program its held calls run.
PROGRAMS = (paths.PODMAN, paths.APT_GET)

# The question for the portal's name (B-12), what messages call it,
# and what its refusals say to give instead of an answer.
NAME = "the portal's DNS name"
NAME_QUESTION = "The portal's public DNS name (it must already point at this machine): "
GIVE_NAME = "To install without being asked, give --host NAME."

# The confirmation (R-REF-15, B-14): what messages call it, what its
# refusals say to give instead of an answer, what ``--yes`` logs in its
# place, the answers that confirm (ASCII, the spaces around it dropped,
# lowercased), and the refusal of any other.
CONFIRMATION = "the confirmation"
GIVE_YES = "To change this host without being asked, give --yes."
NOT_ASKED = "Not asked: --yes was given."
YES = ("y", "yes")
NOT_CONFIRMED = "Not confirmed (only y or yes confirms). Nothing was changed."
# What a run changes on the host beyond Sync's own files, said before the
# question (Q12, as the bash's question said it): task 7.3 makes these,
# and keeps this in step.
HOST_CHANGES = (
    "This changes the host: it installs with apt whichever of "
    f"{', '.join(packages.PACKAGES[:-1])} and {packages.PACKAGES[-1]} are "
    f"missing, installs {release_json.COSIGN} itself, from GitHub, if the one "
    "there is missing or not exactly that release, root's and unwritable by "
    "others, adds a 1 GiB swapfile if no "
    "swap is in use, turns multipathd off (its service and socket), "
    f"adds the account {paths.ACCOUNT} (uid and gid {paths.ACCOUNT_ID}) if "
    "it is missing, and runs the portal."
)
# What the summary adds when the sweep's first pass found leftovers to
# remove (N-e): the run's first change, made after the confirmation.
SWEEPS = (
    "It also removes leftover temporary files of an earlier run's interrupted writes."
)
# The line around a banner, which nothing else said looks like.
RULER = "#" * 64

# What every ending says from the sweep's first removal on, or from
# acquisition's start if it made none (7.2-Q11): no longer that nothing was
# changed, since the run has changed the host (or may have: a removal
# that fails proves nothing either way), but never the portal.
PORTAL = (
    "Nothing of the portal's was changed (its units, files, state and data "
    "are as they were)."
)
# Where the run ends until later tasks give it the change (7.2 to 7.6),
# with nothing done (``NOT_YET``), or naming what the run did.
ENDS_HERE = "This installer ends here: the change itself is not written yet (#2225)."
NOT_YET = f"{ENDS_HERE} {PORTAL}"
# How many removed leftovers a message names; the install log has each.
NAMED = 20
# What is added when a lookup could not be stopped (R-PROC-19) or
# watched while the run had only looked (R-REF-12): true of the
# installer, and of that program, which is one of its lookups.
ONLY_LOOKED = (
    "Nothing was changed: the installer had only looked at this host, and "
    "the lookup this run ended on only looks too."
)

# A release's page, this and then its tag (``state.TAG`` and its version),
# which lists its installer's file: a message names the file and this
# page, never a command that downloads it (B-29).
RELEASE_PAGE = release_json.PAGE
# What the ways out say of every installer they name (B-29).
CHECK = (
    "Before running an installer, check its file against its release's "
    "SHA256SUMS, as the install guide says."
)
# The command that removes the installer's working directory (and only
# it, never across a mount), for whatever cannot be removed.
# --preserve-root=all refuses the argument itself on another filesystem
# than its parent: --one-file-system alone judges each entry by the
# argument's own device, so it would empty a filesystem mounted there.
REMOVE_WORK = f"sudo rm -rf --one-file-system --preserve-root=all {paths.WORK_DIR}"
# What a mount at the working directory's very name is told: no rm.
MOUNTED = (
    f"Something is mounted at {paths.WORK_DIR}; unmount it (sudo umount "
    f"{paths.WORK_DIR}), then run the installer again."
)
# What a leftover directory not as the installer makes it is told.
NOT_OURS = (
    f"{paths.WORK_DIR}, an earlier run's working directory, is not root's "
    "own 0700 directory: look at what it holds and remove it yourself, then "
    "run the installer again."
)
# The longest path --rollback takes: Linux's own bound (PATH_MAX).
PATH_LIMIT = 4096
# How a backup becomes one root may read: root's own copy, in a directory
# of root's alone (B-22).
COPY_BACKUP = (
    f"Make root's own copy of the backup in a directory of root's alone "
    f"(for example: {backup.MAKE_EXAMPLE} && sudo install -m 0600 -o root "
    f"-g root BACKUP {backup.EXAMPLE}) and give --rollback that copy."
)
# How a message gives the backup an unfinished rollback recorded when it
# cannot give its path exactly (``again``), and where that path is. Not
# BACKUP, which the same messages use for a backup of the reader's choice.
RECORDED = "RECORDED_BACKUP"
WHERE_RECORDED = (
    f", {RECORDED} being the backup's path, which is too long or too like a "
    f"setup code to give here: {paths.CHANGING} holds it as rollback_backup"
)
NO_REHEARSAL = (
    "There is no going back to the rehearsal it came from: --rollback goes "
    "back to a release, not to a rehearsal."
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
    """The run refuses: its message says why, and that nothing was
    changed while that is so (up to the sweep's first removal)."""


class Interim(Refusal):
    """The interim end, after acquisition: its message says what the run
    did (``Installer.changed``), so ``Installer.note`` adds no note of
    it."""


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
            Host(oneoff.check).durable(),
            dict(os.environ),
            lambda: report_stream(REPORT),
        )
    # Sync's own check of every call, and the one program a call may run
    # through a held descriptor (cosign), reach the shared host and
    # supervisor here.
    supervisor = Supervisor(Syscalls(), None, held=paths.LAYOUT.held_programs)
    return run(
        arguments, Host(oneoff.check, supervisor), supervisor, sys.argv[0], release
    )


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
        # After the trust check and nothing before it (B-1); before the
        # log, which an unsupported host is not given (B-17).
        preflight.supported(host.durable(), host.machine())
    except durable.Untrusted as refusal:
        out.say(untrusted(refusal, release))
        return 1
    except preflight.Refused as refusal:
        out.say(str(refusal))
        return 1
    installer = Installer(host, supervisor, launcher(path), terminal, errors)
    return installer.perform(options, release)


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
    DNS name (``public``). The ASCII check comes before any change to the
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
        if not given.isascii() or not public(given.lower()):
            raise Usage(
                f"--host takes the portal's public DNS name ({RULE}), such "
                f"as sync.example.org, not {output.shown(given)}."
            )
        found["host"] = given.lower()
    return found


def public(name):
    """Whether ``name``, lowercase, may be the portal's DNS name: of
    ``HOST``'s form and not a special-use name (``SPECIAL_USE``),
    judged by its last label alone, so ``test.example.org`` passes
    (N-1)."""
    return bool(HOST.fullmatch(name)) and name.rpartition(".")[2] not in SPECIAL_USE


def typed_name(answer):
    """The portal's name from ``answer``, what was typed for it at the
    terminal (None at the end of input); ``Refusal`` if it is not one
    (B-12).

    An answer may hold anything, control bytes included, so it is held
    to ``--host``'s own rule and never shown: ASCII first, as typed
    (``parse`` says why), then the spaces around it dropped (U+0020
    alone), lowercased, and a public DNS name (``public``). Anything
    else, an empty line and the end of input included, refuses the
    run, which never asks again.
    """
    typed = (answer or "").strip(" ")
    if typed.isascii() and public(typed.lower()):
        return typed.lower()
    wrong = "What was typed is not one" if typed else "None was given"
    raise Refusal(
        f"{NAME[:1].upper()}{NAME[1:]} must be a public DNS name ({RULE}), "
        f"such as sync.example.org. {wrong}. Nothing was changed. Run the "
        "installer again, or give --host NAME."
    )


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


def numbers(release):
    """A release's version as numbers (``sync-vX.Y.Z`` gives X, Y, Z), so
    releases compare as versions do: 0.10.0 is above 0.9.0 (R-REF-5)."""
    return tuple(int(part) for part in release.removeprefix(state.TAG).split("."))


def older(release, than):
    """Whether ``release`` is older than the release ``than``; never than
    a rehearsal, which is not compared with a release."""
    return than != state.REHEARSAL and numbers(release) < numbers(than)


def installer_of(release, options=""):
    """How a message names the installer of ``release`` and the
    ``options`` to give it: its file and its release's page, never a
    command that downloads it (B-29). A rehearsal has no published
    installer."""
    if release == state.REHEARSAL:
        return f"the rehearsal's own installer{options}"
    name = file_name(release.removeprefix(state.TAG))
    return f"{name}{options} ({RELEASE_PAGE}{release})"


def named(release):
    """How a message names the release at either end of a change: a
    rehearsal in words, never its literal where a release's name goes."""
    return "a rehearsal" if release == state.REHEARSAL else release


def rerun(release, options="", then=": "):
    """The words that say to run ``release``'s installer again with
    ``options``, naming it (``installer_of``) after ``then``; a
    rehearsal's own, which has no file or page to name."""
    if release == state.REHEARSAL:
        return "run the rehearsal's own installer again" + (
            f", with{options}" if options else ""
        )
    return f"run {release}'s installer again{then}{installer_of(release, options)}"


def printed(path):
    """Whether a message can give ``path`` exactly: ``output.shown``
    would not cut, escape or scrub it (nor the log's scrubbing after it).
    One it would change is never given as a path to use."""
    return output.shown(path) == path


def again(record):
    """The options, beyond its release's installer, that finish the
    unfinished change ``record`` (B-8): a rollback whose backup is not
    restored yet needs ``--rollback`` with that backup again; any other
    change needs none. A backup whose path no message can give exactly
    (``printed``) is given as ``RECORDED``, never as a different path:
    ``finish`` says where it is."""
    if "rollback_backup" not in record or record.get("restored"):
        return ""
    path = record["rollback_backup"]
    return f" --rollback {shlex.quote(path) if printed(path) else RECORDED}"


def finish(record, then=": "):
    """The words that say how to finish the unfinished change ``record``:
    its release's installer run again (``rerun``) with ``again``'s
    options, and where to find the backup when they could not give its
    path (``WHERE_RECORDED``). While Sync is held this is the one way out
    that needs no other backup (R-REF-13), so the command it gives must
    work for every path ``rollback_file`` accepts."""
    more = again(record)
    where = WHERE_RECORDED if more and not printed(record["rollback_backup"]) else ""
    return rerun(record["to_release"], more, then) + where


def ways_out(store, release):
    """The ways out while Sync is held, for whatever ended a run failing
    (R-REF-13, B-29); empty when Sync is not held.

    Built from the unfinished change's record: its release's installer
    run again (with ``--rollback`` and its backup again, ``again``), or,
    unless it is a first install or came from a rehearsal, going back to
    the release it came from with a backup, of which the snapshot taken
    before the change is one. With no record the database was not
    changed yet, and ``state.json`` and this installer's ``release``
    name the two installers that may go on, since nothing says which
    one's run placed the hold. Each of these says to check an
    installer's file against ``SHA256SUMS`` first (``CHECK``). With
    neither, nothing says which release the database is: the way is to
    ask for help (R-REF-2). It reads
    only, and never raises: a file it cannot read gives fixed words (the
    refusal of that file itself names its own ways, ``state.OwnWays``).
    """
    if not state.held(store):
        return ""
    held = (
        f"Sync is held stopped ({paths.HOLD} exists) because a change of "
        "release did not finish, and stays stopped, also across a reboot, "
        "until the change is finished or rolled back"
    )
    try:
        record = state.read_record(store)
        try:
            installed = state.read_state(store)
        except FileNotFoundError:
            installed = None
    except (state.Refused, OSError):
        return (
            f"{held}. {paths.STATE} or {paths.CHANGING} cannot be read: run "
            "the installer again, which names the ways out."
        )
    if record is not None:
        origin = record["from_release"]
        back = "."
        if origin == state.REHEARSAL:
            back = f". {NO_REHEARSAL}"
        elif origin is not None:
            back = (
                f", or go back to {origin} with a backup of the database taken "
                f"while it ran (the snapshot taken before the change, "
                f"{paths.SNAPSHOT}, is one): "
                f"{installer_of(origin, ' --rollback BACKUP')}."
            )
        return f"{held}: {finish(record, ', ')}{back} {CHECK}"
    if installed is None:
        return (
            f"{held}. Neither {paths.STATE} nor {paths.CHANGING} is there to "
            "say which release the database is: stop here and ask for help: "
            f"{state.HELP}"
        )
    if installed["release"] != release:
        # An older installer goes on only with --rollback (R-REF-5): the
        # note must not name the very run ``release_order`` refuses.
        back = " --rollback BACKUP" if older(release, installed["release"]) else ""
        return (
            f"{held}. The database was not changed yet: run the installer of "
            f"either release again, {installer_of(release, back)} or "
            f"{installer_of(installed['release'])}. {CHECK}"
        )
    return f"{held}: run this installer again, {installer_of(release)}. {CHECK}"


def unfinished(record, release):
    """Refuse (``Refusal``) unless the run of ``release``'s installer,
    without ``--rollback``, is the one that finishes the unfinished
    change ``record`` (R-REF-4, B-8).

    An earlier run began to change the database and stopped before
    ``state.json`` named the new release, so the database may belong to
    neither. The run that finishes it is the installer of the record's
    ``to_release``; for a rollback whose backup is not restored yet,
    only with ``--rollback`` again (``again``), so this run, given none,
    is refused too. The refusal names that run, and the way back to the
    release the change came from: its installer with ``--rollback`` and
    the snapshot taken before the change began (none for a first
    install, or a change from a rehearsal).
    """
    to, origin = record["to_release"], record["from_release"]
    more = again(record)
    if to == release and not more:
        return
    if "rollback_backup" in record:
        path = record["rollback_backup"]
        restoring = path if printed(path) else "the backup its record names"
        what = f"Going back from {named(origin)} to {named(to)} (restoring {restoring})"
    elif origin is None:
        what = f"The first install of {named(to)}"
    else:
        what = f"The change from {named(origin)} to {named(to)}"
    back = ""
    if origin == state.REHEARSAL:
        back = f" {NO_REHEARSAL}"
    elif origin is not None:
        snapshot = f" --rollback {paths.SNAPSHOT}"
        back = (
            f" To go back to {origin} instead, restore the snapshot taken "
            f"before it began: {installer_of(origin, snapshot)}."
        )
    raise Refusal(
        f"{what} has not finished: an earlier run stopped after it began to "
        "change the database, which may now belong to neither release. "
        f"Nothing was changed. To finish it, {finish(record)}.{back}"
    )


def rollback_during(record, release):
    """Refuse (``Refusal``) a ``--rollback`` to ``release`` while the
    change ``record`` is unfinished, unless it is an allowed one (R-REF-4,
    B-23, the bash reference's rules).

    Allowed: finishing an unfinished rollback (``release`` is the release
    that rollback goes to), going back to the release the change came
    from, or to one older than the release it goes to. Anything else
    (the target of a forward change, a release newer than it) is no
    rollback, and is refused so that what ``state.json`` will record as
    the release gone back from stays true. A first install's change has
    nothing to go back to. A rehearsal is never compared with a release,
    so no release is older than a change to one (the bash compared its
    version; the spec records the difference), and the refusal never
    names a rehearsal as a release to go back to or to be older than.
    """
    to, origin = record["to_release"], record["from_release"]
    if origin is None:
        raise Refusal(
            "--rollback goes back to an earlier release, but the unfinished "
            f"change is the first install (of {named(to)}), so there is "
            "nothing to go back to. Nothing was changed. Without --rollback, "
            f"{rerun(to)}."
        )
    if release == to and "rollback_backup" in record:
        return
    if release == origin:
        return
    if older(release, to):
        return
    came = f"{release} is not the release it came from ({origin})"
    back = f" To go back to {origin}: {installer_of(origin, ' --rollback BACKUP')}."
    if origin == state.REHEARSAL:
        came, back = "it came from a rehearsal", f" {NO_REHEARSAL}"
    than = f"{release} is not older than {to}"
    if to == state.REHEARSAL:
        than = "a rehearsal, which it goes to, is never compared with a release"
    raise Refusal(
        f"--rollback with {release} while the change from {named(origin)} to "
        f"{named(to)} is unfinished: {came}, and {than}. Nothing was changed. "
        f"To finish the change, {finish(record)}.{back}"
    )


def release_order(installed, release, rolling_back):
    """Refuse (``Refusal``) a downgrade, or a ``--rollback`` that is none,
    with no change unfinished (R-REF-5, B-23).

    ``installed`` is ``state.json``'s fields (None on a first install),
    ``rolling_back`` whether ``--rollback`` was given. An older release's
    code would run on a database the installed, newer one has changed,
    which its ``migrate`` cannot undo: the one way back is ``--rollback
    BACKUP``. An equal release is a run again, a newer one an upgrade,
    and neither takes ``--rollback``, nor does a host with no release
    installed or with a rehearsal, which is never compared with a
    release. Versions compare as numbers (``numbers``).
    """
    current = None if installed is None else installed["release"]
    if current is None or current == state.REHEARSAL:
        if not rolling_back:
            return
        found = (
            "no release is installed here"
            if current is None
            else "the portal installed here is a rehearsal, which is never "
            "compared with a release"
        )
        raise Refusal(
            "--rollback goes back from an installed release to an older one, "
            f"but {found}. Nothing was changed. Run the installer without "
            "--rollback."
        )
    downgrade = older(release, current)
    if rolling_back and not downgrade:
        raise Refusal(
            f"--rollback goes back to a release older than the installed "
            f"{current}, which {release} is not. Nothing was changed. Run the "
            "installer without --rollback."
        )
    if downgrade and not rolling_back:
        raise Refusal(
            f"{release} is older than the installed {current}, and its code "
            f"cannot run on the database {current} has changed. Nothing was "
            f"changed. To go back to {release}, give a backup of the database "
            f"taken while {release} ran (sudo {paths.HOST_COMMAND.name} backup "
            f"DIR makes one; {paths.SNAPSHOT} is one if it was taken when "
            f"{current} replaced {release}): --rollback BACKUP restores it "
            f"first. To run {current}'s installer again instead: "
            f"{installer_of(current)}."
        )


def rollback_file(store, given):
    """``--rollback``'s backup ``given``, checked before any change
    (R-REF-6's backup checks, B-22): its path and its size in bytes (for
    the disk check); ``Refusal`` says what is wrong.

    The path must be absolute and plain (no ``.``, ``..`` or empty part,
    no trailing ``/``), printable and at most ``PATH_LIMIT`` characters:
    a relative one is refused, never read against whatever directory the
    run was started in. Root reads this file, so its directory is walked
    to from ``/`` (``Durable.open_trusted``: no link, each directory
    root's and writable by no one else, R-OTH-11), as the backups
    ``backup DIR`` makes already are; otherwise another account could
    swap the file after this check, and the refusal says to copy it into
    a root-only directory. The file is opened in that directory with no
    link followed, and must be a regular file that starts with SQLite's
    header (an empty one would restore as an empty database), root's and
    writable by no one else: a file root moved there, or copied keeping
    its owner or mode, another account could still rewrite between this
    check and the restore, which reads it by its path. Whether it
    is Sync's database is the restore's own check (R-OTH-12). The
    snapshot itself passes: Sync's state directory is such a directory.
    """
    said = output.shown(given)
    root = str(paths.ROOT)
    plain = given.startswith(root) and not given.startswith(root * 2)
    plain = plain and given != root and posixpath.normpath(given) == given
    if not plain or not given.isprintable() or len(given) > PATH_LIMIT:
        raise Refusal(
            f"--rollback takes the backup's absolute, plain path (no '.' or "
            f"'..' or empty part, no control character, at most {PATH_LIMIT} "
            f"characters), not {said}: a relative path would be read against "
            "whatever directory this was started in. Nothing was changed."
        )
    path = paths.ROOT / given
    try:
        directory = store.open_trusted(path.parent)
    except durable.Untrusted as refusal:
        raise Refusal(
            f"--rollback's backup {said} is not in a directory only root can "
            f"change: {output.shown(str(refusal.component))} {refusal.why}. "
            "Root reads the backup, so every directory on the way to it must "
            "be root's and writable by no one else, with no link on the way. "
            f"Nothing was changed. {COPY_BACKUP}"
        ) from None
    try:
        try:
            fd = store.open_read_at(directory, path.name)
        except OSError as error:
            why = UNOPENED.get(error.errno, f"cannot be opened ({error.strerror})")
            raise Refusal(
                f"--rollback's backup {said} {why}: it must be a plain file, a "
                "backup of Sync's database. Nothing was changed."
            ) from None
        try:
            found = store.fstat(fd)
            header = store.read_open(fd, len(backup.HEADER))
        finally:
            store.close(fd)
    finally:
        store.close(directory)
    if found.st_uid != durable.ROOT or found.st_mode & durable.OTHERS_WRITE:
        raise Refusal(
            f"--rollback's backup {said} is user {found.st_uid}'s with mode "
            f"{found.st_mode & 0o7777:04o}: it must be root's and writable by "
            "no one else, or another account could change it after this "
            f"check. Nothing was changed. {COPY_BACKUP}"
        )
    if header != backup.HEADER:
        what = "is not an SQLite database" if found.st_size else "is empty"
        raise Refusal(
            f"--rollback's backup {said} {what}, so it is no backup of Sync's "
            "database. Nothing was changed."
        )
    return path, found.st_size


def unremoved(error):
    """Why a tree in ``/run`` could not be removed, in words: where the
    walk stopped (names read from the disk, shown bounded and plain) and
    why (``durable.NotRemoved``), or the system's reason."""
    if isinstance(error, durable.NotRemoved):
        stopped = paths.WORK_DIR.parent
        for name in error.way:
            stopped /= name  # each one name from a listing: no "/" in it
        return f"{output.shown(str(stopped))} {error.why}"
    if error.errno == errno.EPERM:
        return f"{output.reason(error)}; it may be immutable (lsattr, then chattr -i)"
    return output.reason(error)


def listed(found):
    """The paths ``found`` for a message: the first ``NAMED``, then how
    many more (the install log names each, ``Installer.sweep``)."""
    more = f" and {len(found) - NAMED} more" if len(found) > NAMED else ""
    return ", ".join(output.shown(str(path)) for path in found[:NAMED]) + more


def removals(removed):
    """The leftovers ``removed`` in words for a message: how many, and
    which (``listed``)."""
    noun = "leftover" if len(removed) == 1 else "leftovers"
    return f"{len(removed)} {noun} of interrupted writes: {listed(removed)}"


def origin_of(installed, record, target):
    """The release a ``--rollback`` to ``target`` goes back from: the
    installed one, or, while a change is unfinished, the release the
    database may now hold: the record's ``from_release`` when this run
    finishes that very rollback, else its ``to_release``
    (``rollback_during`` allows no other)."""
    if record is None:
        return installed["release"]
    if record["to_release"] == target:
        return record["from_release"]
    return record["to_release"]


def kind(installed, record, target, rollback):
    """What a run of ``target``'s installer does, in words for the
    summary and the question (lowercase, as after "Ready to"):
    ``installed`` is ``state.json``'s fields (None on a first install),
    ``record`` the unfinished change's (None if none), ``rollback``
    ``--rollback``'s checked backup (None without it). A rehearsal is
    named in words, never as a release."""
    to = named(target)
    if rollback is not None:
        origin = named(origin_of(installed, record, target))
        if restored(record, target):
            return f"finish going back from {origin} to {to}, its backup restored"
        return f"go back from {origin} to {to}, restoring a backup"
    if record is not None:
        if record["from_release"] is None:
            return f"finish the unfinished first install of Sync {to}"
        origin = named(record["from_release"])
        return f"finish the unfinished change from {origin} to {to}"
    if installed is None:
        return f"install Sync {to} for the first time"
    current = installed["release"]
    if current == target:
        return f"install Sync {to} again"
    if current == state.REHEARSAL:
        return f"replace a rehearsal with Sync {to}"
    return f"upgrade Sync from {current} to {to}"


def restored(record, target):
    """Whether this run finishes the unfinished rollback ``record`` to
    ``target`` whose backup an earlier run already restored: ``again``
    then asks for no backup, and none is restored again."""
    return (
        record is not None
        and record["to_release"] == target
        and bool(record.get("restored"))
    )


def banner(installed, record, target, backup_path):
    """A ``--rollback``'s banner, its lines (the bash's, B-14): what it
    goes back from and to, and that the database is replaced by the
    backup ``backup_path``, while the database as it is now is kept: as
    the snapshot first, or, with a change unfinished, by the snapshot
    taken before it began. When an earlier run already restored the
    backup (``restored``), it says that this run only finishes."""
    kept = f"the database as it is now is kept as {paths.SNAPSHOT} first"
    if record is not None:
        kept = (
            f"the snapshot {paths.SNAPSHOT}, taken before the unfinished "
            "change began, is kept"
        )
    going = (
        f"ROLLBACK: going back from {named(origin_of(installed, record, target))} "
        f"to {named(target)}."
    )
    text = (
        f"{going} The database is replaced by the backup "
        f"{output.shown(str(backup_path))} ({kept})."
    )
    if restored(record, target):
        text = (
            f"{going} An earlier run already restored its backup, so this run "
            "restores none and finishes going back."
        )
    return [RULER, f"# {text}", RULER]


class Installer(flow.Run):
    """One installer's run (``flow.Run``): the locks it holds, the
    release it installs, and what its checks found."""

    REFUSALS = (Refusal, preflight.Refused, packages.Refused, release_json.Refused)
    REFUSALS += (*flow.Run.REFUSALS, state.Refused)

    # The release this run installs (``sync-vX.Y.Z``), once ``go`` has
    # it, and ``--rollback``'s backup once checked: its path and size.
    target = rollback_backup = None
    # Whether the state directory has passed its check
    # (``preflight.trusted_paths``): until then nothing in it is read.
    proved = False
    # Whether the run has only looked so far, as every step does up to
    # the first removal the sweep tries, or acquisition's start, which
    # clears it: ``note`` then no longer says nothing changed.
    looking = True
    # The leftovers the sweep removed, in order (``sweep``), and what
    # acquisition did, each in words (``changed``).
    removed = ()
    did = ()
    # Whether an apt-get call was stopped before its end (``apt_run``).
    stopped_apt = False
    # The working directory (``work``): its parent's descriptor and its
    # own, and its device and inode as made; then ``release.json``'s
    # fields, for the verification and pulls (7.2d on).
    work_at = work_fd = work_made = published = None

    def __init__(self, host, supervisor, launcher, terminal=None, errors=None):
        """A run of Sync's installer: ``flow.Run`` over Sync's layout."""
        super().__init__(paths.LAYOUT, host, supervisor, launcher, terminal, errors)

    def go(self, options, version):
        """Take the locks and check the host (the module's steps 4 to
        14), then (for now) end, nothing changed; later tasks add the
        rest of the checks and the change before that end."""
        self.target = f"{state.TAG}{version}"
        self.step = "taking the locks"
        self.held = self.locks.for_installer()
        self.step = "checking the installer's own directories"
        preflight.trusted_paths(self.store, paths.STATE_DIR)
        self.proved = True
        # The rest: the state directory, the first, has just passed.
        preflight.trusted_paths(self.store, *paths.OWN_DIRS[1:])
        self.step = "reading the host's state"
        installed, record = self.read_state()
        self.check_one_offs()
        self.step = "checking the release against the host's"
        given = options.get("rollback")
        self.rollback_backup = self.check_change(installed, record, given)
        preflight.systemd(self.store)
        preflight.wait_for_jobs(self.plain_run, self.supervisor, self.say)
        preflight.account(self.plain_run)
        preflight.subordinate(self.store)
        preflight.ports(self.plain_run, self.host.sockets)
        chosen = self.rollback_backup
        preflight.disk(
            self.store,
            read=self.host.swaps,
            exists=lambda image: self.look(oneoff.image_exists, image),
            say=self.say,
            podman=self.podman(),
            installed=installed,
            record=record,
            target=self.target,
            backup=None if chosen is None else chosen[1],
        )
        # Last, and after every check that needs no answer: only the
        # name's own resolution can refuse once it is typed.
        name = self.name(options, installed)
        preflight.resolves(self.plain_run, name)
        # The sweep's first pass, which only looks: before the summary,
        # so that it says whether the sweep removes anything (N-e).
        regular, other = self.leftovers()
        self.step = "asking for the confirmation"
        self.confirm(options, installed, record, name, sweeps=bool(regular))
        # A job queued while the question waited (R-PROC-20), refused
        # with no wait; with --yes too, which asked nothing.
        self.step = "looking at systemd's jobs again"
        preflight.jobs_again(self.plain_run)
        self.sweep(regular, other)
        self.acquire()
        self.fetch_release(installed, record)
        self.cosign()
        raise Interim(f"{ENDS_HERE} {self.changed()}")

    def fetch_release(self, installed, record):
        """``release.json`` (step 19, task 7.2c2): the working directory
        made (``work``), the file downloaded and checked
        (``release.fetched``), then its Sync image compared, by release,
        with what the host has for this one (``release.compare``: the
        record's ``to_image``, ``state.json``'s ``sync_image``). Its
        download is no change, so it adds nothing to ``did``."""
        self.work()
        self.step = f"downloading {release_json.NAME}"
        version = self.target.removeprefix(state.TAG)
        fields = release_json.fetched(self.plain_run, self.store, self.work_fd, version)
        release_json.compare(fields["sync_image"], self.target, installed, record)
        self.published = fields

    def cosign(self):
        """cosign (step 20, task 7.2d2, ``release.install_cosign``), for
        this machine: each change it makes is added to ``did`` as it is
        made (``done``), the directory, then cosign once renamed."""
        self.step = "checking cosign"
        release_json.install_cosign(
            self.plain_run,
            self.store,
            self.host.machine(),
            self.say,
            self.record,
            self.done,
        )

    def done(self, *changes, replace=False):
        """Add ``changes``, each a change the run made, to ``did``: the
        one way the run records one. With ``replace``, in place of the
        last (a step tried, now done)."""
        self.did = (*(self.did[:-1] if replace else self.did), *changes)

    def work(self):
        """Make the working directory (R-PROC-11), ``paths.WORK_DIR``, in
        ``/run`` (walked to from ``/``, ``Durable.open_trusted``):
        whatever an earlier run killed outright left at its name removed
        first, by that name alone (``Durable.remove_tree_at``), and the
        removal written to the install log, a trace of that run (no
        change of this run's portal, so not in ``did``); then a fresh
        directory made, root's 0700, its descriptor and its device and
        inode kept for cleanup (``remove_work``). A ``/run`` the walk
        refuses refuses in the walk's words; a leftover that cannot be
        removed, or a directory that cannot be made, refuses naming the
        command that removes what is there."""
        self.step = "making the installer's working directory"
        where, name = paths.WORK_DIR, paths.WORK_DIR.name
        try:
            self.work_at = self.store.open_trusted(where.parent)
        except durable.Untrusted as refusal:
            # The walk's own words: it names / or /run, paths of ours.
            raise Refusal(
                f"The installer's working directory {where} cannot be made: "
                f"{refusal.component} {refusal.why}."
            ) from None
        try:
            self.leftover()
            gone = self.store.remove_tree_at(self.work_at, name)
        except (durable.NotRemoved, OSError) as error:
            raise Refusal(
                f"{where}, an earlier run's working directory, could not be "
                f"removed: {unremoved(error)}. Remove it ({REMOVE_WORK}), then "
                "run the installer again."
            ) from None
        if gone:
            self.record(f"Removed {where}, which an earlier run killed outright left.")
        try:
            self.work_fd = self.store.make_dir_at(self.work_at, name, 0o700, 0, 0)
        except OSError as error:
            raise Refusal(
                f"{where} could not be made ({output.reason(error)}). Remove "
                f"whatever is there ({REMOVE_WORK}), then run the installer again."
            ) from None
        made = self.store.fstat(self.work_fd)
        self.work_made = (made.st_dev, made.st_ino)

    def leftover(self):
        """Refuse a directory at the working directory's name that the
        walk is not to remove: one on another filesystem, a mount at the
        name itself, which is told to unmount it (``MOUNTED``: no ``rm``,
        which would empty that filesystem); and one that is not root's
        own 0700 directory, as ``work`` makes it (``NOT_OURS``: another
        account able to write in it could rename what it likes into it
        while root empties it). Anything else there is the walk's."""
        try:
            found = self.store.stat_at(self.work_at, paths.WORK_DIR.name)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(found.st_mode):
            return
        if found.st_dev != self.store.fstat(self.work_at).st_dev:
            raise Refusal(MOUNTED)
        if (found.st_uid, found.st_gid, stat.S_IMODE(found.st_mode)) != (0, 0, 0o700):
            raise Refusal(NOT_OURS)

    def cleanup_steps(self):
        """Cleanup's steps: the working directory's removal, then the
        locks (``flow.Run``'s)."""
        return [self.remove_work, *super().cleanup_steps()]

    def remove_work(self):
        """Cleanup's removal of the working directory (R-PROC-11), by its
        exact name, while its own descriptor stays open (so its inode
        cannot be reused), and only as the walk proves, on the very
        descriptors it opens, that it is the one ``work`` made (its
        device and inode, ``remove_tree_at``'s ``expected``). Without
        that identity (its ``fstat`` failed) nothing is removed: the
        directory is left, and said. Then both descriptors are closed: a
        close that fails is cleanup's own failure, never said as a
        removal's."""
        at, fd, self.work_at, self.work_fd = self.work_at, self.work_fd, None, None
        if at is None:
            return
        try:
            if fd is not None and self.work_made is None:
                # Made, but its identity never read: never removed blind.
                self.say(
                    f"Ownership of {paths.WORK_DIR} could not be established, "
                    "so it was left."
                )
            elif fd is not None:
                self.remove_made(at)
        finally:
            try:
                if fd is not None:
                    self.store.close(fd)
            finally:
                self.store.close(at)

    def remove_made(self, at):
        """Remove the working directory this run made, in ``/run`` open at
        ``at``: anything else at its name is left, and said; nothing there
        is said, since this run did not remove it; a removal that fails
        is said, naming the command that removes it (the next run removes
        it too)."""
        where = paths.WORK_DIR
        try:
            gone = self.store.remove_tree_at(at, where.name, expected=self.work_made)
        except (durable.NotRemoved, OSError) as error:
            if isinstance(error, durable.Replaced) and len(error.way) == 1:
                self.say(f"Left {where} as it is: it is not the one this run made.")
            else:
                self.say(
                    f"Could not remove {where} ({unremoved(error)}): the next "
                    f"run removes it, or {REMOVE_WORK}."
                )
            return
        if not gone:
            self.say(f"{where} was gone already: this run did not remove it.")

    def acquire(self):
        """Acquisition (task 7.2b on), after the sweep: ``looking`` is
        cleared first, so every ending from here says that nothing of the
        portal's was changed and names what the run did (``note``,
        7.2-Q11). Then apt, first (7.2-Q12): the packages dpkg says are
        missing (``packages.missing``, a lookup, unheld) installed with
        ``apt-get update`` and ``install``, each held (7.2-Q10) and
        stopped at once by a signal (7.2-Q9); dpkg asked again, so that
        a package apt left not installed refuses
        (``packages.all_installed``); then apt's cache emptied
        (``packages.clean``, 7.2-Q8). With none missing, apt is not run.
        The 7.2-Q labels are the spec's, in the installer's acquisition.

        Once update has run, every ending names it, and from the
        install's start apt's part too, so the administrator knows apt may
        have changed the host: as tried, then, once dpkg says every
        package is installed, as done. ``clean`` runs
        under ``held_run`` itself, never ``apt_run``: it runs no dpkg, so
        its stop needs no dpkg hint."""
        self.looking = False
        self.step = "looking up the packages Sync needs"
        needed = packages.missing(self.plain_run)
        if not needed:
            return
        named = ", ".join(needed)
        self.say(f"Installing with apt: {named}.")
        packages.apt(self.apt_run, self.supervisor, self.say, "update")
        self.done("updated apt's package lists", f"tried to install with apt: {named}")
        packages.apt(self.apt_run, self.supervisor, self.say, "install", needed)
        self.step = "looking up the packages Sync needs again"
        packages.all_installed(self.plain_run)
        self.done(f"installed with apt: {named}", replace=True)
        packages.clean(self.held_run, self.supervisor, self.say)

    def apt_run(self, call):
        """Run an apt-get call held (7.2-Q10). Whatever ends it once its child
        has started (the supervisor records each child it spawns), an
        interrupt, a call that would not end or could not be watched, or
        anything unexpected the supervisor stopped it for (PS-R-015), is
        noted (``stopped_apt``), so that the note says how to finish
        dpkg's work (``packages.STOPPED``, 7.2-Q9). A signal already pending
        stops the call before its child starts, and a pause between tries
        has none: neither is noted."""
        started = len(self.supervisor.children)
        try:
            return self.held_run(call)
        except Exception:
            if len(self.supervisor.children) > started:
                self.stopped_apt = True
            raise

    def changed(self):
        """What every ending says once the run has changed the host
        (7.2-Q11): that nothing of the portal's was, then what the run did:
        the leftovers the sweep removed (``removals``) and acquisition's
        steps (``did``)."""
        done = [f"removed {removals(self.removed)}"] if self.removed else []
        done += self.did
        before = f" Before this, the installer {'; and '.join(done)}." if done else ""
        return PORTAL + before

    def leftovers(self):
        """The sweep's first pass (``state.leftovers``, R-DUR-26, B-24),
        before the summary and while the run has only looked: every
        directory of ``paths``' table listed and each leftover looked
        at, returned as the regular ones and the rest. If any of that
        fails, or a directory is not one the run's trust check covered
        (``state.Unswept``, S-1), the run refuses, naming the path, and
        nothing was changed."""
        self.step = "looking for leftovers of interrupted writes"
        try:
            return state.leftovers(self.store)
        except state.Unlisted as unlisted:
            raise Refusal(
                f"{output.shown(str(unlisted.path))} cannot be looked at "
                f"({output.reason(unlisted.error)}), so the leftovers of "
                "interrupted writes cannot all be found. Nothing was changed."
            ) from None
        except state.Unswept as unswept:
            raise Refusal(
                f"{unswept.directory} holds a file the tools write atomically "
                "but is not one of the directories the installer checks "
                "first, so its leftovers are not swept. Nothing was changed. "
                "This is the installer's own fault: report it."
            ) from None

    def sweep(self, regular, other):
        """Remove the leftovers of atomic writes a power cut left
        (R-DUR-26, B-24), the run's first change: ``regular``, what the
        first pass (``leftovers``) found, after the confirmation.

        Anything at a leftover's name that is no regular file, ``other``,
        is left as it is, and said (Q10). Then each regular one is removed
        through ``durable``'s checked removal, noted in the install log
        as it goes and kept in ``removed``; one that is no longer a
        regular file by then is left and said too, and one gone already
        is said and passed over. Before each removal, and after the
        last, an interrupt that came meanwhile ends the run
        (``supervisor.check``, R-PROC-2); ``looking`` is cleared just
        after the first check, before the first removal tried. "Nothing
        was changed" holds up to the first removal the sweep makes: a
        removal that fails refuses, naming the file and why, and never
        says it (Q11), since one before it may have been made; ``note``
        names those, and that nothing of the portal's was changed
        (``changed``), as every ending from then on does.
        """
        if other:
            self.say(
                f"Left as they are, since only a regular file is removed: "
                f"{listed(other)}, each at the name of an interrupted write's "
                "leftover."
            )
            for path in other:
                self.record(f"Left {output.shown(str(path))} as it is.")
        if not regular:
            return
        self.step = "removing leftovers of interrupted writes"
        self.removed = []
        for leftover in regular:
            self.supervisor.check()
            # From the first removal tried, only ``removed`` says whether
            # anything was changed (R-REF-12).
            self.looking = False
            said = output.shown(str(leftover))
            try:
                if not self.store.remove_leftover(leftover):
                    self.say(f"Left {said} as it is: it is no longer a regular file.")
                    continue
            except FileNotFoundError:
                # Gone since the first pass, as a leftover gone by its
                # look there is (state.leftovers): nothing to remove.
                self.say(f"{said} was gone already: nothing to remove.")
                continue
            except OSError as error:
                raise Refusal(
                    f"{said}, the leftover of an interrupted write, could not "
                    f"be removed ({output.reason(error)}). Put that right, then "
                    "run the installer again."
                ) from None
            self.removed.append(leftover)
            self.record(f"Removed {said}, the leftover of an interrupted write.")
        self.supervisor.check()

    def confirm(self, options, installed, record, name, sweeps=False):
        """Say what this run will do, then ask the administrator to
        confirm it, unless ``--yes`` was given (R-REF-15, B-14); refuse
        (``Refusal``) unless only ``y`` or ``yes`` is answered.

        Said first, through ``say`` (the terminal and the log): for
        ``--rollback``, its banner (``banner``); then the summary: what
        kind of run this is (``kind``) for which name, and that the
        portal moves when ``--host`` differs from the installed name;
        then the host's changes (``HOST_CHANGES``), and, if ``sweeps``,
        that the sweep removes leftovers (``SWEEPS``). There is no test or
        rehearsal banner: the published installer has no such mode
        (R-OTH-21). The question (``Installer.ask``) is one short line,
        since it may be all the terminal shows: the kind, the release and
        the name, both names when the portal moves, and where the list of
        changes is, above it and in the install log (standard output may
        be a file); never the backup's path, which may be long or odd. An
        answer confirms only if it is ASCII (checked first, as typed) and,
        the spaces (U+0020) around it dropped and lowercased, ``y`` or
        ``yes``; anything else, the end of input included, refuses, the
        answer never echoed.
        """
        doing = kind(installed, record, self.target, self.rollback_backup)
        old = None if installed is None else installed["host"]
        where = f"for the portal at {name}"
        if old is not None and old != name:
            # Whole: state.json's host is held to state.HOSTNAME (DNS
            # characters, at most 253), which output.shown would cut.
            where = f"moving the portal from {old} to {name}"
        lines = [f"Ready to {doing}, {where}.", HOST_CHANGES]
        if sweeps:
            lines.append(SWEEPS)
        if self.rollback_backup is not None:
            lines[:0] = banner(installed, record, self.target, self.rollback_backup[0])
        self.say("\n".join(lines))
        if options.get("yes"):
            self.record(NOT_ASKED)
            return
        question = (
            f"{doing[:1].upper()}{doing[1:]}, {where}, making the changes "
            f"listed above (they are also in {paths.INSTALL_LOG})? [y/N] "
        )
        answer = self.ask(CONFIRMATION, question, GIVE_YES) or ""
        if not (answer.isascii() and answer.strip(" ").lower() in YES):
            raise Refusal(NOT_CONFIRMED)

    def name(self, options, installed):
        """The portal's DNS name (B-12): ``--host``'s, already checked
        (``parse``); else the one ``installed`` (``state.json``'s
        fields) has, so a run again keeps it; else, on a first install,
        asked for at the terminal, once (``typed_name``).

        ``state.json`` takes names ``--host`` does not (``localhost``,
        an address): an installed one of those refuses, saying to give
        ``--host NAME``, rather than be kept unseen. ``--yes`` asks
        nothing, so on a first install it needs ``--host``, and
        refuses before any question. A ``--host`` other than the
        installed name is taken: the portal moves, which the
        confirmation says (7.1e2b).
        """
        given = options.get("host")
        if given is not None:
            return given
        if installed is not None:
            kept = installed["host"]
            if public(kept):
                return kept
            raise Refusal(
                f"The installed portal's name, {output.shown(kept)}, is not a "
                f"public DNS name ({RULE}), so this installer does not keep "
                "it. Nothing was changed. Give the portal's name: --host NAME."
            )
        if options.get("yes"):
            raise Refusal(
                f"--yes asks nothing, and on a first install {NAME} would be "
                "asked for. Nothing was changed. Give it: --host NAME."
            )
        return typed_name(self.ask(NAME, NAME_QUESTION, GIVE_NAME))

    def note(self, ending):
        """The ways out, added to whatever ended the run failing while
        Sync is held (R-REF-13, B-29): only under the locks (before them
        another run may be changing the state this reads), and never to
        a ``state.OwnWays``: a refusal of ``state.json`` or the record
        itself, lost or damaged, names its own ways, and the note would
        be built from the very file that is refused. Any other
        ``state.Refused`` (a directory at the hold's name) gets it. Nor
        before the state directory is proved one only root can change
        (``proved``, B-18): the hold and the record would be read from a
        directory another account may have written.

        Before them, for a lookup that would not die or could not be
        watched (``Unfinished``, ``Unwatched``): the supervisor says
        only that, so this adds that nothing was changed, while that is
        so (``looking``, R-REF-12). Once it is not, whatever ended the
        run (a refusal, an interrupt) gets that nothing of the portal's
        was changed and what the run did (``changed``, 7.2-Q11), but for
        the interim end, which says it itself; and, after an apt-get call
        was stopped, how to finish dpkg's work (``packages.STOPPED``,
        7.2-Q9)."""
        unended = isinstance(ending, (Unfinished, Unwatched))
        parts = [ONLY_LOOKED if unended and self.looking else ""]
        if not self.looking and not isinstance(ending, Interim):
            parts.append(self.changed())
        if self.stopped_apt:
            parts.append(packages.STOPPED)
        if self.proved and not isinstance(ending, state.OwnWays):
            parts.append(ways_out(self.store, self.target))
        return " ".join(part for part in parts if part)

    def ask(self, what, text, instead):
        """Ask the question ``text`` at the terminal and return the
        answer, one line, or None at the end of input (``Host.answer``,
        B-13, B-14); ``what`` names it in messages.

        The one place the installer asks anything. The install log
        records that the question was asked, and its text, before it is
        (the host writes it to the terminal itself); never the answer,
        which no caller may say or log as it was typed. No terminal to
        ask at, no answer within the limit, or an answer too long or
        not UTF-8 each refuses the run in the host's own words, which
        hold nothing of the answer, adding that nothing was changed
        (every question comes before any change, R-REF-12, R-REF-15)
        and ``instead``, the option that needs no answer. It is never
        asked again. An interrupt goes on as it is. A question the
        terminal took only at a later try is logged with how many.
        """
        self.step = f"asking for {what}"
        self.record(f"Asking at the terminal for {what}: {text}")
        try:
            return self.host.answer(what, text, record=self.record)
        except (NoTerminal, Unanswered, BadAnswer) as unasked:
            why = str(unasked)
            # The supervisor's refusals of a terminal start small and
            # end unstopped, as a host command's are said.
            why = why[:1].upper() + why[1:] + ("" if why.endswith(".") else ".")
            raise Refusal(f"{why} Nothing was changed. {instead}") from None

    def podman(self):
        """Whether Podman is installed: anything at its path. Without it
        (a first install, which installs it later) it has no container
        or volume to find, so no lookup is run."""
        return state.present(self.store, paths.PODMAN)

    def look(self, lookup, *arguments):
        """A lookup of Podman's, unheld, before any change (``oneoff``'s,
        given a run): one whose answer is not a documented one refuses,
        saying what Podman said, and that nothing was changed (R-REF-10,
        R-REF-12)."""
        try:
            return lookup(self.plain_run, *arguments)
        except oneoff.OneOffError as error:
            raise Refusal(f"{error} Nothing was changed.") from None

    def read_state(self):
        """``state.json``'s fields (None on a host with no installation)
        and the unfinished change's record (None if there is none), each
        refused if damaged (R-REF-1, R-REF-3).

        With ``state.json`` missing, and only then, the installer's own
        marks of an installation count (R-REF-2): Sync's units
        (B-7), and its data volume, by its directory where Podman keeps
        volumes and, when Podman is installed, by ``podman volume
        exists``, either one counting (B-5: the directory is there before
        Podman is and on a host whose Podman was removed; Podman's answer
        covers storage kept elsewhere). Podman is asked only when
        nothing else has settled it: not when a mark that is a path, or a
        damaged record, already refuses the run (R-REF-2's words, never
        a failed lookup's), and not beside a first install's record
        while Sync is held, where ``state.installed_state`` counts no
        mark (B-6). Beside one not held it is asked, as with no record:
        a volume there means that first install finished. So a
        damaged record never asks Podman: if the volume is known only
        to Podman, the refusal is the damaged record's, and the volume
        is caught on the next run, once the record is moved aside. The
        run is refused either way.
        """
        store = self.store
        volume = oneoff.DATA_VOLUME
        marks = [*state.installed_units(store), paths.VOLUMES_DIR / volume]
        installed = state.installed_state(store, marks)
        record = state.read_record(store)
        # A record here is a first install's: any other was refused.
        settled = record is not None and state.held(store)
        asked = installed is None and not settled and self.podman()
        if asked and self.look(oneoff.volume_exists, volume):
            # Refused, as any other mark is (R-REF-2).
            state.installed_state(store, marks, [f"the volume {volume}"])
        return installed, record

    def check_one_offs(self):
        """The one-offs' first look (R-LCK-12): refuse while any exists.

        This run holds the deployment lock exclusively, so no host
        command runs: a one-off found now is one a killed run left, which
        nothing will remove and which may still write the database or
        the keyring. Each is named with its removal, by its exact name.
        The second look, just before the database is first changed, is
        7.4's.
        """
        if not self.podman():
            return
        left = self.look(oneoff.listing)
        if left:
            listed = ", ".join(output.shown(name) for name in left)
            removals = "; ".join(
                f"sudo podman rm --force {output.shown(name)}" for name in left
            )
            raise Refusal(
                f"One-off containers of Sync's still exist ({listed}). No host "
                "command runs now, so nothing will remove them, and they may "
                "still be writing the database or the keyring. Nothing was "
                f"changed. Remove each, then run the installer again: {removals}"
            )

    def check_change(self, installed, record, rollback):
        """Refuse unless this release may be installed over what the host
        holds (R-REF-4, R-REF-5), and return ``--rollback``'s backup,
        checked (``rollback_file``), or None without ``--rollback``.

        With a change unfinished, the record decides (``unfinished``, or
        ``rollback_during`` for a ``--rollback``); the run it lets
        through finishes that change or restores a backup, so the
        release order is not compared. Otherwise ``state.json``'s release
        does (``release_order``).
        """
        if record is None:
            release_order(installed, self.target, rollback is not None)
        elif rollback is None:
            unfinished(record, self.target)
        else:
            rollback_during(record, self.target)
        if rollback is None:
            return None
        return rollback_file(self.store, rollback)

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
    return flow.held_call(arguments, syscalls, store, INHERITED, flow_holds, PROGRAMS)


def flow_holds(argv, store):
    """Whether ``argv``, a program and its arguments, is exactly a call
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
    are never one (B-4). In 7.2b: apt-get's update, install and clean,
    exactly as ``packages.apt_call`` writes them (``packages.holds``).
    Later tasks add theirs here: systemctl, with its program, the
    extraction container's, and the ``create-key``, ``migrate`` and
    ``collectstatic`` one-offs.
    """
    if argv[0] == str(paths.APT_GET):
        return packages.holds(argv)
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
