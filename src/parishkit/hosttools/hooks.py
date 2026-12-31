"""The shared updater's hook contract (HT-R-035, HT-R-039): what a product
module gives the engine, what each hook is given and returns, and the
check that a module is complete.

A product module (``Module``) is its layout, its state files, its hooks
by name, the declared limit of each hook that changes the host, any
coarse hook with the stages it covers, and some static data: its
machine name, the ``state.json`` field naming its own image, the
group that may read its status file, and the programs and calls its
hooks run held (``accepts``). ``HOOKS`` is the spec's hooks table
(its update rows, and ``validate_prerequisite``; the installer's are
``install.HOOKS``), and ``defects`` the one contract check the engine
makes at its start and each product's CI makes over its registered
module (HT-R-039).

Each hook is called with a ``Context`` and the inputs its row names:

- ``running_release()`` returns the running containers' image digest;
- ``images(target)``, given the verified target (a ``Release``), the
  digests to verify and pull;
- ``preflight(target)`` and ``health()`` return a list of reasons, empty
  for go (or healthy); anything else counts as no answer, a refusal
  (or a failure). ``busy()`` returns a list too, empty for idle;
- ``prune(running, target)``; ``disk_needs(target)``, bytes by
  directory; ``schema_read(release)``, the live schema read with that
  release's image;
- ``backup()`` returns the pre-change copy (anything), which
  ``change(target, copy)`` is given; ``change``'s return is its report,
  which ``rollback(failure, report)`` is given with the ``Failure``;
- ``rollback`` returns when it rolled back and raises ``HookFailed`` when
  it leaves the site for a person;
- ``notify(notice)`` is given a ``Notice``; its failure is logged only, at
  the journal's ``crit`` (HT-R-026). *(Proposed, #3635)* It is also given
  the event of a hand-off cut short that the run just cleared (outcome
  ``interrupted``, step ``handoff``; HT-R-051), before the run goes on. An
  earlier failed change's ``changing`` record may be there then: the event
  is not that change's, so its words must not be told as its cause. Should
  that call not be stoppable, the run ends as held for a person though no
  record may say so, and calls ``notify`` again to say it while the first
  call may still act;
- ``renotify(notice)`` (*Proposed, #3590*) is given the ``Notice`` of a run
  for which ``notify`` is not called, while a ``changing`` record is there
  or the product keeps a notice (``StateFiles.notice``), so that it can try
  again to tell one that nobody was told, whatever the run itself did. It
  asks its container runtime nothing when nothing is owed;
- ``undo()`` (*Proposed, #3577*), given the next run's context with an
  unfinished ``changing`` record at ``change`` that is not marked failed
  (the record's running and target releases as the context's), starts
  again what that change, cut short, had stopped, and returns when
  nothing past the point of no return had changed; it raises
  ``HookFailed`` with ``outcome=FAILED`` when the change had begun, having
  reported how far it got (HT-R-046), and with no outcome when it got no
  answer, which a timer's run asks again at its next firing (#3574);
- ``recheck(target)`` (*Proposed, #3664*), in a resume of a change to the
  same ``target`` that failed: when it is proved that only the last checks
  were left to pass, make those alone again, start what waited for them and
  return True, the site then as after ``change``. Anything else it returns
  is why not, in words, with nothing changed: the resume runs in full. It
  raises ``HookFailed`` when the checks fail again, nothing changed, and
  with ``outcome=FAILED`` when what it started then fails;
- ``serving(release)`` (*Proposed, #3577*) returns a list of reasons the
  site does not serve as ``release``, empty when it does:
  ``--record-running`` asks it before it records anything, with the
  failed ``changing`` record it would remove, if any, as the context's;
- ``page()`` (*Proposed, #3661*) returns the address of the page HT-R-027's
  check asks this host for (``https.check``), ``https://NAME/PATH``: NAME a
  lowercase public DNS name (``names.public``), with a port if not 443, and
  a page that itself answers 200, not a redirect, whenever the site is
  well. The engine makes the check:
  before ``health``, for a module that gives that hook, which must then
  give this one too; and in ``--record-running``, as a warning. A module
  whose ``change`` covers ``health`` makes the check there, and is not
  checked again in an update.

``running_release`` is asked in a resume too, whose failure there means
only that nothing answers as running (the failed change left the site
down); ``busy`` is asked in a resume whatever the failed change stopped,
so it answers at once when nothing that could be busy runs. ``busy`` is
asked three times in a run that reaches the barrier: once in stage 2,
before ``preflight``, the units and any self-update (HT-R-048's cheap
check, #3616, whose failure is only logged), then before and behind
``barrier_on`` (HT-R-022, HT-R-023), where no answer puts the firing off
as busy does, though the status file counts it apart (#3628). So
it reads only the running release, and a failure it shares with a later
hook is that hook's to refuse: ``preflight``, or ``prune`` in a run that
will hand over and so skips ``preflight`` (HT-R-048). That refusal is a
trouble the status file keeps, where a busy deferral would carry the
last check over (HT-R-031), and it is notified once while it repeats.
A ``busy`` that fails in stage 2 and again before ``barrier_on`` is
notified so too (*Proposed, #3619*); one that finds the site busy is not.

Every failure of a hook of stages 2 and 3 (``running_release``,
``preflight``, ``prune``, ``disk_needs``, ``images``, ``schema_read``
before the change, and ``validate_prerequisite`` once the
engine asks it, HT-R-037) is notified so, whether it raises
``HookFailed``, fails unexpectedly, overruns its limit or, for
``disk_needs`` and ``images``, gives no answer (``preflight``'s no answer
is a refusal of its own, notified so too)
(HT-R-031; Decided 2026-12-21, #3619): ``notify`` is then given a refusal
with no ``changing`` record, which a product may tell or leave to its
portal. So is every failure of the engine's own checks and steps before
the barrier (*Proposed, #3623*, ``engine.Update.failure_cause``), some of
them before the run has asked whether the container runtime runs, and one
(a state directory that cannot be trusted) with no ``state.json`` read,
the context's ``state`` empty. So a product's ``notify`` asks for itself
whether that runtime runs before it asks it anything, and never starts a
stopped one (HT-R-026).

Any hook may raise ``HookFailed`` with its plain reason, which gives its
row's outcome; a coarse hook that covers a stage before the point of no
return may say ``outcome=ABANDONED`` (HT-R-047's ``outcome=abandoned``),
and, interrupted, that nothing changed (``Unchanged``).
"""

