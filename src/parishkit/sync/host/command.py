"""The host command, ``/usr/local/sbin/parishkit-sync``: its entry point.

``sudo parishkit-sync COMMAND [ARGS...]`` runs one of Sync's commands
(``setup``, ``recover``, the key commands, ``migrate``, and ``backup
DIR``: ``COMMANDS``, and no other) beside the portal, in a hardened
one-off container of the installed image (the deployment spec's
Installer, The host command). ``backup DIR`` has its own flow
(``backup``): its one-off writes an online copy of the database into a
working directory in DIR, which root checks, copies into a file of its
own and publishes by a link (the host-tooling spec's Backup and
restore).
This module is the zipapp's entry point: ``main`` is what ``runtime``
launches, and the only place the real machine (``host.Host``,
``syscalls.Syscalls``) is built. Everything else is ``run``'s flow,
over a host and a supervisor it is given, so tier L drives it against
the fake host.

The flow, one host command at a time:

1. The supervisor's counting handlers go in before anything starts
   (R-PROC-8), and the install log is opened: every message goes to it
   too, and those it fails to take are said again on standard error once
   cleanup has ended, saying the log is incomplete, with the exit status
   unchanged (PS-R-014).
2. The locks (R-LCK-5, R-LCK-16): the host-command lock, then a probe of
   the intent lock and the deployment lock shared; any held refuses at
   once, a second host command naming the first.
3. The state checks, once the locks are held, so the installer cannot
   change them meanwhile: a restart pending or Sync held refuses, telling
   the administrator to run the installer again (R-REF-11); then
   ``state.json``, read as the installer reads it (R-REF-1, R-REF-2).
4. The one-offs (R-LCK-12, R-LCK-16): while any exists, the run refuses,
   saying it is a leftover of a host command killed outright (one at a
   time, so none other runs) and how to remove it. Then this run's own
   name, refused if a container has it already (R-OTH-1).
5. The command, in its one-off, under a lock holder that keeps both locks
   (R-LCK-8, R-LCK-9): the key commands that read a prompt as terminal
   calls; the rest with their output passed on to the terminal once they
   end, never to the log (R-OTH-3). Its status is the run's. ``backup``
   walks to DIR and makes its working directory first, and publishes
   the copy after (``backup.Backup``).
6. Cleanup, every step tried (R-PROC-9): a one-off whose client ended any
   way but cleanly is removed by its exact name, held too, and a removal
   that fails is said, naming it (R-PROC-10); one whose start Podman
   refused because a container has its name already is not removed, as
   that container is another's (R-OTH-1); a backup's working directory
   is removed once its one-off is gone, unless it keeps the copy; then
   the locks go. A call that could not be watched (``Unwatched``) ends
   the run with status 1; an interrupt with 128 plus its signal; a group
   that would not empty with 1 (R-PROC-19). Anything else that goes
   wrong (a program that cannot be started, its output file that cannot
   be made or read) is said, naming the step it stopped (``Job.step``),
   and ends the run with status 1; cleanup and the repeat of the log's
   lost lines still run.
   An install log that cannot be closed is said on standard error, and
   the status stays as it was.

The holder mode (5.5): ``hold`` arguments run ``locks.Holder`` with the
environment ``main`` reads, its messages written to ``syscalls.REPORT``,
the tool's standard error, never to the call's output. Anyone who may
run the host command may give it ``hold`` arguments, as root, so before
it starts anything (``held_call``) it proves it was started by a host
command's spawn: it holds, through descriptors 3 and 4, the deployment
lock shared and the host-command lock exclusively (``INHERITED``,
``locks.check_inherited``), which ``sudo`` never passes on; and its
program must be exactly a call the flow holds (``flow_holds``): a
one-off's ``run`` as ``command_call`` writes it, or a backup's as
``backup.backup_call`` writes it, of the installed image, or the ``rm
--force`` of a one-off by its name. Anything else is refused
on standard error, as a usage mistake, with nothing run.
"""

import os
import posixpath
import sys

from . import backup, locks, oneoff, output, paths, state
from .host import Host, report_stream, standard_descriptors
from .supervise import Interrupted, NoTerminal, Supervisor, Unfinished, Unwatched
from .syscalls import HELD as FIRST_LOCK
from .syscalls import REPORT, Syscalls

