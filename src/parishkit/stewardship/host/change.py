"""Stewardship's update hooks from the moment the site goes down (#3549).

``change`` is the shared engine's coarse hook (P-11): it runs the target
release's own host half (``tools/stewardship-upgrade-host.sh``, taken out
of its verified image) once, as one held call, reads how far that got
from the file it reports in (HT-R-047, "How to read it"), and then starts
and checks the new release's scheduler, which the host half leaves to the
updater. Before the host half, and before its file is judged when it
ended without its own word, the project's one-off containers are waited
for (``settled``, HT-R-047's "When to read it"). ``rollback`` says what a
person does next, since nothing goes back by itself yet. ``schema_read``
has nothing to do it with yet, and says so in the log. ``notice`` tells
the Administrators.

How a run ends is the host half's own word, never its exit status, which
is only logged:

- ``done``: the new release runs and passed its checks;
- ``abandoned``: everything it stopped runs again, on the old release, so
  the engine starts the scheduler and the update is put off;
- cut short in a phase that only stopped services (``STOPS``), nothing
  retargeted: those are started again (``start all``), and it counts as
  abandoned;
- ``failed``, or cut short later: left for a person.

A signal to the updater while the host half runs (Ctrl-C, a dropped
session, TERM) stops it, and its clean-up runs to its end first
(``cut_short``): the log then says how the site is left and what a person
does next. No call can be made then, so what only stopped is left for the
next run's ``undo`` (#3577), which reads the same file after a run cut
short at ``change`` and undoes what it can, as above, or says why not.

``recheck`` (*Proposed, #3664*) is a resume's after a change of which only
the last checks failed: it has the host half make those alone again, and
if they pass starts the scheduler, with the site up throughout. The proof
that nothing else is left (``left_whole``) is the host half's own line
``files=``, which it writes once all before those checks is done, and
what runs now. Whatever is in doubt has the upgrade run whole.
"""

import re

from parishkit.hosttools import supervise
from parishkit.hosttools.hooks import ABANDONED, DONE, FAILED, HookFailed, Unchanged
from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import Interrupted

from . import before, docker, paths