import dataclasses
import json
import math

from .layout import ROOT
from .supervise import Interrupted

REFUSED, DEFERRED, ABANDONED = "refused", "deferred", "abandoned"
FAILED, DONE, NOTHING = "failed", "done", "none"
# A notice that cannot be sent is logged, never the run's outcome
# (HT-R-026).
LOGGED = "logged"
# The short limit, in seconds, of a hook that does not change the host.
SHORT = 300.0
# The fields of the ``changing`` record a hook may report (HT-R-046);
# ``barrier`` is false once ``barrier_on`` found nothing to stop, so that
# the next run's ``barrier_off`` starts nothing (*Proposed, #3574*).
REPORTED = frozenset({"writers_stopped", "migrations", "background", "barrier"})


@dataclasses.dataclass(frozen=True)
class Hook:
    """A row of the spec's hooks table: whether the hook changes the host
    (and so declares its limit), the outcome its failure gives, and
    whether it may be left out."""

    name: str
    changes: bool
    failure: str
    optional: bool


HOOKS = {
    hook.name: hook
    for hook in (
        Hook("running_release", False, REFUSED, False),
        Hook("images", False, REFUSED, False),
        Hook("preflight", False, REFUSED, True),
        Hook("validate_prerequisite", False, REFUSED, True),
        Hook("prune", True, REFUSED, True),
        Hook("disk_needs", False, REFUSED, False),
        Hook("schema_read", False, REFUSED, False),
        Hook("busy", False, DEFERRED, False),
        Hook("barrier_on", True, DEFERRED, False),
        Hook("barrier_off", True, FAILED, False),
        Hook("quiesce", True, ABANDONED, True),
        Hook("backup", True, ABANDONED, False),
        Hook("change", True, FAILED, False),
        Hook("start", True, FAILED, True),
        # Optional only beside a covered ``health`` (``defects``, #3661).
        Hook("page", False, FAILED, True),
        Hook("health", False, FAILED, False),
        Hook("resume", True, FAILED, True),
        Hook("rollback", True, FAILED, True),
        Hook("notify", False, LOGGED, False),
        Hook("renotify", False, LOGGED, True),
        # The next run's (#3577): a run cut short at ``change`` undone (else
        # its record is marked failed), and the check before
        # ``--record-running`` records the release that runs.
        Hook("undo", True, REFUSED, True),
        # A resume's, in place of the whole change (#3664).
        Hook("recheck", True, REFUSED, True),
        Hook("serving", False, REFUSED, True),
    )
}
# The stages each coarse hook may cover (HT-R-035, P-11): Stewardship's
# coarse ``change`` covers ``quiesce``, ``backup``, ``start``, ``health``
# and ``resume``. No hook covers the barrier's, ``notify`` or a check of
# the core's (HT-R-039: only stages it runs in their place).
COARSE = {"change": frozenset({"quiesce", "backup", "start", "health", "resume"})}
# The stages before the point of no return: a coarse hook covering one may
# end the run abandoned.
BEFORE_CHANGE = frozenset({"quiesce", "backup"})


