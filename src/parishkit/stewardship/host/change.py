"""Stewardship's update hooks from the moment the site goes down (#3549).

``change`` is the shared engine's coarse hook (P-11): it runs the target
release's own host half (``tools/stewardship-upgrade-host.sh``, taken out
of its verified image) once, as one held call, reads how far that got
from the file it reports in (HT-R-047, "How to read it"), and then starts
and checks the new release's scheduler, which the host half leaves to the
updater. Before the host half, and before its file is judged when it
ended without its own word, the project's one-off containers are waited
for (``settled``, HT-R-047's "When to read it"). ``rollback`` goes back to
the release before, where P-7 allows it (``unbegun``), and else says what a
person does next. ``schema_read`` reads the live database's schema for the
comparisons before the change, which may refuse the update, and after it,
which only reports yet (#3591). ``notice`` tells the Administrators.

How a run ends is the host half's own word, never its exit status, which
is only logged:

- ``done``: the new release runs and passed its checks;
- ``abandoned``: everything it stopped runs again, on the old release, so
  the engine starts the scheduler and the update is put off;
- cut short in a phase that only stopped services (``STOPS``), nothing
  retargeted: those are started again (``start all``), and it counts as
  abandoned; but in a resume nothing is started, and it has failed
  (#3834), since an earlier try may have changed the database, on which
  the old release must not run;
- ``failed`` once the site was down, the file proving that no migration and
  no background service of the new release had begun: the same host half
  puts the release before back (``go_back``, P-7);
- ``failed`` otherwise, or cut short later: left for a person.

A signal to the updater while the host half runs (Ctrl-C, a dropped
session, TERM) stops it, and its clean-up runs to its end first
(``cut_short``): the log then says how the site is left and what a person
does next. No call can be made then, so what only stopped is left for the
next run's ``undo`` (#3577), which reads the same file after a run cut
short at ``change`` and undoes what it can, as above, or says why not.
After a resume no run undoes it: a person runs ``--resume`` again, and is
never given a command that starts services (``RESUME_AGAIN``, #3834).

A failed change that only stopped services has a short way back (#3832):
start them, then ``--record-running``. ``advise`` alone gives it, in the
run that saw the change fail. ``--record-running`` names what does not run
and where to read what to do (``missing``), never a command: a restore or
an upgrade by hand may have stopped services on purpose since.

``recheck`` (*Proposed, #3664*) is a resume's after a change of which only
the last checks failed: it has the host half make those alone again, and
if they pass starts the scheduler, with the site up throughout. The proof
that nothing else is left (``left_whole``) is the host half's own line
``files=``, which it writes once all before those checks is done, and
what runs now. Whatever is in doubt has the upgrade run whole.
"""

import contextlib
import dataclasses
import re

from parishkit.hosttools import engine, records, supervise
from parishkit.hosttools.hooks import ABANDONED, DONE, FAILED, HookFailed, Unchanged
from parishkit.hosttools.output import error_words, shown
from parishkit.hosttools.supervise import Interrupted, Unfinished

from . import before, docker, notice, paths, schema