TOOL = "parishkit-sync"

# The Sync commands the host command runs, as the deployment spec's The
# host command lists them, and no other: it runs as root, so a name not
# here (Sync's serve or restore, say) is refused as a usage mistake before
# anything reaches Sync, as a defence in depth. backup has its own flow
# and its own one-off (``backup.backup_call``); the others' one-offs are
# ``command_call``'s (``RUNS``).
# COMMANDS stays a plain literal: Sync's CLI tests read it from this
# source with ast.literal_eval.
COMMANDS = (
    "setup",
    "recover",
    "create-key",
    "rotate-key",
    "delete-key",
    "migrate",
    "backup",
)
# Its own literal, not COMMANDS' last entry, so a command added after it
# cannot become the backup (a test checks it is in COMMANDS).
BACKUP = "backup"
RUNS = tuple(command for command in COMMANDS if command != BACKUP)
USAGE = (
    f"usage: sudo {TOOL} COMMAND [ARGS...]\n"
    f"       sudo {TOOL} backup DIR\n"
    f"Runs one of Sync's commands ({', '.join(COMMANDS)}) beside the "
    "portal. Give the command first, then its own options; Sync's --help "
    "after a command shows them. backup DIR writes an online copy of the "
    "database to a new file in DIR, an absolute path to a directory of "
    f"backups alone (root:root, mode 0700, such as {backup.EXAMPLE}) under "
    "directories that are root's and writable by no one else; the copy "
    "holds no master key."
)
USAGE_STATUS = 2

# The key commands: only these mount the keyring read-write (R-OTH-4).
# create-key needs no network; the two that ask the administrator to
# confirm read the terminal (terminal calls, R-PROC-7).
KEY_COMMANDS = frozenset({"create-key", "rotate-key", "delete-key"})
OFFLINE = frozenset({"create-key"})
PROMPTING = frozenset({"rotate-key", "delete-key"})

# A command's limit: the prompting ones wait for the administrator.
LIMIT = 1800.0

# What a host command's lock holder inherits from the tool's spawn
# (``locks.Locks.held``, R-LCK-8, R-LCK-16), as ``locks.check_inherited``
# proves it: the deployment lock, shared, at ``syscalls.HELD``, and the
# host-command lock, exclusive, just above.
INHERITED = (
    (FIRST_LOCK, paths.DEPLOYMENT_LOCK, False),
    (FIRST_LOCK + 1, paths.COMMAND_LOCK, True),
)

PENDING = (
    "An install or update has not finished: a restart of Sync is still "
    "pending, so nothing was run. Run the installer again, then this."
)
HELD = (
    f"An install or update has not finished: Sync is held stopped "
    f"({paths.HOLD}), so nothing was run. Run the installer again, then this."
)
NOT_INSTALLED = (
    "Sync is not installed on this host, so nothing was run. Run the installer first."
)


class Refusal(Exception):
    """The run refuses: its message says why; nothing was run."""


def main(release):
    """The zipapp's entry point; return the exit status.

    Standard input, output and error are made sure of first, before
    anything opens a file. Arguments starting with ``locks.HOLD`` make
    this a lock holder; any others are a host command's.
    """
    standard_descriptors()
    arguments = sys.argv[1:]
    if arguments[:1] == [locks.HOLD]:
        # The environment is read here, and only here: it is the one the
        # tool built for the held program (R-PROC-21).
        return hold(
            arguments,
            Syscalls(),
            Host().durable(),
            dict(os.environ),
            lambda: report_stream(REPORT),
        )
    supervisor = Supervisor(Syscalls(), None)
    return run(arguments, Host(supervisor), supervisor, launcher(sys.argv[0]), release)


def launcher(zipapp):
    """The arguments that start this zipapp again, as a lock holder: the
    host's own Python, isolated (``-I``: the holder's environment is its
    program's, and none of it may change how the holder starts) and
    without site (``-S``), as the zipapp's first line runs it.

    ``zipapp`` is ``sys.argv[0]``, which ``main`` reads at start-up: the
    path the kernel ran through the zipapp's first line, and the archive
    Python imports this package from. No environment variable reaches it
    (Python runs isolated, ``-I``). It is resolved here, once, to an
    absolute path with no link in it, so neither a relative path (read
    against a directory that may change) nor a link (which may be pointed
    elsewhere later) decides which file the holder runs: it is the file
    this run started from. Replacing that file needs root, as the
    installed one is root's in root's directories.
    """
    return (str(paths.PYTHON), "-IS", posixpath.realpath(zipapp))


