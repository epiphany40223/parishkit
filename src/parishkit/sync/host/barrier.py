"""The updater's hooks up to Sync's stop, and the one that undoes them (the host-tooling
spec, How an update waits for a job).

- ``preflight`` looks at what would fail the update, while Sync still runs.
- ``busy`` is asked before the barrier and behind it. A job that runs is no reason: an
  update that waited for a moment without one might never come. Only one that cannot be
  stopped is, and a Sync that cannot say what runs gives no answer.
- ``barrier_on`` raises Sync's maintenance flag, behind which nothing starts.
- ``quiesce`` waits until no job runs (``drain``), then holds and stops Sync. In a
  run that goes on with a change that failed before any migration, it then makes the
  snapshot (``snapshot.again``): the engine asks for no ``backup`` then. If it can't,
  it starts the old Sync again, as the engine undoes nothing of such a run.
- ``barrier_off`` undoes both. The engine asks it when an update is put off or given up
  before its change, and the timer's next run asks it after a cut.

**The flag** is an update's own by its reason (``MINE``), so the next run knows it too.
One that a repair left, which was killed, is taken over. Anybody else's stays up, with
its reason, and the update goes on behind it. A Sync that was down had none raised, so
``flag_up`` has one up before the new release first starts.

**A Sync that gives no answer** is no reason to stop it, unlike in a repair: the update
waits until the longest that a job can take, and gives up.
"""

import re
from pathlib import PurePosixPath

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import SHOWN_LIMIT, reason, shown
from parishkit.hosttools.supervise import Interrupted, Unfinished, said, status

from . import (
    calls,
    drain,
    failed,
    hostfiles,
    oneoff,
    paths,
    snapshot,
    state,
    units,
)
from .preflight import VOLUME  # The module's name is a hook's here.

REASON = (
    "Updating to {} once the running job has ended, for which it waits {} minutes at "
    "most."
)
VERSION = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,9}){2}")
# The same of a Sync that was down before the update could raise it.
WHILE_DOWN = "Updating to {}."
MINE = re.compile(
    f"{re.escape(REASON)}|{re.escape(WHILE_DOWN)}".replace(
        r"to\ \{\}", rf"to\ {VERSION.pattern}"
    ).replace(r"\{\}", "[0-9]{1,3}")
)
# What a person can do about a flag that an update could not lower.
OFF = f"sudo podman {' '.join(calls.argv('maintenance off')[1:])}"
# It does not say whose the flag is, as nobody may know.
BY_HAND = (
    "Sync's maintenance mode may still be on, and then no job starts. Unless somebody "
    f"needs it, turn it off once Sync runs: {OFF}"
)
# What is wrong with a flag whose reason Sync cannot read, as one that somebody made by
# hand without the right to read it, or that is a link or a directory.
UNREADABLE = "why Sync is in maintenance mode cannot be read"
RECORD_IT = (
    "If this run or a later one says that the change is marked failed, record the "
    "release that runs, once Sync is well: sudo parishkit-sync-update --record-running"
)
# What a person must not do with a Sync that is held, and what to do with one that is
# stopped after all.
HANDS_OFF = "Do not start it or lift its hold by hand."
GO_ON = (
    "If this run or a later one says that the change is marked failed, go on to the "
    "new release: sudo parishkit-sync-update --resume. Until one does, the timer's "
    "next run tries again."
)
# The limits of these hooks, in seconds, which tests add up. ``quiesce``'s is for the
# longest limit that Sync's settings have, as no constant can follow a setting, and
# for the snapshot after it.
LIMITS = {"barrier_on": 600.0, "quiesce": 16100.0}
# ``busy`` has the shared limit of 300. After so many it has no time for one call more.
ENOUGH = 200.0


def preflight(context, target):
    """Why the update would fail, while Sync still runs, or no reason.

    A run that goes on with a failed change asks only the new release to read
    ``sync.yaml``: it never goes back, and the old one may not be able to. Nor does it
    ask for the network of a Sync that is held, which may be down."""
    resumed = context.record is not None
    if state.held(context.store) and not resumed:
        return [f"Sync is held stopped ({paths.HOLD})"]
    if reasons := one_offs(context):
        return reasons
    try:
        _yaml_fits(context, [target] if resumed else [context.running, target])
    except HookFailed as error:
        if len(str(error)) > SHOWN_LIMIT:  # The engine cuts it there.
            context.note(str(error))
            raise HookFailed(f"{shown(error.reason, 120)}: see the log") from None
        raise
    return []


