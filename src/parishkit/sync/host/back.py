"""Going back by itself: the updater's ``rollback`` and ``undo`` (the host-tooling spec,
Going back).

- ``rollback``: the change or the new release failed, in a run that goes on. It has the
  old release back and running; then the engine has the flag lowered and the release
  marked failed.
- ``undo``: a kill or a power cut ended the run in its change, and this is the next one.
  It puts back what was changed; then the engine has Sync started.

**Both go by the record's ``migrations``.** While it is ``none`` the database was not
touched, so the old release's host files are all that goes back. From ``partial`` on
``rollback`` also has the snapshot put back, and then the old release's own ``migrate``
and ``collectstatic``. ``undo`` leaves such a change to a person: the shared tools never
count one as undone.

**Nothing is changed before** the old release's image has read ``sync.yaml``, which no
tool puts back, and given its files, Podman's generator has taken them, and the snapshot
is proved to be whole and the old release's.

**The database goes back only if no job of the new release can have run.** None starts
while the maintenance flag is up. So the flag that is up must be the very one that
``change`` wrote down before the new release first started (``_lowered``). One that is
gone, one that was raised anew, and one that nothing tells of all leave the new release
as it is, for a person (``Stays``). That is looked at again once Sync is down, as
somebody can lower the flag until then.

**A cut** leaves Sync held until its files, its database and its pages are all the old
release's again. Each step looks at what is there, so it can be done again.
"""

from parishkit.hosttools.hooks import FAILED, Context, HookFailed, Release
from parishkit.hosttools.output import error_words
from parishkit.hosttools.supervise import Interrupted, Unfinished

from . import (
    barrier,
    calls,
    change,
    hostfiles,
    notice,
    oneoff,
    paths,
    snapshot,
    state,
    units,
)

# The limits of these hooks, in seconds, which tests add up.
LIMITS = {"undo": 1750.0, "rollback": 11700.0}
TOOL = "sudo parishkit-sync-update"
RESUME = f"go on to the new release: {TOOL} --resume. Or ask for help: {state.HELP}"

# Of a change whose run left no word of its end. It may also have failed by itself on a
# full disk, where neither its event nor its mark could be written.
CUT = (
    "The last update ended before it could record why: the server or the update was "
    "stopped, or nothing could be written to this server's disk. It had begun to change"
)


class Stays(HookFailed):
    """Nothing goes back: ``why``. Jobs of the new release may have run, unless it never
    ``started``."""

    def __init__(self, why, started=True):
        jobs = ", as jobs of the new release may have run" if started else ""
        super().__init__(f"Nothing goes back{jobs}: {why}")
        self.why, self.started = why, started


def rollback(context, failure, report):
    """Have the old release back and running, after ``failure``."""
    old, new = context.running, context.target
    touched = context.record["migrations"] != "none"
    try:
        _removed(context)
        _back(context, touched)
        units.start(context)
    except (Interrupted, Unfinished):
        raise
    except Stays as stays:
        held = f"{_stays(context)} " if state.held(context.store) else ""
        if not stays.started:
            context.note(
                f"Nothing goes back: {stays.why}. Sync {new.version} never started, so "
                "no job of its ran, but its change of the database may be half done. "
                f"{held}What failed: {failure.message} Once that is put right, {RESUME}"
            )
            raise
        context.note(
            f"Sync {new.version} stays, as its jobs may have begun, and going back "
            f"would lose what they did: {stays.why}. {held}What failed: "
            f"{failure.message} If Sync {new.version} works well all the same, record "
            f"its release: {TOOL} --record-running. If not, {RESUME}"
        )
        raise
    except Exception as error:  # Whatever it is, a person has to know what to do.
        context.note(
            f"{_left(context, 'could not be brought back', error)}Put that right, then "
            f"{RESUME}"
        )
        raise
    lost = (
        " Its database is the copy from right before the change, whose time is in this "
        "log. What Sync wrote after that is gone: its log and its audit records, who "
        "signed in, and a light or dark look that somebody chose. No job ran in that "
        "time."
    )
    context.note(
        f"Sync {old.version} runs again, with its files and its database as before the "
        f"update.{lost if touched else ''} What failed: {failure.message}"
    )


def undo(context):
    """Put back what a change that was cut short did, if its database was not touched.
    Without an answer the timer's next run tries again."""
    if context.record["migrations"] != "none":
        _for_a_person(context)
        raise HookFailed(
            "the change had begun on Sync's database, or may have", outcome=FAILED
        )
    try:
        if names := _listed(context):
            raise HookFailed(". ".join(oneoff.left(names)))
        _back(context, False)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:
        context.note(
            f"{_left(context, 'was not brought back yet', error)}Once that is put "
            "right, the timer's next run brings it back. If a run says that the change "
            f"is marked failed, go on to the new release: {TOOL} --resume"
        )
        raise


def cut(context, found=False):
    """Say of a change that an earlier run left for a person what to do, if no run has
    told how it ended, and keep that for Sync's Audit page (``notice.left``).

    The shared engine marks a change failed itself when a signal stops it, as when the
    server shuts down, and then calls no hook. So the first hook of the next run says
    it, whichever run that is. Whatever fails here is only said.

    If it was told, a run that only ``found`` it says how Sync is now. A ``--resume``
    that was cut since left no trace of its own: it goes on with the first run's
    record."""
    try:
        record = notice.left(context)
        if record is None:
            return
        old, new = (
            Release(
                *(record[f"{side}_{each}"] for each in ("release", "version", "image"))
            )
            for side in ("from", "to")
        )
        its = Context(
            *(context.run_id, old, new, context.state, record, context.run),
            *(context.report, context.note, context.store, context.clock),
        )
        told = notice.told_of(context, record)
        if not told and not notice.was_said(context, record):
            _for_a_person(its)
            return
        if not told:
            message = "The update did not finish. The server's update log says why."
            notice.keep(context, record, message)
        if found and (stays := _stays(its)):
            context.note(stays)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:
        context.note(f"What to do about the last update: {error_words(error)}.")