def hold(arguments, syscalls, store, environment, stream, errors=None):
    """Run a lock holder for the call ``arguments`` name, once hold mode's
    checks pass (``held_call``); return its exit status.

    A refusal is said on standard error (``errors`` in a test), starting
    nothing, and the status is ``USAGE_STATUS``: ``hold`` is no command
    for an administrator. Otherwise the holder's messages go to the
    stream ``stream()`` opens (the tool's standard error, at
    ``syscalls.REPORT``), never to its own standard output or error; it
    is opened only once the checks pass, since a holder mode started
    other than by its tool may have nothing at ``REPORT``.
    """
    try:
        call = held_call(arguments, syscalls, store)
    except (locks.NotHeld, ValueError) as refusal:
        output.Output(None, errors=errors).error(
            f"{TOOL} {locks.HOLD} is for the host command's own use, and "
            f"refuses: {refusal}. Nothing was run."
        )
        return USAGE_STATUS
    report = output.Output(None, terminal=stream()).say
    return locks.Holder(syscalls, report, environment).run(call)


def held_call(arguments, syscalls, store):
    """The call a holder mode's ``arguments`` name, once it is proved one a
    host command's flow holds; raise ``locks.NotHeld``, or ``ValueError``,
    naming the first check that fails.

    In this order: the locks it inherited (``INHERITED``: the defence,
    since ``sudo`` passes no descriptor on, so a caller who may run only
    this command cannot start a holder mode that passes); the arguments,
    a holder's; the program, ``paths.PODMAN``; and the call, exactly one
    the flow holds (``flow_holds``). The last two are defence in depth:
    even if the first were passed, a holder mode runs nothing but what a
    host command itself runs, one of ``COMMANDS`` in a hardened one-off
    of the installed image, or the removal of a one-off.
    """
    locks.check_inherited(syscalls, store, INHERITED)
    call = locks.holder_call(arguments)
    if call.argv[0] != str(paths.PODMAN):
        raise ValueError(f"{output.shown(call.argv[0])} is not {paths.PODMAN}")
    if not flow_holds(call.argv, store):
        podman = " ".join(call.argv[1:])
        raise ValueError(f"podman {output.shown(podman)} is not a call the flow holds")
    return call


def flow_holds(argv, store):
    """Whether ``argv``, Podman's program and arguments, is exactly a call
    a host command's flow holds; ``ValueError`` if ``state.json`` cannot
    be read for a ``run``.

    The removal must be ``oneoff.removal``'s for a one-off's name. A
    ``run`` must start with what ``command_call``, the flow's own
    builder, writes for the one-off it names, the installed image and one
    of ``RUNS``, with nothing after it but Sync's own arguments,
    which go to Sync inside the one-off, never to Podman. So the
    accepted shape cannot drift from the one the flow writes: the name a
    one-off's, ``oneoff.run_call``'s required and hardening flags in its
    order, Sync's network (``none`` for ``create-key``), Sync's mounts
    (the keyring read-write only for a key command), ``--interactive
    --tty`` together and only for a prompting command, no other option,
    and the image ``state.json``'s ``sync_image``, by digest.

    Or a backup's ``run`` must be exactly what ``backup.backup_call``
    writes for the one-off it names, the installed image and the working
    directory it mounts at ``paths.IMAGE_BACKUP``, with nothing after it:
    no network, no keyring, Sync's ``backup`` of the fixed path, and the
    working directory an absolute, plain path named for that one-off
    (``backup.work_name``) and, on the host (``store``), a backup's
    working directory: in a dedicated backup directory walked to from
    ``/``, the image's user's, 0700 (``backup.work_problem``). The
    installer's restore (``backup.restore_call``) is never one.
    """
    podman = tuple(argv[1:])
    if podman[:2] == ("rm", "--force") and len(podman) == 3:
        return oneoff.is_name(podman[2]) and argv == oneoff.removal(podman[2]).argv
    if podman[:1] != ("run",) or "--name" not in podman[:-1]:
        return False
    one_off = podman[podman.index("--name") + 1]
    if not oneoff.is_name(one_off):
        return False
    image = installed_image(store)
    if any(
        argv[: len(built)] == built
        for built in (command_call(TOOL, one_off, image, c, ()).argv for c in RUNS)
    ):
        return True
    try:
        built = backup.backup_call(
            TOOL, one_off, image, backup.mounted_work(podman), store
        )
    except ValueError:
        return False
    return argv == built.argv


