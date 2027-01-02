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

from . import calls, change, hostfiles, oneoff, paths, state, units

# The limits of these hooks, in seconds, which tests add up.
LIMITS = {"undo": 1750.0, "rollback": 2900.0}
TOOL = "sudo parishkit-sync-update"


def rollback(context, failure, report):
    """Have the old release back and running, after ``failure``."""
    if context.record["migrations"] != "none":
        now = (
            f"Sync {context.target.version} was started, in maintenance mode, so no "
            "job of its starts."
        )
        if state.held(context.store):
            now = "Sync stays stopped. Do not start it or lift its hold by hand."
        context.note(
            f"{now} To go on with the new release: {TOOL} --resume. Or ask for help: "
            f"{state.HELP}"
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
    except (HookFailed, OSError) as error:  # The second as on a full disk.
        context.note(
            f"{_left(context, 'could not be brought back', error)} Put that right, "
            f"then go on to the new release: {TOOL} --resume. Or ask for help: "
            f"{state.HELP}"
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
    except (HookFailed, OSError) as error:
        context.note(
            f"{_left(context, 'was not brought back yet', error)} Once that is put "
            "right, the timer's next run brings it back. If a run says that the change "
            f"is marked failed, go on to the new release: {TOOL} --resume"
        )
        raise


def _left(context, what, error):
    """What the log says first when the old Sync is not back, for ``error``."""
    stays = "Sync stays stopped. " if state.held(context.store) else ""
    return (
        f"Sync {context.running.version} {what}: {str(error).rstrip('.')}. {stays}"
        "Do not start it or lift its hold by hand."
    )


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
    ``sync.yaml``, with Sync held and down. A Sync that runs as the old release with
    nothing owed is left alone: only the end of going back was cut."""
    store, run = context.store, context.run
    made = calls.OneOffs(context.run_id)
    old = hostfiles.with_caddy(run, context.running)
    name = change.portal_name(context, made, old.image)
    files = hostfiles.take(run, store, paths.UPDATE_WORK_DIR, old, name).files
    if (
        not state.held(store)
        and not state.read_pending(store)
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