def _yaml_fits(context, releases):
    """Have ``sync.yaml`` be one that the update can use and each of ``releases`` can
    read, or ``HookFailed``. It only looks."""
    run, store = context.run, context.store
    if not state.held(store):
        recorded = hostfiles.read_record(store)[0]["subnets"]
        hostfiles.edited(hostfiles.read_yaml(store), recorded, hostfiles.subnet(run))
    made = calls.OneOffs(context.run_id)
    for each in releases:
        if not _there(run, each.image):
            # Only if somebody removed it since this updater was taken out of it.
            context.note(
                f"The image of {shown(each.tag, 40)} is not on this server yet, so it "
                f"was not asked whether it can read {paths.SYNC_YAML}."
            )
            continue
        what = f"reading {paths.SYNC_YAML} as {shown(each.tag, 40)} does"
        hostfiles.read_bootstrap(run, made, each.image, paths.SYNC_YAML, what)


def _there(run, image):
    """Whether Podman has ``image``."""
    try:
        return oneoff.image_exists(run, image)
    except oneoff.OneOffError as error:
        raise HookFailed(str(error)) from None


def one_offs(context):
    """Why an update cannot go on while one-off containers are there (R-LCK-12), or no
    reason. What to do is long, so it is in the log."""
    try:
        names = oneoff.listing(context.run)
    except oneoff.OneOffError as error:
        raise HookFailed(str(error)) from None
    if not names:
        return []
    why, todo = oneoff.left(names)
    context.note(f"{why}. {todo}")
    return [
        "a container that one of Sync's tools started for one task is still there: the "
        "log says what to do"
    ]