def installed_image(store):
    """The installed image, ``state.json``'s ``sync_image``, read as the
    flow reads it (``state.read_state``: a read, which changes nothing;
    holder mode has proved it holds the deployment lock, so no installer
    changes it meanwhile); ``ValueError`` if it cannot be read."""
    try:
        return state.read_state(store)["sync_image"]
    except (FileNotFoundError, state.Refused):
        raise ValueError(
            f"{paths.STATE} cannot be read for the installed image"
        ) from None


def parse(arguments):
    """The command and its arguments, or None for a usage mistake: no
    command, one not in ``COMMANDS``, an empty argument, or a ``backup``
    given anything but one absolute path (its arguments are the host's,
    never passed on to Sync)."""
    if not arguments or arguments[0] not in COMMANDS:
        return None
    if not all(arguments):
        return None
    if arguments[0] == BACKUP and (
        len(arguments) != 2 or not arguments[1].startswith(str(paths.ROOT))
    ):
        return None
    return arguments[0], tuple(arguments[1:])


def run(arguments, host, supervisor, launcher, release="", terminal=None, errors=None):
    """Run one host command over ``host`` and a supervisor not yet
    prepared; return the exit status.

    ``launcher`` starts this zipapp as a lock holder. ``terminal`` and
    ``errors`` are standard output and error unless a test gives others.
    """
    out = output.Output(host.now, terminal=terminal, errors=errors)
    parsed = parse(arguments)
    if parsed is None:
        if arguments in (["-h"], ["--help"], [BACKUP, "-h"], [BACKUP, "--help"]):
            out.say(f"{USAGE}\n({TOOL} {release})")
            return 0
        if arguments and arguments[0] not in COMMANDS and arguments[0][:1] != "-":
            out.say(f"{TOOL} does not run {output.shown(arguments[0])}.")
        if arguments[:1] == [BACKUP]:
            out.say(
                f"{TOOL} backup takes one argument: an absolute path to a directory."
            )
        out.say(f"{USAGE}\n({TOOL} {release})")
        return USAGE_STATUS
    supervisor.prepare()
    # A signal ends a bounded copy (the backup's) between its chunks.
    store = host.durable(supervisor.check)
    try:
        log = store.open_log(paths.INSTALL_LOG)
    except OSError as error:
        log = Unopened(error)
    out = output.Output(host.now, log, terminal=terminal, errors=errors)
    supervisor.report = out.say
    job = Job(host, supervisor, store, out, launcher)
    status = 1
    try:
        status = job.go(*parsed)
    except (
        Refusal,
        locks.LockRefused,
        state.Refused,
        oneoff.OneOffError,
        backup.BackupError,
        NoTerminal,
    ) as refusal:
        job.say(str(refusal))
    except Interrupted as interrupt:
        job.say(f"Stopped by signal {interrupt.signum}; cleaning up.")
    except (Unwatched, Unfinished):
        pass  # the supervisor has said what; the status is 1
    except Exception as error:
        # Anything else (a program that could not be started, its output
        # file that could not be made or read back) is said, naming the
        # step it stopped, so it reaches the install log; cleanup and the
        # repeat below still run, and the status is 1.
        job.say(f"Stopped: {job.step} failed ({error}).")
    finally:
        for _, error in supervisor.cleanup([job.remove, job.tidy, job.release]):
            job.say(f"A step of the cleanup failed: {error}")
        out.repeat(supervisor.report_failures)
        try:
            log.close()
        except OSError as error:
            # Lines written before may be lost with it (PS-R-014): said on
            # standard error, the status unchanged.
            out.unclosed(error)
    return supervisor.exit_status(status)


