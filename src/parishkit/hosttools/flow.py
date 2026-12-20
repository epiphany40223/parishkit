"""What every tool's run shares: its skeleton, and its holder mode's check.

The host command (``command``) and the installer (``installer``) each
run as one ``Run``, over a host and a supervisor they are given, so tier
L drives both against the fake host:

1. The supervisor's counting handlers go in before anything starts
   (R-PROC-8), and the install log is opened (``Durable.open_log``):
   every message goes to it too, and those it fails to take are said
   again on standard error once cleanup has ended, saying the log is
   incomplete, with the exit status unchanged (PS-R-014). A log that
   cannot be opened makes every message one it failed to take
   (``Unopened``). A run that changes nothing (``--check-host``) opens
   none (``Unlogged``, ``Run.open_log``).
2. The tool's own flow (``Run.go``), which takes its locks and says what
   it does through ``Run.say``.
3. Whatever ends the flow is said: a refusal (``Run.REFUSALS``, which
   each tool extends with its own) in its own words, an interrupt with
   its signal, and anything unexpected naming the step it stopped
   (``Run.step``); a call that could not be watched, or a group that
   would not empty, the supervisor has said already. To any of these a
   tool may add a note of its own (``Run.failed``, ``Run.note``: the
   installer's ways out while Sync is held), which is then said also
   where the supervisor has spoken. Each ends the run
   with status 1, or 128 plus the signal, as ``Supervisor.exit_status``
   decides.
4. Cleanup, every step tried (R-PROC-9, ``Run.cleanup_steps``, the
   locks last), then the log's lost lines said again, then the log
   closed; one that cannot be closed is said on standard error, the
   status unchanged.

Holder mode (``hold``): a tool started with ``locks.HOLD`` arguments is
a lock holder for one call (5.5). Anyone who may run the tool may give
it such arguments, as root, so before it starts anything it proves, with
``held_call``, that it holds the locks its tool's spawn gives a holder
(``locks.check_inherited``), that its program is one the tool's holder
mode names (each tool's own ``PROGRAMS``), and that the call is exactly
one its flow holds (the tool's ``holds``);
anything else is refused on standard error, as a usage mistake, with
nothing run.
"""

from . import locks, output
from .durable import NotReopened
from .layout import ROOT, Layout
from .supervise import Interrupted, NoTerminal, Unfinished, Unwatched

# A holder mode's refusal, and a usage mistake's, status: Sync's tools'
# (the updater's is EX_USAGE, ``updater.USAGE_STATUS``).
USAGE_STATUS = 2
# The update log's rotation (Proposed, HT-R-030; ``Run.rotate``): at the
# start of a run that holds its product's locks, a log of this many bytes
# or more becomes NAME.1, and this many earlier files are kept. A timer
# run with nothing to do logs a few events, under 2 KiB, so at one every
# 15 minutes a file holds about three weeks and the files some three to
# four months, in about 20 MiB plus one run's events (rotation happens
# only at a run's start, so NAME may pass the cap by one run).
LOG_CAP = 4 << 20
LOG_KEPT = 4


def _why(error):
    """What an error says, bounded: an ``OSError`` in the system's words
    (``output.reason``), any other in its own, or its type's name."""
    if isinstance(error, OSError):
        return output.reason(error)
    return output.shown(str(error) or type(error).__name__)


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


class Unlogged:
    """The log of a run that writes none (``platforms.CheckHost``, which
    changes nothing, HT-R-036): it takes every line and keeps none, so
    its messages reach the terminal alone."""

    def __call__(self, line):
        """Keep nothing."""

    def close(self):
        """Nothing to close."""


