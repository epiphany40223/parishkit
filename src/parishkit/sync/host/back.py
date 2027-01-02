"""Going back by itself: the updater's ``rollback`` and ``undo`` (the host-tooling spec,
Going back).

- ``rollback``: the change or the new release failed, in a run that goes on. It has the
  old release back and running; then the engine has the flag lowered and the release
  marked failed.
- ``undo``: a kill or a power cut ended the run in its change, and this is the next one.
  It puts back what was changed; then the engine has Sync started.

**Both go by the record's ``migrations``.** While it is ``none`` the database was not
touched, so the old release's host files are all that goes back. Anything else ``undo``
leaves to a person, and ``rollback`` does too until it can restore the snapshot.

**Nothing is changed before** the old release's image has read ``sync.yaml``, which no
tool puts back, and given its files, and Podman's generator has taken them.

**A cut** leaves Sync held until all its files are the old release's again. Each step
looks at what is there, so the next run does them all again.
"""

from parishkit.hosttools.hooks import FAILED, HookFailed
from parishkit.hosttools.supervise import Interrupted, Unfinished, status

from . import barrier, calls, change, hostfiles, oneoff, paths, state, units

# The limits of these hooks, in seconds, which tests add up.
LIMITS = {"undo": 1750.0, "rollback": 2900.0}
TOOL = "sudo parishkit-sync-update"
RESUME = f"go on to the new release: {TOOL} --resume. Or ask for help: {state.HELP}"


def rollback(context, failure, report):
    """Have the old release back and running, after ``failure``."""
    if context.record["migrations"] != "none":
        new = context.target.version
        if _is_off(context):
            context.note(
                f"Sync {new} runs, and its maintenance mode is off. Somebody may have "
                "turned it off. So its jobs may have begun, and going back would lose "
                "what they did. If it works well, record its release: "
                f"{TOOL} --record-running. If not, {RESUME}"
            )
            raise HookFailed(
                "Nothing goes back, as jobs of the new release may have run already"
            )
        context.note(
            f"{_stays(context) or _in_maintenance(new)} Put right what failed, then "
            f"{RESUME}"
        )
        raise HookFailed(
            "The database may be the new release's already, and this updater cannot "
            "put the old one back"
        )
    old = context.running
    try:
        _removed(context)
        _files(context)
        units.start(context)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:  # Whatever it is, a person has to know what to do.
        context.note(
            f"{_left(context, 'could not be brought back', error)}Put that right, then "
            f"{RESUME}"
        )
        raise
    context.note(
        f"Sync {old.version} runs again, with its files and its database as before the "
        f"update. What failed: {failure.message}"
    )


def undo(context):
    """Put back what a change that was cut short did, if its database was not touched.
    Without an answer the timer's next run tries again."""
    if context.record["migrations"] != "none":
        raise HookFailed(
            "the change had begun on Sync's database, or may have", outcome=FAILED
        )
    try:
        if names := _listed(context):
            raise HookFailed(". ".join(oneoff.left(names)))
        _files(context)
    except (Interrupted, Unfinished):
        raise
    except Exception as error:
        context.note(
            f"{_left(context, 'was not brought back yet', error)}Once that is put "
            "right, the timer's next run brings it back. If a run says that the change "
            f"is marked failed, go on to the new release: {TOOL} --resume"
        )
        raise


def _left(context, what, error):
    """What the log says first when the old Sync is not back, for ``error``."""
    stays = _stays(context)
    return (
        f"Sync {context.running.version} {what}: {str(error).rstrip('.')}. "
        f"{stays + ' ' if stays else ''}"
    )


def _stays(context):
    """What the log says of a Sync that is held. One that is not has all its files of
    one release, so nobody is told not to start it."""
    if state.held(context.store):
        return f"Sync stays stopped. {barrier.HANDS_OFF}"
    return ""


def _in_maintenance(version):
    return f"Sync {version} was started, in maintenance mode, so no job of its starts."


def _is_off(context):
    """Whether Sync runs with its maintenance mode off. One that is held has been down
    since the flag went up. Of one that gives no answer the flag's own file tells, if
    it can be asked: 1 is ``head``'s own "no such file", and Podman's failures have
    other statuses."""
    if state.held(context.store):
        return False
    sync = barrier.Update(context)
    found, _ = sync.once("health")
    if found is None and sync.down():
        return False
    if found is None:
        found, _ = sync.once("health again")
    if found is not None:
        return not found.up
    what = "looking whether Sync's maintenance mode is on"
    return status(sync.make("flag", what)) == 1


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


def _files(context):
    """Have every host file the old release's, its network up and trusted in
    ``sync.yaml``, with Sync held and down. A Sync that has all of the old release's and
    is not held is left alone: only the end of going back was cut. A restart may still
    be owed, which ``barrier_off`` ends. To stop it here could cut off a job, if
    somebody turned maintenance mode off since."""
    store, run = context.store, context.run
    made = calls.OneOffs(context.run_id)
    old = hostfiles.with_caddy(run, context.running)
    name = change.portal_name(context, made, old.image)
    files = hostfiles.take(run, store, paths.UPDATE_WORK_DIR, old, name).files
    if (
        not state.held(store)
        and set(state.read_pending(store)) <= {"restart"}
        and not hostfiles.differences(store, files).needs
    ):
        return
    units.hold_and_stop(context, going_back=True)
    hostfiles.install(
        *(store, run, files),
        *(lambda services: units.stop(context, services), context.note),
    )
    units.network(context)
    hostfiles.trusted_proxies(
        *(store, run, made, paths.UPDATE_WORK_DIR, old.image, context.note)
    )