def _for_a_person(context):
    """Say what to do about a change that was cut and is for a person, and then keep its
    event, so that a run that is cut between the two says it again."""
    touched = context.record["migrations"] != "none"
    what = f"{CUT} {"Sync's database" if touched else 'Sync'}."
    _say(context, what)
    notice.keep(context, context.record, what)


def _say(context, what):
    """If the old release's unit is there and the hold is not, all of that release is
    back: the hold goes last. Else ``what`` was cut, and how to go on."""
    if not state.held(context.store) and _installed(context) == context.running.image:
        context.note(
            f"Sync {context.running.version} is back, with its files and its database: "
            "only the end of going back was cut."
        )
        barrier.say_what_to_do(context)
        return
    stays = _stays(context)
    context.note(
        f"{what} {stays + ' ' if stays else ''}To go on with the update, {RESUME}"
    )


def _installed(context):
    """The image that Sync's installed unit names, or None if that cannot be told."""
    try:
        return hostfiles.unit_image(context.store)
    except HookFailed:
        return None


def _left(context, what, error):
    """What the log says first when the old Sync is not back, for ``error``."""
    stays = _stays(context)
    return (
        f"Sync {context.running.version} {what}: {str(error).rstrip('.')}. "
        f"{stays + ' ' if stays else ''}"
    )


def _stays(context):
    """What the log says of a Sync that is held, or that is still the new release. The
    old one has all its files again once it is not held, so nobody is told not to start
    it."""
    if state.held(context.store):
        return f"Sync stays stopped. {barrier.HANDS_OFF}"
    if _installed(context) != context.target.image:
        return ""
    new = context.target.version
    if why := _lowered(context):
        return f"Sync {new} was started, and its jobs may have begun: {why}."
    return f"Sync {new} was started, in maintenance mode, so no job of its starts."


def _lowered(context, flag=None):
    """Why jobs of the new release may have run since it first started, or None if the
    maintenance flag was up all that time. ``flag`` is its path as ``sync.yaml`` has it
    now, if that was asked.

    What Sync itself says now would not do: it can't say that the flag was lowered and
    raised again, and nothing at all while it is down."""
    try:
        path, kept = snapshot.kept_mark(context.store)
        if flag is not None and str(flag) != path:
            raise HookFailed(f"maintenance_file in {paths.SYNC_YAML} was changed")
        now = barrier.mark(context.store, path)
    except HookFailed as error:
        return f"it cannot be told whether its maintenance mode stayed on, as {error}"
    if now is None:
        return "its maintenance mode is off, so somebody may have turned it off"
    if now != kept:
        return (
            "its maintenance mode was turned on anew since it started, so it may have "
            "been off"
        )
    return None


def _listed(context):
    try:
        return oneoff.listing(context.run)
    except oneoff.OneOffError as error:
        raise HookFailed(str(error)) from None


def _removed(context):
    """Remove each one-off of this run that outlived its command, by its exact name.
    Another tool's is left, and refuses."""
    others = []
    for name in _listed(context):
        if not oneoff.is_of(name, context.run_id):
            others.append(name)
            continue
        try:
            oneoff.remove(context.run, name)
        except oneoff.OneOffError as error:
            raise HookFailed(str(error)) from None
    if others:
        raise HookFailed(". ".join(oneoff.left(others)))


def _up_again(context, why):
    """Have the new release run again, as its flag came down just before it was stopped,
    and raise ``Stays`` for ``why``. Nothing else of it was changed."""
    cut = "a job of its that had begun by then may have been cut off"
    try:
        units.start(context)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:
        said = str(error).rstrip(".")
        why = (
            f"{why}. It was stopped by then, and {cut}. It did not start again: {said}"
        )
    else:
        why = f"{why}. It was stopped by then and started again, so {cut}"
    raise Stays(why)


def _back(context, touched):
    """Have every host file the old release's, its network up and trusted in
    ``sync.yaml``, with Sync held and down; and if the change ``touched`` the database,
    that and the pages' files too.

    If it did not, a Sync that has all of the old release's and is not held is left
    alone: only the end of going back was cut. A restart may still be owed, which
    ``barrier_off`` ends. To stop it here could cut off a job, if somebody turned
    maintenance mode off since."""
    store, run = context.store, context.run
    made = calls.OneOffs(context.run_id)
    old = hostfiles.with_caddy(run, context.running)
    name, flag = change.portal(context, made, old.image)
    files = hostfiles.take(run, store, paths.UPDATE_WORK_DIR, old, name).files
    if touched:
        size = snapshot.checked(context)
        if why := _lowered(context, flag):  # Last, as that reading may take minutes.
            raise Stays(why, not state.held(store))
    elif (
        not state.held(store)
        and set(state.read_pending(store)) <= {"restart"}
        and not hostfiles.differences(store, files).needs
    ):
        return
    started = not state.held(store)
    units.hold_and_stop(context, going_back=True)
    if touched:
        if why := _lowered(context, flag):
            if started:  # Else its database may be half migrated.
                _up_again(context, why)
            raise Stays(why, started)
        change.way_back(context)
        snapshot.restore(context, made, size)
    hostfiles.install(
        *(store, run, files),
        *(lambda services: units.stop(context, services), context.note),
    )
    if touched:
        units.prepare(context, made, old.image)
    units.network(context)
    hostfiles.trusted_proxies(
        *(store, run, made, paths.UPDATE_WORK_DIR, old.image, context.note)
    )
