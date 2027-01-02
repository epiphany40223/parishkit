"""The running job waited for before Sync is stopped (the host-tooling spec, How a
repair waits for a job; the deployment spec, What the updater does by /health).

While Sync's maintenance flag is up, its scheduler starts nothing, and what has started
goes on to its end, or to the limit in Sync's own settings, at which Sync stops it. So:

- the flag goes up, with a reason that every page shows;
- held calls, one after another, each ask Sync every five seconds and end once nothing
  runs (``oneoff.DRAIN``). After each, this looks at the whole answer (``judge``);
- once nothing runs, Sync is held and stopped at once. The flag is still up, so nothing
  can have started in between.

**Whose the flag is** decides who lowers it. A repair's own has a reason of one form
(``MINE``), so also a later run knows it. That is lowered when this gives up, and at the
end, by ``finish``: by this run, or by the next one if this is cut off. Anybody else's
stays as it is, with its reason. What ``finish`` cannot tell or do, the installer's
``health``, which comes after it, does or says.

**A signal** ends a run with nothing more started, so the waiting call itself lowers the
flag then. A signal between two calls, as while this pauses for a Sync that gives no
answer, a kill and a power cut leave it up: the reason says what to do.

Pure logic over the run and the pauses that the context gives.
"""

import json
import re
from dataclasses import dataclass

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import said, status

from . import calls, state, units

SYNC = f"{calls.CONTAINER}.service"
# The values of ``/health`` that only an older portal leaves out, and the limits it has.
LEAST, MOST = 600, 7200
# For how long a Sync that gives no answer is asked again, and how often; and how long
# the scheduler may be unable to say what runs (``healthcheck.UNSURE``).
PATIENCE, AGAIN = 60.0, 10.0
UNSURE = 600
# How long after its limit Sync has surely stopped a job that it can stop.
SLACK = 105
# The least time between two lines that say what is still waited for: a turn can be
# as short as five seconds, while Sync cannot say what runs.
EVERY = 50
# What ``judge`` finds.
DONE, WAIT, REFUSED = "done", "wait", "refused"
REASON = (
    "Repairing Sync once the running job has ended, for which it waits {} minutes at "
    "most. If nobody is repairing Sync now, run the installer again."
)
MINE = re.compile(re.escape(REASON).replace(r"\{\}", "[0-9]{1,3}"))
RESTART = f"sudo systemctl restart {SYNC}"
STOP = f"sudo systemctl stop {SYNC}"
THEN = "Then run the installer again."
STUCK = (
    "a job of Sync's could not be stopped",
    f"Restart Sync, which ends that job: {RESTART}. {THEN}",
)
CANNOT_SAY = (
    "Sync cannot say whether a job runs, as it has not been able to use its database "
    "for some time",
    "See whether this server's disk is full (df -h), and make room if it is. Then "
    f"restart Sync: {RESTART}. {THEN} If it says this again, stop Sync ({STOP}), and "
    "run the installer once more.",
)
LOWERED = (
    "somebody turned Sync's maintenance mode off while this waited for a job",
    "Run the installer again.",
)
OVERDUE = ("a job of Sync's goes on after its time limit", STUCK[1])
OFF_AGAIN = "Sync's maintenance mode, which a repair turned on, is off again."


@dataclass(frozen=True)
class Answer:
    """What of ``/health`` decides: the steps that run and those that are stuck, for
    how many seconds nobody knew them, whether the flag is up, and the time limit."""

    running: int
    stuck: int
    unsure: int
    up: bool
    limit: int


def read(output):
    """The ``Answer`` in what ``healthcheck --json`` wrote, its last line, or None if
    it is a bad one. An older portal has neither of the last two fields."""
    try:
        found = json.loads(output.strip().rpartition(b"\n")[2])
    except (ValueError, RecursionError):
        return None
    if not isinstance(found, dict):
        return None
    counts = [
        found.get("steps_running"),
        found.get("steps_stuck"),
        found.get("steps_unsure", 0),
        found.get("drain_limit", LEAST),
    ]
    right = all(type(each) is int and each >= 0 for each in counts)
    if not right or not LEAST <= counts[3] <= MOST:
        return None
    if type(found.get("maintenance")) is not bool:
        return None
    return Answer(*counts[:3], found["maintenance"], counts[3])


def judge(found, raised):
    """What the ``Answer`` ``found`` says, by the spec's tables: ``DONE``, ``WAIT``, or
    ``REFUSED`` with why and what to do. Before the flag is ``raised`` it is never
    ``DONE``, as something may start."""
    if raised and not found.up:
        return REFUSED, LOWERED
    if found.stuck:
        return REFUSED, STUCK
    if raised and not found.running:
        return DONE, None
    if found.unsure >= UNSURE:
        return REFUSED, CANNOT_SAY
    return WAIT, None