# The names the host half's file may hold (contract 1), and their values.
PHASES = ("prepare", "background", "stopped", "offline", "online")
VALUES = {
    "contract": ("1",),
    "phase": PHASES,
    "resumed": ("yes",),
    "migrations": ("started", "finished"),
    "background": ("started",),
    "undone": ("yes",),
    "outcome": (DONE, ABANDONED, FAILED),
}
# What a name of a later contract may look like; anything else before the
# ``=`` is no ``name=value``.
NAME = re.compile("[a-z][a-z0-9_]*")
# The line that says that all but the last checks is done, with one sha256 of
# the files the upgrade put in place (#3664). Its value is only compared.
WHOLE = "files"
# The phases in which what it stopped can simply be started again.
STOPS = ("background", "stopped")
PROGRESS_LIMIT = 1 << 16
# A damaged file reads as one cut short past the point of no return.
DAMAGED = {"phase": "offline"}
# What ``change`` may take: the one-off containers waited for, before the
# host half and after it, the host half and its clean-up, the services
# started again, or the scheduler's start, and the questions about it.
# ``undo`` (the next run's) waits, starts them again and asks.
LIMITS = {
    "change": docker.HOST_HALF_LIMIT
    + docker.HOST_HALF_GRACE
    + 2 * docker.ONE_OFF_WAIT
    + docker.LIMITS["start all"]
    + docker.LIMITS["start new"]
    + 25 * docker.QUERY,
    "rollback": docker.QUERY,
    "undo": docker.ONE_OFF_WAIT + docker.LIMITS["start all"] + 5 * docker.QUERY,
    "recheck": docker.HOST_CHECKS_LIMIT
    + docker.HOST_HALF_GRACE
    + docker.ONE_OFF_WAIT
    + docker.LIMITS["start new"]
    + docker.LIMITS["render"]
    + docker.LIMITS["query"]
    + 50 * docker.QUERY,
}
COVERS = ("quiesce", "backup", "start", "health", "resume")
BEGINS = (
    "The upgrade begins: a backup with its off-site copy, then the change itself, "
    "with the site down. It may take an hour or more. Follow it in the newest "
    f"{paths.TRANSCRIPTS}. Let it end by itself: stopped from here, it may leave "
    "the site for a person."
)
WAITING = (
    "A one-off container of the project still works: waiting until none is "
    "left, up to {limit:.0f} minutes, before going on."
)
NEXT = (
    "What to do next: read the last lines of the newest {transcripts}. To go on "
    "with the change: update --resume, or, to a newer release that carries a fix, "
    "update --resume --to TAG. To go back instead: once sudo docker ps shows no "
    "one-off container of the project (named PROJECT-upgrade-..., or with run in "
    "its name), since one may still be working, the scripted rollback (the "
    "deployment runbook, On a server with the updater), then update "
    "--record-running. Until then every update is refused."
)
# Said too where the scheduler is known to be stopped (``idle``, #3664):
# in the failure, which the terminal, the log and the e-mail all give, and
# at the end of ``NEXT``. The scheduler starts every queued task, so those
# that people ask for wait as well. ``WAITS`` is in plain words, since the
# e-mail leaves out any other (``update_facts.plain_cause``: no option, no
# "ParishSoft"), and short enough for a hook's reason (``output.shown``).
# Where nobody can know, the note says that instead (``MAY_WAIT``).
WAITS = (
    "The scheduler is stopped, so data refreshes, reminders and other tasks wait. "
    "Find what failed in the server's transcript, fix it, then resume"
)
NEXT_WAITS = (
    " The scheduler is stopped too, so the ParishSoft refresh, reminders and every "
    "other task, such as an export somebody asks for, wait until a person acts: "
    "fix what failed, if anything did, then update --resume."
)
MAY_WAIT = (
    " The scheduler may be stopped too; while it is, refreshes, reminders and other "
    "tasks wait."
)
AGAIN = (
    "All but the last checks of the upgrade is done, and it runs as it was left, "
    "so only those checks are made again, with the site up and nothing stopped."
)
PASSED = "The last checks passed: the new release's scheduler is started next."
# What a signal left stopped, where nothing past the point of no return
# changed (``cut_short``), and how it is started again: by the next run
# (``undo``), or, behind a failed change's record, by a person.
STOPPED = (
    "Nothing was changed: what ran before still runs, but its scheduler is "
    "stopped, so scheduled sends and tasks wait. {then}"
)
CUT_EARLY = (
    "Nothing past the point of no return changed, but what the host half stopped "
    "is stopped still, so the site may be down. {then}"
)
THEN_NEXT = (
    "The next run starts it again before anything else; to start it now, without "
    "updating: update --record-running."
)
THEN_RESUME = (
    "The failed change's record holds the site: update --resume runs the change again."
)


def progress(data):
    """What the host half's file says, each name's last value; nothing
    when it did nothing, ``DAMAGED`` for a line it never writes. A last
    line without its newline was cut short, and a name this contract does
    not have is passed over."""
    found = {}
    for line in data.decode("utf-8", "replace").split("\n")[:-1]:
        name, equals, value = line.partition("=")
        if not (equals and NAME.fullmatch(name)):
            return DAMAGED
        if name in VALUES and value not in VALUES[name]:
            return DAMAGED
        found[name] = value
    return found if "contract" in found else {}


def outcome(found):
    """How the host half ended. One cut short stopped nothing while it was
    still checking, unless ``web`` was down already; else what it stopped
    may still be stopped."""
    checking = found.get("phase", PHASES[0]) == PHASES[0] and "resumed" not in found
    return found.get("outcome", ABANDONED if checking else FAILED)


def record(found):
    """The engine's record of a change (HT-R-046). In a file
    cut short past the point of no return a line may be missing, so there
    a migration and a background service count as begun."""
    phase = found.get("phase", PHASES[0])
    lost = "outcome" not in found and PHASES.index(phase) >= PHASES.index("offline")
    migrations = {"started": "partial", "finished": "finished"}
    unsaid = "partial" if lost else "none"
    return {
        "writers_stopped": phase in (*STOPS, "offline") or "resumed" in found,
        "migrations": migrations.get(found.get("migrations"), unsaid),
        "background": lost or "background" in found,
    }


