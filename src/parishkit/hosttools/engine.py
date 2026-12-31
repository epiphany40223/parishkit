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
fetches nothing. A run given a ``timer.Timing`` (the timer's, ``--now``
or ``--resume``) reads the update policy and keeps its copy once it holds
the locks, decides once a change cut short is settled (below) and before
it fetches anything for an update, and looks again after stage 4's
first ``busy``, just before the ``changing`` record and ``barrier_on``;
``timer``'s docstring says where.

Stage 2's first, cheap ``busy`` (HT-R-048's order, #3616) comes once the
policy lets the run install and before anything else of the install,
the updater's units and any self-update included (``early_busy``): a
busy site is deferred as at stage 4's first ``busy``, and is spared the
prune, the pull and the hand-off. A check that fails, or gives no
answer, is logged and the run goes on (*Proposed, #3616*); stage 4's two
checks put the firing off at no answer before anything stops, as for a
busy site, but count it apart (#3628, below).

Every failure of a hook of stages 2 and 3 (``PREPARING``: a refusal it
raises, a crash, an overrun, no answer) is notified once while it repeats,
and again when it changes (HT-R-031; Decided 2026-12-21, #3619): it has a
cause (``Update.failure_cause``). A site found busy names no cause (a
deferral behind the barrier still calls ``notify``, its ``changing``
record written), nor does a signal, which sends nothing. The same rule
notifies every failure of the engine's own checks and steps up to the
barrier (*Proposed, #3623*): naming the target (``resolve``),
the running release's identity (``identify``), the images' fetch and
verification (``fetch``, in a run that will hand over too), a directory
that cannot be checked for room (``disk``) and the rest that
``failure_cause`` lists.
*Proposed, #3619:* the cheap ``busy``'s failure is only logged, but when
stage 4's first ``busy`` fails too, that deferral names a cause of
``busy``'s (``Update.first_busy``).

A stuck update is made visible through the status file (*Proposed,
#3628*; the Administrator's answers 2 and 3 on #3622, Decided
2026-12-21): ``put_off`` counts the timer's nights in a row whose update
was put off because ``busy`` answered busy, and ``busy_unanswered`` says
since when stage 4's ``busy`` has given no answer, which puts each such
firing off with nothing changed until the next (``Update.busy_status``).
An update, a run with nothing to install, and a timer's run held on
purpose (checking or installing off, the campaign hold) start both
again. The product's portal alerts on each once it lasts; the engine
sends no notice of a stuck update as such (a failing ``busy`` is
notified as above).

A run cut short (HT-R-046, *Proposed, #3577*): the next run settles a
``changing`` record that is not marked failed (``settle``). One whose
change had not begun (at the barrier or the backup, or at ``change`` when
the product's ``undo`` says so) is undone as an abandonment and the run
goes on; any other is marked failed. The timer's run does so at any
firing, before its policy decides whether the run goes on; the turn the
change started in stays used. Its next run is another firing, not a
person's (*Proposed, #3574*): so it marks a record failed only on
``undo``'s own word that the change began, and leaves one it merely could
not undo for the next firing to try again, refused and logged each time and
notified once.
A failed record holds the site:
every run refuses, but two a person asks for by name (``kind``):

- ``--resume`` (``RESUME``) goes on with it to its target, or ``--to`` a
  newer release, through every stage again but the record (the failed
  one is kept, never ``barrier_off``) and the backup, once what runs is
  the release the change went from or to; any end but done keeps the
  record failed and the site as it was. When only the last checks were
  left, the product's ``recheck`` makes those alone again, and none of
  these stages runs (``rechecked``, *Proposed, #3664*);
- ``--record-running`` (``RECORD``) names the release that runs from its
  own image (``releases.named``), verified, and once ``serving`` says
  the site serves as it, writes it to ``state.json`` and removes the
  failed record, marking a newer release it went back from.

Updating itself first (HT-R-048 to HT-R-052, #3584): a run that will
install a target whose verified record offers a newer updater
(``selfupdate.chosen``) skips ``preflight``, prunes, checks the disk and
pulls the target's own image alone, with that updater taken out of it
(``releases.fetch``'s ``updater``); then proves it, writes the hand-off
record, swaps it in and execs it with the locks still held
(``hand_over``). The new updater, given ``handoff.Handoff``, checks the
locks and the record, takes the run over and runs every stage again.
Every run that will install, once its policy lets it and the cheap
``busy`` has not found the site busy, first makes the updater's units
its own, deferring a timer's run whose unit gives less
than its own (``own_units``): so the new updater's units go in at the
take-over (or, when that run is put off as busy, at the next run that
installs), and units that failed to are tried again by the next such
run. A failure before the exec is a refusal that puts the old updater
back (``self_update_failed``).
``--install-self`` (``INSTALL``) installs the updater that runs, proved
by its own release's verified record, and its units, and nothing else
(``install_self``).

The product's ``releases`` object resolves and verifies the target
(``resolve.Resolver``, #3526).

A database that differs from the running release's fingerprint refuses the
update before anything stops (HT-R-042, ``differs``), but not a ``--resume``
nor a person's run with ``DESPITE``. After the change a difference fails it
(HT-R-043), but for a product that only reports it yet (Stewardship, #3591),
whose comparison comes once the run is recorded and reported
(``report_schema``).

The site is checked through HTTPS (HT-R-027, *Proposed, #3661*, ``site``):
an update fails without an answer, and ``--record-running``, in this first
version, only warns (``site_warned``).

A run killed between the hand-off record and the take-over leaves the
record. The next run that may install, or ``--record-running``, tells by
the installed updater's sha256 how far the hand-off got, puts the records
right and goes on (``recover``, HT-R-051's **Cut short**, *Proposed,
#3635*); one it cannot tell is refused, notified once while it repeats,
and cleared by ``--install-self`` (``left_handoff``).

The update log is rotated under the locks, once it holds
``flow.LOG_CAP`` bytes, ``flow.LOG_KEPT`` earlier files kept
(``flow.Run.rotate``, HT-R-030): the lines this run wrote before go with
the earlier file, never lost.
"""

import dataclasses

from . import flow, handoff, https, locks, policy, records, selfupdate, statefiles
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
    Differs,
    Failure,
    HookFailed,
    NoneEligible,
    Notice,
    Release,
    Unchanged,
    accepts,
    copied,
    defects,
)
from .layout import ROOT_HOME, SERVER_LOCK, SYSTEMCTL
from .locks import SERVER_WAIT
from .output import CRIT, Events, shown, timestamp
from .output import error_words as _why
from .releases import published as utc_time
from .releases import tag_parts
from .supervise import Call, Interrupted, Unfinished, program_answer
from .timer import NotYet

# Exit statuses (Proposed, "A run"): 75 is EX_TEMPFAIL, which the timer's
# unit counts as success (SuccessExitStatus=75), so a deferral is retried
# without marking the unit failed, while a caller of --now sees it.
STATUS = {NOTHING: 0, DONE: 0, DEFERRED: 75, REFUSED: 1, ABANDONED: 1, FAILED: 2}
# An interrupted run's outcome, in the log and the status file only (the
# exit status is the signal's).
INTERRUPTED = "interrupted"
# How a run put off because the site is busy ends (its outcome and step),
# and the last check's results that the portal may alert on, which such a
# run keeps (``last_check``).
BUSY = ((DEFERRED, "busy"), (DEFERRED, "barrier_on"))
# How long the site's check through HTTPS goes on trying, and the time
# between two tries, in seconds (*Proposed, #3661*).
SITE_WAIT, SITE_GAP = 60.0, 5.0
GIB = 1024**3
TROUBLES = (REFUSED, ABANDONED, FAILED, INTERRUPTED)
# What the last ``busy`` of a run said (``Update.busy_said``, *Proposed,
# #3628*): busy, idle, or, at stage 4, no answer (a failure, or no list of
# reasons), which puts the firing off as busy does but is counted as a
# time the site could not be told, never as a night it was busy.
SAID_BUSY, SAID_IDLE, NO_ANSWER = "busy", "idle", "no answer"
# What ``hook`` returns for a hook left out or covered, when the caller
# must tell that from a hook that returned nothing.
NONE = object()
# The runs besides an update that a person asks for by name (*Proposed,
# #3577*): a resume of a failed change, and the release that runs
# recorded.
RESUME, RECORD = "resume", "record-running"
# And the way out by hand of a broken self-update, which installs the
# updater that runs (HT-R-052, #3584).
INSTALL = "install-self"
# The option by which a person has one ``--now`` go on although the database
# differs (HT-R-042, #3591), so that a false difference never cuts
# a site off from an urgent repair; and what a refusal says without it. The
# command comes last, with no full stop, which would be copied with it.
DESPITE = "--despite-schema"
DIFFERS_NEXT = (
    "The update is refused before anything stopped: the site runs as before. A "
    "newer release may accept or repair what nobody here made. If the update "
    "cannot wait, a person can make it all the same: sudo {tool} --now --to {tag} "
    f"{DESPITE}"
)
# What is said of a difference found after the change, where it only reports.
ONLY_REPORTED = (
    "The update is done: for now this is only reported. While it lasts, the next "
    "update is refused before anything stops."
)
# The outcomes ``--record-running`` marks a release a person went back from
# with (``rolled_back``): one that ran, and one whose update did not finish.
# A portal takes the first alone as no failure (HT-R-032, *Proposed, #3835*).
WENT_BACK = "rolled back from"
FAILED_BACK = "failed, then rolled back from"
# The step, and the cause notified once while it repeats, of a failed
# self-update (HT-R-052).
SELF_UPDATE = "self-update"
# The step and cause of the units' part (HT-R-048, The units), notified
# once while it repeats, and what a refusal there says of the next run.
UNITS = "units"
UNITS_AGAIN = "The next run that installs a release tries again, with nothing stopped."
# What a person can run once the site is held for one (HT-R-046), the
# engine's own options only: the product's ways back are its hooks' words.
HELD_NEXT = (
    "Go on with --resume (to a newer release: --resume --to TAG), or, once a "
    "person has put the site right by other means, record the release that "
    "runs with --record-running."
)


# What a timer's run says of a change it leaves for the next firing to undo.
TRIED_AGAIN = (
    "The change's record is not marked failed: the next firing of the timer "
    "tries again to undo it; to do it now: --record-running."
)
# The runs that send no notice: ``--record-running`` (HT-R-033) and
# ``--install-self`` (HT-R-052), whose outcome the person who ran it sees.
UNTOLD = (RECORD, INSTALL)
# The step and cause of a hand-off record that a run cut short left
# (HT-R-051), notified once while it repeats when it cannot be cleared.
LEFT_HANDOFF = "handoff"
# The way on from one that cannot be cleared, by why (``left_handoff``).
# ``--install-self`` makes the checks that ``recover`` makes, so the
# installed updater's own is named only where those did not just fail.
OWN_WAY = (
    "Run the installed updater's own {install} (sudo {installed} {install}): once "
    "its own release's verified record names it, it installs its units and removes "
    "the record, and the next run updates itself again if it must. If that refuses "
    "or cannot start, run {copy}."
)
WAIT_WAY = (
    "The next run tries again by itself. If this lasts although GitHub can be "
    "reached, run {copy}."
)
COPY_WAY = (
    "The installed updater's own {install} would refuse for the same reason, so "
    "run {copy}."
)
ASIDE_WAY = (
    "Do not run the installed updater. Copy another out first; then, if a file is "
    "there, move it aside by hand (sudo mv {installed} {aside}), and run {copy}."
)
# The hooks of stages 2 and 3 ("A run") whose every failure is notified
# once while it repeats (HT-R-031; Decided 2026-12-21, #3619): not
# ``busy``, whose failure at stage 2 is only logged (#3616) and at stage 4
# is a deferral, named a cause only when both fail (*Proposed, #3619*,
# ``Update.first_busy``), nor the next run's ``undo`` and ``barrier_off``,
# which ``settle`` notifies as its own causes. ``validate_prerequisite``
# is stage 3's check of each answer again (HT-R-037), not called until
# P-16's host check is built: listed now so that it is notified as the
# others are once it is.
PREPARING = frozenset(
    {"running_release", "preflight", "prune", "disk_needs", "images"}
    | {"schema_read", "validate_prerequisite"}
)


def _release(record, side):
    """The release a ``changing`` record goes ``from`` or ``to``, as far as
    it names it (its tag, version and own image)."""
    names = ("release", "version", "image")
    return Release(*(record[f"{side}_{name}"] for name in names))


def _said(reasons):
    """What ``busy``'s answer says (``SAID_BUSY``, ``SAID_IDLE``, or
    ``NO_ANSWER`` for anything but a list of reasons, HT-R-035)."""
    if not isinstance(reasons, list | tuple):
        return NO_ANSWER
    return SAID_BUSY if reasons else SAID_IDLE


def _busy_words(reasons):
    """The words a deferral at stage 4's ``busy`` begins with: no answer is
    not said to be a busy site (#3628), though it puts the firing off."""
    if _said(reasons) == NO_ANSWER:
        return "Whether the site is busy cannot be told"
    return "The site is busy"


def _gib(size, *, up=False):
    """``size`` in GiB with at most one decimal, rounded down, or up for a
    need, so that too little room never reads as enough."""
    tenths = -(-size * 10 // GIB) if up else size * 10 // GIB
    return f"{tenths / 10:g} GiB"


def _put_off(value):
    """The status file's ``put_off`` as (nights, night, busy), or none put
    off for one that is missing (an updater before #3628) or in no form."""
    if isinstance(value, dict):
        nights, night, busy = (value.get(name) for name in ("nights", "night", "busy"))
        known = night is None or isinstance(night, str)
        if type(nights) is int and nights >= 0 and known and type(busy) is bool:
            return nights, night, busy
    return 0, None, False


def _unanswered(value, now):
    """The status file's ``busy_unanswered`` rebuilt as ``{"since",
    "last"}``, or None for one that is missing (an updater before #3628),
    in no form, or whose times are not UTC to the second (``utc_time``,
    as the status file writes them) in order up to ``now``: one still to
    come is from a clock put right, and starts again."""
    if not isinstance(value, dict):
        return None
    since, last = value.get("since"), value.get("last")
    if utc_time(since) is None or utc_time(last) is None:
        return None
    # The same form throughout, so the text sorts as the times do.
    return {"since": since, "last": last} if since <= last <= now else None


def _checks(value, now):
    """The status file's ``checks`` rebuilt as ``{"every", "since"}``, or
    None for one that is missing (an updater before #3641) or in no form. A
    ``since`` still to come is from a clock put right, and starts again."""
    if not isinstance(value, dict) or "every" not in value:
        return None
    every, since = value["every"], value.get("since")
    if every not in (None, policy.EVERY_DAY, *policy.WEEKDAYS):
        return None
    if since is not None and utc_time(since) is None:
        return None
    # The same form throughout, so the text sorts as the times do.
    return {"every": every, "since": since and min(since, now)}


def _available(value, now):
    """The status file's ``available`` rebuilt as ``{"release", "found",
    "not_before"}``, or None for one that is missing (an updater before it),
    null or in no form. A ``found`` still to come is from a clock put right,
    and starts again."""
    if not isinstance(value, dict) or "not_before" not in value:
        return None
    release, found, ready = (
        value.get(name) for name in ("release", "found", "not_before")
    )
    if tag_parts(release) is None or utc_time(found) is None:
        return None
    if ready is not None and utc_time(ready) is None:
        return None
    # The same form throughout, so the text sorts as the times do.
    return {"release": release, "found": min(found, now), "not_before": ready}


class Ending(Exception):
    """What ends a run: its outcome, its plain message, the step, and for
    a refusal the spec has notified (HT-R-020's disk, HT-R-033's
    backstop, HT-R-042's schema, HT-R-046's held record, *Proposed,
    #3574*, ``preflight``'s reasons and a change the timer could not
    undo, Decided 2026-12-21 (#3619), any failure of a hook of
    stages 2 and 3, and, *Proposed, #3623*, of the engine's own checks,
    ``Update.failure_cause``) its ``cause``, which is
    notified once while it repeats. A hook's failure also says ``how`` it
    failed, in a fixed word (``Update.hook``), so that stage 4's first
    ``busy`` can name a cause from it (``Update.first_busy``)."""

    def __init__(self, outcome, message, step=None, cause=None, how=None):
        super().__init__(message)
        self.outcome = outcome
        self.message = message
        self.step = step
        self.cause = cause
        self.how = how


@dataclasses.dataclass(frozen=True)
class Wanted:
    """The release an update run is to, not yet resolved: ``tag``, or the
    eligible release for None. The run resolves it under the locks
    (``Update.resolve``); a run given a ``hooks.Release`` instead (a
    test, or a hand-off's already resolved target) resolves nothing."""

    tag: object = None


class OutOfTime(HookFailed):
    """A hook's held call that its limit leaves no time for
    (``Update.hook_call``): the hook overran, so its cause says
    "overran" (#3619), as one that returns late does, not "refused".
    Else a slow dependency could flip the cause between the two, and
    the same trouble would be notified at each flip."""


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
    deferring; ``kind`` is ``RESUME`` or ``RECORD`` for those runs (each
    a hand-run), None for an update, or ``INSTALL``; ``timing`` is the
    update policy in the run (``timer.Timing``: the timer's decisions, or
    what a hand-run skips), or None for a run that reads no policy;
    ``arguments`` are the run's own, which a hand-off record keeps for
    the new updater, and ``environment`` the run's, which the new
    updater is tried and started with (HT-R-049, HT-R-050); ``options``
    are ``flow.Run``'s ``terminal`` and ``errors``. ``updater`` may leave
    out its sha256, which is then read from the file the run started from
    (``launcher``'s last argument) once it is needed (``identity``)."""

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
        kind=None,
        timing=None,
        arguments=(),
        environment=None,
        **options,
    ):
        super().__init__(module.layout, host, supervisor, launcher, **options)
        self.module, self.files, self.releases = module, module.files, releases
        self.run_id, self.updater, self.now = run_id, updater, now
        self.kind = kind
        self.arguments, self.environment = list(arguments), dict(environment or {})
        # Why a database that differs before the change does not refuse this
        # run (``differs``), or None. A resume keeps it when the change it was
        # to go on with proves undone, and it becomes an ordinary update.
        self.despite = None
        if kind == RESUME:
            self.despite = (
                "A --resume goes on all the same: an update cut off in the middle "
                "may leave the database between two releases."
            )
        elif DESPITE in self.arguments:
            self.despite = f"Going on all the same, as {DESPITE} asks."
        # ``resolved``: whether the resolution succeeded (the release list
        # fetched and verified, whatever it found), the status file's last
        # successful check (HT-R-031, *Proposed, #3574*).
        self.timing, self.resolved = timing, False
        # What the resolution found, for ``not_installed``: the tag asked for
        # (None: the eligible release), the tag found (None: nothing may be
        # installed) and when that one is old enough; None with no answer.
        self.answer = None
        # Whether the run is the timer's: the next one is then a firing
        # within a quarter hour, with nobody watching.
        self.by_timer = timing is not None and timing.timer
        # A failed ``changing`` record this run goes on from (a resume, or
        # ``--record-running``), and whether it is a resume's, whose record
        # it then keeps writing.
        self.found, self.resuming = None, False
        # The target of a change cut short that this run undid, or found
        # recorded; and whether a resume goes to its change's own target
        # because no ``--to`` named one.
        self.undone_to, self.same_target = None, False
        # The timer's turn named by the ``changing`` record this run found,
        # if any: an earlier run's change started in it, which used it.
        self.spent = None
        # Whether that record is marked failed at ``change``: what runs is
        # then not known until a person records it (HT-R-031).
        self.lost = False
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
        # The file the run was started from, held open from its beginning
        # until the locks are held, and whether it was gone by then
        # (``hold_own_file``).
        self.own_file, self.own_gone = None, False
        # How stage 2's cheap ``busy`` failed in this run (``hook``'s
        # ``how``, or "no answer"), or None: ``first_busy`` reads it.
        self.busy_failed = None
        # What the run's last ``busy`` said (``SAID_BUSY``, ``SAID_IDLE``,
        # ``NO_ANSWER`` at stage 4 only), or None if none answered or
        # stage 4 asked none: ``busy_status`` reads it (#3628).
        self.busy_said = None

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
            journal=self.by_timer,
            secrets=self.layout.secrets,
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
        if given is None:
            self.hold_own_file()
        if isinstance(target, Release):
            self.target = target
        self.wanted = target.tag
        run = f"Update run {self.run_id}" + (f" (--{self.kind})" if self.kind else "")
        if self.wanted is None:
            self.event(f"{run} begins.", "start")
        else:
            self.out.fields["to"] = self.wanted
            self.event(f"{run} to {self.wanted} begins.", "start")
        try:
            ending = self.attempt(given)
        except Interrupted as interrupt:
            self.report(self.interrupted(interrupt), notify=False)
            raise
        self.report(ending, notify=self.kind not in UNTOLD)
        if self.changed and ending.outcome == DONE and self.module.schema_only_reported:
            self.report_schema()
        return STATUS[ending.outcome]

    def report_schema(self):
        """The comparison with the target's fingerprint for a product that
        only reports it (``hooks.Module.schema_only_reported``, #3591),
        after the run is recorded and reported done: whatever goes wrong
        here, a call that could not be stopped too, is logged, and a signal
        costs only this comparison."""
        stands = "The update was finished and recorded before this."
        try:
            self.schema(self.target)
        except Interrupted:
            said = f"The comparison of the database was stopped. {stands}"
            self.event(said, "warning", step=self.stage)
            raise
        except Exception as error:
            why = str(error).rstrip(".")
            said = f"The database was not compared: {why}. {stands}"
            self.event(said, "warning", step=self.stage)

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
        there = self.record_there()
        if not (self.changed and there):
            # Any record there holds the site, this run's or one it found
            # (an interrupt while settling one, or in --record-running), but
            # for one a timer's run leaves unmarked.
            self.held_for_person = there and not self.next_settles()
            said = f"Interrupted at {stage}; the records are left as they are."
            if there and self.recorded and not self.resuming:
                # Its record is not marked failed: the next run undoes it
                # (HT-R-046), so a person need not work it out (#3577).
                said += (
                    " The change had not begun: the next run, or --record-running, "
                    "starts again what it stopped."
                )
            return Ending(INTERRUPTED, said, stage)
        self.held_for_person = True
        said = f"Interrupted at {stage}, past the point of no return: the site is "
        said += "held for a person."
        said += self.keep_failed() or " The change's record is marked failed."
        return Ending(INTERRUPTED, said, stage)

    def next_settles(self):
        """Whether the ``changing`` record there is the next firing's to
        settle, so no person is needed yet (*Proposed, #3574*): in a timer's
        run, one that can be read and is not marked failed."""
        if not self.by_timer:
            return False
        try:
            return not statefiles.read_changing(self.store, self.files)["failed"]
        except (OSError, ValueError):
            return False

    def attempt(self, given):
        """The stages, in order; return how the run ended, undone as its
        outcome says."""
        try:
            if found := defects(self.module):
                raise Ending(REFUSED, "Defect of this release: " + "; ".join(found))
            self.take_locks(given)
            self.rotate()
            if self.kind == INSTALL:
                return self.install_self()
            if self.timing is not None:
                self.timing.kept(self)
            self.records(given)
            if self.kind == RECORD:
                return self.record_running()
            if self.target is None:
                self.resolve()
            if self.resuming:
                self.resumed_to()
            if self.running.tag == self.target.tag:
                said = f"{shown(self.target.tag)} already runs; nothing to do."
                raise Ending(NOTHING, said)
            if self.timing is not None and (why := self.timing.installs(self.target)):
                raise Ending(DEFERRED, f"{why}.", "policy")
            if self.rechecked():
                return self.finish()
            # Stage 2's first, cheap ``busy``, before the units and any
            # self-update (HT-R-048's order): a busy site is spared the
            # prune, the pull and the hand-off.
            self.early_busy()
            # Every run that will install makes the units its own first, so
            # one that failed to is tried again at the next (HT-R-048).
            self.own_units(defer=self.by_timer)
            # An updater that will hand over leaves ``preflight`` and the
            # rest to the new one, which runs every stage again (HT-R-048).
            offer = self.offer()
            if offer is None:
                self.decide()
            self.room()
            source = self.pull(offer)
            if offer is not None:
                self.hand_over(offer, source)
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
            cause = None
            if outcome == REFUSED:
                cause = self.failure_cause(self.stage, "failed unexpectedly")
                if self.stage == LEFT_HANDOFF:
                    said += " This run stopped nothing, and the next one tries again."
            ending = Ending(outcome, said, self.stage, cause)
        else:
            return self.finish()
        return self.unwound(ending)

    def take_locks(self, given):
        """Take the server-wide lock, then the product's, or check the
        three a hand-off passed on (HT-R-050). The server-wide lock is
        never waited for long: a timer run that finds it held defers, and
        ``--now`` waits ``SERVER_WAIT``, then refuses. A run whose updater
        was replaced before it held them all goes no further
        (``not_replaced``); one handed over is not asked, since its record
        proves it (``handed``)."""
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
        self.not_replaced()

    def hold_own_file(self):
        """As the run begins, once its log is open: open the file it was
        started from, the installed updater or a copy, so that
        ``not_replaced`` can tell whether another run replaced it
        (*Proposed, #3636*)."""
        try:
            self.own_file = self.store.open_read(selfupdate.running_file(self.launcher))
        except FileNotFoundError:
            # The run did start from it, so it is gone since.
            self.own_gone = True
        except OSError:
            # No sign that it was replaced: the run goes on, and the step
            # that must read it refuses, notified (``identity``).
            pass

    def close_own_file(self):
        """Close what ``hold_own_file`` opened, if it is open still."""
        fd, self.own_file = self.own_file, None
        if fd is not None:
            self.store.close(fd)

    def not_replaced(self):
        """End a run when its path no longer holds the file it was started
        from (HT-R-051's **Replaced while it waited**, *Proposed, #3636*):
        this process is then the updater before, which would name itself
        with the new file's sha256, keep the new file as the previous copy
        and put its own units back. A timer's run is put off to the next
        firing, and a person's refused. The locks go first, so it is
        reported as a run that never got them is: logged, with no status
        file written, since that would name the updater before, and no
        notice."""
        path = selfupdate.running_file(self.launcher)
        if self.own_file is not None:
            there = selfupdate.still_there(self.store, self.own_file, path)
            self.close_own_file()
        else:
            there = not self.own_gone
        if there:
            return
        self.release()
        again = "Run it again" if self.now else "The timer's next firing tries again"
        raise Ending(
            REFUSED if self.now else DEFERRED,
            f"{path} is no longer the file this run was started from, so this run "
            f"changed nothing. {again}. If no file is there, run the "
            f"{selfupdate.INSTALL_SELF} of the newest release's updater, copied out "
            "of its verified image.",
        )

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
        refused, naming ``--record-running``), any other hand-off record,
        which a run cut short left, cleared or refused (``recover``), any
        unfinished change settled or refused (``unfinished``),
        and ``running_release`` compared with ``state.json`` (HT-R-033); in
        a resume, the failed change's running release instead."""
        files, self.stage = self.files, "records"
        try:
            self.store.close(self.store.open_trusted(files.directory))
        except (Untrusted, OSError) as error:
            # Only a directory that was opened and found wanting names a
            # cause (#3623). The status file is under it: with one that is
            # not there, is no directory or cannot be opened, that it was
            # told could not be kept, and every firing would tell it again.
            wanting = isinstance(error, Untrusted) and error.opened
            cause = self.failure_cause("state directory") if wanting else None
            why = f"{files.directory} cannot be used: {_why(error)}."
            raise Ending(REFUSED, why, cause=cause) from None
        # Until it is read (``unfinished``), any record there holds the site,
        # so a run refused before that (a damaged state.json) says so too.
        self.held_for_person = self.record_there()
        found = None if given is None else self.handed(given)
        try:
            damaged = self.failure_cause("state.json", "damaged")
            self.state = self.load(statefiles.read_state, files.state, damaged)
        except FileNotFoundError:
            how = "Record the running release with update --record-running."
            if self.kind == RECORD:
                # *Proposed (#3577):* the first state.json is P-12's, by hand.
                how = "--record-running records the running release only in one."
            said = f"{files.state} is missing. {how}"
            cause = self.failure_cause("state.json", "missing")
            raise Ending(REFUSED, said, cause=cause) from None
        if found is not None:
            self.take_over(found)
        elif records.present(self.store, files.handoff):
            self.recover()
        record = self.unfinished()
        if record is None and self.kind == RESUME:
            said = "No change is unfinished, so there is nothing to resume."
            raise Ending(REFUSED, said)
        if record is not None and (self.over(record) or not record["failed"]):
            # Every run's, whatever the policy says (HT-R-046): the timer's
            # too, outside its window or with updates off, so what a change
            # cut short had stopped runs again at the next firing.
            try:
                self.ready()
            except Ending as why:
                raise self.unsettled(record, why) from None
            record = self.settle(record)
        self.found = record
        if record is None and self.kind == RESUME:
            # Undone, so nothing had begun: the resume is an update to the
            # change's target (HT-R-046's "the run goes on").
            self.kind, self.wanted = None, self.wanted or self.undone_to
            self.despite = "Going on all the same, as a person's --resume does."
        # The timer's decision (*Proposed, #3574*): after the records that
        # hold or refuse every run, so Home still learns of those, and
        # before anything is fetched or asked of the product for an update.
        if self.timing is not None and (why := self.timing.timed(self)):
            raise Ending(NOTHING, f"Nothing to do now: {why}.", "policy")
        # Only now: a run refused above, or with nothing to do now, has
        # fetched nothing.
        self.ready()
        if self.kind == RECORD:
            return
        if record is not None:
            return self.resumed_from(record)
        if self.by_timer and (why := self.timing.asleep(self)):
            # Its first question of the product would start it (HT-R-036),
            # and so might a notice, so this names no cause, as in ``settle``.
            raise Ending(REFUSED, f"{why}.", "running_release")
        digest = self.hook("running_release")
        self.running = self.checked(
            "The running release",
            self.releases.identify,
            digest,
            cause=self.failure_cause("identify"),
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

    def ready(self):
        """Have ``releases`` make ready for this run, once: before a change
        cut short is settled, whose hooks may need it, or else once the
        run is to go on."""
        if not self.begun:
            self.stage, self.begun = "records", True
            cause = self.failure_cause("begin")
            self.checked(
                "The updater's own tools", self.releases.begin, self, cause=cause
            )

    def unfinished(self):
        """The ``changing`` record, if there is one (HT-R-046): a record
        there, readable or not, holds the site; a damaged one is refused,
        and so is one marked failed, but in the two runs a person asks for
        by name (``kind``). Return it, or None. The timer's turn it names
        is used (``spent``), however the change it records ended. One not
        marked failed needs no person yet in a timer's run, which settles it
        or leaves it to the next firing (*Proposed, #3574*); nor does one
        that is ``over``, whatever its mark."""
        if not self.held_for_person:
            return None
        record = self.load(statefiles.read_changing, self.files.changing, "held")
        self.spent = record.get("turn")
        failed = record["failed"] and not self.over(record)
        self.lost = failed and record["stage"] == "change"
        self.held_for_person = failed or not self.by_timer
        if failed and self.kind is None:
            raise self.held_refusal(record)
        return record

    def over(self, record):
        """Whether the change ``record`` names finished and was recorded, so
        that only its record is left to remove (``settle``), one a resume
        left marked failed too (*Proposed, #3664*). Never in
        ``--record-running``, which first sees that the site serves."""
        named = self.state["release"] == record["to_release"]
        return named and self.kind != RECORD

    def held_refusal(self, record, why=""):
        """The refusal of a run that the record holds for a person, in the
        recovery tools' words (#3550), which the runbook's refusals are
        listed by, with what a person can run (*Proposed, #3577*)."""
        marked = "is marked" if record["failed"] else "is not marked"
        said = (
            f"{self.files.changing} records a change to "
            f"{shown(record['to_release'])} that did not finish (at "
            f"{record['stage']}) and {marked} failed: the site is held for a "
            f"person.{why}"
        )
        return Ending(REFUSED, f"{said} {HELD_NEXT}", cause="held")

    def settle(self, record):
        """HT-R-046's next run, for a record not marked failed, or ``over``
        (*Proposed, #3577*), with the record's running and target releases as the
        hooks' context. A record whose target ``state.json`` already names
        was left by a run done but for its removal: it goes, logged; return
        None. A change cut short before it began (at the barrier
        or the backup, or at ``change`` when ``undo`` says nothing past the
        point of no return changed) is undone as an abandonment:
        ``barrier_off`` starts what it stopped, and the record goes, logged;
        return None. Any other (``undo`` left out, or failing, or
        ``barrier_off`` failing) is marked failed (``marked``), and return
        it so. But a timer's run marks it only when ``undo`` says the change
        began, or is left out (*Proposed, #3574*): a question with no answer
        or a start that failed, as just after a reboot, may pass, so the run
        refuses and the next firing tries again (``put_off``). Nor does it
        ask anything of a container runtime that does not run
        (``Timing.asleep``), since that would start it; nor have a notice
        sent then, which may need that runtime too. A record that cannot
        be removed is a failed try like the rest (``unsettled``)."""
        if self.state["release"] == record["to_release"]:
            # The change finished and was recorded (HT-R-019); only its
            # record's removal was cut short.
            self.forget_settled(record)
            self.held_for_person, self.undone_to = False, record["to_release"]
            said = f"The change to {shown(record['to_release'])} finished and was "
            self.event(f"{said}recorded: its record is removed.", "undo")
            return None
        if self.by_timer and (why := self.timing.asleep(self)):
            asleep = Ending(REFUSED, f"{why}.", "undo")
            raise self.put_off(record, asleep, cause=None)
        # The hooks' context is the record's, for these calls only: however
        # they end (an interrupt too), the run's own is put back.
        given, self.changing = self.target, record
        self.running, self.target = _release(record, "from"), _release(record, "to")
        try:
            if record["stage"] == "change" and self.hook("undo", default=NONE) is NONE:
                raise Ending(FAILED, "Nothing says whether it had begun.", "undo")
            self.hook("barrier_off")
        except Ending as why:
            began = (why.step, why.outcome) == ("undo", FAILED)
            if self.by_timer and not began:
                raise self.put_off(record, why) from None
            return self.marked(why)  # before ``finally``: the record's context
        finally:
            self.changing, self.running, self.target = None, None, given
        self.forget_settled(record)
        self.held_for_person, self.undone_to = False, record["to_release"]
        said = f"The change to {shown(record['to_release'])} cut short at "
        self.event(f"{said}{record['stage']} had not begun: undone.", "undo")
        return None

    def forget(self, turn):
        """Remove the ``changing`` record, once ``state.json`` names the
        timer's ``turn`` as used (None: no turn to keep), since until the
        status file is written, at the run's end, only the record does. One
        that cannot be written keeps the record (*Proposed, #3574*)."""
        self.stage = "record"
        if turn is not None and self.state.get("turn_used") != turn:
            self.state = {**self.state, "turn_used": turn}
            statefiles.write_state(self.store, self.files, self.state)
        self.store.remove(self.files.changing)

    def forget_settled(self, record):
        """``forget`` the record that ``settle`` is done with; one that
        cannot be is still the next firing's (``unsettled``)."""
        try:
            self.forget(self.spent)
        except Interrupted:
            raise
        except Exception as error:
            said = f"{self.stage} failed ({_why(error)})."
            cause = self.failure_cause(self.stage, "failed unexpectedly")
            why = Ending(REFUSED, said, self.stage, cause)
            raise self.unsettled(record, why) from None

    def unsettled(self, record, why):
        """How a run ends when a step of the engine's own around the undo
        fails, ``why``: ``ready`` before it, or ``forget`` after it. A
        timer's run ends as when the undo itself fails (``put_off``), so
        one change cut short is notified once whatever fails, firing after
        firing (HT-R-046, *Proposed, #3623*), and not while the container
        runtime is stopped. A person's run, who sees it, ends as it
        failed."""
        if not self.by_timer:
            return why
        cause = None if self.timing.asleep(self) else "undo"
        return self.put_off(record, why, cause)

    def put_off(self, record, why, cause="undo"):
        """The refusal of a timer's run that could not undo the change cut
        short now (*Proposed, #3574*): its record is left unmarked. The site
        is not held for a person: refused, as the status file says, firing
        after firing, it alerts as any update that cannot be installed. But
        what sends that alert may be among what the change had stopped, so
        with its ``cause`` it is also notified, once while it repeats; the
        release it names is the change's. One that finished, whose record
        alone is left (``settle``), is said to have."""
        self.wanted = record["to_release"]
        left = f"cut short at {record['stage']}, which this run could not undo"
        again = TRIED_AGAIN
        if self.state["release"] == record["to_release"]:
            left = "that finished, but this run could not remove its record"
            again = "The next firing of the timer tries again."
        return Ending(
            REFUSED,
            f"{self.files.changing} records a change to "
            f"{shown(record['to_release'])} {left}: {why.message} {again}",
            why.step,
            cause,
        )

    def marked(self, begun):
        """Mark the unfinished record failed now (HT-R-046), saying why, and
        refuse, holding the site, unless this is a resume or
        ``--record-running``, which go on from it; return the record."""
        self.held_for_person = True
        failed = self.keep_failed()
        record = {**self.changing, "failed": True}
        self.lost = record["stage"] == "change"
        why = f" This run marked it so: {begun.message}{failed}"
        if failed or self.kind is None:
            # Nothing of this run's own is left for the report to name.
            self.changing = None
            raise self.held_refusal(record, why)
        self.event(why.strip(), "mark", step="undo")
        return record

    def resumed_from(self, record):
        """A resume of the failed change ``record`` (HT-R-046), once what
        runs now is what the change left (``runs_now``). It goes on from
        the release the record went from, as ``state.json`` names it and
        its verified record names the image: the base its checks and the
        change need, whether the site is down or serves the target. Its
        target is the record's, unless ``--to`` names a newer one. The
        record is the run's own from here."""
        self.resuming, self.changing, self.recorded = True, record, True
        self.runs_now(record)
        self.stage = "running_release"
        self.running = self.checked(
            "The running release", self.releases.identify, record["from_image"]
        )
        if self.running.tag != record["from_release"]:
            raise Ending(
                REFUSED,
                f"The failed change went from {shown(record['from_release'])}, but "
                f"{self.files.state} names {shown(self.state['release'])}, and "
                f"that release's verified record does not name the image the "
                "change went from.",
                "running_release",
            )
        self.out.fields["from"] = self.running.tag
        if self.target is None and self.wanted is None:
            self.wanted, self.same_target = record["to_release"], True

    def runs_now(self, record):
        """Refuse a resume unless the site itself (``running_release``)
        runs the image the failed change went from or the one it went to,
        never trusting the record alone (HT-R-046, *Proposed, #3577*). A
        recovery tool, or a person, may have put another release there
        since; going on would then change it back, maybe to an older
        release (HT-R-016). A site that answers nothing (the change left
        it down) is taken as the record says, logged."""
        try:
            digest = self.hook("running_release")
        except Ending as unanswered:
            said = f"What runs cannot be read ({unanswered.message}), so the "
            said += f"failed change's record names it: {record['from_release']}."
            self.event(said, "check", step="running_release")
            return
        if digest in (record["from_image"], record["to_image"]):
            return
        raise Ending(
            REFUSED,
            f"{shown(str(digest))} runs, which the failed change neither went from "
            "nor to: the site was changed since. Once it serves, record the "
            "release that runs with --record-running.",
            "running_release",
        )

    def resumed_to(self):
        """A resume goes to the failed change's target or a newer release,
        never back behind what it began to install (HT-R-046)."""
        failed = self.changing
        there, began = tag_parts(self.target.tag), tag_parts(failed["to_release"])
        if there is None or began is None or there < began:
            raise Ending(
                REFUSED,
                f"A resume goes to {shown(failed['to_release'])}, which the failed "
                f"change began to install, or to a newer release, never to "
                f"{shown(self.target.tag)}.",
                "resolve",
            )

    def rechecked(self):
        """Whether a resume needed only the change's last checks, which
        passed (``recheck``, *Proposed, #3664*): nothing was stopped, so
        there was no busy site to spare and no barrier, and the release is
        recorded as after any update. Only for the very image the change
        went to, by its own release's updater (none left to install), and
        without ``--to``, with which a person has the whole upgrade run.
        The product's proof decides; without it the resume runs in full,
        logged with why. The database is compared with the target's
        fingerprint where ``change`` has it done: the failed change ended
        before that."""
        change, target = self.changing, self.target
        if not self.same_target or target.image != change["to_image"]:
            return False
        if self.module.hooks.get("recheck") is None or self.offer() is not None:
            return False
        answer = self.hook("recheck", target)
        if answer is not True:
            why = shown(str(answer or "no answer"))
            said = f"The last checks alone are not enough ({why}): the "
            self.event(f"{said}whole upgrade is made again.", "check", step="recheck")
            return False
        # As after ``change``: a failure from here on is past it.
        self.changed = True
        if not self.module.schema_only_reported:
            self.schema(target)
        return True

    def resolve(self):
        """Stage 1's resolution (Proposed, "A run"), once the run holds the
        locks and has read the records, so a run put off or refused at
        the locks, or by an unfinished change, has fetched nothing: the
        release ``releases.resolve`` names for the tag wanted (the
        eligible one for None), given the running release (HT-R-015 walks
        the releases newer than it). Like any check of the core it runs
        with the run's signal handlers in place, within the short limit
        of a step that changes nothing (``hooks.SHORT``, its calls each
        bounded by their own limits): its failure, or a release named after
        the limit, refuses the run, logged, and is notified once while it
        repeats (``failure_cause``, *Proposed, #3623*). A release not old
        enough yet is no failure. ``NoneEligible`` is refused like any
        failure, but counts as a successful check, even after the limit:
        it is a complete, verified answer (*Proposed, #3642*)."""
        self.stage, asked = "resolve", self.wanted
        begun = self.supervisor.syscalls.now()
        try:
            target = self.releases.resolve(self.wanted, self.running)
        except Interrupted:
            raise
        except NotYet as young:
            # The list was fetched and verified: a check that succeeded.
            self.resolved, self.wanted = True, young.tag
            # Without a time nothing can be said of when it may be installed.
            self.answer = (asked, young.ready and young.tag, young.ready)
            raise Ending(DEFERRED, f"{young}.", "resolve") from None
        except Exception as error:
            self.resolved = isinstance(error, NoneEligible)
            if self.resolved and asked is None:
                self.answer = (None, None, None)
            why = f"The target cannot be named: {_why(error)}."
            cause = self.failure_cause("resolve")
            raise Ending(REFUSED, why, "resolve", cause) from None
        elapsed = self.supervisor.syscalls.now() - begun
        if elapsed > SHORT:
            why = "Resolving the target overran its limit of "
            why += f"{SHORT:g} s ({elapsed:g} s)"
            self.event(why, "limit", step="resolve", limit=SHORT, elapsed=elapsed)
            cause = self.failure_cause("resolve", "overran")
            raise Ending(REFUSED, f"{why}.", "resolve", cause)
        self.resolved = True
        self.target, self.wanted = target, target.tag
        self.answer = (asked, target.tag, None)
        self.out.fields["to"] = target.tag
        self.event(f"The target is {shown(target.tag)}.", "check", step="resolve")

    def wanted_tag(self):
        """The tag the run is to, for its report: the target's once
        resolved, else as asked (None for the eligible release)."""
        return self.wanted if self.target is None else self.target.tag

    def handed(self, given):
        """The hand-off record, read and checked to name this run before
        anything else is read (HT-R-050); anything else is a refusal that
        leaves it for the next run (``recover``). Its causes are not
        ``left_handoff``'s, whose notice, when that run cannot clear it
        either, is the one that says the way on."""
        path = self.files.handoff
        cause = self.failure_cause
        try:
            found = statefiles.read_handoff(self.store, self.files)
        except FileNotFoundError:
            said = f"No hand-off record is at {path}."
            missing = cause(LEFT_HANDOFF, "missing")
            raise Ending(REFUSED, said, cause=missing) from None
        except ValueError as error:
            said = f"{path} cannot be used: {error}."
            damaged = cause(LEFT_HANDOFF, "damaged")
            raise Ending(REFUSED, said, cause=damaged) from None
        wrong = handoff.differences(
            found, self.run_id, self.host.pid(), self.identity(), self.wanted, given
        )
        if wrong:
            said = f"{path} is not this run's: its {', '.join(wrong)} differ."
            raise Ending(REFUSED, said, cause=cause(LEFT_HANDOFF, "another run's"))
        return found

    def recover(self):
        """Clear a hand-off record that is not this run's, which a run
        killed between writing it and the take-over left (HT-R-051's **Cut
        short**, *Proposed, #3635*), and let the run go on; or refuse
        (``left_handoff``). That run stopped nothing, so the installed
        updater, told by its file's sha256, is all there is to settle:

        - the one taking over: the swap happened, but not the take-over. It
          is looked for first: an updater before #3636 that waited for the
          locks while another run replaced it names its own release with the
          new file's sha256 as the one handing over, so the two may be the
          same bytes, and only this one's release comes from a verified
          record;
        - the one handing over: the swap never happened; a new file left
          beside it goes, once its sha256 proves it the hand-off's;
        - neither: the record is stale if the installed updater is the one
          that runs and its own release's verified record names it
          (``proved``); otherwise nobody can tell, so it is refused.

        Then ``state.json``'s ``updater`` names the installed one, and only
        then the record goes. Each step may be cut short and made again by
        the next run, which finds the record while anything is left to do;
        a step that fails refuses, the record left. The event is notified
        once the record is gone, so never twice; a kill just before that
        leaves it told by the log alone, which nobody needs to act on.

        A timer's run whose policy lets it install nothing only says what
        it found: it replaces no updater, so nothing it does needs the
        record gone. One outside its window does clear it, as it settles a
        change cut short."""
        self.stage = LEFT_HANDOFF
        try:
            found = statefiles.read_handoff(self.store, self.files)
        except (OSError, ValueError) as error:
            raise self.left_handoff(None, _why(error), OWN_WAY) from None
        said, leaves = self.said_of_handoff(found), self.only_checks()
        if leaves:
            said += " This run may install nothing, so it leaves the record."
        self.event(said, LEFT_HANDOFF, step=LEFT_HANDOFF)
        if leaves:
            self.stage = "records"
            return
        installed = selfupdate.installed_path(self.module.name)
        try:
            sha256 = selfupdate.identity(self.store, None, installed)["sha256"]
        except selfupdate.FAULTS as error:
            why = f"The installed updater, {installed}, cannot be read: {_why(error)}."
            raise self.left_handoff(found, why, ASIDE_WAY) from None
        new = None
        if sha256 == found["to"]["sha256"]:
            release = found["to"]["release"]
            how = "after the new updater was put in place, before it took over"
        elif sha256 == found["from"]["sha256"]:
            release, new = found["from"]["release"], found["to"]["sha256"]
            how = "before the new updater was put in place"
        else:
            # Not "since": a hand-off that a copy run by hand began, cut
            # short before its swap, finds the updater that was there.
            release = self.proved(found, installed, sha256)
            how = "and the installed updater is another one, now verified"
        self.stage = LEFT_HANDOFF
        removed = selfupdate.clear(self.store, installed, new)
        self.state = {**self.state, "updater": {"release": release, "sha256": sha256}}
        statefiles.write_state(self.store, self.files, self.state)
        self.store.remove(self.files.handoff)
        target = found["target"]["release"]
        said = (
            f"The hand-off for {shown(target)} was cut short {how}. That run "
            f"had stopped nothing. The installed updater is {shown(release)}; "
            "the hand-off's record is removed"
        )
        said += f", and so is {', '.join(removed)}" if removed else ""
        said += "."
        self.event(said, LEFT_HANDOFF, step=LEFT_HANDOFF)
        if self.kind not in UNTOLD:
            # The hand-off's own outcome, never this run's.
            told = Ending(INTERRUPTED, said, LEFT_HANDOFF)
            self.send("notify", told, target)
        self.stage = "records"

    def only_checks(self):
        """Whether this is a timer's run that the policy lets install
        nothing at any time (HT-R-048's "a run that only checks"): checking
        or installing off, the campaign hold, or no policy it can use."""
        loaded = self.timing.loaded if self.by_timer else None
        if loaded is None:
            return False
        return loaded.barred is not None or self.timing.off()

    def proved(self, found, installed, sha256):
        """The release of the installed updater, which is neither one the
        hand-off record ``found`` names, once it is proved genuine as
        ``--install-self`` proves itself: it is the one that runs, and its
        own release's verified record names its ``sha256``. Otherwise the
        run is refused, since only a person can say what put it there."""
        running = selfupdate.running_file(self.launcher)
        there = f"The installed updater, {installed} (sha256 {sha256}), is neither"
        if running != installed:
            why = f"{there}, and this run was started from another, {running}."
            raise self.left_handoff(found, why, OWN_WAY)
        own = self.identity()
        there = f"{there}: it says it is {shown(own['release'])}"
        try:
            self.ready()
            record = self.checked(
                "The installed updater's own release",
                self.releases.record,
                own["release"],
            )
        except Ending as unproved:
            why = f"{there}, which cannot be verified now. {unproved.message}"
            raise self.left_handoff(found, why, WAIT_WAY) from None
        if own["sha256"] != sha256 or (record.updater or {}).get("sha256") != sha256:
            why = f"{there}, whose verified release record does not name it."
            raise self.left_handoff(found, why, COPY_WAY)
        return own["release"]

    def said_of_handoff(self, found):
        """What a hand-off record ``found`` that a run cut short left says."""
        return (
            f"{self.files.handoff} records a hand-off from updater "
            f"{shown(found['from']['release'])} to updater "
            f"{shown(found['to']['release'])}, for "
            f"{shown(found['target']['release'])}, that a run cut short left."
        )

    def left_handoff(self, found, why, way):
        """The refusal of a run that cannot clear a hand-off record a run
        cut short left (``recover``), ``found`` (None for one that cannot
        be read), and ``why``: it names the updaters and the target the
        record names, the installed updater, and the ``way`` on for that
        reason (``OWN_WAY`` and the others), by ``--install-self``
        (HT-R-052). Notified once while it repeats: every run that may
        install meets it, trying again."""
        installed = selfupdate.installed_path(self.module.name)
        if found is None:
            to = "the newest release's updater"
            said = f"{self.files.handoff} records an unfinished hand-off, but "
            said += f"cannot be read ({why})."
        else:
            to = f"updater {shown(found['to']['release'])}"
            said = f"{self.said_of_handoff(found)} {why}"
        install = selfupdate.INSTALL_SELF
        copy = f"the {install} of {to}, copied out of its release's verified image"
        # Not under its own name: the copy may be there, as the runbook has it.
        aside = ROOT_HOME / f"{installed.name}.aside"
        way = way.format(install=install, installed=installed, copy=copy, aside=aside)
        said += f" No update goes on until it is cleared. {way}"
        return Ending(REFUSED, said, LEFT_HANDOFF, LEFT_HANDOFF)

    def take_over(self, found):
        """Take over a handed-over run: ``state.json``'s ``updater`` names
        this updater, then the record goes, logged (HT-R-050). Its units
        are put in once the run is known to install (``own_units``)."""
        self.stage = "handoff"
        self.state = {**self.state, "updater": self.updater}
        statefiles.write_state(self.store, self.files, self.state)
        self.store.remove(self.files.handoff)
        given = found["from"]["release"]
        self.event(f"Took over the run from updater {shown(given)}.", "handoff")

    def identity(self):
        """This updater's identity, its release and sha256 (HT-R-051): the
        sha256 read once, from the file the run started from, when it was
        not given; one that cannot be read refuses the run."""
        if "sha256" not in self.updater:
            path = selfupdate.running_file(self.launcher)
            try:
                found = selfupdate.identity(self.store, self.updater["release"], path)
            except (Untrusted, OSError, ValueError) as error:
                why = f"The updater that runs, {path}, cannot be read: {_why(error)}."
                cause = self.failure_cause("updater")
                raise Ending(REFUSED, why, SELF_UPDATE, cause) from None
            self.updater = found
        return self.updater

    def own_units(self, defer=False):
        """Make the updater's units this updater's own (HT-R-048, The
        units), in every run that will install and in ``--install-self``:
        those that differ written, then systemd told to read them again.
        So units that could not be put in, or a reload that failed, are
        tried again by the next such run. With ``defer`` (a timer's run,
        which lives in the service unit it was started in, perhaps the
        updater's before), the limits that unit gives (``systemctl show``)
        are compared first, and if they are less than this updater's own
        declare, the units are put in and read again and the run ends
        deferred, with nothing stopped: the next firing starts under them
        (#3523's Q3). When they were in already, something else gives
        less (a drop-in, or a reload owed), which a person may need to
        see: that deferral, and any refusal here, is notified once while
        it repeats (``UNITS``). A product with no units has nothing to
        install."""
        units = self.module.units
        if not units:
            return
        self.stage = UNITS
        short = self.short_limits() if defer else None
        try:
            written = selfupdate.install_units(self.store, units)
        except (Untrusted, OSError, ValueError) as error:
            why = f"The updater's units could not be written: {_why(error)}."
            raise Ending(REFUSED, f"{why} {UNITS_AGAIN}", UNITS, UNITS) from None
        if written or short is not None:
            self.ask("telling systemd to read the units again", selfupdate.RELOAD)
        if written:
            said = f"The updater's units are now this one's: {', '.join(written)}."
            self.event(said, UNITS, step=UNITS)
        if short is not None:
            said = (
                "This run lives in a service unit that gives less than this "
                f"updater's own: {short}. "
            )
            if written:
                said += "This updater's units are in; "
            else:
                said += (
                    "This updater's units were in already, so something else "
                    "gives it less (a drop-in, or a reload not made till now); "
                    "systemd has read them again, and "
                )
            said += "the next firing of the timer starts under them."
            raise Ending(DEFERRED, said, UNITS, None if written else UNITS)

    def short_limits(self):
        """Why the service unit this run lives in gives less than this
        updater's own (``selfupdate.short_limits``), or None."""
        product = self.module.name
        unit = selfupdate.service(product)
        argv = (str(SYSTEMCTL), *selfupdate.LIMITS_ASKED, unit)
        said = self.ask(f"asking systemd how {unit} stops", argv)
        return selfupdate.short_limits(self.module.units, product, said)

    def ask(self, what, argv):
        """Run one of the units' calls of systemd, unheld; return what it
        wrote, or refuse the run saying why it gave no answer."""
        call = Call(what, argv, selfupdate.ASK, selfupdate.ASK_GRACE, env=())
        try:
            result = self.plain_run(call)
        except (Interrupted, Unfinished):
            raise
        except Exception as error:
            said = f"{what} failed: {_why(error)}. {UNITS_AGAIN}"
            raise Ending(REFUSED, said, UNITS, UNITS) from None
        code, words = program_answer(result, "systemctl")
        if code != 0:
            said = f"{what} failed: {words}. {UNITS_AGAIN}"
            raise Ending(REFUSED, said, UNITS, UNITS)
        return (result.output or b"").decode("utf-8", "replace")

    def offer(self):
        """The updater the target's verified record offers when this run is
        to update itself to it first (HT-R-048, ``selfupdate.chosen``), or
        None. One that may not be (no updater named, a hand-off number it
        does not take, another of this updater's own release) refuses the
        run with nothing copied; it is notified once while it repeats."""
        self.stage = SELF_UPDATE
        release = self.updater["release"]
        try:
            return selfupdate.chosen(
                release, self.target, lambda: self.identity()["sha256"]
            )
        except selfupdate.Failed as failed:
            raise Ending(REFUSED, str(failed), SELF_UPDATE, SELF_UPDATE) from None

    def hand_over(self, offer, source):
        """Update itself to ``offer``, the target's updater, which the
        product took out of its verified image to ``source``, and hand the
        run over to it (HT-R-049, HT-R-050): proved and tried, the hand-off
        record written, swapped in with this one kept as the previous copy,
        then this process replaced by it, its three locks inherited. It
        returns only by raising: a failure is HT-R-052's refusal
        (``self_update_failed``). A signal counted before the rename
        removes the new file and the record; one counted after it leaves
        both, for the next run (HT-R-051). An exec that fails with a signal
        counted meanwhile is still a failed exec, undone and reported."""
        installed = selfupdate.installed_path(self.module.name)
        running = selfupdate.running_file(self.launcher)
        to = {"release": offer["release"], "sha256": offer["sha256"]}
        new, step, swapped = None, "prove", False
        self.identity()  # the hand-off record's ``from``
        # What earlier writes cut short left beside the installed updater
        # goes first (R-DUR-26).
        self.sweep(installed, SELF_UPDATE)
        try:
            new, _ = selfupdate.prove(
                self.store,
                self.plain_run,
                installed,
                source,
                to,
                self.launcher[:-1],
                self.environment,
            )
            self.event(f"Updater {to['release']} passed its self-test.", SELF_UPDATE)
            step = "record"
            statefiles.write_handoff(self.store, self.files, self.handoff_fields(to))
            step = "swap"
            selfupdate.swap(self.store, installed, new, running, self.supervisor.check)
            new, swapped, step = None, True, "exec"
            self.event(f"Handing the run over to updater {to['release']}.", "handoff")
            # What ``begin`` made (the working directory) goes now: the new
            # updater makes its own, and nothing after the exec cleans up.
            self.begun = False
            self.releases.end()
            fds = [lock.fd for lock in self.held]
            argv = selfupdate.handoff_argv(
                self.launcher[:-1], installed, self.run_id, fds
            )
            self.supervisor.replace(argv, self.environment, fds)
        except Interrupted:
            if not swapped:
                self.undo_self_update(installed, new, swapped)
            raise
        except Exception as error:
            if isinstance(error, selfupdate.Failed):
                swapped = swapped or error.swapped
            failed = self.self_update_failed(step, error, installed, new, swapped)
            raise failed from None
        said = "The exec of the new updater returned."
        raise Ending(REFUSED, said, SELF_UPDATE, SELF_UPDATE)

    def sweep(self, installed, step):
        """Remove what atomic writes cut short left beside the installed
        updater (``selfupdate.sweep``, R-DUR-26), logged at ``step``, before
        a self-update or ``--install-self`` writes there."""
        if removed := selfupdate.sweep(self.store, installed):
            said = f"Removed what writes cut short left: {', '.join(removed)}."
            self.event(said, step)

    def handoff_fields(self, to):
        """The hand-off record's fields (HT-R-051), but its number."""
        target = self.target
        fields = {"run": self.run_id, "time": timestamp(self.host.now())}
        fields["options"] = {"arguments": self.arguments}
        fields["target"] = {"release": target.tag, "sha256": target.record.sha256}
        fields |= {"from": self.updater, "to": to, "pid": self.host.pid()}
        locked = [lock.fd for lock in self.held]
        return fields | {"start_time": self.host.start_time(), "locks": locked}

    def undo_self_update(self, installed, new, swapped):
        """HT-R-052's step 1: the new file removed, the previous copy put
        back if it was swapped in, and the hand-off record removed; return
        what could not be undone, in words (empty when all was). It runs
        as a cleanup, signals only counted (``Supervisor.cleanup``): an
        exec that failed unblocks the signals, and one pending then would
        otherwise stop the read that puts the previous copy back, leaving
        the new updater, the record, and no word of the failure."""
        left = []

        def put_back():
            """The previous copy back, or why not, in ``left``."""
            try:
                selfupdate.put_back(self.store, installed)
            except selfupdate.Failed as failed:
                left.append(str(failed))

        def forget():
            """The hand-off record removed, or why not, in ``left``."""
            try:
                self.store.remove(self.files.handoff)
            except Exception as error:
                said = f"{self.files.handoff} could not be removed ({_why(error)})."
                left.append(said)

        steps = [lambda: selfupdate.discard(self.store, new)]
        steps += [put_back] if swapped else []
        for _, error in self.supervisor.cleanup([*steps, forget]):
            left.append(f"The undo failed ({_why(error)}).")
        return " ".join(left)

    def self_update_failed(self, step, error, installed, new, swapped):
        """A self-update that failed before the exec, or an exec that
        returned an error (HT-R-052): undone (``undo_self_update``), and a
        refusal saying where, why and what runs, notified once while it
        repeats. The site is as this run found it: this run stopped
        nothing, and in a resume the failed record stays as it was, the
        site held for a person (HT-R-052's "What it leaves")."""
        left = self.undo_self_update(installed, new, swapped)
        why = str(error) if isinstance(error, selfupdate.Failed) else _why(error)
        said = (
            f"The updater could not update itself to {self.target.tag} at {step}: "
            f"{why.removesuffix('.')}."
        )
        if swapped and not left:
            said += f" The updater before it is back at {installed}."
        said += f" {left}" if left else ""
        if self.resuming:
            said += (
                " The site is as the failed change left it, held for a person; "
                "its record is unchanged by this run."
            )
        else:
            said += f" The site runs {self.running.tag}, unchanged by this run."
        return Ending(REFUSED, said, SELF_UPDATE, SELF_UPDATE)

    def install_self(self):
        """``--install-self`` (HT-R-052's way out by hand), under the locks:
        with ``state.json`` there and no ``changing`` record but one marked
        failed, and its own pinned cosign in place (``releases.begin``),
        the updater that runs is installed once its own release's verified
        record (``releases.record``) names its sha256 and its release is no
        older than the installed updater's; then its units, ``state.json``'s
        ``updater`` and the hand-off record removed. Nothing else changes,
        and the status file says the site as it was: held for a person
        while a failed record is there, with no release named as running
        once one failed at ``change`` (HT-R-031), and its last check kept
        (``last_check``), since no release was checked.
        Return how the run ended."""
        files, self.stage = self.files, INSTALL
        self.held_for_person = self.record_there()
        try:
            self.state = self.load(statefiles.read_state, files.state)
        except FileNotFoundError:
            how = "Record the running release with update --record-running first."
            raise Ending(REFUSED, f"{files.state} is missing. {how}") from None
        if self.held_for_person:
            record = self.load(statefiles.read_changing, files.changing, "held")
            self.lost = record["failed"] and record["stage"] == "change"
            if not record["failed"]:
                raise self.held_refusal(record)
        self.ready()
        own = self.identity()
        tag = own["release"]
        found = self.checked("This updater's own release", self.releases.record, tag)
        offered = found.updater or {}
        if offered.get("sha256") != own["sha256"]:
            raise Ending(
                REFUSED,
                f"This updater is not the one {tag}'s verified release record "
                f"names (its sha256 is {own['sha256']}).",
                INSTALL,
            )
        installed = selfupdate.installed_path(self.module.name)
        self.older(installed, own)
        running = selfupdate.running_file(self.launcher)
        if running != installed:
            self.sweep(installed, INSTALL)
            try:
                selfupdate.install(
                    self.store, installed, running, own["sha256"], self.supervisor.check
                )
            except selfupdate.Failed as failed:
                raise Ending(REFUSED, str(failed), INSTALL) from None
            self.event(f"Installed updater {tag} at {installed}.", INSTALL)
        self.own_units()
        self.state = {**self.state, "updater": own}
        statefiles.write_state(self.store, files, self.state)
        if self.store.remove(files.handoff):
            self.event(f"Removed the hand-off record {files.handoff}.", INSTALL)
        return Ending(DONE, f"Updater {tag} is installed, with its units.")

    def older(self, installed, own):
        """Refuse ``--install-self`` of an updater (``own``, its identity)
        older than the one installed (HT-R-048's "Never older"), whose
        release is read from the file itself, never from ``state.json``
        alone: a hand-off cut short past the swap leaves that naming the
        updater before (``selfupdate.installed_release``). The identities
        the records name (the hand-off record's, ``state.json``'s) count
        only for the file whose sha256 they give."""
        named = [self.state.get("updater") or {}]
        if records.present(self.store, self.files.handoff):
            try:
                found = statefiles.read_handoff(self.store, self.files)
                named += [found["to"], found["from"]]
            except (OSError, ValueError):
                pass  # damaged: it names nothing this run trusts
        try:
            there = selfupdate.installed_release(self.store, installed, own, named)
        except selfupdate.Failed as failed:
            raise Ending(REFUSED, str(failed), INSTALL) from None
        tag = own["release"]
        if there is not None and (tag_parts(tag) or ()) < (tag_parts(there) or ()):
            why = f"The installed updater, {there}, is newer than this one, {tag}."
            raise Ending(REFUSED, why, INSTALL)

    def early_busy(self):
        """Stage 2's first, cheap ``busy`` (HT-R-048's order; #3616), in
        every run that will install: a timer's run its policy lets
        install, ``--now``, ``--resume`` and a handed-over run, which
        starts again at stage 1. It runs under the locks, since its calls
        are held (HT-R-035). Busy ends the run deferred at step ``busy``,
        exactly as stage 4's first ``busy`` does (``BUSY``, HT-R-031: no
        turn used, and no cause named, so notified only in a resume that
        holds a failed record), before anything of stage 3.

        A check that fails or gives no answer does not defer
        (*Proposed, #3616*): it is logged as a ``check`` event naming
        why, and the run goes on, since stage 4's two checks still put
        the firing off at no answer before anything stops (HT-R-022,
        HT-R-023). It is no time the site could not be told either
        (``busy_said`` stays as it was, #3628): only those two checks
        are. An answer here, busy or idle, is kept. A
        product's ``busy`` may fail where a later step refuses:
        Stewardship's, on a running release too old for the updater,
        which ``preflight`` refuses, or ``prune`` first in a run that
        will hand over, since that run skips ``preflight`` (HT-R-048).
        That refusal is a trouble the status file keeps (``last_check``
        refused, ``waiting``), which Home shows and the portal's alert on
        a lasting trouble can see; deferring here would hide it behind a
        busy deferral, which carries the last check over (``BUSY``), at
        every firing. That refusal is notified once while it repeats
        (``failure_cause``, #3619). The failure here is only logged
        (*Proposed, #3619*), since it ends nothing: what then ends the run
        is notified if it is a failure of stages 2 and 3, and if stage 4's
        first ``busy`` fails too, that deferral names a cause of
        ``busy``'s (``first_busy``), so a ``busy`` that always fails is
        notified once while it repeats. A call that could not be stopped
        (``Stuck``) or a signal (``Interrupted``) still ends the run."""
        try:
            reasons = self.hook("busy")
        except Ending as failed:
            # ``hook``'s own words: "busy: why." (a ``HookFailed``, an
            # unexpected error or an overrun; an overrun is also logged
            # there, as a ``limit`` event).
            why, self.busy_failed = failed.message, failed.how
        else:
            if isinstance(reasons, list | tuple):
                self.busy_said = _said(reasons)
                self.answered("busy", reasons, DEFERRED, "The site is busy")
                return
            why, self.busy_failed = "busy gave no list of reasons.", "no answer"
        # Not "goes on" alone: the barrier's checks are where no answer
        # puts the firing off.
        said = "The first busy check could not tell whether the site is busy, "
        said += f"so the two checks at the barrier decide: {why}"
        self.event(said, "check", step="busy")

    def decide(self):
        """Stage 2's ``preflight``, given the target: any reason refuses.
        It runs under the locks, since its calls are held; an updater that
        hands over leaves it to the new one (HT-R-048). Its refusal is
        notified once while it repeats (*Proposed, #3574*): it is the
        product's condition for a person to put right, which the timer
        would otherwise meet at every firing in the window unseen. Its
        reasons, or no answer, are cause "preflight"; one it raises, or a
        crash or an overrun, is ``hook``'s (``failure_cause``, #3619)."""
        reasons = self.hook("preflight", self.target, default=[])
        said = "It cannot be installed now"
        self.answered("preflight", reasons, REFUSED, said, cause="preflight")

    def room(self):
        """Prune to the steady state, then check the disk, before anything
        is pulled (HT-R-020)."""
        self.hook("prune", self.running, self.target)
        self.disk(self.hook("disk_needs", self.target))

    def pull(self, offer=None):
        """The target's images (``images``, given its verified record),
        verified and pulled by digest. An updater that will hand over to
        the target's ``offer`` (HT-R-048) pulls the product's own image
        alone, reads nothing else of the record, and has the product take
        that updater out of it, instead of the target's other files;
        return where it is, else None. No list of digests is the hook's
        failure, notified as any other, as ``disk_needs``' (#3619). The
        fetch's own failure has one cause in both runs (*Proposed, #3623*),
        since the same registry or signature may fail in either, and in
        the new updater's run after a hand-off."""
        failed = self.failure_cause("fetch")
        if offer is None:
            digests = self.hook("images", self.target)
            if not isinstance(digests, list | tuple):
                cause = self.failure_cause("images", "no answer")
                raise Ending(REFUSED, "images gave no answer.", "images", cause)
            fetch = self.releases.fetch
            what = "The target's images"
            self.checked(what, fetch, self.target, digests, cause=failed)
            return None
        self.stage = SELF_UPDATE
        return self.checked(
            "The target's image and its updater",
            lambda: self.releases.fetch(self.target, [self.target.image], offer),
            cause=failed,
        )

    def checks(self):
        """The rest of stage 3: the database compared with the running
        release's fingerprint (HT-R-042), a difference refusing the update.
        A resume, which none refuses, compares as the failed change's
        ``migrations`` say (HT-R-046): none, with the running release's;
        finished, with its target's; partly done, not at all, so the
        comparison after the change decides."""
        migrations = self.changing["migrations"] if self.resuming else "none"
        if migrations == "none":
            self.schema(self.running)
        elif migrations == "finished":
            self.schema(_release(self.changing, "to"))
        else:
            said = "The database against a fingerprint: not compared, since the "
            said += "failed change's migrations may be partly done."
            self.event(said, "check", step=self.stage)

    def schema(self, release):
        """Compare the live schema (``schema_read``, read with
        ``release``'s image) with ``release``'s fingerprint (HT-R-042,
        HT-R-043). A difference is judged by ``differs``."""
        fingerprint = self.hook("schema_read", release)
        cause = None if self.changed else "schema"
        what = f"The database against {release.tag}'s fingerprint"
        try:
            self.checked(
                what, self.releases.check_schema, release, fingerprint, cause=cause
            )
        except Differs as found:
            self.differs(f"{what}: {found}")

    def differs(self, said):
        """What follows from a database that differs, ``said`` in whole
        sentences. Before the change it refuses the update (HT-R-042),
        notified once while it repeats and naming the way on for a person,
        unless the run goes on ``despite`` it, logged. The next run after a
        change cut short needs no such exception: that change is undone only
        when it is proved that it had not begun, so the database is still the
        running release's, and any other is ``--resume``'s alone. After the
        change it fails the update (HT-R-043), or is only logged for a
        product that only reports it yet (``schema_only_reported``)."""
        if self.changed and not self.module.schema_only_reported:
            raise Ending(FAILED, said, self.stage)
        why = self.despite
        if self.changed:
            why = ONLY_REPORTED
        elif why is None:
            # Always the refused release: the timer passes over releases too
            # young for it, which a bare ``--now`` would install.
            tool = f"parishkit-{self.module.name}-update"
            way = DIFFERS_NEXT.format(tool=tool, tag=self.target.tag)
            raise Ending(REFUSED, f"{said} {way}", self.stage, "schema")
        self.event(f"{said} {why}", "check", step=self.stage)

    def checked(self, what, function, *arguments, cause=None):
        """Run one of ``releases``' checks, logged with its result (the
        words it returns, if any); any failure ends the run refused before
        the change, failed after. That two differ is ``schema``'s to judge."""
        try:
            result = function(*arguments)
        except (Interrupted, Differs):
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
        may be the product's own account's. No answer is the hook's
        failure, notified as any other (``failure_cause``, #3619); a
        directory that cannot be checked is this check's (*Proposed,
        #3623*), another trouble than too little room ("disk")."""
        if not isinstance(needs, dict):
            cause = self.failure_cause("disk_needs", "no answer")
            raise Ending(REFUSED, "disk_needs gave no answer.", "disk_needs", cause)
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
                cause = self.failure_cause("disk")
                raise Ending(REFUSED, why, "disk_needs", cause) from None
            need, _, first = devices.get(device, (0, room, directory))
            devices[device] = (need + size, room, first)
        for need, room, directory in devices.values():
            if room is None or room < need:
                free = "an unknown amount" if room is None else _gib(room)
                raise Ending(
                    REFUSED,
                    f"Not enough disk space: {directory} needs {_gib(need, up=True)}, "
                    f"and {free} is free.",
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
        once the window has closed or a hold was set meanwhile. A resume
        makes the same checks of the site as it is now, whatever the
        failed change's record says of the writers (a recovery tool or a
        person may have started them again since), but writes no new
        record, the failed one kept, and takes no backup, the failed
        change's pre-change copy kept (HT-R-046)."""
        self.first_busy()
        if self.timing is not None:
            self.stage = "policy"
            if why := self.timing.last_look(self):
                raise Ending(DEFERRED, f"Not now: {why}.", "policy")
        if not self.resuming:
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
        reasons = self.asked_busy()
        self.answered("busy", reasons, DEFERRED, _busy_words(reasons))
        stopped = self.hook("quiesce", default=NONE) is not NONE
        if self.resuming:
            if stopped:
                self.progress(writers_stopped=True)
            return
        self.progress(stage="backup", **({"writers_stopped": True} if stopped else {}))
        self.saved = self.hook("backup")

    def first_busy(self):
        """Stage 4's first ``busy``: busy, a failure or no answer defers
        (HT-R-022). A site found busy names no cause, nor does a failure
        here alone, since stage 4's checks are where no answer counts as
        busy. *(Proposed, #3619)* But when stage 2's cheap ``busy`` failed
        too in this run (``busy_failed``), the deferral names the cause
        ``busy: how``, how this one failed ("refused", "failed
        unexpectedly", "overran" or "no answer"): else a ``busy`` that
        always fails would defer at every firing, notified never, its
        last check a deferral, and seen only on Home. It is the run's only
        cause, so it is notified once while it repeats, as a failure of
        stage 2's hooks is (HT-R-031)."""
        try:
            reasons = self.asked_busy()
        except Ending as failed:
            if self.busy_failed is not None:
                failed.cause = f"busy: {failed.how}"
            raise
        cause = None
        if self.busy_failed is not None and not isinstance(reasons, list | tuple):
            cause = "busy: no answer"
        said = _busy_words(reasons)
        self.answered("busy", reasons, DEFERRED, said, cause=cause)

    def asked_busy(self):
        """One of stage 4's two ``busy`` checks: its answer, and what it
        said kept in ``busy_said`` (*Proposed, #3628*). A failure (raised
        on, as ``hook``'s ``Ending``) or no list of reasons is
        ``NO_ANSWER``: the firing is put off as for a busy site, with
        nothing changed, and tried again at the next one (HT-R-022), but
        the status file counts it as a time the site could not be told
        (``busy_status``), not as a night put off because it was busy."""
        try:
            reasons = self.hook("busy")
        except Ending:
            self.busy_said = NO_ANSWER
            raise
        self.busy_said = _said(reasons)
        return reasons

    def change(self):
        """Stages 6 and 7: past the point of no return, ``change`` (given
        the target and the copy), the schema compared with the target's
        (or later, if that is only reported: ``report_schema``), ``start``, the
        site's check through HTTPS unless ``change`` made it (HT-R-027),
        ``health`` and ``resume``. A resume's record names the release it
        tries now (HT-R-046)."""
        fields = {"stage": "change", "migrations": "partial"}
        if self.resuming:
            target = self.target
            fields |= {"to_release": target.tag, "to_version": target.version}
            fields["to_image"] = target.image
        self.progress(**fields)
        # What serves is not known again until the run ends knowing it
        # (``finish``, a rollback): the old release, the new one or the
        # maintenance page (HT-R-047, "The site").
        self.changed, self.serving = True, None
        self.made = self.hook("change", self.target, self.saved)
        if not self.module.schema_only_reported:
            self.schema(self.target)
        self.hook("start")
        if "health" not in self.module.covered() and (why := self.site()):
            raise Ending(FAILED, f"The new release does not serve: {why}", "page")
        problems = self.hook("health", default=[])
        self.answered("health", problems, FAILED, "The new release is not healthy")
        self.hook("resume")

    def site(self):
        """HT-R-027's check (*Proposed, #3661*): the page the product's
        ``page`` hook names, asked of this host through HTTPS
        (``https.check``) for up to ``SITE_WAIT`` seconds. Return None once
        it answers, or for a product without the hook, for which nothing
        is asked; else why it did not. Each failed try that another
        follows is logged, and a pass in one line."""
        url = self.hook("page", default=NONE)
        if url is NONE:
            return None
        why = https.check(
            *(self.plain_run, self.supervisor, url, SITE_WAIT, SITE_GAP), self.noted
        )
        if why is None:
            said = f"The site answers through HTTPS on this host: {url}."
            self.event(said, "check", step="page")
        return why

    def site_warned(self):
        """``site`` for ``--record-running``: whatever goes wrong is one
        warning, and the run goes on, since this way out of a held site
        must not hang on a check no real server has proved yet
        (*Proposed, #3661*). A call that could not be stopped is no
        exception: it only reads. A signal still ends the run, also one
        whose call could not be stopped, which hides it (``Unfinished``)."""
        warning = "visitors may not be able to open the site"
        advice = "Put the cause right, then open the site in a browser."
        try:
            why = self.site()
        except Interrupted:
            raise
        except Exception as error:
            why = error.message if isinstance(error, Ending) else f"{_why(error)}."
            warning = "this run could not check whether visitors can open the site"
            advice = "Open the site in a browser to see."
        self.supervisor.check()
        if why:
            said = f"Warning: {warning}. {why} This does not stop the release "
            said += f"from being recorded. {advice}"
            self.event(said, "warning", step="page")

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
                ": the next run removes it, since state.json names the release."
                if self.held_for_person
                else "; it is gone, but its removal may not survive a power cut."
            )
            self.event(said, "warning", step="finish")
            return Ending(DONE, said, "finish")
        # A resume's failed record held the site until now.
        self.recorded = self.held_for_person = False
        return Ending(DONE, said)

    def record_running(self):
        """``--record-running`` (HT-R-033's backstop, *Proposed, #3577*),
        once ``records`` settled any change cut short: the release that
        runs, named by its own image and verified (``releases.named``),
        written to ``state.json`` (every other field kept, its failed mark
        cleared, a release rolled back from marked, ``rolled_back``) once
        ``serving`` finds the site serving as it. A site that then fails
        its check through HTTPS is only warned of (``site_warned``). A
        failed record is then removed; without ``serving`` nothing is
        recorded while one is there. Nothing else changes: it adds no
        ``updater`` to ``state.json`` (one already there is kept), since it
        puts none in place, and every tool tells the installed updater from
        its own file (HT-R-051, #3608). Return how the run ended."""
        digest = self.hook("running_release")
        found = self.checked("The release that runs", self.releases.named, digest)
        changing = self.files.changing
        kept = "so nothing is recorded"
        if self.found is not None:
            kept += f" and {changing} is kept"
        reasons = self.hook("serving", found, default=NONE)
        if reasons is NONE and self.found is not None:
            said = f"Nothing checks that the site serves as {found.tag}, {kept}."
            raise Ending(REFUSED, said, "serving")
        if reasons is not NONE:
            self.answered("serving", reasons, REFUSED, f"It does not serve, {kept}")
        self.site_warned()
        self.stage = "record"
        state, cleared = statefiles.succeeded(
            self.state, found, self.module.image_field
        )
        marked = self.rolled_back(state, found)
        statefiles.write_state(self.store, self.files, marked)
        said = f"Recorded {found.tag} as the release that runs."
        if cleared:
            said += " Its failed mark is cleared."
        if marked is not state:
            mark = marked["failed"]
            said += f" {mark['release']} is marked as {mark['outcome']}."
        self.state, self.running, self.serving = marked, found, found.tag
        if self.found is not None:
            self.store.remove(changing)
            self.held_for_person = False
            said += f" The failed change's record, {changing}, is removed."
        return Ending(DONE, said)

    def rolled_back(self, state, found):
        """``state`` with a release newer than ``found``, the one that
        runs, marked failed: a person went back from it, so nothing
        installs it again by itself (HT-R-033's second rule after a
        recovery run, HT-R-032). It is the newest of the release
        ``state.json`` named before and the failed change's target, which
        never ran but was gone back from all the same; none is marked when
        neither is newer, or a mark names it or a newer release already.

        The mark says whether that release ran (``WENT_BACK``) or its update
        did not finish (``FAILED_BACK``, with when that change began and the
        stage it reached), since only the second is a failure to tell of
        (*Proposed, #3835*). So a mark of an earlier, deliberate rollback
        gives way to that of a later update to the same release. A time in
        the record that is none, or still to come, gives way to now: the
        portal could not use the whole status file, or would tell of the
        failure each day until then."""
        left = [self.state["release"]]
        if self.found is not None:
            left.append(self.found["to_release"])
        now = tag_parts(found.tag)
        newer = [(was, tag) for tag in left if (was := tag_parts(tag)) and now]
        newer = [each for each in newer if each[0] > now]
        if not newer:
            return state
        was, release = max(newer)
        mark = state.get("failed")
        marked = tag_parts(mark["release"]) if mark else None
        failed = self.found is not None and self.found["to_release"] == release
        if marked is not None and marked >= was:
            over = failed and mark["outcome"] == WENT_BACK
            if marked > was or not over:
                return state
        time, step, outcome = timestamp(self.host.now()), RECORD, WENT_BACK
        if failed:
            step, outcome = self.found["stage"], FAILED_BACK
            began = utc_time(self.found["time"])
            if began and began.timestamp() <= self.host.now():
                time = self.found["time"]
        mark = {"release": release, "time": time, "step": step}
        return {**state, "failed": mark | {"outcome": outcome}}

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
        if self.resuming and fields.get("migrations") == "none":
            # A resume that found nothing left to migrate keeps what the
            # record says (HT-R-046): never back to none.
            fields = {name: fields[name] for name in fields if name != "migrations"}
        self.write_record(fields)

    def record_there(self):
        """Whether anything is at the ``changing`` record's name."""
        return records.present(self.store, self.files.changing)

    def hook(self, name, *inputs, default=None):
        """Run the module's hook ``name`` with its context and ``inputs``
        and return what it returns; ``default`` for one left out or
        covered. Its failure, or its return after its limit (the short
        one for a hook that changes nothing), ends the run with its row's
        outcome (failed, once the change has begun) and, for a hook of
        stages 2 and 3, a cause (``failure_cause``); a call it could not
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
        # The record the hook is given: the run's own, or the failed one
        # ``--record-running`` goes on from (what ``serving`` judges by).
        record = self.found if self.changing is None else self.changing
        context = Context(
            self.run_id,
            self.running,
            self.target,
            copied(self.state or {}),
            copied(record),
            self.hook_call,
            self.reported,
            self.noted,
            self.store,
            self.host.now,
        )
        given = None
        # ``how``: the way it failed, in a fixed word, for its cause; ``why``
        # may differ at each failure (an overrun's time, an error's text).
        try:
            result = function(context, *inputs)
        except Interrupted:
            raise
        except Unfinished as error:
            raise Stuck(name, error) from None
        except HookFailed as error:
            how = "overran" if isinstance(error, OutOfTime) else "refused"
            why, given = shown(str(error)), error.outcome
        except Exception as error:
            why, how = f"failed unexpectedly ({_why(error)})", "failed unexpectedly"
        else:
            elapsed = self.supervisor.syscalls.now() - begun
            if elapsed <= limit:
                return result
            why, how = f"overran its limit of {limit:g} s ({elapsed:g} s)", "overran"
            self.event(why, "limit", step=name, limit=limit, elapsed=elapsed)
        outcome = self.outcome_of(name, given)
        cause = self.failure_cause(name, how) if name in PREPARING else None
        raise Ending(outcome, f"{name}: {why}.", name, cause, how)

    def failure_cause(self, name, how="failed"):
        """The cause a failure before the barrier is notified by once while
        it repeats (HT-R-031): what failed, ``name``, and ``how``, in fixed
        words. ``report`` records none of a run that sends no notice.

        *A hook of stages 2 and 3* (``PREPARING``; Decided 2026-12-21,
        #3619): the hook, and "refused" for its ``HookFailed``, "failed
        unexpectedly", "overran" for a late return or a call it had no
        time left for (``OutOfTime``), or "no answer".

        *One of the engine's own checks or steps* (*Proposed, #3623*):
        ``begin``, ``identify``, ``resolve``, ``fetch``, ``disk`` (a
        directory that cannot be checked) and ``updater`` (the running one
        cannot be read) "failed", since ``releases`` raises whatever says
        what is wrong, so a refusal and a crash look alike; ``resolve``
        "overran" too; ``state directory`` "failed" (it cannot be trusted);
        ``state.json`` "missing" or "damaged"; ``handoff``
        "missing", "damaged" or "another run's" (one that a run cut short
        left is ``LEFT_HANDOFF``'s, ``left_handoff``); and any other step of
        its own that stops the run before the barrier, by its ``stage``,
        "failed unexpectedly". ``schema`` has its own cause. While a
        timer's run has a change cut short to undo, a failed ``begin`` is
        a failed try at that instead (``unsettled``).

        Each such failure leaves the site as it was, so the timer meets it
        again at every firing in the window, unseen but for Home and the
        portal's alert on a trouble that lasts (#3553). *(Proposed,
        #3619)* ``report`` compares the cause and the target, never the
        message, which may differ at every firing; so the same failure is
        notified once, and another check or hook, another way of failing
        or another target again. Past the point of no return
        (``schema_read`` after ``change``) this cause is never told: the
        failed change's own ending replaces it (``roll_back`` and ``left``
        name none, a held site is "held"), and the change is told as one,
        its ``changing`` record there."""
        return f"{name}: {how}"

    def outcome_of(self, name, given):
        """The outcome a hook's failure gives: its row's, or failed once
        the change has begun; abandoned when a coarse hook covering a
        stage before the point of no return says so (HT-R-047), and then
        the change counts as not begun; and failed when ``undo`` says the
        change it judges began, not merely that it got no answer, or
        ``recheck`` that what it started failed."""
        if name in ("undo", "recheck") and given == FAILED:
            return FAILED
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
            raise OutOfTime("its time limit has run out")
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
        """Cleanup's steps: the file the run was started from closed, if
        it never held every lock, what ``releases`` made ready, then the
        locks."""
        ending = [self.releases.end] if self.begun else []
        return [self.close_own_file, *ending, *super().cleanup_steps()]

    def unwound(self, ending):
        """Unwind what the run did (``unwind``); any failure while doing so
        leaves the site for a person, so the run always reaches its
        report. (The ``undo`` hook is another thing: the next run's
        judgement of a change cut short, ``settle``.)"""
        try:
            return self.unwind(ending)
        except Interrupted:
            raise
        except Stuck as stuck:
            return self.stuck(stuck, ending)
        except Exception as error:
            why = f"{self.stage} failed ({_why(error)})."
            return self.left(ending, why, mark=self.changed)

    def unwind(self, ending):
        """Unwind what the run did, as its outcome says, and return how it
        ended: a failed change rolled back or left for a person; after a
        deferral or abandonment the barrier taken down (if ``barrier_on``
        was called) and the record removed."""
        if ending.outcome in (DONE, NOTHING) or not self.recorded:
            return ending
        if self.resuming:
            return self.kept_failed(ending)
        if self.changed:
            return self.roll_back(ending)
        if self.barrier:
            try:
                self.hook("barrier_off")
            except Ending as off:
                # Held for a person, but no release failed: the change never
                # began (HT-R-032; *Proposed, #3577*).
                return self.left(ending, off.message, mark=False)
        self.forget(self.used(ending))
        self.recorded = self.barrier = False
        return ending

    def kept_failed(self, ending):
        """A resume that did not finish (HT-R-046): its outcome stands, the
        record stays marked failed, and nothing of the run is undone (no
        ``rollback``, no ``barrier_off``), so what its barrier stopped may
        still be stopped; a failure past the point of no return marks the
        release it tried failed (HT-R-032)."""
        self.held_for_person = True
        said = f"{ending.message} The change's record stays marked failed, and "
        said += "nothing of this run is undone"
        if self.barrier:
            said += ": what its barrier_on stopped may still be stopped"
        said += "."
        if self.changed and ending.outcome == FAILED:
            said += self.try_mark(ending, "left for a person")
        return Ending(ending.outcome, f"{said} {HELD_NEXT}", ending.step, ending.cause)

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
        write that fails is said, never raised. A timer's run whose change
        never began (no ``mark``) ends abandoned instead, the record left
        unmarked for the next firing to undo (*Proposed, #3574*), with the
        cause that one has if it cannot either (``put_off``), so the two
        are notified once."""
        if self.by_timer and not mark:
            said = f"{ending.message} Then {why} {TRIED_AGAIN}"
            return Ending(ABANDONED, said, ending.step, "undo")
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
        written whole, and ``notify`` where the outcome needs one, or else
        ``renotify`` while something may still be untold (HT-R-026,
        *Proposed, #3590*). Nothing here ends the run: a failure is
        logged."""
        details = {"step": ending.step, "outcome": ending.outcome}
        self.event(ending.message, "end", **details)
        if len(self.held) < 3:
            return
        last = statefiles.carried(self.store, self.files)
        cause = "held" if self.held_for_person else ending.cause
        if self.kind in UNTOLD:
            # Whatever refused it, nobody was sent a notice: recorded as
            # one, the timer's next run would take the same refusal for
            # told. The one recorded stays (``shows_nothing``).
            cause = None
        # Keyed with the target named by then: a failure before ``resolve``
        # (``running_release``'s, in a timer's run) is for None, while a
        # ``--now --to`` run's is for its tag, so moving between the two
        # notifies the same failure once more, which is accepted (#3619).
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
        if not notify:
            return
        if (self.changing is not None or notified) and not repeated:
            self.send("notify", ending)
        elif self.record_there() or records.present(self.store, self.files.notice):
            self.send("renotify", ending)

    def status(self, ending, last, notified):
        """The status file's fields (HT-R-031), whole: what this run knows,
        and the last update carried over when it made none, and the last
        refusal notified when it named none and shows nothing of that
        trouble over (``shows_nothing``). A run refused, deferred or
        abandoned left the release as it was, even one undone behind the
        barrier, so it is no update: the
        date of the last real one stays. Every message is scrubbed as a log
        line is. ``running`` is null once a change began and the run did
        not end knowing what serves (*Proposed, #3549*): ``state.json``
        keeps the release before it until a person records the one that
        runs (HT-R-019), but the status file must not name a release that
        may no longer run; ``held_for_person`` and ``last_update`` say
        why. So it stays, run after run, while the record found is marked
        failed at ``change`` (``lost``)."""
        scrub, now = self.out.scrub, timestamp(self.host.now())
        state = self.state or {}
        running = self.serving or state.get("release")
        if (self.changed or self.resuming or self.lost) and self.serving is None:
            # A resume begins with a failed change's site: not known either.
            running = None
        status = {"product": self.module.name, "updater": self.updater}
        status |= {"running": running, "held_for_person": self.held_for_person}
        status |= {"failed": state.get("failed"), "waiting": None}
        status["last_check"] = self.last_check(ending, last, now)
        unchanged = ending.outcome in (REFUSED, DEFERRED, ABANDONED)
        if unchanged:
            status["waiting"] = {
                "release": self.wanted_tag(),
                "why": scrub(ending.message),
            }
        # The run reached the barrier, or resumes.
        if self.changing is not None and not unchanged:
            # A resume refused early has not named both releases yet.
            was = self.running.tag if self.running else self.changing["from_release"]
            to = self.wanted_tag() or self.changing["to_release"]
            update = {"time": now, "from": was, "to": to}
            update |= {"step": ending.step, "outcome": ending.outcome}
            status["last_update"] = update | {"message": scrub(ending.message)}
        elif "last_update" in last:
            status["last_update"] = last["last_update"]
        status["available"] = self.not_installed(last, now)
        self.timed_status(status, ending, last, now)
        self.busy_status(status, ending, last, now)
        if notified is None and self.shows_nothing(ending, last, now):
            notified = last.get("notified")
            if self.handoff_over((notified or {}).get("cause")):
                notified = None
        if notified is not None:
            status["notified"] = notified
        return status

    def not_installed(self, last, now):
        """The status file's ``available`` (*Proposed, #3214*; P-21): the
        release this server could install, found by the last run that looked
        and not installed since, so that the portal can name it while nothing
        installs it by itself; or None. ``waiting`` is only what this run did
        not install, and the next firing, which looks for nothing, clears it.

        ``found`` is since when it is the one named here, and ``not_before``
        when it will be old enough (P-4), or null for one the run verified and
        may install. A run whose resolution gave no answer carries the last
        over. So does one to a release that a person named (``--to``), when
        that one may not be installed or the last is newer: it verified none
        above the one named. Any other answer replaces it, by nothing when none
        may be installed, so one that was withdrawn goes at the next look.

        Never one no newer than the release that runs, nor one marked on this
        server, or older than such a one: no run installs those by itself
        (HT-R-032)."""
        kept = found = _available(last.get("available"), now)
        if self.answer is not None:
            asked, tag, ready = self.answer
            if tag is None:
                found = None
            elif not (kept and asked and tag_parts(kept["release"]) > tag_parts(tag)):
                first = kept["found"] if kept and kept["release"] == tag else now
                ready = ready and timestamp(ready.timestamp())
                found = {"release": tag, "found": first, "not_before": ready}
        if found is None:
            return None
        state = self.state or {}
        mark = state.get("failed", {}).get("release")
        passed = [tag_parts(tag) for tag in (state.get("release"), self.serving, mark)]
        this = tag_parts(found["release"])
        return None if any(each and each >= this for each in passed) else found

    def handoff_over(self, cause):
        """Whether ``cause``, the last refusal notified, was of a hand-off
        record that is gone, whichever run removed it (one that then handed
        over itself writes no status file), so that one left later is told
        as new. Not ``handoff: missing``: that no record is there is that
        trouble itself, and does not show it over."""
        about = cause == LEFT_HANDOFF or str(cause).startswith(f"{LEFT_HANDOFF}: ")
        if not about or cause == self.failure_cause(LEFT_HANDOFF, "missing"):
            return False
        return not records.present(self.store, self.files.handoff)

    def shows_nothing(self, ending, last, now):
        """Whether this run, which names no cause of its own, carries the
        last refusal notified over (*Proposed, #3619*, HT-R-031). It does
        when it keeps the last check (``keeps_check``: a timer's run that
        checked nothing, one put off as busy after a trouble, at stage 2
        or 4, or ``--install-self``), and when a signal ended it, which is
        taken to show nothing wherever it came. Else a firing outside the
        window would drop it, and the same refusal would be notified again
        each night. A run that writes a last check of its own shows the
        trouble over, so it drops it (one that installs, one that only
        checks, one put off at the last look or at the units, one with
        checking off), and the same trouble back after it is notified
        again. But a refusal that names no cause (*Proposed, #3623*: a
        container runtime that does not run, a ``--resume`` refused)
        stopped before it could show that, so it keeps it, though its last
        check is its own. So does a run that sends no notice (``UNTOLD``),
        but for a ``--record-running`` that recorded what runs: that ends
        a site held for a person, so the next one is told. A busy deferral at
        stage 4 keeps it although the run went past the step that refused:
        no notice told anyone that it was over."""
        if self.kind in UNTOLD:
            return self.kind == INSTALL or ending.outcome != DONE
        nothing = ending.outcome in (INTERRUPTED, REFUSED)
        return nothing or self.keeps_check(ending, last, now)

    def keeps_check(self, ending, last, now):
        """Whether this run keeps the last check as it was, as
        ``last_check`` says when; only one in its form, whose time is not
        still to come, is kept."""
        kept = last.get("last_check")
        kept = kept if isinstance(kept, dict) else {}
        then, how = kept.get("time"), (ending.outcome, ending.step)
        if not (isinstance(then, str) and then <= now):
            return False
        if self.kind == INSTALL:
            return True
        keeps = how == (NOTHING, "policy")
        if self.timing is not None and how in BUSY:
            keeps = kept.get("result") in TROUBLES
        # Only a timer's run keeps it either way (a ``Timing`` is there).
        return keeps and not self.timing.off()

    def last_check(self, ending, last, now):
        """The status file's last check (*Proposed, #3574*): this run's time
        and outcome; but a timer's run whose policy let it check nothing
        keeps the last one as it was, its own time too. Else the firing a
        quarter hour after a refused or abandoned update would read as a
        check that found nothing wrong, and no such trouble would ever last
        long enough to alert (#3553). So does a run put off because the site
        is busy, but only if the last one was a trouble, which it does not
        show to be over: one busy firing a night must not hide an update
        that then fails each night. Not so with checking turned off, when
        no later check would ever end the trouble; nor is a time still to
        come kept, which the portal refuses. ``--install-self`` checks no
        release, so it keeps the last one too, whatever its outcome: a
        check that never happened must not end a trouble (#3553); only a
        server with none yet gets this run's, as the portal needs one."""
        if self.keeps_check(ending, last, now):
            return last["last_check"]
        return {"time": now, "result": ending.outcome}

    def turn(self):
        """The identity of the timer's turn this run is in, or None (no
        ``Timing``, ``--now``, or a run that decided nothing)."""
        return None if self.timing is None else self.timing.turn()

    def used(self, ending):
        """The timer's turn that this run's own change used, or None: a
        change started once its ``changing`` record was written, unless the
        run was merely deferred."""
        started = self.changing is not None and ending.outcome != DEFERRED
        return self.turn() if started else None

    def timed_status(self, status, ending, last, now):
        """The status file's fields for the timer (*Proposed, #3574*),
        each carried over from ``last`` when this run makes none.

        ``last_successful_check`` is the time and the timer's turn of a
        run whose resolution succeeded, always written: null until one
        has (``last_check`` may be one that failed, so the alert for no
        successful check reads this, #3553). ``first_written`` is when
        the first status file of this ``format`` that the run carries
        from was written, from which that alert counts while the check
        is null, so a server that never checks is noticed too.
        ``turn_used`` is the turn of a timer's run that wrote the
        ``changing`` record and was not merely deferred, which allows no
        second change in it (``policy.decide``'s ``used``): this run's
        (``used``), or that of the record this run found (``spent``), whose
        own run may have been killed before it wrote this file. ``policy``
        is ``policy_used``'s."""
        status["first_written"] = last.get("first_written", now)
        if self.resolved:
            status["last_successful_check"] = {"time": now, "turn": self.turn()}
        else:
            status["last_successful_check"] = last.get("last_successful_check")
        used = self.used(ending) or self.spent or last.get("turn_used")
        if used is not None:
            status["turn_used"] = used
        found = self.policy_used(last, status.get("turn_used"))
        if found:
            status["policy"] = found
        checks = self.checks_due(last, now)
        if checks is not None:
            status["checks"] = checks

    def policy_used(self, last, used):
        """The status file's ``policy``: which policy this run used
        (``source``) and what is wrong with the file when it is not that
        (``said``, P-9's "What is said"); and, *Proposed, #3214*, for the
        portal's settings page, its ``settings`` (``policy.settings``), when
        the run read them (``read_at``) and the turn in which an update may
        ``next`` start (``policy.opening``), given the turn ``used`` as this
        file and ``state.json`` name it, which are what the next firing
        goes by.

        A run that read no policy (``--record-running``, ``--install-self``)
        carries the last over; {} if there is none. So does one that was
        refused before it asked for the server's zone, with the default in
        use, if it is what the last run used too: its window would be told in
        the wrong zone. Else it tells ``source`` and ``said`` alone. What is
        carried over leaves ``next`` out if this run is the first to find
        its turn used (``spent``): it may name that very turn.

        Nothing an update needs hangs on the three new fields, so a failure
        to reckon them is logged, and the rest of the file is written."""
        kept = last.get("policy")
        kept = kept if isinstance(kept, dict) else {}
        kept = {name: kept[name] for name in statefiles.POLICY if name in kept}
        if used != last.get("turn_used"):
            kept.pop("next", None)
        timing = self.timing
        if timing is None or timing.loaded is None:
            return kept
        loaded = timing.seen or timing.loaded
        said = None if loaded.said is None else self.out.scrub(loaded.said)
        found = {"source": loaded.source, "said": said}
        if timing.seen is None:
            return kept if kept | found == kept else found
        try:
            turns = (used, (self.state or {}).get("turn_used"))
            turn = policy.opening(loaded, self.host.now(), turns)
            span = turn and {
                "opens": timestamp(turn.opens.timestamp()),
                "closes": timestamp(turn.closes.timestamp()),
            }
            return found | {
                "settings": policy.settings(loaded, timing.where),
                "read_at": timestamp(timing.read_at),
                "next": span,
            }
        except Interrupted:
            raise
        except Exception as error:
            said = f"The status file does not tell the update settings: {_why(error)}."
            self.event(said, "status")
            return found

    def checks_due(self, last, now):
        """The status file's ``checks`` (*Proposed, #3641*): how often the
        policy has the timer check (``policy.Loaded.every``), by which the
        portal tells how long without a check is too long, and since when,
        or null when no change of it was seen. A change starts the portal's
        count again: the last check was made by the old policy, and the
        first by the new one may be a week away. Not so from daily to weekly:
        that week still ends within the weekly limit of the last daily check.
        A run that read no policy (``--record-running``, ``--install-self``),
        or could use none (no time-zone database), carries the last over;
        None if there is none."""
        kept = _checks(last.get("checks"), now)
        loaded = None if self.timing is None else self.timing.loaded
        if loaded is None or loaded.policy is None:
            return kept
        every, since = loaded.every, None if kept is None else now
        counts_on = (every, policy.EVERY_DAY) if every else (None,)
        if kept is not None and kept["every"] in counts_on:
            since = kept["since"]
        return {"every": every, "since": since}

    def busy_status(self, status, ending, last, now):
        """The status file's two fields of a stuck update (*Proposed,
        #3628*; the Administrator's answers 2 and 3 on #3622), each
        carried over from ``last`` when this run says nothing of it, and
        always written, null or none when there is nothing to tell:
        ``put_off`` (``nights_put_off``) and ``busy_unanswered``
        (``unanswered``). The portal reads them for Home and its alert.

        A run that shows nothing stuck (``nothing_stuck``: an update, a
        run that finds nothing to install, or a timer's run held on
        purpose) starts the count of nights again and clears the time
        with no answer; its night still moves on."""
        nights, night, busy = self.nights_put_off(ending, last)
        unanswered = self.unanswered(last, now)
        if self.nothing_stuck(ending):
            nights, busy, unanswered = 0, False, None
        status["put_off"] = {"nights": nights, "night": night, "busy": busy}
        status["busy_unanswered"] = unanswered

    def nothing_stuck(self, ending):
        """Whether this run shows that no update is stuck (*Proposed,
        #3628*): one that installs a release and ends ``done``, or finds
        nothing to install (no newer release, or the one it names already
        runs), or a timer's run held on purpose (``held_on_purpose``)."""
        how = (ending.outcome, ending.step)
        went = ending.outcome == DONE or how == (NOTHING, None)
        return (went and self.kind in (None, RESUME)) or self.held_on_purpose()

    def held_on_purpose(self):
        """Whether the policy this timer's run read holds updates by the
        Administrator's choice: checking off, installing off or the
        campaign hold (P-21). The updater is then not trying, so nothing
        is stuck, and once the hold ends three fresh busy nights are
        needed (*Proposed, #3628*, a coordinator's decision, which departs
        from #3628's "a timing deferral leaves it unchanged" for holds
        alone). A release not yet old enough is no hold: it is put off by
        the policy, but the updater still tries, so it leaves both. Nor is
        a damaged policy, which is a fault, not a choice."""
        loaded = self.timing.loaded if self.by_timer else None
        found = None if loaded is None else loaded.policy
        if found is None:
            return False
        return not found.check or not found.install or found.campaign_hold

    def nights_put_off(self, ending, last):
        """``put_off`` as (nights, night, busy): ``nights``, how many of the
        timer's nights in a row ended with the update put off because
        ``busy`` answered busy; ``night``, the night of the turn the last
        timer's run that decided anything was in, or outside the window
        of the next turn (``timer.Timing.night``); ``busy``, whether that
        night's last decisive firing so far was put off because the site
        was busy.

        A night is counted once a timer's run finds itself in a later one,
        as a rule the first firing after the window closed, a quarter hour
        later, so ``nights`` counts only windows that have ended. Within a
        night, each timer's run that reaches a decision sets ``busy`` to
        its own: a deferral because ``busy`` answered busy sets it; a
        refusal, an abandoned or failed update, or one a signal cut short
        clears it, since the update was then tried, or stopped, for some
        other reason that night, which its own alert tells. A deferral by
        the policy or the release's age, by another lock or the link, and
        a ``busy`` that gave no answer (``NO_ANSWER``, which ``unanswered``
        counts instead) leave it. So a night counts only when its last
        decisive firing was put off as busy, and a night that does not
        count does not break the count either: only an update or a run
        that shows nothing stuck (``busy_status``) starts it again. A night
        in which the server did not try (it was off, or nothing it ran
        reached a decision) neither counts nor breaks the count."""
        nights, night, busy = _put_off(last.get("put_off"))
        tonight = None if self.timing is None else self.timing.night()
        if tonight is None:
            return nights, night, busy
        if tonight != night:
            # Compared only for equality: a clock put right may go back.
            nights, night, busy = nights + (1 if busy else 0), tonight, False
        how = (ending.outcome, ending.step)
        if how == (DEFERRED, "busy") and self.busy_said == SAID_BUSY:
            busy = True
        elif ending.outcome in TROUBLES:
            busy = False
        return nights, night, busy

    def unanswered(self, last, now):
        """``busy_unanswered``: since when stage 4's ``busy`` has given no
        answer, and when it last did not (``{"since", "last"}``), or null
        once a ``busy`` answers, at any stage. A run that asked none, or
        whose only failure was stage 2's cheap check, which ends nothing
        (#3616), carries it over (``_unanswered``, which starts one in no
        form, or still to come, again); ``busy_status`` clears it for a
        run that shows nothing stuck."""
        kept = _unanswered(last.get("busy_unanswered"), now)
        if self.busy_said == NO_ANSWER:
            return {"since": kept["since"] if kept else now, "last": now}
        return kept if self.busy_said is None else None

    def send(self, name, ending, target=None):
        """Call the hook ``name`` (``notify`` or ``renotify``) with the run's
        ``hooks.Notice``; its failure is logged only, at the journal's
        ``crit``, since nobody may know of the trouble (HT-R-026). Given a
        ``target`` (a tag), the notice is of an earlier run's trouble and
        this run goes on after it (``recover``), so a call that could not be
        stopped, which may still act, ends the run (``Stuck``)."""
        notice = Notice(
            ending.outcome,
            self.out.scrub(ending.message),
            ending.step,
            self.running.tag if self.running else None,
            target or self.wanted_tag(),
            self.held_for_person,
        )
        try:
            self.hook(name, notice)
        except Interrupted:
            raise
        except Exception as error:
            if target is not None and isinstance(error, Stuck):
                raise
            why = error.message if isinstance(error, Ending) else _why(error)
            said = f"Nobody is known to have been told: {why}"
            self.event(said, "notify", priority=CRIT)