@dataclasses.dataclass(frozen=True)
class Release:
    """A release as the engine uses it, from its verified record: its tag
    (``state.json``'s ``release``), version, the product's own image and
    the images it pins (``paired``, by their record fields), each by
    digest, and the verified record itself (``record``) for the hooks.
    The caller builds it from slice 6's verified ``releases.Record``."""

    tag: str
    version: str
    image: str
    paired: dict = dataclasses.field(default_factory=dict)
    record: object = None


@dataclasses.dataclass(frozen=True)
class Module:
    """A product's part of the updater (the spec's product module):
    ``name``, its machine name (``sync``, HT-R-018's ``PRODUCT``); its
    ``layout`` and state ``files``; its ``hooks`` by name, each called
    with a ``Context``; ``image_field``, the ``state.json`` field naming
    its own image (Sync's ``sync_image``, HT-R-019); the limit in seconds
    of each hook that changes the host; its coarse hooks, each naming the
    stages it covers; ``status_gid``, the group of the product's
    account that may read the status file, or None; and what its hooks
    run held (``Context.run``): ``programs``, their absolute paths, and
    ``holds(argv, store)``, whether a program's arguments are exactly a
    call its hooks hold. The update tool's holder mode accepts only
    those (``updater.holder_mode``), and the engine refuses any other
    before it is run (``accepts``), so what the hooks call and what the
    holder accepts are one declaration. A module whose hooks hold no
    call gives neither. ``units`` are the updater's two systemd units by
    file name (``timer.units``), which an updater installs as it takes a
    run over or installs itself (HT-R-048, #3584); None for a product
    with no timer. ``schema_only_reported`` (#3591) is for a product whose
    comparison of the schema after the change never fails an update yet:
    the engine then makes that one only once the update is recorded and
    reported (``engine.Update.report_schema``). The one before the change
    refuses all the same (``Differs``)."""

    name: str
    layout: object
    files: object
    hooks: dict
    image_field: str
    limits: dict = dataclasses.field(default_factory=dict)
    covers: dict = dataclasses.field(default_factory=dict)
    status_gid: object = None
    programs: tuple = ()
    holds: object = None
    units: object = None
    schema_only_reported: bool = False

    def covered(self):
        """The stages a coarse hook covers, each once if declared right."""
        return [name for names in self.covers.values() for name in names]