class Run:
    """One run of a tool: its product's layout, host, supervisor, store,
    output and launcher, the locks it holds, and the step it is on.

    ``layout`` is the product's (``layout.Layout``): the log's path and
    name and the locks' files are its, never this module's. ``launcher``
    is the argument list that starts this tool's zipapp as a lock holder
    (``locks.Locks.held``). ``terminal`` and ``errors`` are standard
    output and error unless a test gives others. A tool subclasses it,
    giving its layout, ``go`` (its flow), its own refusals (``REFUSALS``)
    and, if it has more to clean up than its locks, ``cleanup_steps``.
    """

    # The refusals a run says in their own words, ending it with status 1:
    # those of the shared modules. A product's tool adds its own (Sync's
    # adds its state's, ``state.Refused``).
    REFUSALS = (locks.LockRefused, NoTerminal)

    def __init__(self, layout, host, supervisor, launcher, terminal=None, errors=None):
        # A run without its product's layout would have no log or locks
        # of its own to open: refused here, before anything is touched.
        if not isinstance(layout, Layout):
            raise TypeError("a run needs its product's layout (layout.Layout)")
        self.layout = layout
        self.host = host
        self.supervisor = supervisor
        self.launcher = launcher
        self.terminal = terminal
        self.errors = errors
        # The locks this run holds, taken by ``go`` and let go at cleanup.
        self.held = ()
        # What the run is doing, for the message if it fails unexpectedly:
        # each call's own name once it runs one.
        self.step = "starting"
        self.store = self.log = self.out = self.locks = None

    def start(self):
        """Prepare the supervisor (its handlers before anything starts,
        R-PROC-8), open the tool's log, and make the run's output and
        locks; the supervisor reports through the output from then on."""
        self.supervisor.prepare()
        # A signal ends a bounded copy (a backup's) between its chunks.
        self.store = self.host.durable(self.supervisor.check)
        self.log = self.open_log()
        self.out = self.output()
        self.supervisor.report = self.out.say
        self.locks = locks.Locks(
            self.store, self.supervisor, self.say, self.layout.locks
        )

    def output(self):
        """The run's output, over its log once that is open: plain lines,
        unless a tool says otherwise (the updater's are JSON events)."""
        return output.Output(
            self.host.now,
            self.log,
            terminal=self.terminal,
            errors=self.errors,
            log_name=self.layout.log_name,
            secrets=self.layout.secrets,
        )

    def open_log(self):
        """Open the tool's log (``Durable.open_log``), or, if it cannot be
        opened, ``Unopened``; a tool that writes no log says otherwise
        (``Unlogged``)."""
        try:
            return self.store.open_log(
                self.layout.log, self.layout.product, self.layout.log_label
            )
        except OSError as error:
            return Unopened(error)

    def perform(self, *arguments):
        """Start the run, run its flow (``go``) with ``arguments``, say
        whatever ended it, and clean up; return the exit status."""
        self.start()
        status = 1
        try:
            status = self.go(*arguments)
        except self.REFUSALS as refusal:
            self.failed(str(refusal), refusal)
        except Interrupted as interrupt:
            self.failed(
                f"Stopped by signal {interrupt.signum}; cleaning up.", interrupt
            )
        except (Unwatched, Unfinished) as ending:
            # The supervisor has said what; the status is 1.
            self.failed("", ending)
        except Exception as error:
            # Anything else (a program that could not be started, its output
            # file that could not be made or read back) is said, naming the
            # step it stopped, so it reaches the install log; cleanup and the
            # repeat below still run, and the status is 1.
            self.failed(f"Stopped: {self.step} failed ({error}).", error)
        finally:
            for _, error in self.supervisor.cleanup(self.cleanup_steps()):
                self.say(f"A step of the cleanup failed: {error}")
            self.out.repeat(self.supervisor.report_failures)
            try:
                self.log.close()
            except OSError as error:
                # Lines written before may be lost with it (PS-R-014): said
                # on standard error, the status unchanged.
                self.out.unclosed(error)
        return self.supervisor.exit_status(status)

    def go(self, *arguments):
        """The tool's flow; return its exit status."""
        raise NotImplementedError

    def failed(self, text, ending):
        """Say what ended the flow failing (``ending``, the exception) and,
        in the same message, what the tool adds to every failure
        (``note``); with neither, nothing is said."""
        said = " ".join(part for part in (text, self.note(ending)) if part)
        if said:
            self.say(said)

    def note(self, ending):
        """What a tool adds to whatever ended its run failing: nothing,
        unless a tool says otherwise (the installer, while Sync is held,
        names the ways out, R-REF-13)."""
        return ""

    def cleanup_steps(self):
        """Cleanup's steps, in order (R-PROC-9): the locks last."""
        return [self.release]

    def say(self, text):
        """Say a message; one the log fails to take is kept, as the
        supervisor keeps its own, to be said again after cleanup."""
        try:
            self.out.say(text)
        except Exception as error:
            self.supervisor.report_failures.append((text, error))

    def record(self, text):
        """Write a message to the install log alone, kept as ``say``
        keeps one the log fails to take."""
        try:
            self.out.record(text)
        except Exception as error:
            self.supervisor.report_failures.append((text, error))

    def rotate(self):
        """Rotate the run's log once it holds ``LOG_CAP`` bytes, keeping
        ``LOG_KEPT`` earlier files (``durable.Durable.rotate_log``), and
        say what happened (``said_of_log``). Every run that writes the
        update log calls it once it holds its product's intent and
        deployment locks, which keep any other such run from rotating the
        same log at the same time: the updater's engine, and each of the
        update tool's modes that write the log (HT-R-030).

        This run's lines before the rotation are in the earlier file. A
        log another run rotated since this one opened it is not rotated
        again: the run writes on to the log now at the name. A log that
        could not be opened is left alone, and any failure is said, the
        run writing on to the file it has, wherever that now is."""
        if isinstance(self.log, Unopened):
            return
        layout = self.layout
        label, name = layout.log_label, layout.log
        try:
            fresh, rotated = self.store.rotate_log(
                self.log, name, layout.product, label, LOG_CAP, LOG_KEPT
            ) or (None, False)
        except NotReopened as error:
            why = _why(error.error)
            if error.rotated:
                said = (
                    f"The {label} was rotated to {name}.1, but a new one could "
                    f"not be opened at {name} ({why}): this run writes on to "
                    f"{name}.1."
                )
            else:
                said = (
                    f"The {label} was rotated by another run since this one "
                    f"opened it, and the new one at {name} could not be opened "
                    f"({why}): this run writes on to its earlier file."
                )
            self.said_of_log(said)
            return
        except Exception as error:
            self.said_of_log(f"The {label} was not rotated: {_why(error)}.")
            return
        if fresh is None:
            return
        earlier, self.log = self.log, fresh
        self.out.use_log(fresh)
        if rotated:
            said = f"The {label} was rotated: its earlier lines are in {name}.1."
        else:
            said = (
                f"The {label} was rotated by another run since this one opened "
                f"it: this run's earlier lines are in an earlier file, and it "
                f"writes on to {name}."
            )
        try:
            earlier.close()
        except OSError as error:
            said += f" That file could not be closed ({_why(error)})."
        self.said_of_log(said)

    def said_of_log(self, text):
        """Say what ``rotate`` did: a message, unless a tool says
        otherwise (the updater's engine logs it as its own event)."""
        self.say(text)

    def plain_run(self, call):
        """Run a call unheld (a lookup), as the step in hand."""
        self.step = call.what
        return self.host.run(call)

    def held_run(self, call):
        """Run a call, as the step in hand, under a lock holder that keeps
        the locks ``holder_keeps`` names (R-LCK-8)."""
        self.step = call.what
        kept = self.holder_keeps()
        return self.host.run(self.locks.held(call, self.launcher, *kept))

    def holder_keeps(self):
        """The locks a held call's holder keeps: all this run holds,
        unless a tool says otherwise."""
        return self.held

    def release(self):
        """Cleanup's last step: let the locks go (a holder still running
        keeps its own copies until it ends)."""
        self.locks.release(*self.held)
        self.held = ()