class Unopened:
    """The install log when it could not be opened: every line it is given
    fails with the error the open gave, so each message is said again at
    the end, as one the log failed to take."""

    def __init__(self, error):
        self.error = error

    def __call__(self, line):
        raise self.error

    def close(self):
        """Nothing to close."""


class Job:
    """One host command's run: its host, supervisor, store, output and
    launcher, the locks it holds, and its one-off while that may exist."""

    def __init__(self, host, supervisor, store, out, launcher):
        self.host = host
        self.supervisor = supervisor
        self.store = store
        self.out = out
        self.launcher = launcher
        self.locks = locks.Locks(store, supervisor, self.say)
        self.held = ()
        # What the run is doing, for the message if it fails unexpectedly:
        # each call's own name once it runs one.
        self.step = "starting"
        # The one-off's name from just before it starts until it is known
        # gone: until then it counts as running (R-PROC-10).
        self.one_off = None
        # A backup's working directory and copy (``backup.Backup``).
        self.saving = None

    def say(self, text):
        """Say a message; one the log fails to take is kept, as the
        supervisor keeps its own, to be said again after cleanup."""
        try:
            self.out.say(text)
        except Exception as error:
            self.supervisor.report_failures.append((text, error))

    def plain_run(self, call):
        """Run a call unheld (a lookup), as the step in hand."""
        self.step = call.what
        return self.host.run(call)

    def held_run(self, call):
        """Run a call, as the step in hand, under a lock holder that keeps
        both locks (R-LCK-8, R-LCK-16)."""
        self.step = call.what
        return self.host.run(self.locks.held(call, self.launcher, *self.held))

    def go(self, command, arguments):
        """Take the locks, check the host, and run the command in its
        one-off; return the command's status."""
        what = f"{TOOL} {command}"
        self.step = "taking the locks"
        self.held = self.locks.for_command(what)
        self.step = "reading the host's state"
        if state.read_pending(self.store):
            raise Refusal(PENDING)
        if state.held(self.store):
            raise Refusal(HELD)
        installed = state.installed_state(self.store)
        if installed is None:
            raise Refusal(NOT_INSTALLED)
        left = oneoff.listing(self.plain_run)
        if left:
            raise Refusal(leftovers(left))
        one_off = oneoff.name(self.host.pid(), self.host.token())
        if oneoff.exists(self.plain_run, one_off):
            raise Refusal(
                f"A container named {one_off} exists already, which this "
                "command did not make; nothing was run, and it is left as it is."
            )
        image = installed["sync_image"]
        if command == BACKUP:
            return self.run_backup(what, one_off, image, arguments[0])
        call = command_call(what, one_off, image, command, arguments)
        self.one_off = one_off
        try:
            result = self.held_run(call)
        except NoTerminal:
            # A prompting command without the tool's terminal (run over ssh
            # without -t, or from cron) is refused by the spawn, before its
            # holder or Podman starts (R-PROC-7), so no container was made:
            # nothing for cleanup to remove. The one-off counts as running
            # only once its start may have begun (R-PROC-10), and a held
            # "podman rm --force" of a name that never existed would only
            # be one more call to say nothing.
            self.one_off = None
            raise
        return self.ended(result, one_off)

    def ended(self, result, one_off):
        """A one-off's status, once its call has ended: its output passed on
        to the terminal, 1 if it was stopped (at its limit or for its
        output), else Sync's, 128 plus a signal that ended it; it counts as
        gone after a clean end (``--rm``), or when Podman refused its start
        because the name was taken meanwhile (R-OTH-1)."""
        if result.output:
            self.out.relay(result.output)
        ended = result.ended
        if ended.timed_out or ended.overflowed:
            return 1
        if ended.status == 0:
            # A clean end: --rm has removed it.
            self.one_off = None
        elif oneoff.name_taken(result, one_off):
            # Podman refused the start because a container took the name
            # after the check above: this run made no container, and that
            # one is another's, never removed (R-OTH-1). A terminal call's
            # output was the terminal's, so for one this cannot show, and
            # cleanup removes by name as after any other end.
            self.one_off = None
            self.say(
                f"A container named {one_off} appeared after this command "
                "looked for one, which this command did not make; nothing was "
                "run, and it is left as it is."
            )
        return ended.status if ended.status >= 0 else 128 - ended.status

    def run_backup(self, what, one_off, image, directory):
        """``backup DIR``'s flow (``backup.Backup``): walk to DIR and make
        the working directory, check it again, run Sync's backup into it
        in a held one-off, then publish the copy and say where, with the
        keys it needs; return the run's status."""
        stamp = output.stamp(self.host.now())
        self.step = "making the backup's working directory"
        self.saving = backup.Backup(self.store, self.say, directory)
        work = self.saving.prepare(one_off)
        self.saving.recheck()
        try:
            call = backup.backup_call(what, one_off, image, work, self.store)
        except ValueError as error:
            raise backup.BackupError(f"{error}; nothing was backed up.") from None
        self.one_off = one_off
        status = self.ended(self.held_run(call), one_off)
        if status != 0:
            self.say(f"The backup failed (status {status}); no backup was made.")
            return status
        self.step = "publishing the backup"
        name = self.saving.publish(stamp)
        published = output.shown(str(self.saving.directory / name))
        self.say(
            f"Backed up the database to {published} (owner root, mode 0600). "
            "It holds no master key: every key in the keyring, retired ones "
            "too, must be in the parish password manager, or the backup's "
            "credentials cannot be read."
        )
        ids = backup.key_ids(self.store)
        if not ids:
            self.say(
                f"WARNING: the keyring {paths.KEYRING} holds no key, or cannot "
                "be read, so the backup's credentials cannot be read with any "
                "key from it. Find the keys before relying on this backup."
            )
            return 1
        self.say(f"The keys, by ID: {', '.join(output.shown(i) for i in ids)}")
        return 0

    def tidy(self):
        """Cleanup's middle step: a backup's working directory, removed once
        its one-off is gone, unless it keeps the copy (``Backup.tidy``)."""
        if self.saving is not None:
            self.saving.tidy(self.one_off is None)

    def remove(self):
        """Cleanup's first step: remove the one-off by its exact name if
        it may still exist, saying so, naming it, if that fails
        (R-PROC-10). The locks are still held, so the removal is too."""
        if self.one_off is None:
            return
        try:
            oneoff.remove(self.held_run, self.one_off)
        except Exception as error:
            self.say(
                f"The one-off container {self.one_off} could not be removed "
                f"({error}); it may still be running. Remove it by hand: "
                f"sudo podman rm --force {self.one_off}"
            )
            return
        self.one_off = None

    def release(self):
        """Cleanup's last step: let the locks go (a holder still running
        keeps its own copies until it ends)."""
        self.locks.release(*self.held)
        self.held = ()