def _limit_problem(table, name, limit):
    """What is wrong with the limit declared for ``name``, a hook of
    ``table``, or None: only a hook that changes the host declares one (the
    others have the short limit), in seconds, a finite number above zero."""
    row = table.get(name)
    if row is None:
        return f"a limit names {name}, which is no hook"
    if not row.changes:
        return f"{name} changes nothing, so it takes the short limit"
    if type(limit) not in (int, float) or not (math.isfinite(limit) and limit > 0):
        return f"{name}'s limit is not a number of seconds"
    return None


def _coverage_problems(module):
    """What is wrong with a module's coarse hooks: one that may cover no
    stage, covers itself or a stage it may not, a stage covered twice, or
    covered and given too."""
    found = []
    for coarse, names in module.covers.items():
        allowed = COARSE.get(coarse)
        if allowed is None:
            found.append(f"{coarse} may cover no other stage")
        if not callable(module.hooks.get(coarse)):
            found.append(f"its coarse hook {coarse} is missing")
        for name in names:
            if name == coarse:
                found.append(f"{coarse} covers itself")
            elif name not in HOOKS:
                found.append(f"{name} is covered but is no hook")
            elif allowed is not None and name not in allowed:
                found.append(f"{coarse} may not cover {name}")
            if name != coarse and name in module.hooks:
                found.append(f"{name} is both given and covered")
    covered = module.covered()
    if len(covered) != len(set(covered)):
        found.append("a coarse hook covers a stage twice")
    return found


def held_problems(module):
    """What is wrong with what a module's hooks run held: a check of the
    calls without programs, or programs without a check, a check that is
    not a function, or a program that is not an absolute path."""
    found = []
    if bool(module.programs) != (module.holds is not None):
        found.append("its held calls' programs and check are not given together")
    if module.holds is not None and not callable(module.holds):
        found.append("its check of held calls is not a function")
    for program in module.programs:
        if not str(program).startswith(str(ROOT)):
            found.append(f"its held program {program} is not an absolute path")
    return found


def accepts(module, argv, store):
    """Whether the module's holder accepts the call ``argv``: its program
    one of ``module.programs`` and the call one ``module.holds`` holds,
    as the update tool's holder mode checks it (``flow.held_call``). The
    engine asks before each held call, so a hook whose call its holder
    would refuse fails in every tier, not only on a real host."""
    if module.holds is None or not argv:
        return False
    programs = [str(program) for program in module.programs]
    return str(argv[0]) in programs and bool(module.holds(tuple(argv), store))


def hook_problems(table, hooks, limits, covered=()):
    """What is wrong with a product's ``hooks`` by name and their ``limits``
    against ``table`` (the update's ``HOOKS``, or the installer's own): a
    hook or limit of a name that is no hook (a misspelt optional hook would
    pass as left out), a required hook missing and not ``covered``, or a
    host-changing hook without its limit or a limit on one that changes
    nothing."""
    found = []
    for name, function in hooks.items():
        if name not in table:
            found.append(f"{name} is no hook")
        elif not callable(function):
            found.append(f"{name} is not a function")
    for name, limit in limits.items():
        if problem := _limit_problem(table, name, limit):
            found.append(problem)
    for row in table.values():
        here = callable(hooks.get(row.name))
        if not (here or row.optional or row.name in covered):
            found.append(f"the required hook {row.name} is missing")
        if here and row.changes and row.name not in limits:
            found.append(f"{row.name} declares no limit")
    return found


