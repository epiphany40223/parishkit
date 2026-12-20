"""Stewardship's update hooks from the moment the site goes down (#3549).

``change`` is the shared engine's coarse hook (P-11): it runs the target
release's own host half (``tools/stewardship-upgrade-host.sh``, taken out
of its verified image) once, as one held call, reads how far that got
from the file it reports in (HT-R-047, "How to read it"), and then starts
and checks the new release's scheduler, which the host half leaves to the
updater. ``rollback`` says what a person does next, since nothing goes
back by itself yet. ``notify`` and ``schema_read`` have nothing to do it
with yet, and say so in the log.

How a run ends is the host half's own word, never its exit status, which
is only logged:

- ``done``: the new release runs and passed its checks;
- ``abandoned``: everything it stopped runs again, on the old release, so
  the engine starts the scheduler and the update is put off;
- ``failed``, or cut short with anything stopped: left for a person.

A signal to the updater while the host half runs (Ctrl-C, a dropped
session, TERM) stops it, and its clean-up runs to its end first
(``cut_short``): the log then says how the site is left and what a person
does next. Picking the run up from there is #3577's.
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
# The phases in which what it stopped can simply be started again.
STOPS = ("background", "stopped")
PROGRESS_LIMIT = 1 << 16
# A damaged file reads as one cut short past the point of no return.
DAMAGED = {"phase": "offline"}
# What ``change`` may take: the host half and its clean-up, then the
# scheduler's start and the questions about it.
LIMITS = {
    "change": docker.HOST_HALF_LIMIT
    + docker.HOST_HALF_GRACE
    + docker.LIMITS["start new"]
    + 10 * docker.QUERY,
    "rollback": docker.QUERY,
}
COVERS = ("quiesce", "backup", "start", "health", "resume")
BEGINS = (
    "The upgrade begins: a backup with its off-site copy, then the change itself, "
    "with the site down. It may take an hour or more. Follow it in the newest "
    f"{paths.TRANSCRIPTS}. Let it end by itself: stopped from here, it leaves "
    "the site for a person."
)
NEXT = (
    "What to do next: read the last lines of the newest {transcripts}. Wait until "
    "sudo docker ps shows no one-off container (run) of the project, since one "
    "may still be working. Then, from the operators' computer, run the scripted "
    "upgrade to {image} again with STEWARDSHIP_BESIDE_UPDATER=1, or the scripted "
    "rollback (the deployment runbook, On a server with the updater). From here "
    "on every update is refused, until the release that runs is recorded (the "
    "same section)."
)
AGAIN = (
    "No release was changed yet, so what was stopped can first be started again, "
    "once sudo docker ps shows no one-off container (run) of the project: "
    "sudo docker compose -f {compose} -p {project} up --detach --wait"
)
STOPPED = (
    "Nothing was changed: the old release runs as before, but its scheduler is "
    "stopped, so scheduled sends and tasks wait. Start it with: sudo {start}. "
    "Every update is refused until the change's record is settled (the deployment "
    "runbook, On a server with the updater)."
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


def again(found, files):
    """``AGAIN``, filled in, for a host half cut short with something
    stopped and nothing retargeted, which the core does not start again
    itself yet (HT-R-047, "Undoing a run cut short"; #3577); else None.
    Not after its own ``outcome=``, nor where ``web`` was down before it."""
    cut = not {"outcome", "resumed"} & set(found)
    return AGAIN.format(**files) if cut and found.get("phase") in STOPS else None


def command(name, files):
    """The call ``name``, whole, as a person types it after ``sudo``."""
    return " ".join(docker.argv(name, **files))


class Change:
    """The hooks, for one run. ``releases`` (``published.Releases``) has
    the run's store, which reads the host half's file; ``again`` is how to
    start again what a host half cut short early left stopped."""

    def __init__(self, releases):
        self.releases = releases
        self.again = None

    def hooks(self):
        """The hooks, by name."""
        mine = (self.change, self.rollback, self.schema_read, self.notify)
        return {hook.__name__: hook for hook in mine}

    def change(self, context, target, copy):
        """Run the target's host half, then its scheduler."""
        files = None
        try:
            files = before.compose(context)
            call = self.host_half(context, target)
            context.note(BEGINS)
            ended = context.run(call)
        except HookFailed as why:  # the host half was not started
            raise HookFailed(str(why), ABANDONED) from None
        except Interrupted as interrupt:
            raise self.cut_short(context, files, interrupt) from None
        found = progress(self.read())
        how, phase = outcome(found), found.get("phase", "nothing")
        context.note(
            f"The upgrade's host half ended after {ended.ended.elapsed:.0f} s "
            f"({docker.why(ended) or 'status 0'}): {how}, its last phase {phase}."
        )
        if unknown := sorted(set(found) - set(VALUES)):
            context.note(f"It also reported {shown(', '.join(unknown))}: passed over.")
        if how == ABANDONED:
            said = "the upgrade stopped early, and the old release runs as before; "
            raise HookFailed(f"{said}{paths.TRANSCRIPTS} says why", ABANDONED)
        context.report(**record(found))
        if how == FAILED:
            self.again = again(found, files)
            raise HookFailed(f"the upgrade did not finish (its last phase: {phase})")
        self.scheduler(context, target, files)

    def cut_short(self, context, files, interrupt):
        """The interrupt to raise again, once a signal ended the run while
        the host half ran or was about to. The supervisor stopped the host
        half and waited for its clean-up, so its file says how it ended
        (HT-R-047). This says how the site is left and what a person does
        next, and reports the record's fields. Where nothing past the point
        of no return changed, the interrupt is ``Unchanged``, so the engine
        leaves the record unmarked, for the next run to undo; else the
        engine marks it failed, for the recovery tools (#3550). Before the
        Compose file is known nothing was started, and there is no command
        to give: the runbook has it."""
        if files is None:
            return Unchanged(interrupt.signum)
        found = progress(self.read())
        how, phase = outcome(found), found.get("phase", "nothing")
        said = f"Stopped while the upgrade's host half ran: {how}, its last phase "
        context.note(f"{said}{phase}.")
        if how == ABANDONED:
            context.note(STOPPED.format(start=command("start", files)))
            return Unchanged(interrupt.signum)
        context.report(**record(found))
        self.again = again(found, files)
        self.advise(context)
        return interrupt

    def host_half(self, context, target):
        """The call of the target's host half. Its record may not say
        whether the schema changes, which then counts as yes."""
        root, project, yaml, uuid = before.site(
            context, "root", "project", "yaml", "install_id"
        )
        schema = "0" if target.record.schema_change is False else "1"
        fields = {"image": target.image, "root": root, "project": project}
        fields |= {"yaml": yaml, "uuid": uuid, "schema": schema}
        given = (context.run_id, str(paths.PROGRESS))
        return supervise.Call(
            "the upgrade's host half",
            docker.argv("host half", **fields),
            docker.HOST_HALF_LIMIT,
            docker.HOST_HALF_GRACE,
            env=tuple(zip(docker.HOST_HALF_ENV, given, strict=True)),
            silent=True,
        )

    def read(self):
        """The host half's file, whole; nothing if it made none."""
        try:
            return self.releases.run.store.read(paths.PROGRESS, PROGRESS_LIMIT)
        except FileNotFoundError:
            return b""

    def scheduler(self, context, target, files):
        """Start the new release's scheduler and see that it is healthy
        (Compose waits for that), that it and ``web`` run the target's
        image, that debug logging is off, and that the database takes its
        logins."""
        run, starting = context.run, "starting the new release's scheduler"
        docker.answer(run, "start new", starting, **files)
        found = {name: before.container(context, name) for name in ("web", "scheduler")}
        for service, container in found.items():
            what = f"reading {service}'s image"
            runs = docker.answer(run, "image of", what, container=container).strip()
            if runs != target.image:
                raise HookFailed(f"{service} runs {shown(runs)}, not {target.tag}")
        scheduler = found["scheduler"]
        what = "reading the scheduler's debug setting"
        said = docker.answer(run, "debug", what, container=scheduler).strip()
        if said not in ("", f"{docker.DEBUG}=0"):
            raise HookFailed(f"the scheduler has {shown(said)}")
        (root,) = before.site(context, "root")
        what = "checking the scheduler's database logins"
        docker.answer(run, "sources", what, container=scheduler, root=root)

    def advise(self, context):
        """Say what a person does next: ``again``, if anything can be
        started again first, then ``NEXT``."""
        then = NEXT.format(transcripts=paths.TRANSCRIPTS, image=context.target.image)
        for text in (self.again, then):
            if text:
                context.note(text)

    def rollback(self, context, failure, report):
        """Nothing goes back by itself yet: say what a person does."""
        self.advise(context)
        raise HookFailed("nothing is undone by itself; the message before says more")

    def schema_read(self, context, release):
        """No fingerprint yet (``published.Releases.check_schema``)."""

    def notify(self, context, notice):
        """Nothing sends a notice yet (HT-R-026)."""
        raise HookFailed("this updater cannot send one yet; this log has it all")
