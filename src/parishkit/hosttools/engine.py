"""The shared updater's engine: one run of the host-tooling spec's stages
("A run"), calling a product's hooks (HT-R-034; their contract is
``hooks``, HT-R-035).

The engine owns what no hook may do: the locks (the server-wide one
first, then the product's intent and deployment locks, HT-R-018, or the
three a hand-off passed on, ``handoff``), ``state.json``, the
``changing`` record (written before ``barrier_on``, HT-R-046), the update
log (one JSON line per event, ``output.Events``, HT-R-030) and the status
file (HT-R-031), all through ``statefiles``. Each run ends in one outcome:

- *none:* the target already runs;
- *refused:* nothing changed (a defect of the module, found before any
  lock is taken, HT-R-039; another run; a damaged or unfinished record;
  a check of stage 3);
- *deferred:* the site busy (``busy``, or ``barrier_on`` failing), or
  another product's run holding the server, from the timer; the barrier
  undone (``barrier_off``) and the record removed;
- *abandoned:* ``quiesce`` or ``backup`` failing (or a coarse hook
  covering them saying so), undone as a deferral is;
- *failed:* past the point of no return (``change`` and after):
  ``rollback``, then ``barrier_off``, and the release marked failed in
  ``state.json`` (HT-R-032); with no rollback, or one that fails, or any
  failure while undoing, the ``changing`` record is marked failed and
  kept, the site held for a person. A call that could not be stopped
  (``Unfinished``) may still act, so it ends the run held, with no
  other hook that changes the host;
- *done:* the new release recorded (HT-R-019), then the record removed.
  Past a healthy ``resume`` nothing rolls back: a ``state.json`` that
  cannot be written holds the site for a person, and a record that
  cannot be removed is logged.

Stage 3 is in phases (``records``, ``decide``, ``room``, ``pull``,
``checks``) so that slice 11's hand-off goes in after the product's
image is pulled (HT-R-048). Every hook and every check of the core logs
one event; a signal (``flow.Run`` says it) or a kill leaves the records
as they are: the ``changing`` record names the stage reached, and the
change is recorded as begun (``migrations`` "partial") before ``change``
is called. Only a signal past the point of no return marks that record
failed (``interrupted``). The end event, the status file and ``notify``
are reached on every other way out.

The target is resolved inside the run, once it holds the locks and has
read the records (``resolve``): a run put off at the server-wide lock
fetches nothing. A run given a ``timer.Timing`` (the timer's, or
``--now``) reads the update policy and keeps its copy once it holds the
locks, decides before it fetches anything, and looks again after the
first ``busy``, just before the ``changing`` record and ``barrier_on``;
``timer``'s docstring says where.

Left to later slices of #3216: resolving and verifying the target (the
engine is given a ``releases`` object that makes itself ready, names the
target, names the running release from its digest, fetches the target's
images and compares schema fingerprints), the extra locks, the link
and HTTPS checks (HT-R-041, HT-R-027), the next run's handling of a
``changing`` or ``handoff`` record (here each is a refusal that changes
nothing), the hand-off's sending side and cosign, and notices retried.

The update log is rotated under the locks, once it holds
``flow.LOG_CAP`` bytes, ``flow.LOG_KEPT`` earlier files kept
(``flow.Run.rotate``, HT-R-030): the lines this run wrote before go with
the earlier file, never lost.
"""

import dataclasses
import json

from . import flow, handoff, locks, records, statefiles
from .durable import Untrusted
from .hooks import (
    ABANDONED,
    BEFORE_CHANGE,
    DEFERRED,
    DONE,
    FAILED,
    HOOKS,
    NOTHING,
    REFUSED,
    REPORTED,
    SHORT,
    Context,
    Failure,
    HookFailed,
    Notice,
    Release,
    Unchanged,
    accepts,
    defects,
)
from .layout import SERVER_LOCK
from .output import Events, reason, shown, timestamp
from .supervise import Interrupted, Unfinished
from .timer import NotYet

# Exit statuses (Proposed, "A run"): 75 is EX_TEMPFAIL, which the timer's
# unit counts as success (SuccessExitStatus=75), so a deferral is retried
# without marking the unit failed, while a caller of --now sees it.
STATUS = {NOTHING: 0, DONE: 0, DEFERRED: 75, REFUSED: 1, ABANDONED: 1, FAILED: 2}
# An interrupted run's outcome, in the log and the status file only (the
# exit status is the signal's).
INTERRUPTED = "interrupted"
# How long --now waits, in seconds, for another run to let the server go;
# a timer run defers at once (Proposed, HT-R-018).
SERVER_WAIT = 5.0
# What ``hook`` returns for a hook left out or covered, when the caller
# must tell that from a hook that returned nothing.
NONE = object()


def _copied(value):
    """A copy of JSON data a hook may change freely, the engine's own
    left as it is."""
    return json.loads(json.dumps(value))


def _why(error):
    """What an error says, bounded: an ``OSError`` in the system's words
    (``reason``), any other in its own, or its type's name."""
    if isinstance(error, OSError):
        return reason(error)
    return shown(str(error) or type(error).__name__)