def early(found):
    """Whether a host half was cut short having only stopped services,
    nothing retargeted (HT-R-047, "Undoing a run cut short"), so that
    starting them again undoes it. Not after its own ``outcome=``, nor
    where ``web`` was down before it (``resumed``)."""
    cut = not {"outcome", "resumed"} & set(found)
    return cut and found.get("phase") in STOPS


def idle(found):
    """Whether the scheduler is known to be stopped once a host half with
    this file has ended: the updater stopped it, the host half goes past
    ``prepare`` only once it saw that, and never starts it. Before that it
    may have refused because the scheduler runs, and a damaged file says
    nothing."""
    return found is not DAMAGED and found.get("phase", PHASES[0]) != PHASES[0]


def command(name, files):
    """The call ``name``, whole, as a person types it after ``sudo``."""
    return " ".join(docker.argv(name, **files))


class Change:
    """The hooks, for one run. ``releases`` (``published.Releases``) has
    the run's store, which reads the host half's file. ``idle`` is whether
    the scheduler is known to be stopped since this run's host half."""

    def __init__(self, releases):
        self.releases = releases
        self.idle = False

    def hooks(self):
        """The hooks, by name."""
        mine = (self.change, self.rollback, self.schema_read, self.undo, self.recheck)
        return {hook.__name__: hook for hook in mine}

    def change(self, context, target, copy):
        """Wait for the project's one-off containers, run the target's
        host half, then judge how it ended (``judged``) and start its
        scheduler."""
        files = None
        try:
            files = before.compose(context)
            call = self.host_half(context, target)
            self.settled(context, files)
            context.note(BEGINS)
            ended = context.run(call)
        except HookFailed as why:  # the host half was not started
            raise HookFailed(str(why), ABANDONED) from None
        except Interrupted as interrupt:
            raise self.cut_short(context, files, interrupt) from None
        try:
            found = self.judged(context, files)
        except HookFailed:  # a wait that failed: nothing was started since
            self.idle = idle(progress(self.read()))
            raise
        how, phase = outcome(found), found.get("phase", "nothing")
        context.note(
            f"The upgrade's host half ended after {ended.ended.elapsed:.0f} s "
            f"({docker.why(ended) or 'status 0'}): {how}, its last phase {phase}."
        )
        if unknown := sorted(set(found) - {*VALUES, WHOLE}):
            context.note(f"It also reported {shown(', '.join(unknown))}: passed over.")
        if how == ABANDONED:
            said = "the upgrade stopped early, and the old release runs as before"
            still = ""
            if context.record["failed"]:  # a resume: the new one may run
                said = "the upgrade stopped early and changed nothing more"
                still = ". The scheduler is still stopped" if idle(found) else ""
            raise HookFailed(f"{said}; {paths.TRANSCRIPTS} says why{still}", ABANDONED)
        if early(found):
            self.start_all(context, files)
            said = f"the upgrade was cut short in its phase {phase}, before it changed "
            said += "anything, and what it stopped runs again as before"
            raise HookFailed(said, ABANDONED)
        self.idle = idle(found)  # also once done, until it is started below
        context.report(**record(found))
        if how == FAILED:
            said = f"the upgrade did not finish (its last phase: {phase})"
            raise HookFailed(f"{said}. {WAITS}" if self.idle else said)
        self.idle = False  # from its start on, nobody knows
        self.scheduler(context, target, files)

    def judged(self, context, files):
        """The host half's file, once it can be judged: when the host half
        wrote its contract but not its own word, a one-off container it
        made may still be working, so they are waited for first."""
        found = progress(self.read())
        if found and "outcome" not in found:
            self.settled(context, files)
            found = progress(self.read())
        return found

    def settled(self, context, files):
        """Wait until the project has no one-off container left (HT-R-047,
        "When to read it"), saying so while it waits; at once when there is
        none. A wait that ends otherwise fails the hook."""
        run, project = context.run, files["project"]
        what = "looking for the project's one-off containers"
        if not docker.answer(run, "one-offs", what, project=project).split():
            return
        context.note(WAITING.format(limit=docker.ONE_OFF_WAIT / 60))
        what = "waiting for the project's one-off containers to end"
        docker.answer(run, "wait", what, project=project)
        context.note("No one-off container of the project is left.")

    def start_all(self, context, files):
        """Start again every service the host half stopped, each in the
        container it had (HT-R-047, "Undoing a run cut short")."""
        what = "starting again what the upgrade stopped"
        docker.answer(context.run, "start all", what, **files)
        context.note("Everything the upgrade stopped runs again, as before.")

    def cut_short(self, context, files, interrupt):
        """The interrupt to raise again, once a signal ended the run while
        the host half ran or was about to. The supervisor stopped the host
        half and waited for its clean-up, so its file says how it ended
        (HT-R-047). This says how the site is left and what a person does
        next, and reports the record's fields. No call can be made now.
        Where nothing past the point of no return changed (nothing begun,
        abandoned, or cut short in ``STOPS``), the interrupt is
        ``Unchanged``, so the engine leaves the record unmarked, for the
        next run to undo (``undo``); else the engine marks it failed, for
        the recovery tools (#3550)."""
        found = progress(self.read()) if files is not None else {}
        how, phase = outcome(found), found.get("phase", "nothing")
        if files is not None:
            said = f"Stopped while the upgrade's host half ran: {how}, its last phase "
            context.note(f"{said}{phase}.")
        if how == ABANDONED:
            context.note(STOPPED.format(then=self.then(context, files, "start")))
            return Unchanged(interrupt.signum)
        if early(found):
            then = self.then(context, files, "start all")
            context.note(CUT_EARLY.format(then=then))
            return Unchanged(interrupt.signum)
        self.idle = idle(found)  # also once done: only ``change`` starts it
        context.report(**record(found))
        self.advise(context)
        return interrupt

    def then(self, context, files, name):
        """How what a signal left stopped is started again: by the next
        run, or, behind a failed change's record (a resume's), by a person,
        with the call ``name`` once the Compose file is known."""
        if not context.record["failed"]:
            return THEN_NEXT
        start = f" To start it now: sudo {command(name, files)}" if files else ""
        return THEN_RESUME + start

    def undo(self, context):
        """The next run's, for a run cut short at ``change`` whose record is
        not marked failed (HT-R-046, *Proposed, #3577*): the host half's
        file, judged once the one-off containers are gone, says whether the
        change began. Return when it did not (nothing started, abandoned,
        or cut short in ``STOPS``, whose services are started again), so the
        engine undoes the rest as an abandonment; else report its fields
        and fail with ``FAILED``, saying how far it got, so the engine marks
        it failed. A question or a start that failed has no outcome: it
        says nothing of the change (#3574).

        So a file that already says the change began is believed at once,
        before Docker is asked or waited for: the host half has ended (this
        run holds its locks), so no container left can change what it says,
        and a wait that failed would leave the record unmarked, firing after
        firing, with the recovery tools locked out (#3574). One may still be
        working then, which ``advise`` says to look for."""
        found = progress(self.read())
        if outcome(found) == ABANDONED or early(found):
            files = before.compose(context)
            found = self.judged(context, files)
        how, phase = outcome(found), found.get("phase", "nothing")
        said = f"The upgrade's host half cut short: {how}, its last phase {phase}."
        context.note(said)
        if how == ABANDONED:
            return
        if early(found):
            self.start_all(context, files)
            return
        context.report(**record(found))
        self.advise(context)
        if how == DONE:
            # The new scheduler was never started, so --record-running
            # would find the site not serving; a resume starts and checks it.
            raise HookFailed(
                "the upgrade finished, but no run started its scheduler, checked "
                "and recorded the new release: update --resume runs it again to "
                "the end",
                FAILED,
            )
        said = f"the upgrade did not finish (its last phase: {phase})"
        raise HookFailed(said, FAILED)

    def left_whole(self, context, target, found):
        """Why more than the last checks may be left of the failed change
        to ``target``, whose host half's file says ``found``; None when it
        is proved that nothing is: that file has the line ``WHOLE``, which
        follows every other step (a run that begins another change removes
        the file); no scheduler runs, so none was started since; every
        other service of the product's image runs the target's, healthy;
        and the database is as the target's own upgrade check expects."""
        if not found.get(WHOLE):
            return "the upgrade did not report that all before them was done"
        if before.runs(context, "scheduler"):
            return "a scheduler runs"
        others = [name for name in before.SERVING if name != "scheduler"]
        before.check_running(context, target, others)
        hooks = before.Before()
        return "; ".join(hooks.upgrade_check(context, target, target.tag)) or None

    def recheck(self, context, target):
        """Make the last checks of the failed change again, alone, and start
        the scheduler if they pass (True); or return why the upgrade must run
        whole (``left_whole``, or files that are not as it left them, which
        the host half compares by writing ``WHOLE`` anew). Nothing is
        changed before the checks pass, and the change's own file stays, so
        a run cut short anywhere leaves the next one the same choice; once
        the scheduler was started, that is the whole upgrade."""
        try:
            files = before.compose(context)
            self.settled(context, files)
            found = progress(self.read())
            if why := self.left_whole(context, target, found):
                return why
            before.take(context.run, target.image, docker.TARGET)
        except (HookFailed, OSError, ValueError) as unknown:
            return str(unknown)  # the report too, if it cannot be read
        context.note(AGAIN)
        context.store.remove(paths.CHECKS_PROGRESS)
        checks = ("host checks", paths.CHECKS_PROGRESS, docker.HOST_CHECKS_LIMIT)
        context.run(self.host_half(context, target, *checks))
        again = progress(self.read(paths.CHECKS_PROGRESS))
        if WHOLE not in again:
            return "the check run stopped before its checks; its transcript says why"
        if again[WHOLE] != found[WHOLE]:
            return "the files the upgrade put in place have changed since"
        if again.get("outcome") != DONE:
            raise HookFailed(f"the last checks failed, nothing was changed. {WAITS}")
        context.note(PASSED)
        try:
            self.scheduler(context, target, files)
        except HookFailed as why:
            raise HookFailed(f"the last checks passed, but {why}", FAILED) from None
        return True

    def host_half(
        self,
        context,
        target,
        name="host half",
        file=paths.PROGRESS,
        limit=docker.HOST_HALF_LIMIT,
    ):
        """The call ``name`` of the target's host half, which reports in
        ``file``. Its record may not say whether the schema changes, which
        then counts as yes."""
        root, project, yaml, uuid = before.site(
            context, "root", "project", "yaml", "install_id"
        )
        schema = "0" if target.record.schema_change is False else "1"
        fields = {"image": target.image, "root": root, "project": project}
        fields |= {"yaml": yaml, "uuid": uuid, "schema": schema}
        given = (context.run_id, str(file))
        return supervise.Call(
            "the upgrade's host half",
            docker.argv(name, **fields),
            limit,
            docker.HOST_HALF_GRACE,
            env=tuple(zip(docker.HOST_HALF_ENV, given, strict=True)),
            silent=True,
        )

    def read(self, file=paths.PROGRESS):
        """The host half's file, whole; nothing if it made none."""
        try:
            return self.releases.run.store.read(file, PROGRESS_LIMIT)
        except FileNotFoundError:
            return b""

    def scheduler(self, context, target, files):
        """Start the new release's scheduler, made anew, then see that the
        site serves as the target (``before.check_serving``)."""
        starting = "starting the new release's scheduler"
        docker.answer(context.run, "start new", starting, **files)
        before.check_serving(context, target)

    def advise(self, context):
        """Say what a person does next (``NEXT``), and that work waits
        until then (``NEXT_WAITS``), or may (``MAY_WAIT``)."""
        said = NEXT.format(transcripts=paths.TRANSCRIPTS)
        context.note(said + (NEXT_WAITS if self.idle else MAY_WAIT))

    def rollback(self, context, failure, report):
        """Nothing goes back by itself yet: say what a person does, and
        that the scheduler is stopped if the failure itself did not: that
        first, since the e-mail cuts a cause's end off."""
        self.advise(context)
        if self.idle and WAITS not in failure.message:
            raise HookFailed(f"{WAITS}. Nothing is undone by itself")
        raise HookFailed("nothing is undone by itself; the message before says more")

    def schema_read(self, context, release):
        """No fingerprint yet (``published.Releases.check_schema``)."""