# The names the host half's file may hold (contract 1), and their values.
PHASES = ("prepare", "background", "stopped", "offline", "online")
VALUES = {
    "contract": ("1",),
    "phase": PHASES,
    "resumed": ("yes",),
    "migrations": ("started", "finished"),
    "background": ("started",),
    "undone": ("yes",),
    "copy": ("missing",),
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
# The one report after which it goes back by itself (``unbegun``, P-7), byte
# for byte.
UNBEGUN = (
    b"contract=1\nphase=prepare\nphase=background\nphase=stopped\nphase=offline\n"
    b"outcome=failed\n"
)
# What ``change`` may take: the one-off containers waited for, before the
# host half and after it, the host half and its clean-up, the services
# started again, or the scheduler's start, and the questions about it.
# ``rollback`` runs it once more. ``undo`` (the next run's) waits, starts
# them again and asks.
LIMITS = {
    "change": docker.HOST_HALF_LIMIT
    + docker.HOST_HALF_GRACE
    + 2 * docker.ONE_OFF_WAIT
    + docker.LIMITS["start all"]
    + docker.LIMITS["start new"]
    + 25 * docker.QUERY,
    "rollback": docker.HOST_HALF_LIMIT
    + docker.HOST_HALF_GRACE
    + 2 * docker.ONE_OFF_WAIT
    + docker.LIMITS["start new"]
    + 25 * docker.QUERY,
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
# The limit and the grace, in seconds, of each small call around the reading
# of the schema. With that one's (``docker.LIMITS``) all of them end well
# within the hook's 300 s, past which the engine would end the update.
ASIDE, ASIDE_GRACE = 20.0, 5.0
# How the image's command says why it read nothing, and what an image that
# does not have it says (``cli``), each with this status.
NOT_READ, NO_COMMAND = "ERROR: schema fingerprint refused: ", "invalid command"
REFUSED_STATUS = 2
# What a person types to run the updater.
UPDATE = "sudo parishkit-stewardship-update"
RECORD_RUNNING = f"{UPDATE} --record-running"
# What a person does next, a message a line (``advise``), each command alone
# on its own: copied from the terminal or the log, it has no word or full
# stop after it.
LOOK = f"What to do next: read the last lines of the newest {paths.TRANSCRIPTS}."
# The same once going back by itself was begun, by whichever run says it.
LOOK_BACK = (
    "What to do next: going back to the release before was begun, but did not "
    f"finish. Read the last lines of the newest {paths.BACK_TRANSCRIPTS}; why the "
    f"update itself failed is in the newest {paths.TRANSCRIPTS}."
)
# The same where only the last steps were left: said by the run whose record of
# it failed (``ending``), or by the next one after a power cut, when that
# release's scheduler may not have been started.
LOOK_DONE = (
    "What to do next: going back to the release before had finished, but its last "
    "steps were not recorded."
)
WENT_UNSAID = (
    "Once what failed, such as a full disk, is put right, this checks the site, "
    "keeps that release recorded and ends the hold:",
    RECORD_RUNNING,
    "If it ends refused, it says why; while the scheduler is stopped, refreshes, "
    "reminders and other tasks wait. Then do one of these.",
)
# Both ways on make a backup with its off-site copy; and going back, which goes
# on without its copy (#4116), may have failed for something else of the link's.
NO_LINK = (
    "If the server's internet connection is bad and will not be back soon: the "
    "deployment runbook, A site that is down while the internet is bad."
)
OTHERWISE = (
    "To go on with the change, once what failed is put right:",
    f"{UPDATE} --resume",
    "Or, to a newer release that carries a fix:",
    f"{UPDATE} --resume --to TAG",
    "To go back to the release before: once sudo docker ps shows no one-off "
    "container of the project (named PROJECT-upgrade-... or PROJECT-rollback-..., "
    "or with run in its name), since one may still be working, do the scripted "
    "rollback (the "
    "deployment runbook, On a server with the updater), then:",
    RECORD_RUNNING,
    "Until then every update is refused.",
)
# Said between the two where the failed change only stopped services
# (``only_stopped``, #3832), by the run that saw it fail. ``{down}`` is
# ``MAYBE_DOWN`` or nothing, ``{before}`` ``WAS_STOPPED`` or nothing.
WAY_BACK = (
    "Nothing was changed. But services may be stopped still, the scheduler "
    "too{down}. Refreshes, reminders and other tasks wait until you act.",
    "The shortest way back, unless a --resume, a restore, a rollback or an "
    "upgrade by hand was begun since:",
    "1. Put right what failed, such as a full disk.",
    "2. Wait until this shows no one-off container of the project (named "
    "PROJECT-upgrade-..., or with run in its name):",
    "sudo docker ps",
    "3. Start the services. This starts every service of the site, also one "
    "that was stopped before the update. If one was stopped on purpose, "
    "mail-dispatch above all, decide about it first.{before}",
    "{start}",
    "4. Check that the site serves as before, which ends the hold. The timer "
    "does not try the failed release again by itself.",
    RECORD_RUNNING,
)
MAYBE_DOWN = ", so the site may be down"
WAS_STOPPED = (
    " The scheduler was stopped before the update already: go on only if the "
    "reason for that is gone."
)
# The same by a later run, which did not see how the site was left: no
# command that starts services, but how to find out.
FIND_OUT = (
    "That change had only stopped services: it changed nothing. But they may be "
    "stopped still, the scheduler too, so the site may be down, and refreshes, "
    "reminders and other tasks may wait.",
    "This run did not see how the site was left. Do not start services by "
    "guess. This says which do not run, and starts nothing:",
    RECORD_RUNNING,
    "If all run as before, it ends the hold. If not, do one of these.",
)
# Said when it goes back by itself (``go_back``, P-7); once the release before
# runs; and, once that is recorded too, that nobody need act (``ending``).
GOING_BACK = (
    "Nothing of {new} had begun to change the database, to send mail or to run "
    "tasks, so the site goes back to {old} by itself: a new backup, with its "
    "off-site copy if that works soon, then the release before, with the site down "
    "until it runs. It may take an hour or more. Follow it in the newest "
    f"{paths.BACK_TRANSCRIPTS}. "
    "Let it end by itself: stopped from here, it leaves the site for a person."
)
RUNS_AGAIN = "The site runs {old} again{but}."
WENT_BACK = (
    "Nothing needs doing now: {new} is not tried again by itself, and a newer "
    "release is offered as always. Why it failed is in the last lines of the newest "
    f"{paths.TRANSCRIPTS}."
)
# The host half carries the site's two settings over unless it cannot read them
# (#4082), which only its transcript says; so this claims neither.
NOT_KEPT = (
    f"One thing to look at: if the newest {paths.BACK_TRANSCRIPTS} says that a "
    'setting "is not kept", set it again as the deployment runbook says, On a '
    "server with the updater."
)
# Said at the end of a going back, however it ended, whose host half reported
# ``copy=missing`` (#4116).
NOT_COPIED = (
    "Going back went on without an off-site copy of its own new backup. The backup "
    "from the start of this update is off-site. The next off-site copy that works "
    "makes up for it; System health shows whether one was made."
)
# The same in the failure's own words, for the e-mail: after ``WAITS``, this is as
# long as a hook's reason may be (``output.shown``).
NOT_OFF_SITE = ". The new backup is not off-site yet"
STILL_STOPPED = ", its scheduler stopped as it was before the update"
# The way on where only the old release's scheduler is missing: no migration and
# no background service of the new one ever began, so it may be started.
# ``{start}`` is the command.
ALL_BUT = (
    "The release before runs again, but its scheduler did not start, or did not "
    "pass its checks. Refreshes, reminders and other tasks may wait until you act.",
    "Once what failed is put right, start the scheduler:",
    "{start}",
    "Then check that the site serves as before, which ends the hold. The timer "
    "does not try the failed release again by itself.",
    RECORD_RUNNING,
    "If that does not help, do one of these.",
)
# What ``--record-running`` says when a service does not run (``missing``).
NOT_RUNNING = "No container runs for: {names}."
NO_GUESS = (
    "Do not start anything by guess: it may be stopped on purpose. If a restore, a "
    "rollback or an upgrade by hand stopped it, do as its own last lines say."
)
# A resume that fails prints no "What to do next": the last one in the log is
# then an earlier try's (#3834).
AS_FAILED = (
    " If not, and a --resume was begun since the update failed, run --resume "
    "again. Otherwise do as the failed update's own last lines say, from \"What "
    f'to do next" on, in {paths.UPDATE_LOG}.'
)
# Said too where the scheduler is known to be stopped (``idle``, #3664):
# in the failure, which the terminal, the log and the e-mail all give, and
# at the end of ``OTHERWISE``. The scheduler starts every queued task, so those
# that people ask for wait as well. ``WAITS`` is in plain words, since the
# e-mail leaves out any other (``update_facts.plain_cause``: no option, no
# "ParishSoft"), and short enough for a hook's reason (``output.shown``).
# Where nobody can know, the note says that instead (``MAY_WAIT``).
WAITS = (
    "The scheduler is stopped, so data refreshes, reminders and other tasks wait. "
    "Find what failed in the server's transcript, fix it, then resume"
)
# The same where the change only stopped services: the update log has the way
# back (``WAY_BACK``). ``{site}`` is ``SITE_TOO`` or nothing.
WAITS_UNCHANGED = (
    "Nothing changed, but the scheduler is stopped{site}, so tasks wait. "
    "Fix what failed, then do as the server's update log says"
)
SITE_TOO = " and the site may be down"
NEXT_WAITS = (
    "The scheduler is stopped too, so the ParishSoft refresh, reminders and every "
    "other task, such as an export somebody asks for, wait until a person acts."
)
MAY_WAIT = (
    "The scheduler may be stopped too; while it is, refreshes, reminders and other "
    "tasks wait."
)
AGAIN = (
    "All but the last checks of the upgrade is done, and it runs as it was left, "
    "so only those checks are made again, with the site up and nothing stopped."
)
PASSED = "The last checks passed: the new release's scheduler is started next."
# What a signal left stopped, where nothing past the point of no return
# changed (``cut_short``), and that the next run starts it again (``undo``),
# a message a line.
STOPPED = (
    "Nothing was changed: what ran before still runs, but its scheduler is "
    "stopped, so scheduled sends and tasks wait."
)
CUT_EARLY = (
    "Nothing past the point of no return changed, but what the host half stopped "
    "is stopped still, so the site may be down."
)
THEN_NEXT = (
    "The next run starts it again before anything else. To start it now, without "
    "updating:",
    RECORD_RUNNING,
)
# The same in a resume, whatever cut its host half short: never a command that
# starts services, however little this try did, since an earlier one may have
# changed the database, on which the old release must not run (#3834).
RESUME_AGAIN = (
    "This try changed nothing more. But services may be stopped still, the "
    "scheduler too, so the site may be down, and scheduled sends and tasks may "
    "wait.",
    "Do not start them by hand: an earlier try may have gone further, and changed "
    "the database. The failed change's record holds the site. This runs the change "
    "again:",
    f"{UPDATE} --resume",
    "Other ways on, such as a newer release or going back: the deployment "
    "runbook, On a server with the updater.",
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
    starting them again undoes it, but for a resume, whose earlier try the
    file does not tell of. Not after its own ``outcome=``, nor where
    ``web`` was down before it (``resumed``)."""
    cut = not {"outcome", "resumed"} & set(found)
    return cut and found.get("phase") in STOPS


def idle(found):
    """Whether the scheduler is known to be stopped once a host half with
    this file has ended: the updater stopped it, the host half goes past
    ``prepare`` only once it saw that, and never starts it. Before that it
    may have refused because the scheduler runs, and a damaged file says
    nothing."""
    return found is not DAMAGED and found.get("phase", PHASES[0]) != PHASES[0]


def only_stopped(found, failed):
    """Whether a failed change with this file only stopped services, nothing
    retargeted or migrated, so that a person may simply start them again
    (#3832), however it ended. Not where ``web`` was down before it
    (``resumed``), nor in a resume (``failed``, the record's), whose earlier
    try may have changed more: the scheduler may then be stopped on
    purpose."""
    more = {"resumed", "migrations"} & set(found)
    return not failed and not more and found.get("phase") in STOPS


def unbegun(data, failed):
    """Whether a failed change whose file is ``data`` may be undone by going
    back to the release before (P-7): the site is down and the images may be
    the new ones, but no migration and no background service of the new
    release ever began. The host half writes a line before what it names, and
    none after one it could not write, so its own ``outcome=`` proves that no
    line is missing, or that what it names never began. This alone acts by
    itself, so the file is compared whole: a line more, less or elsewhere is
    a doubt, so a person's. Not in a resume (``failed``, the record's), whose
    earlier try may have gone further; nor once ``web`` was healthy
    (``online``), when the new release serves and going back would only take
    it down."""
    return not failed and data == UNBEGUN


def command(name, files):
    """The call ``name``, whole, as a person types it after ``sudo``."""
    return " ".join(docker.argv(name, **files))


class Change:
    """The hooks, for one run. ``releases`` (``published.Releases``) has
    the run's store, which reads the host half's file. ``idle`` is whether
    the scheduler is known to be stopped since this run's host half,
    ``back`` the lines of a change that only stopped services (``way_back``),
    none for any other, and ``waits`` how a failure's own message says that
    the scheduler is stopped. ``undoes`` is whether ``rollback`` goes back
    (``unbegun``), ``went`` whether that is done, and ``look`` the first line
    of what a person does next."""

    def __init__(self, releases):
        self.releases = releases
        self.idle, self.back, self.waits = False, (), WAITS
        self.undoes, self.went, self.look = False, False, LOOK

    def hooks(self):
        """The hooks, by name."""
        mine = (self.change, self.rollback, self.schema_read, self.undo, self.recheck)
        return {hook.__name__: hook for hook in mine}

    def asked(self, found):
        """``Before``'s hooks ``found``, by name, whose two that
        ``--record-running`` asks say there, when a service has no running
        container, which do not and where to read what to do (``missing``,
        #3832); their answers and failures are unchanged. And its
        ``barrier_off``, which has nothing left to do after ``go_back``: that
        started the scheduler and saw the site serve, and a second look could
        only fail, or be stopped, over a site that runs."""

        def telling(hook):
            """``hook``, with that."""

            def told(context, *inputs):
                """Ask it."""
                try:
                    return hook(context, *inputs)
                except before.NotRunning:
                    if self.releases.run.kind == engine.RECORD:
                        self.missing(context)
                    raise

            return told

        def barrier_off(context):
            """``Before``'s, but after going back."""
            if not self.went:
                found["barrier_off"](context)

        names = ("running_release", "serving")
        told = {name: telling(found[name]) for name in names}
        return found | told | {"barrier_off": barrier_off}

    def ending(self, found):
        """The notice's hooks ``found``, by name, which after going back first
        say what is left to do. They run once the engine has recorded how the
        run ended, or could not: only a run whose record is gone may say that
        nothing needs doing. No signal ends a run between ``go_back`` and
        them, since nothing in between asks for one."""

        def saying(hook):
            """``hook``, with that."""

            def said(context, given):
                """Say it, then tell."""
                if self.went and notice.trouble(context.store) is None:
                    new = context.target.tag
                    context.note(WENT_BACK.format(new=new))
                    context.note(NOT_KEPT)
                    self.uncopied(context)
                elif self.went:
                    self.uncopied(context)
                    self.advise(context)
                return hook(context, given)

            return said

        return found | {name: saying(hook) for name, hook in found.items()}

    def missing(self, context):
        """Name every service that does not run, if Docker says, and where
        it stands what to do. Never a command that starts them: nothing
        here knows what was done to the site since the failed change."""
        with contextlib.suppress(HookFailed):  # why it failed is said anyway
            gone = [name for name in before.SERVING if not before.runs(context, name)]
            if gone:
                context.note(NOT_RUNNING.format(names=", ".join(gone)))
        context.note(NO_GUESS + (AS_FAILED if context.record else ""))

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
            found = progress(self.read())
            self.idle = idle(found)
            self.way_back(context, files, found)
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
        self.way_back(context, files, found)
        if early(found):
            if not context.record["failed"]:
                self.start_all(context, files)
                said = f"the upgrade was cut short in its phase {phase}, before it "
                said += "changed anything, and what it stopped runs again as before"
                raise HookFailed(said, ABANDONED)
            # A resume starts nothing, so the site is not as it was found:
            # failed, below, which also tells the Administrators (#3834).
            for line in RESUME_AGAIN:
                context.note(line)
        self.idle = idle(found)  # also once done, until it is started below
        context.report(**record(found))
        if how == FAILED:
            said = f"the upgrade did not finish (its last phase: {phase})"
            # Only now that the record says that nothing began.
            self.undoes = unbegun(self.read(), context.record["failed"])
            waits = self.idle and not self.undoes
            raise HookFailed(f"{said}. {self.waits}" if waits else said)
        self.idle = False  # from its start on, nobody knows
        self.scheduler(context, target, files)

    def judged(self, context, files, file=paths.PROGRESS):
        """The host half's ``file``, once it can be judged: when the host half
        wrote its contract but not its own word, a one-off container it
        made may still be working, so they are waited for first."""
        found = progress(self.read(file))
        if found and "outcome" not in found:
            self.settled(context, files)
            found = progress(self.read(file))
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
        container it had (HT-R-047, "Undoing a run cut short"). Never in a
        resume (#3834)."""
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
        if how == ABANDONED or early(found):
            lines = (STOPPED if how == ABANDONED else CUT_EARLY, *THEN_NEXT)
            for line in RESUME_AGAIN if context.record["failed"] else lines:
                context.note(line)
            return Unchanged(interrupt.signum)
        self.idle = idle(found)  # also once done: only ``change`` starts it
        self.way_back(context, files, found)
        context.report(**record(found))
        self.advise(context)
        return interrupt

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
        if back := self.read(paths.BACK_PROGRESS):  # it was going back (P-7)
            done = outcome(progress(back)) == DONE
            self.look = LOOK_DONE if done else LOOK_BACK
            self.back = WENT_UNSAID if done else ()
            self.uncopied(context)
        self.way_back(context, None, found)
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
        then counts as yes. Going back (``host back``, which never takes
        that), ``target`` is the release before; the script is still the
        new one's."""
        root, project, yaml, uuid = before.site(
            context, "root", "project", "yaml", "install_id"
        )
        stays = target.record and target.record.schema_change is False
        changes = "0" if stays else "1"
        fields = {"image": target.image, "root": root, "project": project}
        fields |= {"yaml": yaml, "uuid": uuid, "schema": changes}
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

    def scheduler(self, context, target, files, whose="the new release's"):
        """Start the scheduler of the release ``target``, made anew, then see
        that the site serves as that one (``before.check_serving``)."""
        starting = f"starting {whose} scheduler"
        docker.answer(context.run, "start new", starting, **files)
        before.check_serving(context, target)

    def way_back(self, context, files, found):
        """Keep what is said of a change that only stopped services
        (``only_stopped``), if this is one: ``WAY_BACK``, with the command
        that starts them all, or, in a later run (no ``files``),
        ``FIND_OUT``."""
        if not only_stopped(found, context.record["failed"]):
            return
        down = found["phase"] == "stopped"
        self.waits = WAITS_UNCHANGED.format(site=SITE_TOO if down else "")
        self.back = FIND_OUT
        if files:
            words = {"down": MAYBE_DOWN if down else ""}
            already = context.record.get("barrier") is False
            words["before"] = WAS_STOPPED if already else ""
            words["start"] = f"sudo {command('start all', files)}"
            self.back = tuple(line.format(**words) for line in WAY_BACK)

    def uncopied(self, context):
        """Whether going back went on without its backup's off-site copy
        (#4116), as its report says; if so, say it."""
        with contextlib.suppress(OSError, ValueError):
            if progress(self.read(paths.BACK_PROGRESS)).get("copy") == "missing":
                context.note(NOT_COPIED)
                return True
        return False

    def advise(self, context):
        """Say what a person does next, a message a line: the way back of a
        change that only stopped services, then the others (``OTHERWISE``);
        for any other change these alone, and that work waits until then
        (``NEXT_WAITS``), or may (``MAY_WAIT``). Where going back did not put
        the site back, also the way without the internet, which that needs."""
        last = () if self.back else (NEXT_WAITS if self.idle else MAY_WAIT,)
        if self.look is LOOK_BACK and not self.back:
            last = (NO_LINK, *last)
        for line in (self.look, *self.back, *OTHERWISE, *last):
            context.note(line)

    def rollback(self, context, failure, report):
        """Go back to the release before if the change's own report proved
        that this is safe (``undoes``, P-7). Else, or if that fails, is stopped
        by a signal or leaves a call that could not be stopped, say what a
        person does, and that the scheduler is stopped if the failure itself
        did not: that first, since the e-mail cuts a cause's end off."""
        if self.undoes:
            try:
                return self.go_back(context)
            except (HookFailed, OSError, ValueError) as why:
                context.note(f"Going back failed: {why}.")
                copy = NOT_OFF_SITE if self.uncopied(context) else ""
                self.advise(context)
                if self.idle:
                    said = f"going back failed too. {WAITS}{copy}"
                    raise HookFailed(said) from None
                said = f"the release before runs again, but {why}"
                raise HookFailed(said) from None
            except (Interrupted, Unfinished):
                self.uncopied(context)
                self.advise(context)
                raise
        self.advise(context)
        if self.idle and self.waits not in failure.message:
            raise HookFailed(f"{self.waits}. Nothing is undone by itself")
        raise HookFailed("nothing is undone by itself; the message before says more")

    def go_back(self, context):
        """Put the release before back (P-7): the target's host half in its
        rollback mode, which first asks that release's own upgrade check and
        makes a new backup, judged by its own report as ``change`` judges the
        upgrade; then that release's scheduler, unless the update found it
        stopped. ``HookFailed`` says why it did not, with ``idle`` still set
        until the scheduler's start.

        That mode goes on without the backup's off-site copy (#4116). It may,
        because it is only ever called from here, after ``UNBEGUN``, whose
        ``phase=stopped`` proves that this same update's own copy was made."""
        old, new = context.running, context.target.tag
        files = before.compose(context)
        self.settled(context, files)
        # The file cannot say this. A signal may come between the healthy web
        # and its line ``phase=online``, and stopping an unhealthy one may fail;
        # each leaves the same file with web up. A rollback that then failed
        # would start the background services again, from the new release's
        # Compose file. With web down it starts nothing.
        if before.runs(context, "web"):
            raise HookFailed("web still runs, though the failed update stopped it")
        context.note(GOING_BACK.format(new=new, old=old.tag))
        context.store.remove(paths.BACK_PROGRESS)
        self.look = LOOK_BACK
        call = self.host_half(context, old, "host back", paths.BACK_PROGRESS)
        ended = context.run(call)
        found = self.judged(context, files, paths.BACK_PROGRESS)
        how, phase = outcome(found), found.get("phase", "nothing")
        context.note(
            f"Going back ended after {ended.ended.elapsed:.0f} s "
            f"({docker.why(ended) or 'status 0'}): {how}, its last phase {phase}."
        )
        if how != DONE:
            raise HookFailed(f"it did not finish (its last phase: {phase})")
        stopped = context.record.get("barrier") is False
        if not stopped:
            self.idle = False  # from its start on, nobody knows
            start = f"sudo {command('start new', files)}"
            self.back = tuple(line.format(start=start) for line in ALL_BUT)
            self.scheduler(context, old, files, "the old release's")
        but = STILL_STOPPED if stopped else ""
        context.note(RUNS_AGAIN.format(old=old.tag, but=but))
        # What a person does if the engine cannot record it (``ending``).
        self.went, self.look, self.back = True, LOOK_DONE, WENT_UNSAID

    def schema_read(self, context, release_of):
        """The live schema's fingerprint (``schema.document``), read by the
        image of ``release_of`` (HT-R-042, HT-R-043), or, in words, why it
        was not, since no ordinary failure here may end an update (#3591):
        only a difference found refuses one. Raised are a signal, and a call
        that could not be stopped (``Unfinished``): it may still act, so
        nothing more is started. The
        one-off is removed if its client failed or was killed, which leaves
        it running, and once more before the site stops
        (``before.Before.barrier_on``)."""
        if why := schema.too_old(release_of):
            return why
        aside = dataclasses.replace(context, run=hurried(context.run))
        gone = "removing the one-off container"
        try:
            docker.result(aside.run, "remove", "removing an earlier one-off container")
            try:
                return self.live_schema(context, aside, release_of)
            except (Interrupted, Unfinished):
                raise
            except Exception:
                docker.result(aside.run, "remove", gone)
                raise
        except (Interrupted, Unfinished):
            raise
        except HookFailed as error:
            why = str(error)
        except Exception as error:
            why = error_words(error)
        return f"the live schema was not read: {why}"

    def live_schema(self, context, aside, release_of):
        """Read it (``docker.CALLS["schema"]``); any exception says why
        not. ``aside`` is the context for the small calls."""
        (root,) = before.site(context, "root")
        files = before.compose(aside)
        image = docker.valid("image", release_of.image, "the release's image")
        adds = {"migration": {"image": image, "pull_policy": "never"}}
        added = records.dumped({"services": adds}, lambda found: None)
        context.store.write(paths.SCHEMA_SERVICE, added)
        what = f"reading the database's schema with {release_of.tag}'s image"
        ended = docker.result(context.run, "schema", what, root=root, **files)
        if failed := docker.why(ended):
            raise HookFailed(unread(ended) or failed)
        try:
            data = context.store.read(paths.SCHEMA_LIVE, schema.LIMIT)
            return schema.document(data, release_of.version)
        except (OSError, ValueError) as error:
            raise HookFailed(f"what it wrote: {error_words(error)}") from None


def hurried(run):
    """``run``, with each call held to ``ASIDE`` seconds."""

    def hurry(call):
        """Run it."""
        limit = min(call.limit, ASIDE)
        return run(dataclasses.replace(call, limit=limit, grace=ASIDE_GRACE))

    return hurry


def unread(ended):
    """Why the image's own command read no schema, in its words, or None if
    it did not say."""
    if supervise.status(ended) != REFUSED_STATUS:
        return None
    wrote = docker.output(ended)
    if NO_COMMAND in wrote:
        return "the release's image does not have the command that reads it"
    said = [line for line in wrote.splitlines() if line.startswith(NOT_READ)]
    return shown(said[-1].removeprefix(NOT_READ).strip()) if said else None