class Update(drain.Drain):
    """An update's questions to Sync."""

    def look(self):
        """Sync's ``Answer``, asked again for up to a minute, or None if Sync is
        stopped. ``HookFailed`` if it gives none."""
        found, _ = self.once("health")
        if found or self.down():
            return found
        found, ended = self.once("health again")
        if found is None:
            raise HookFailed(_silent(ended))
        return found

    def begin(self, limit):
        """Raise the flag, for a job's ``limit`` in seconds; as ``once``."""
        words = REASON.format(self.context.target.version, -(-limit // 60))
        return self.once("drain begin", reason=words)

    def reason(self):
        """Why the flag that is up is so. ``HookFailed`` if Sync cannot read it: nothing
        would tell at the end whether the flag is an update's to lower, and the update
        would fail for that after all its work. ``busy`` asks it, so before there is
        anything to undo."""
        ended = self.make("flag", "reading why Sync is in maintenance mode")
        reason = drain.reason_in(ended)
        if reason is None:
            self.context.note(
                "Sync could not read why it is in maintenance mode: "
                f"{said(ended, 'it')}. Look at the file that maintenance_file in "
                f"{paths.SYNC_YAML} names. Sync has to be able to read it. Or, if "
                f"nobody needs it, turn it off: {OFF}"
            )
            raise HookFailed(f"{UNREADABLE}, so nothing of Sync's was stopped")
        return reason

    def refuse(self, why):
        """Give up. The engine shows a short reason, so what to do is in the log too."""
        self.context.note(f"{why[0]}. {why[1]}".strip())
        raise HookFailed(f"{why[0]}, so nothing of Sync's was stopped")


def _silent(ended):
    """That Sync gives no answer, as the last call ``ended``."""
    why = shown(said(ended, "it"), 90)
    return f"Sync gives no answer that can be used ({why})"


def _not_on(ended):
    """That the flag did not go up, as the call ``ended``."""
    why = shown(said(ended, "it"), 90)
    return f"Sync did not say that its maintenance mode is on: {why}"


def busy(context):
    """Why Sync cannot be stopped now, or no reason. A job that runs is none."""
    update = Update(context)
    found = update.look()
    if found is None:
        return []
    kind, why = drain.judge(found, False)
    if kind == drain.REFUSED and why == drain.STUCK:
        return [f"{why[0]}. To end it: {drain.RESTART}"]
    update.hold_to((kind, why))
    if found.up and update.waited < ENOUGH:  # Else only ``barrier_on`` asks.
        update.reason()
    return []


def ours(reason):
    """Whether a flag with this ``reason`` is an update's to lower: an update's own, or
    that of a repair, none of which can be at work now."""
    if reason is None:  # It could not be read.
        return False
    return MINE.fullmatch(reason) is not None or drain.repairs(reason)


def barrier_on(context):
    """Have Sync start nothing more: raise its maintenance flag, unless somebody's is
    up. A Sync that is stopped starts nothing. ``HookFailed``, with nothing stopped, if
    nobody can tell whose the flag is that is up.

    First the one-off that read the schema is removed once more: a Podman that hung may
    have kept it, and ``quiesce`` and every later run would refuse for it."""
    try:
        one_off = oneoff.name(1, context.run_id)  # ``schema_read`` makes no other.
        calls.OneOffs(context.run_id).remove(context.run, one_off)
    except HookFailed as error:
        context.note(str(error))
    update = Update(context)
    found = update.look()
    if found is None:
        return
    reason = update.reason() if found.up else ""
    if found.up and not ours(reason):
        context.note(f"{drain.theirs(reason)} The update goes on behind it.")
        return
    found, ended = update.begin(found.limit)
    if found is None or not found.up:
        raise HookFailed(_not_on(ended))


def quiesce(context):
    """Have Sync held and down, once no job of its runs; and its database copied, if
    only this hook can (``snapshot.again``)."""
    update = Update(context)
    held = state.held(context.store)
    ran = _wait(update) and not held
    if reasons := one_offs(context):
        raise HookFailed(reasons[0])
    units.hold_and_stop(context)
    if not snapshot.again(context):
        return
    try:
        snapshot.backup(context)
    except HookFailed:  # Not after a signal, which starts nothing more.
        _started_again(context, ran)
        raise


def _started_again(context, ran):
    """Have the old Sync run again after a copy that failed, if it ``ran`` and its unit
    is still the old release's; the log says which. The copy's own failure is the
    caller's to raise, whatever comes of this.

    Nothing of this run has touched the database or the files. But an earlier one may
    have failed while it put the new release's files in: they are then mixed, and only
    going on puts that right."""
    store, old = context.store, context.running
    why = "Sync stays stopped, as it did not run before this"
    if ran:
        try:
            if hostfiles.unit_image(store) == old.image:
                barrier_off(context)
                context.note(
                    f"Sync {old.version} runs again, as before this run, so nothing of "
                    "it is stopped now."
                )
                return
            why = "Sync stays stopped, as its files may be partly the new release's"
        except (Interrupted, Unfinished):
            raise
        except Exception as error:
            why = f"Sync may be stopped, as it could not be brought back: {error}"
    hands_off = f" {HANDS_OFF}" if state.held(store) else ""
    context.note(
        f"{why.rstrip('.')}.{hands_off} Put right what the copy failed on, then go on "
        f"with --resume, or ask for help: {state.HELP}"
    )


def flag_up(context, made):
    """Have the maintenance flag up in a Sync that is held and down, by one of the
    one-offs ``made``, before the new release starts: else its jobs could begin before
    it is proved healthy, and going back would lose what they did. One that is up keeps
    its reason.

    Behind the hold nothing starts Sync meanwhile, and whoever lifts it does so only
    after this has returned."""
    if not state.held(context.store):
        raise HookFailed(
            "Sync is not held, so it could start before its maintenance mode is on"
        )
    what = "turning Sync's maintenance mode on before it starts"
    ended = made.result(
        *(context.run, "maintenance on stopped", what),
        image=context.target.image,
        reason=WHILE_DOWN.format(context.target.version),
    )
    if status(ended) != 0:
        raise HookFailed(f"{what} failed: {failed.words(ended, 'it')}")


def mark(store, flag):
    """What tells the maintenance flag that is up from any that is raised later: its
    inode number, and when that last changed. None if there is none. ``flag`` is its
    path in Sync's image, ``maintenance_file`` in ``sync.yaml``.

    Root looks at it where Podman keeps the data volume, so this needs no Sync that
    runs. Anything at that name is a flag, as it is for Sync: a directory or a broken
    link too. Whoever lowers the flag removes it, by Sync's command or by hand, so one
    that is raised again is another file. ``HookFailed`` if nothing tells."""
    path = PurePosixPath(str(flag))
    if path.parent != paths.IMAGE_DATA or path.name == "..":
        raise HookFailed(
            f"maintenance_file in {paths.SYNC_YAML} names no file right in "
            f"{paths.IMAGE_DATA}"
        )
    opened = []
    try:
        opened.append(store.open_trusted(VOLUME))
        opened.append(store.open_dir_at(opened[0], paths.VOLUME_DATA))
        try:
            found = store.stat_at(opened[1], path.name)
        except FileNotFoundError:
            return None
    except snapshot.ERRORS as error:
        why = reason(error) if isinstance(error, OSError) else str(error)
        raise HookFailed(f"{VOLUME} could not be looked at: {why}") from None
    finally:
        for fd in reversed(opened):
            store.close(fd)
    return [found.st_ino, found.st_ctime_ns]


def _wait(update):
    """Return once no job runs, or if Sync is stopped: whether it ran when this began.
    ``HookFailed`` if waiting is no use, or if Sync gives no answer until its end.

    A turn that Podman holds to its limit lowers an update's own flag as it is ended.
    So the flag goes up again then, once Sync answers, and a job that runs has its
    whole time from there, as in Sync."""
    ended = update.make("flag", "reading why Sync is in maintenance mode")
    if status(ended) != 0 and update.down():
        return False
    mine = ours(drain.reason_in(ended))
    # Only its own flag may the call lower, once it is told to end.
    name = "drain" if mine else "drain theirs"
    limit = drain.LEAST  # Until the first answer says it.
    fell = False  # Whether a turn that was ended may have lowered the flag.

    def following():
        nonlocal limit, fell
        while True:
            found, ended = update.once("health again" if fell else name)
            if fell and found and not found.up:
                found, ended = update.begin(found.limit)
                if found:
                    update.began = update.waited
                elif not ended.ended.timed_out and not update.down():
                    raise HookFailed(f"{_not_on(ended)}. Nothing was stopped")
            if found:
                limit, fell = found.limit, False
                return found
            if update.down():
                return None
            fell = fell or (mine and ended.ended.timed_out)
            if update.waited - update.began > limit + drain.SLACK:
                raise HookFailed(f"{_silent(ended)}, so nothing of Sync's was stopped")

    update.until_idle(following(), following)
    return True


def barrier_off(context):
    """Have Sync run as before the barrier: started, if it was held or its start was cut
    off, and with no flag of an update's. It fails if Sync gives no answer for a minute,
    and the log then says how Sync is and what a person can do: in the timer's run its
    next run tries again, but one by hand is then marked failed, and every later one
    refuses."""
    try:
        _undo(context)
    except (Interrupted, Unfinished):
        raise
    except Exception:  # Whatever it is, a person has to know what to do.
        say_what_to_do(context)
        raise


def say_what_to_do(context):
    """Say how Sync is, with its old files, and what a person can do."""
    if state.held(context.store):
        context.note(f"Sync stays stopped. {HANDS_OFF} {GO_ON}")
    elif _stopped(context):
        context.note(
            "Sync is stopped. Once what stopped it is put right, it can be "
            f"started: sudo systemctl start {calls.CONTAINER}.service"
        )
        context.note(BY_HAND)
        context.note(GO_ON)
    else:
        context.note(BY_HAND)
        context.note(RECORD_IT)


def _stopped(context):
    """Whether systemd says that Sync is stopped; not if it can't be asked."""
    try:
        return Update(context).down()
    except HookFailed:
        return False


def _undo(context):
    store = context.store
    if state.held(store) or "restart" in state.read_pending(store):
        units.start(context)
    update = Update(context)
    found = update.look()
    if found is None:
        raise HookFailed("Sync is stopped, so its maintenance mode could not be seen")
    if not found.up:
        return
    ended = update.make("flag", "reading why Sync is in maintenance mode")
    if status(ended) != 0:  # It may be an update's, and nobody would lower it later.
        raise HookFailed(
            "Nothing says who turned Sync's maintenance mode on: "
            + shown(said(ended, "it"), 90)
        )
    if not ours(drain.reason_in(ended)):
        return
    if why := drain.lower(context):
        raise HookFailed(why)
    context.note("Sync's maintenance mode is off again, so its jobs go on.")