class Ending(Exception):
    """What ends a run: its outcome, its plain message, the step, and for
    a refusal the spec has notified (HT-R-020's disk, HT-R-033's
    backstop, HT-R-042's schema, HT-R-046's held record, and *Proposed,
    #3574*, ``preflight``'s) its ``cause``."""

    def __init__(self, outcome, message, step=None, cause=None):
        super().__init__(message)
        self.outcome = outcome
        self.message = message
        self.step = step
        self.cause = cause


@dataclasses.dataclass(frozen=True)
class Wanted:
    """The release an update run is to, not yet resolved: ``tag``, or the
    eligible release for None. The run resolves it under the locks
    (``Update.resolve``); a run given a ``hooks.Release`` instead (a
    test, or a hand-off's already resolved target) resolves nothing."""

    tag: object = None


class Stuck(Exception):
    """A hook's call that could not be stopped (``supervise.Unfinished``,
    R-PROC-19): it may still act, so the run stops at once."""

    def __init__(self, name, error):
        super().__init__(str(error))
        self.name = name


class Update(flow.Run):
    """One update run of ``module`` (``hooks.Module``) to a target
    (``go``: a ``Wanted`` tag, resolved under the locks, or a
    ``hooks.Release``). ``releases`` is given this run once its records
    are read (``begin``, for what it downloads into and its calls, held
    by ``held_call``) and undoes that at cleanup (``end``); it names the
    running release from its image digest (``identify``, a
    ``hooks.Release``), names the target (``resolve(tag, running)``, the
    eligible release for a tag of None), verifies and pulls the target's
    images (``fetch``) and compares a schema fingerprint with a release's
    (``check_schema``); each raises an exception saying what is wrong, and
    may return words to log in place of "checked" (a comparison it did
    not make). ``updater`` is this updater's
    identity (its release and sha256); ``now`` says the run is a hand-run
    ``--now``, which waits briefly for the server-wide lock instead of
    deferring; ``timing`` is the update policy in the run
    (``timer.Timing``: the timer's decisions, or what ``--now`` skips),
    or None for a run that reads no policy; ``options`` are
    ``flow.Run``'s ``terminal`` and ``errors``."""

    def __init__(
        self,
        module,
        host,
        supervisor,
        launcher,
        releases,
        run_id,
        updater,
        now=False,
        timing=None,
        **options,
    ):
        super().__init__(module.layout, host, supervisor, launcher, **options)
        self.module, self.files, self.releases = module, module.files, releases
        self.run_id, self.updater, self.now = run_id, updater, now
        # ``resolved``: whether the resolution succeeded (the release list
        # fetched and verified, whatever it found), the status file's last
        # successful check (HT-R-031, *Proposed, #3574*).
        self.timing, self.resolved = timing, False
        # ``changing`` is the record's fields once written; ``saved`` is
        # backup's output and ``made`` change's report.
        self.target = self.running = self.state = self.changing = None
        self.deadline = self.saved = self.made = None
        # The tag the run is to, as asked (None: the eligible release),
        # until the target is resolved.
        self.wanted = None
        # The release that runs, as far as the run knows (the status file's
        # ``running``): the running one's tag, None from the change until
        # the run knows again, the target's once healthy.
        self.serving = None
        # The engine's own step (a hook's name, or "record", "mark",
        # "finish"), for messages and marks: ``flow.Run.step`` is a call's.
        self.stage = "starting"
        # Whether a record may be on disk, whether ``barrier_on`` was
        # called, whether the change began, and whether the site is held.
        self.recorded = self.barrier = self.changed = self.held_for_person = False
        # Whether ``releases`` was given this run, so cleanup ends it.
        self.begun = False

    def output(self):
        """The update log's JSON events, naming the product and run."""
        fields = {"product": self.module.name, "run": self.run_id}
        return Events(
            self.host.now,
            self.log,
            fields,
            terminal=self.terminal,
            errors=self.errors,
            log_name=self.layout.log_name,
        )

    def event(self, text, event, **details):
        """Say a message as an event; one the log fails to take is kept,
        as ``say`` keeps one."""
        try:
            self.out.say(text, event, **details)
        except Exception as error:
            self.supervisor.report_failures.append((text, error))

    def holder_keeps(self):
        """A held call's holder keeps the deployment lock and the
        server-wide lock (HT-R-018, Proposed): killed, the run leaves no
        other product's run free to start, nor an installer or host
        command of its own, while the call may still act. Never the intent
        lock (``locks.Locks.held``)."""
        server, _, deployment = self.held
        return deployment, server

    def go(self, target, given=None):
        """Run every stage to ``target`` (a ``Wanted`` tag, resolved under
        the locks, or a ``hooks.Release``); report the outcome and return
        the exit status. ``given`` is a hand-off's ``handoff.Handoff``. A
        signal ends the run as ``flow.Run`` says, once the end event and
        the status file are written (``interrupted``)."""
        if isinstance(target, Release):
            self.target = target
        self.wanted = target.tag
        if self.wanted is None:
            self.event(f"Update run {self.run_id} begins.", "start")
        else:
            self.out.fields["to"] = self.wanted
            self.event(f"Update run {self.run_id} to {self.wanted} begins.", "start")
        try:
            ending = self.attempt(given)
        except Interrupted as interrupt:
            self.report(self.interrupted(interrupt), notify=False)
            raise
        self.report(ending)
        return STATUS[ending.outcome]

    def interrupted(self, interrupt):
        """How a run a signal ended is reported. Its records are left as
        they are, but for one thing (*Proposed, #3549*): past the point of
        no return the ``changing`` record is marked failed, as the next run
        would mark it (HT-R-046), so that the recovery tools take it now
        (#3550). A coarse hook that found nothing past that point changed
        (``Unchanged``) leaves it unmarked, for the next run to undo."""
        stage = self.stage
        if isinstance(interrupt, Unchanged):
            # As a coarse hook's abandonment: the change counts as not
            # begun only where that hook may say so.
            self.outcome_of(stage, ABANDONED)
        self.held_for_person = self.recorded and self.record_there()
        if not (self.changed and self.held_for_person):
            said = f"Interrupted at {stage}; the records are left as they are."
            return Ending(INTERRUPTED, said, stage)
        said = f"Interrupted at {stage}, past the point of no return: the site is "
        said += "held for a person."
        said += self.keep_failed() or " The change's record is marked failed."
        return Ending(INTERRUPTED, said, stage)

    def attempt(self, given):
        """The stages, in order; return how the run ended, undone as its
        outcome says."""
        try:
            if found := defects(self.module):
                raise Ending(REFUSED, "Defect of this release: " + "; ".join(found))
            self.take_locks(given)
            self.rotate()
            if self.timing is not None:
                self.timing.kept(self)
            self.records(given)
            if self.target is None:
                self.resolve()
            if self.running.tag == self.target.tag:
                said = f"{shown(self.target.tag)} already runs; nothing to do."
                raise Ending(NOTHING, said)
            if self.timing is not None and (why := self.timing.installs(self.target)):
                raise Ending(DEFERRED, f"{why}.", "policy")
            self.decide()
            self.room()
            self.pull()
            # Slice 11's hand-off goes here, after the product's image.
            self.checks()
            self.gate()
            self.change()
        except Interrupted:
            raise
        except Ending as caught:
            ending = caught
        except Stuck as stuck:
            return self.stuck(stuck)
        except Exception as error:
            # An engine's own step that fails (a record that cannot be
            # written): failed past the point of no return, abandoned
            # behind the barrier, refused before it.
            outcome = FAILED if self.changed else ABANDONED if self.barrier else REFUSED
            said = f"{self.stage} failed ({_why(error)})."
            ending = Ending(outcome, said, self.stage)
        else:
            return self.finish()
        return self.undone(ending)

    def take_locks(self, given):
        """Take the server-wide lock, then the product's, or check the
        three a hand-off passed on (HT-R-050). The server-wide lock is
        never waited for long: a timer run that finds it held defers, and
        ``--now`` waits ``SERVER_WAIT``, then refuses."""
        files = self.layout.locks
        paths = (SERVER_LOCK, files.intent, files.deployment)
        if given is not None:
            try:
                self.held = handoff.inherited(
                    self.supervisor.syscalls, self.store, given, paths
                )
            except locks.NotHeld as error:
                why = f"The hand-off's locks are not held: {error}."
                raise Ending(REFUSED, why) from None
            return
        try:
            wait = SERVER_WAIT if self.now else 0
            server = self.locks.take_within(SERVER_LOCK, True, wait)
            if server is None:
                raise Ending(
                    REFUSED if self.now else DEFERRED,
                    "Another install, update or recovery tool is changing this "
                    "server; one runs at a time. Find it with: sudo fuser -v "
                    f"{SERVER_LOCK}",
                )
            self.held = (server,)
            self.held += self.locks.for_installer()
        except locks.LockRefused as error:
            raise Ending(REFUSED, str(error)) from None

    def said_of_log(self, text):
        """What the log's rotation did (``flow.Run.rotate``), as its own
        event."""
        self.event(text, "rotate")

    def load(self, reader, path, cause=None):
        """A state file as ``reader`` reads it; a damaged one is refused."""
        try:
            return reader(self.store, self.files)
        except ValueError as error:
            why = f"{path} cannot be used: {error}."
            raise Ending(REFUSED, why, cause=cause) from None

    def records(self, given):
        """Stage 3's records, under the locks: a hand-off's record checked
        first (HT-R-050's first acts), then ``state.json`` (missing:
        refused, naming ``--record-running``), any other hand-off record
        and any unfinished change refused (the site held for a person),
        and ``running_release`` compared with ``state.json`` (HT-R-033)."""
        files = self.files
        try:
            self.store.close(self.store.open_trusted(files.directory))
        except (Untrusted, OSError) as error:
            why = f"{files.directory} cannot be used: {_why(error)}."
            raise Ending(REFUSED, why) from None
        found = None if given is None else self.handed(given)
        try:
            self.state = self.load(statefiles.read_state, files.state)
        except FileNotFoundError:
            raise Ending(
                REFUSED,
                f"{files.state} is missing. Record the running release with "
                "update --record-running.",
            ) from None
        if found is not None:
            self.take_over(found)
        elif records.present(self.store, files.handoff):
            raise Ending(REFUSED, f"{files.handoff} records an unfinished hand-off.")
        if records.present(self.store, files.changing):
            # A record there, readable or not, holds the site (HT-R-046).
            self.held_for_person = True
            record = self.load(statefiles.read_changing, files.changing, "held")
            # In the recovery tools' words (#3550), which the runbook's
            # refusals are listed by.
            marked = "is marked" if record["failed"] else "is not marked"
            raise Ending(
                REFUSED,
                f"{files.changing} records a change to "
                f"{shown(record['to_release'])} that did not finish (at "
                f"{record['stage']}) and {marked} failed: the site is held for "
                "a person.",
                cause="held",
            )
        # The timer's decision (*Proposed, #3574*): after the records that
        # hold or refuse every run, so Home still learns of those, and
        # before anything is fetched or asked of the product.
        if self.timing is not None and (why := self.timing.timed(self)):
            raise Ending(NOTHING, f"Nothing to do now: {why}.", "policy")
        # Only now: a run refused above has fetched nothing.
        self.stage, self.begun = "records", True
        self.checked("The updater's own tools", self.releases.begin, self)
        digest = self.hook("running_release")
        self.running = self.checked(
            "The running release", self.releases.identify, digest
        )
        if self.state["release"] != self.running.tag:
            raise Ending(
                REFUSED,
                f"{files.state} names {shown(self.state['release'])}, but "
                f"{shown(self.running.tag)} runs. Record the running one with "
                "update --record-running.",
                "running_release",
                "backstop",
            )
        self.out.fields["from"] = self.serving = self.running.tag

    def resolve(self):
        """Stage 1's resolution (Proposed, "A run"), once the run holds the
        locks and has read the records, so a run put off or refused at
        the locks, or by an unfinished change, has fetched nothing: the
        release ``releases.resolve`` names for the tag wanted (the
        eligible one for None), given the running release (HT-R-015 walks
        the releases newer than it). Like any check of the core it runs
        with the run's signal handlers in place, within the short limit
        of a step that changes nothing (``hooks.SHORT``, its calls each
        bounded by their own limits): its failure, or an answer after
        the limit, refuses the run, logged."""
        self.stage = "resolve"
        begun = self.supervisor.syscalls.now()
        try:
            target = self.releases.resolve(self.wanted, self.running)
        except Interrupted:
            raise
        except NotYet as young:
            # The list was fetched and verified: a check that succeeded.
            self.resolved, self.wanted = True, young.tag
            raise Ending(DEFERRED, f"{young}.", "resolve") from None
        except Exception as error:
            why = f"The target cannot be named: {_why(error)}."
            raise Ending(REFUSED, why, "resolve") from None
        elapsed = self.supervisor.syscalls.now() - begun
        if elapsed > SHORT:
            why = "Resolving the target overran its limit of "
            why += f"{SHORT:g} s ({elapsed:g} s)"
            self.event(why, "limit", step="resolve", limit=SHORT, elapsed=elapsed)
            raise Ending(REFUSED, f"{why}.", "resolve")
        self.resolved = True
        self.target, self.wanted = target, target.tag
        self.out.fields["to"] = target.tag
        self.event(f"The target is {shown(target.tag)}.", "check", step="resolve")

    def wanted_tag(self):
        """The tag the run is to, for its report: the target's once
        resolved, else as asked (None for the eligible release)."""
        return self.wanted if self.target is None else self.target.tag

    def handed(self, given):
        """The hand-off record, read and checked to name this run before
        anything else is read (HT-R-050); anything else is a refusal that
        leaves it for the next run."""
        path = self.files.handoff
        try:
            found = statefiles.read_handoff(self.store, self.files)
        except FileNotFoundError:
            raise Ending(REFUSED, f"No hand-off record is at {path}.") from None
        except ValueError as error:
            raise Ending(REFUSED, f"{path} cannot be used: {error}.") from None
        wrong = handoff.differences(
            found, self.run_id, self.host.pid(), self.updater, self.wanted, given
        )
        if wrong:
            said = f"{path} is not this run's: its {', '.join(wrong)} differ."
            raise Ending(REFUSED, said)
        return found

    def take_over(self, found):
        """Take over a handed-over run: ``state.json``'s ``updater`` names
        this updater, then the record goes, logged (HT-R-050)."""
        self.stage = "handoff"
        self.state = {**self.state, "updater": self.updater}
        statefiles.write_state(self.store, self.files, self.state)
        self.store.remove(self.files.handoff)
        given = found["from"]["release"]
        self.event(f"Took over the run from updater {shown(given)}.", "handoff")

    def decide(self):
        """Stage 2's ``preflight``, given the target: any reason refuses.
        It runs under the locks, since its calls are held; an updater that
        hands over leaves it to the new one (HT-R-048). Its refusal is
        notified once while it repeats (*Proposed, #3574*): it is the
        product's condition for a person to put right, which the timer
        would otherwise meet at every firing in the window unseen."""
        reasons = self.hook("preflight", self.target, default=[])
        said = "It cannot be installed now"
        self.answered("preflight", reasons, REFUSED, said, cause="preflight")

    def room(self):
        """Prune to the steady state, then check the disk, before anything
        is pulled (HT-R-020)."""
        self.hook("prune", self.running, self.target)
        self.disk(self.hook("disk_needs", self.target))

    def pull(self):
        """The target's images (``images``, given its verified record),
        verified and pulled by digest. Slice 11's updater that will hand
        over pulls the product's own image alone here (HT-R-048)."""
        digests = self.hook("images", self.target)
        self.checked("The target's images", self.releases.fetch, self.target, digests)

    def checks(self):
        """The rest of stage 3: the database compared with the running
        release's fingerprint (HT-R-042), then ``link_needs`` (its link
        check comes with HT-R-041)."""
        self.schema(self.running)
        self.hook("link_needs", self.target)

    def schema(self, release):
        """Compare the live schema (``schema_read``, read with
        ``release``'s image) with ``release``'s fingerprint (HT-R-042,
        HT-R-043)."""
        fingerprint = self.hook("schema_read", release)
        cause = None if self.changed else "schema"
        what = f"The database against {release.tag}'s fingerprint"
        self.checked(
            what, self.releases.check_schema, release, fingerprint, cause=cause
        )

    def checked(self, what, function, *arguments, cause=None):
        """Run one of ``releases``' checks, logged with its result (the
        words it returns, if any); any failure ends the run refused before
        the change, failed after."""
        try:
            result = function(*arguments)
        except Interrupted:
            raise
        except Exception as error:
            outcome = FAILED if self.changed else REFUSED
            said = f"{what}: {_why(error)}."
            raise Ending(outcome, said, self.stage, cause) from None
        said = result if isinstance(result, str) else "checked"
        self.event(f"{what}: {said}.", "check", step=self.stage)
        return result

    def answered(self, name, reasons, outcome, said, cause=None):
        """End the run with ``outcome`` (and ``cause``, ``Ending``'s)
        unless a hook's answer is an empty list of reasons; no answer
        counts as a reason."""
        answered = isinstance(reasons, list | tuple)
        if not answered or reasons:
            why = "; ".join(shown(str(r)) for r in reasons) if answered else "no answer"
            raise Ending(outcome, f"{said} ({why}).", name, cause)

    def disk(self, needs):
        """Refuse unless each filesystem has room for what ``disk_needs``
        says the target needs in its directories (bytes, by path), which
        may be the product's own account's."""
        if not isinstance(needs, dict):
            raise Ending(REFUSED, "disk_needs gave no answer.", "disk_needs")
        devices = {}
        for directory, size in needs.items():
            try:
                fd = self.store.open_unowned(directory)
                try:
                    device, room = self.store.room(fd)
                finally:
                    self.store.close(fd)
            except (Untrusted, OSError) as error:
                why = f"{directory} cannot be checked: {_why(error)}."
                raise Ending(REFUSED, why, "disk_needs") from None
            need, _, first = devices.get(device, (0, room, directory))
            devices[device] = (need + size, room, first)
        for need, room, directory in devices.values():
            if room is None or room < need:
                raise Ending(
                    REFUSED,
                    f"Not enough disk space: {directory} needs {need} bytes, and "
                    f"{'an unknown number' if room is None else room} are free.",
                    "disk_needs",
                    "disk",
                )
        self.event("The disk has room for the update.", "check", step="disk_needs")

    def gate(self):
        """Stages 4 and 5: ``busy``, the record, ``barrier_on``, ``busy``
        again, ``quiesce`` (the writers recorded stopped once it returns)
        and ``backup``. Between the first ``busy`` and the record, the
        timer's last look at its policy (``timer.Timing.last_look``): after
        ``busy``, which may take minutes, so ``barrier_on`` never starts
        once the window has closed or a hold was set meanwhile."""
        self.answered("busy", self.hook("busy"), DEFERRED, "The site is busy")
        if self.timing is not None:
            self.stage = "policy"
            if why := self.timing.last_look(self):
                raise Ending(DEFERRED, f"Not now: {why}.", "policy")
        self.stage = "record"
        record = statefiles.changing_record(
            self.run_id,
            self.running,
            self.target,
            timestamp(self.host.now()),
            self.turn(),
        )
        # From here a record may be on disk, even if the write fails.
        self.recorded = True
        statefiles.write_changing(self.store, self.files, record)
        self.changing = record
        self.barrier = True
        self.hook("barrier_on")
        self.answered("busy", self.hook("busy"), DEFERRED, "The site is busy")
        stopped = self.hook("quiesce", default=NONE) is not NONE
        self.progress(stage="backup", **({"writers_stopped": True} if stopped else {}))
        self.saved = self.hook("backup")

    def change(self):
        """Stages 6 and 7: past the point of no return, ``change`` (given
        the target and the copy), the schema compared with the target's,
        ``start``, ``health`` and ``resume``."""
        self.progress(stage="change", migrations="partial")
        # What serves is not known again until the run ends knowing it
        # (``finish``, a rollback): the old release, the new one or the
        # maintenance page (HT-R-047, "The site").
        self.changed, self.serving = True, None
        self.made = self.hook("change", self.target, self.saved)
        self.schema(self.target)
        self.hook("start")
        problems = self.hook("health", default=[])
        self.answered("health", problems, FAILED, "The new release is not healthy")
        self.hook("resume")

    def finish(self):
        """Stage 8 after a healthy ``resume``: the new release recorded
        (HT-R-019), then the record removed. Nothing here rolls back: a
        ``state.json`` that cannot be written holds the site for a person
        (the record kept, marked failed if it can be), and a record that
        cannot be removed is logged, the run done."""
        self.stage, self.serving = "finish", self.target.tag
        state, cleared = statefiles.succeeded(
            self.state, self.target, self.module.image_field, self.changing.get("turn")
        )
        try:
            statefiles.write_state(self.store, self.files, state)
        except Interrupted:
            raise
        except Exception as error:
            self.held_for_person = True
            return Ending(
                FAILED,
                f"{self.target.tag} runs and passed its checks, but "
                f"{self.files.state} could not be written ({_why(error)}). "
                "Nothing was rolled back: the site is held for a person, who "
                "records the running release with update --record-running."
                + self.keep_failed(),
                "finish",
            )
        self.state = state
        if cleared:
            self.event(f"{self.target.tag} runs: its failed mark is cleared.", "mark")
        said = f"Updated from {self.running.tag} to {self.target.tag}."
        try:
            self.store.remove(self.files.changing)
        except Interrupted:
            raise
        except Exception as error:
            self.held_for_person = self.record_there()
            said += f" {self.files.changing} could not be removed ({_why(error)})"
            said += (
                ": each run is refused, holding the site for a person, until a "
                "person removes it."
                if self.held_for_person
                else "; it is gone, but its removal may not survive a power cut."
            )
            self.event(said, "warning", step="finish")
            return Ending(DONE, said, "finish")
        self.recorded = False
        return Ending(DONE, said)

    def progress(self, **fields):
        """Write the ``changing`` record with ``fields`` changed, as the
        engine's own step."""
        self.stage = "record"
        self.write_record(fields)

    def write_record(self, fields):
        """Write the ``changing`` record with ``fields`` changed."""
        record = {**self.changing, **fields}
        statefiles.write_changing(self.store, self.files, record)
        self.changing = record

    def reported(self, **fields):
        """A hook's report of its progress into the record (``REPORTED``
        fields only, and only while there is a record)."""
        if self.changing is None or not set(fields) <= REPORTED:
            raise ValueError(f"a hook may report only {', '.join(sorted(REPORTED))}")
        self.write_record(fields)

    def record_there(self):
        """Whether anything is at the ``changing`` record's name."""
        return records.present(self.store, self.files.changing)

    def hook(self, name, *inputs, default=None):
        """Run the module's hook ``name`` with its context and ``inputs``
        and return what it returns; ``default`` for one left out or
        covered. Its failure, or its return after its limit (the short
        one for a hook that changes nothing), ends the run with its row's
        outcome (failed, once the change has begun); a call it could not
        stop raises ``Stuck``."""
        function = self.module.hooks.get(name)
        if function is None or name in self.module.covered():
            return default
        row = HOOKS[name]
        limit = self.module.limits.get(name, SHORT) if row.changes else SHORT
        self.stage = name
        self.event(f"{name} begins.", "step", step=name)
        begun = self.supervisor.syscalls.now()
        self.deadline = begun + limit
        context = Context(
            self.run_id,
            self.running,
            self.target,
            _copied(self.state or {}),
            _copied(self.changing),
            self.hook_call,
            self.reported,
            self.noted,
        )
        given = None
        try:
            result = function(context, *inputs)
        except Interrupted:
            raise
        except Unfinished as error:
            raise Stuck(name, error) from None
        except HookFailed as error:
            why, given = shown(str(error)), error.outcome
        except Exception as error:
            why = f"failed unexpectedly ({_why(error)})"
        else:
            elapsed = self.supervisor.syscalls.now() - begun
            if elapsed <= limit:
                return result
            why = f"overran its limit of {limit:g} s ({elapsed:g} s)"
            self.event(why, "limit", step=name, limit=limit, elapsed=elapsed)
        raise Ending(self.outcome_of(name, given), f"{name}: {why}.", name)

    def outcome_of(self, name, given):
        """The outcome a hook's failure gives: its row's, or failed once
        the change has begun; abandoned when a coarse hook covering a
        stage before the point of no return says so (HT-R-047), and then
        the change counts as not begun."""
        covers = set(self.module.covers.get(name, ()))
        if given == ABANDONED and covers & BEFORE_CHANGE:
            self.changed = False
            return ABANDONED
        return FAILED if self.changed else HOOKS[name].failure

    def noted(self, text):
        """Say a hook's own message, as an event of its step."""
        self.event(text, "note", step=self.stage)

    def hook_call(self, call):
        """Run a hook's call held (``held_call``), within what is left of
        its limit."""
        left = self.deadline - self.supervisor.syscalls.now()
        if left <= 0:
            raise HookFailed("its time limit has run out")
        return self.held_call(dataclasses.replace(call, limit=min(call.limit, left)))

    def held_call(self, call):
        """Run a call held, a hook's or ``releases``', once it is one the
        module's holder accepts (``hooks.accepts``): one it would refuse
        fails here, nothing started, in every tier alike, rather than only
        at its holder on a real host."""
        if not accepts(self.module, call.argv, self.store):
            program = shown(str(call.argv[0])) if call.argv else "nothing"
            raise HookFailed(
                f"{shown(call.what)} runs {program} as no call "
                f"{self.module.name}'s holder accepts"
            )
        return self.held_run(call)

    def cleanup_steps(self):
        """Cleanup's steps: what ``releases`` made ready, then the locks."""
        ending = [self.releases.end] if self.begun else []
        return [*ending, *super().cleanup_steps()]

    def undone(self, ending):
        """Undo what the run did (``undo``); any failure while undoing
        leaves the site for a person, so the run always reaches its
        report."""
        try:
            return self.undo(ending)
        except Interrupted:
            raise
        except Stuck as stuck:
            return self.stuck(stuck, ending)
        except Exception as error:
            why = f"{self.stage} failed ({_why(error)})."
            return self.left(ending, why, mark=self.changed)

    def undo(self, ending):
        """Undo what the run did, as its outcome says, and return how it
        ended: a failed change rolled back or left for a person; after a
        deferral or abandonment the barrier undone (if ``barrier_on`` was
        called) and the record removed."""
        if ending.outcome in (DONE, NOTHING) or not self.recorded:
            return ending
        if self.changed:
            return self.roll_back(ending)
        if self.barrier:
            try:
                self.hook("barrier_off")
            except Ending as off:
                return self.left(ending, off.message, mark=True)
        self.stage = "record"
        self.store.remove(self.files.changing)
        self.recorded = self.barrier = False
        return ending

    def roll_back(self, ending):
        """A failure past the point of no return: ``rollback`` (given the
        failure and ``change``'s report) and ``barrier_off``, the release
        marked failed (HT-R-032); one that cannot be undone is left for a
        person."""
        failure = Failure(ending.step, ending.outcome, ending.message)
        try:
            if self.hook("rollback", failure, self.made, default=NONE) is NONE:
                raise Ending(FAILED, "There is no rollback.", "rollback")
            self.hook("barrier_off")
        except Ending as undoing:
            return self.left(ending, undoing.message, mark=True)
        self.mark(ending, "rolled back")
        self.serving = self.running.tag
        self.stage = "record"
        self.store.remove(self.files.changing)
        self.recorded = self.barrier = False
        return Ending(
            FAILED, f"{ending.message} Rolled back to {self.running.tag}.", ending.step
        )

    def left(self, ending, why, mark):
        """Leave the site for a person: the record marked failed and kept,
        and with ``mark`` the release marked failed; each best-effort, so a
        write that fails is said, never raised."""
        self.held_for_person = self.record_there()
        said = f"{ending.message} Then {why}" + self.keep_failed()
        if mark:
            said += self.try_mark(ending, "left for a person")
        if self.held_for_person:
            said += " The site is held for a person."
        return Ending(FAILED, said, ending.step)

    def stuck(self, stuck, ending=None):
        """A call that could not be stopped may still act: no other hook
        that changes the host runs. The record (if any) is marked failed,
        a change begun marks the release failed, and the site is held for
        a person."""
        self.held_for_person = True
        said = f"{stuck.name}: {stuck} No other step runs while it may still act."
        if ending is not None:
            said = f"{ending.message} Then {said}"
        said += self.keep_failed()
        if self.changed:
            marked = ending or Ending(FAILED, said, stuck.name)
            said += self.try_mark(marked, "left for a person")
        return Ending(FAILED, said + " The site is held for a person.", stuck.name)

    def keep_failed(self):
        """Mark the record failed, if one was written; what went wrong,
        said, or nothing."""
        if self.changing is None:
            return ""
        try:
            self.progress(failed=True)
        except Interrupted:
            raise
        except Exception as error:
            return f" The change's record could not be marked failed ({_why(error)})."
        return ""

    def try_mark(self, ending, outcome):
        """``mark``, best-effort: what went wrong, said, or nothing."""
        try:
            self.mark(ending, outcome)
        except Interrupted:
            raise
        except Exception as error:
            return f" The release could not be marked failed ({_why(error)})."
        return ""

    def mark(self, ending, outcome):
        """Mark the target failed in ``state.json`` (HT-R-032)."""
        self.stage = "mark"
        mark = {"release": self.target.tag, "time": timestamp(self.host.now())}
        mark |= {"step": ending.step or "unknown", "outcome": outcome}
        self.state = {**self.state, "failed": mark}
        statefiles.write_state(self.store, self.files, self.state)

    def report(self, ending, notify=True):
        """Stage 9: the end event; under the locks, the status file,
        written whole, and ``notify`` where the outcome needs one. Nothing
        here ends the run: a failure is logged."""
        details = {"step": ending.step, "outcome": ending.outcome}
        self.event(ending.message, "end", **details)
        if len(self.held) < 3:
            return
        last = statefiles.carried(self.store, self.files)
        cause = "held" if self.held_for_person else ending.cause
        notified = (
            None if cause is None else {"cause": cause, "release": self.wanted_tag()}
        )
        try:
            status = self.status(ending, last, notified)
            gid = self.module.status_gid
            statefiles.write_status(self.store, self.files, status, gid)
        except Interrupted:
            raise
        except Exception as error:
            self.event(f"The status file was not written: {_why(error)}.", "status")
        repeated = notified is not None and last.get("notified") == notified
        if notify and (self.changing is not None or notified) and not repeated:
            self.send(ending)

    def status(self, ending, last, notified):
        """The status file's fields (HT-R-031), whole: what this run knows,
        and the last update and notified refusal carried over when it made
        none. A run refused, deferred or abandoned left the release as it
        was, even one undone behind the barrier, so it is no update: the
        date of the last real one stays. Every message is scrubbed as a log
        line is. ``running`` is null once a change began and the run did
        not end knowing what serves (*Proposed, #3549*): ``state.json``
        keeps the release before it until a person records the one that
        runs (HT-R-019), but the status file must not name a release that
        may no longer run; ``held_for_person`` and ``last_update`` say
        why."""
        scrub, now = self.out.scrub, timestamp(self.host.now())
        state = self.state or {}
        running = self.serving or state.get("release")
        if self.changed and self.serving is None:
            running = None
        status = {"product": self.module.name, "updater": self.updater}
        status |= {"running": running, "held_for_person": self.held_for_person}
        status |= {"failed": state.get("failed"), "waiting": None}
        status["last_check"] = {"time": now, "result": ending.outcome}
        unchanged = ending.outcome in (REFUSED, DEFERRED, ABANDONED)
        if unchanged:
            status["waiting"] = {
                "release": self.wanted_tag(),
                "why": scrub(ending.message),
            }
        if self.changing is not None and not unchanged:
            update = {"time": now, "from": self.running.tag, "to": self.target.tag}
            update |= {"step": ending.step, "outcome": ending.outcome}
            status["last_update"] = update | {"message": scrub(ending.message)}
        elif "last_update" in last:
            status["last_update"] = last["last_update"]
        self.timed_status(status, ending, last, now)
        if notified is not None:
            status["notified"] = notified
        return status

    def turn(self):
        """The identity of the timer's turn this run is in, or None (no
        ``Timing``, ``--now``, or a run that decided nothing)."""
        return None if self.timing is None else self.timing.turn()

    def timed_status(self, status, ending, last, now):
        """The status file's fields for the timer (*Proposed, #3574*),
        each carried over from ``last`` when this run makes none.

        ``last_successful_check`` is the time and the timer's turn of a
        run whose resolution succeeded, always written: null until one
        has (``last_check`` moves every run, so the alert for no
        successful check reads this, #3553). ``first_written`` is when
        the first status file of this ``format`` that the run carries
        from was written, from which that alert counts while the check
        is null, so a server that never checks is noticed too.
        ``turn_used`` is the turn of a timer's run that wrote the
        ``changing`` record and was not merely deferred, which allows no
        second change in it (``policy.decide``'s ``used``). ``policy``
        says which policy the run used and what is wrong with the file
        when it is not that (P-9's "What is said"), for a run that read
        it."""
        turn = self.turn()
        status["first_written"] = last.get("first_written", now)
        if self.resolved:
            status["last_successful_check"] = {"time": now, "turn": turn}
        else:
            status["last_successful_check"] = last.get("last_successful_check")
        started = self.changing is not None and ending.outcome != DEFERRED
        if turn is not None and started:
            status["turn_used"] = turn
        elif "turn_used" in last:
            status["turn_used"] = last["turn_used"]
        loaded = None if self.timing is None else self.timing.loaded
        if loaded is not None:
            said = None if loaded.said is None else self.out.scrub(loaded.said)
            status["policy"] = {"source": loaded.source, "said": said}

    def send(self, ending):
        """Call ``notify`` with the run's ``hooks.Notice``; its failure is
        logged only (HT-R-026)."""
        notice = Notice(
            ending.outcome,
            self.out.scrub(ending.message),
            ending.step,
            self.running.tag if self.running else None,
            self.wanted_tag(),
            self.held_for_person,
        )
        try:
            self.hook("notify", notice)
        except Interrupted:
            raise
        except Exception as error:
            why = error.message if isinstance(error, Ending) else _why(error)
            self.event(f"The notice was not sent: {why}", "notify")