def hold(
    whose,
    check,
    arguments,
    syscalls,
    store,
    environment,
    stream,
    errors=None,
    refused=USAGE_STATUS,
    *,
    secrets,
):
    """Run a lock holder for the call ``arguments`` name, once ``check``
    (the tool's ``held_call``) passes; return its exit status.

    A refusal is said on standard error (``errors`` in a test), starting
    with ``whose`` (whose use holder mode is for), starting nothing, and
    the status is ``refused``, the tool's usage mistake's (Sync's tools'
    ``USAGE_STATUS``; the updater's is its own, ``updater.USAGE_STATUS``):
    ``hold`` is no command for an administrator. Otherwise the holder's
    messages go to the stream ``stream()`` opens (the tool's standard
    error, at ``syscalls.REPORT``), never to its own standard output or
    error; it is opened only once the checks pass, since a holder mode
    started other than by its tool may have nothing at ``REPORT``. Both
    are scrubbed of the product's ``secrets`` (its ``Layout.secrets``).
    """
    try:
        call = check(arguments, syscalls, store)
    except (locks.NotHeld, ValueError) as refusal:
        output.Output(None, errors=errors, secrets=secrets).error(
            f"{whose}, and refuses: {refusal}. Nothing was run."
        )
        return refused
    report = output.Output(None, terminal=stream(), secrets=secrets).say
    return locks.Holder(syscalls, report, environment).run(call)


def held_call(arguments, syscalls, store, inherited, holds, programs):
    """The call a holder mode's ``arguments`` name, once it is proved one
    its tool's flow holds; raise ``locks.NotHeld``, or ``ValueError``,
    naming the first check that fails.

    In this order: the locks it inherited (``inherited``, as
    ``locks.check_inherited`` reads it: the defence, since ``sudo``
    passes no descriptor on, so a caller who may run only the tool cannot
    start a holder mode that passes); the arguments, a holder's; the
    program, exactly one of ``programs`` (the absolute paths the tool's
    flow holds calls of: the host command's Podman alone, the
    installer's apt-get too); and the call, exactly one the flow holds
    (``holds(argv, store)``, the tool's own). The last two are defence in
    depth: even if the first were passed, a holder mode runs nothing but
    what its tool itself runs.
    """
    locks.check_inherited(syscalls, store, inherited)
    call = locks.holder_call(arguments)
    if call.argv[0] not in [str(program) for program in programs]:
        named = " or ".join(str(program) for program in programs)
        named = named or "a program it holds"  # none: a module with no hooks
        raise ValueError(f"{output.shown(call.argv[0])} is not {named}")
    if not holds(call.argv, store):
        # The program by its name alone: its path was just proved.
        name = (ROOT / call.argv[0]).name
        rest = " ".join(call.argv[1:])
        raise ValueError(f"{name} {output.shown(rest)} is not a call the flow holds")
    return call