def minutes(seconds):
    """``seconds`` in whole minutes, rounded up, in words."""
    count = max(1, -int(-seconds // 60))
    return f"{count} minute{'' if count == 1 else 's'}"


class Drain:
    """One wait, by the hook's ``context``. ``reason`` is the flag's, once it is a
    repair's own; for anybody else's it stays empty. ``began`` is what the hook had left
    when the flag was last raised: Sync counts a job's limit from then."""

    def __init__(self, context):
        self.context, self.reason, self.began = context, "", None

    def ask(self, name):
        """Make the call ``name``, and again until Sync gives an answer: the
        ``Answer``, or None if Sync is stopped or gives none for a minute."""
        context = self.context
        until = None
        while True:
            fields = {"reason": self.reason} if name == "drain begin" else {}
            what = "waiting for the job that runs in Sync"
            ended = calls.result(context.run, name, what, **fields)
            found = read(ended.output or b"") if status(ended) == 0 else None
            if found:
                if name == "drain begin":
                    self.began = context.pause(0)
                return found
            what = "asking whether Sync is stopped"
            down = calls.result(context.run, "service", what)
            if status(down) == 0 and stopped(down.output or b""):
                return None
            left = context.pause(0)
            if until is None:
                until = left - PATIENCE
            if left <= until:
                context.note(
                    f"Sync gives no answer that can be used ({said(ended, 'it')}), so "
                    "this cannot tell whether a job runs. One that does is cut off."
                )
                return None
            if self.reason:  # A call that was ended at its limit has lowered the flag.
                name = "drain begin"
            context.pause(AGAIN)

    def wait(self):
        """Return once no job of Sync's runs, with the flag up; or at once, if Sync is
        stopped. A Sync that gives no answer is not waited for: a repair is what it
        needs. ``HookFailed`` if waiting is no use, with nothing stopped."""
        context = self.context
        found = self.ask("health")
        if found is None:
            return
        reason = flag(context) if found.up else ""
        if not found.up or repairs(reason):
            self.reason = REASON.format(-(-found.limit // 60))
        self.hold_to(judge(found, False))  # Its words come before any wait.
        if self.reason:
            following = "drain"
            found = self.ask("drain begin")
        else:
            context.note(
                f"Sync is in maintenance mode already ({because(reason)}). That stays "
                "on."
            )
            following = "drain theirs"
            self.began = context.pause(0)
        told = None
        while found:
            waited = self.began - context.pause(0)
            verdict = judge(found, True)
            self.hold_to(verdict)
            if verdict[0] == DONE:
                if told is not None:
                    context.note("No job runs any more. Stopping Sync.")
                return
            if waited > found.limit + SLACK:
                self.hold_to((REFUSED, OVERDUE))
            left = minutes(found.limit - waited)
            runs = f"{found.running} job{' runs' if found.running == 1 else 's run'}"
            if found.unsure:  # The count is of when its database last answered.
                runs = "Sync cannot say at the moment whether a job runs"
            now = context.pause(0)
            if told is not None:
                if told - now >= EVERY:
                    told = now
                    context.note(f"Still waiting: {runs}, at most {left} more.")
            else:
                told = now
                begins = (
                    f"{runs}. Waiting until none does, for at most {left}."
                    if found.unsure
                    else "A job is running. Waiting until it has ended, for at most "
                    f"{left}. To go on sooner, cancel it on Sync's Runs page."
                )
                context.note(
                    f"{begins} Ctrl-C stops waiting. If Sync's pages then still say "
                    "that changes are paused, run the installer again."
                )
            found = self.ask(following)

    def hold_to(self, verdict):
        """Give up if the ``verdict`` is to: the flag goes down, and the jobs go on."""
        kind, why = verdict
        if kind == REFUSED:
            self.give_up()
            raise HookFailed(
                f"{why[0]}, so nothing of Sync's was stopped", advice=why[1]
            )

    def give_up(self):
        """Lower the flag, if it is a repair's own: also by its reason now, if that can
        be read, as somebody may have put another there, or one with no reason. If
        that fails it is only said."""
        if not self.reason:
            return
        reason = flag(self.context)
        if reason is not None and not repairs(reason):
            return
        if why := lower(self.context):
            self.context.note(f"{why}. Until then Sync starts no job.")


def stopped(output):
    """Whether systemd says that Sync's service is down, and not about to start."""
    return output.strip() in (b"ActiveState=inactive", b"ActiveState=failed")


def flag(context):
    """The reason that the flag which is up has, or None if it cannot be read."""
    what = "reading why Sync is in maintenance mode"
    ended = calls.result(context.run, "flag", what)
    if status(ended) != 0:
        return None
    return (ended.output or b"").decode("utf-8", "replace").strip()


def repairs(reason):
    """Whether a flag with this ``reason`` is a repair's."""
    return reason is not None and MINE.fullmatch(reason) is not None


def because(reason):
    """``reason``, for a message."""
    if reason is None:
        return "its reason could not be read"
    return f"the reason given is “{shown(reason, 200)}”" if reason else "with no reason"


def lower(context):
    """Lower the flag; why that failed and what to do, or nothing."""
    what = "turning Sync's maintenance mode off"
    ended = calls.result(context.run, "maintenance off", what)
    if status(ended) == 0:
        return ""
    return f"{what} failed: {said(ended, 'it')}. To do it, run the installer again"


def hold_and_stop(context):
    """Have Sync held and down (``units.hold_and_stop``), once no job of its runs."""
    drain = Drain(context)
    drain.wait()
    try:
        units.hold_and_stop(context)
    except (HookFailed, OSError):
        if not state.held(context.store):  # It runs on, and is to go on with its jobs.
            drain.give_up()
        raise


def finish(context):
    """Lower the flag of a repair's own, this one's or that of one that was cut off,
    now that Sync runs. What else there is to say of it, ``install_start.health``
    says."""
    ended = calls.result(context.run, "health", "asking Sync")
    if status(ended) != 0:  # No answer, which a busy moment gives too.
        context.pause(AGAIN)
        ended = calls.result(context.run, "health", "asking Sync")
    found = read(ended.output or b"") if status(ended) == 0 else None
    if found is None or not found.up or not repairs(flag(context)):
        return
    if why := lower(context):
        raise HookFailed(why)
    context.note(OFF_AGAIN)