def defects(module):
    """What is wrong with a module's hooks (HT-R-039), sorted: its hooks
    and limits against the table (``hook_problems``), any wrong coverage,
    held calls declared wrong (``held_problems``), and a ``health`` with no
    ``page``, whose update would skip HT-R-027's check unsaid. The shared
    contract test and the engine's start both use it."""
    found = _coverage_problems(module) + held_problems(module)
    if "health" in module.hooks and "page" not in module.hooks:
        found.append("health is given without page, which the site's check needs")
    found += hook_problems(HOOKS, module.hooks, module.limits, module.covered())
    return sorted(set(found))


def copied(value):
    """A copy of JSON data a hook may change freely, the run's own left as
    it is."""
    return json.loads(json.dumps(value))


class HookFailed(Exception):
    """A hook's own plain reason why it could not do its part. A coarse
    hook covering a stage before the point of no return may give
    ``outcome=ABANDONED``: nothing past it changed (HT-R-047). An
    installer's hook may give its own ``advice``, whole sentences, which the
    run says instead of "Put that right. Then run the installer again."
    (*Proposed, #3686*); the text of the exception is then both."""

    def __init__(self, reason, outcome=None, advice=""):
        super().__init__(f"{reason.rstrip('.')}. {advice}" if advice else reason)
        self.reason, self.outcome, self.advice = reason, outcome, advice


class Unchanged(Interrupted):
    """A signal that came while a coarse hook covering a stage before the
    point of no return ran, which found that nothing past it changed
    (HT-R-047's abandonment, cut short; *Proposed, #3549*). The run ends
    as any interrupted run does, but its change counts as not begun, so
    its ``changing`` record is left unmarked, for the next run to undo
    (HT-R-046)."""


class Differs(Exception):
    """What a product's ``releases.check_schema`` raises when it compared the
    database with a release's fingerprint and they differ (HT-R-042): in
    whole sentences, how many differences there are, each one named before,
    and what to do with them. The engine alone decides what follows
    (``engine.Update.differs``). A comparison that could not be made is no
    ``Differs``: the product returns why, in words, to have it logged."""


class NoneEligible(Exception):
    """What a product's ``releases.resolve`` raises when the check worked
    but nothing may be installed (HT-R-031, *Proposed, #3642*): the release
    list was fetched, every record the resolution needed was verified, and
    each newer release (or the one a person names) waits for a person,
    itself or behind another, or is too new to install over the running
    one. The run is refused in its words as for any other exception, but
    counts as a successful check, even when it comes after the time limit.
    Never raised for a list or a record that could not be fetched or
    verified, nor when none is newer than one that failed on this host
    (HT-R-032): the product then returns the running release, as when
    nothing is newer (*Proposed, #3646*)."""


@dataclasses.dataclass(frozen=True)
class Failure:
    """What ``rollback`` is told of the failure: the step, its outcome and
    the plain message."""

    step: object
    outcome: str
    message: str


@dataclasses.dataclass(frozen=True)
class Notice:
    """What ``notify`` sends (HT-R-026, HT-R-035): the outcome, the plain
    message, the step, the releases from and to (tags, or None), and
    whether the site is held for a person (CRITICAL when it is down)."""

    outcome: str
    message: str
    step: object
    running: object
    target: object
    held_for_person: bool


@dataclasses.dataclass(frozen=True)
class Context:
    """What a hook is given (HT-R-035): the run, the running and target
    ``Release``, copies of ``state.json`` and the ``changing`` record,
    ``run`` (a call held under the deployment lock within the hook's
    limit), ``report`` (the ``REPORTED`` fields of the record, set by
    keyword) and ``note`` (say a message of the hook's own words, which
    the engine logs as an event of this step); and, for a hook that keeps
    something of its own (*Proposed, #3590*), the run's ``store`` and
    ``clock`` (the seconds since the epoch). An installer's hook also has
    ``pause(seconds)`` (*Proposed, #3680*): it waits, but never past the
    hook's limit, and returns the seconds left of that; a signal ends it."""

    run_id: str
    running: object
    target: object
    state: dict
    record: object
    run: object
    report: object
    note: object = None
    store: object = None
    clock: object = None
    pause: object = None