def command_call(what, one_off, image, command, arguments, limit=LIMIT):
    """The call that runs Sync's ``command`` with ``arguments`` in the
    one-off ``one_off`` of ``image`` (``oneoff.run_call``), with its
    options (``options``) and the keyring named to Sync; a terminal call
    for a prompting command. The flow's only builder of a one-off's run
    but a backup's (``backup.backup_call``, which this refuses, so no
    caller's path reaches Sync's backup), and the shape hold mode accepts
    (``flow_holds``)."""
    if command not in RUNS:
        raise ValueError(f"{what}: {command!r} is not a command run so")
    return oneoff.run_call(
        what,
        one_off,
        image,
        options(command),
        ("--keyring-dir", str(paths.KEYRING), command, *arguments),
        limit,
        terminal=command in PROMPTING,
    )


def options(command):
    """A command's one-off options: its network and mounts (R-OTH-4), and
    a terminal for one that reads a prompt."""
    network = "none" if command in OFFLINE else oneoff.NETWORK
    found = ("--network", network, *oneoff.mounts(command in KEY_COMMANDS))
    if command in PROMPTING:
        found = ("--interactive", "--tty", *found)
    return found


def leftovers(names):
    """The refusal while one-offs exist (R-LCK-16): only one host command
    runs at a time, and a killed one's held call keeps the locks until it
    ends, so any found now is a leftover; each is named with its removal."""
    listed = ", ".join(output.shown(name) for name in names)
    removals = "; ".join(f"sudo podman rm --force {output.shown(n)}" for n in names)
    return (
        f"A one-off container that a host command killed outright left behind "
        f"is still there ({listed}); it may still be running that command, "
        f"so nothing was run. Remove it, then run this again: {removals}"
    )
