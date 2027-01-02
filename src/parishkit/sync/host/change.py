"""The change itself: the updater's hooks from ``change`` on (the host-tooling spec, The
change).

When ``change`` begins, Sync is held and down, and the snapshot of its database is whole
(``barrier.quiesce``, ``snapshot``). Then, in this order:

- ``change``: the new release's host files, its maintenance flag up, and then its
  ``migrate`` and ``collectstatic``;
- ``start``: the network, what ``sync.yaml`` says of it, and then the start, which lifts
  the hold last;
- ``page`` and ``health`` only look, with Sync in maintenance mode;
- ``resume`` lowers the flag. **From then on nothing goes back**: jobs may run.

**What the record says of the database** (``migrations``) is what goes back later. The
engine writes ``partial`` before it calls ``change``, which says at once that it is
``none``. It is ``partial`` again, on the disk, before ``migrate`` can write anything,
and ``finished`` after ``collectstatic``. In a run that goes on with a failed change,
the engine does not take it back to ``none``.

**A cut** never leaves a Sync that runs on files and a database that do not belong
together: the hold stays until both are the new release's. Each step looks at what is
there, so a run that goes on does all of them again.

``serving`` is for a person's ``--record-running``, which records what runs.
"""

from parishkit.hosttools.durable import NotFlushed
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.records import present

from . import barrier, calls, drain, health, hostfiles, paths, snapshot, state, units

# The limits of these hooks, in seconds, which tests add up. ``units`` has ``start``'s.
LIMITS = {"change": 4600.0, "start": units.LIMITS["start"], "resume": 700.0}
NEEDED = (paths.CHANGING, paths.SNAPSHOT, paths.SNAPSHOT_FOR)


def change(context, target, saved):
    """Have the host's files, the database and the pages' files as ``target`` has them,
    with Sync held and its maintenance mode on."""
    store, run = context.store, context.run
    context.report(migrations="none")
    made = calls.OneOffs(context.run_id)
    name, flag = portal(context, made, target.image)
    files = hostfiles.take(run, store, paths.UPDATE_WORK_DIR, target, name).files
    hostfiles.install(
        *(store, run, files),
        *(lambda services: units.stop(context, services), context.note),
    )
    barrier.flag_up(context, made)
    _marked(context, flag)
    way_back(context)
    context.report(migrations="partial")
    units.prepare(context, made, target.image)
    context.report(migrations="finished")


def _marked(context, flag):
    """Write down which maintenance flag is up, at ``flag``, while Sync is held and down
    and the database is the old release's: going back puts that back only if the same
    one is still up. A change that goes on never goes back."""
    if context.record["failed"]:
        return
    try:
        mark = barrier.mark(context.store, flag)
    except HookFailed as error:
        context.note(
            "If this update fails from here on, a person has to decide what comes "
            "next, as nothing would tell whether a job of the new release has run: "
            f"{error}."
        )
        return
    if mark is None:
        raise HookFailed(
            "Sync's maintenance mode went off again while Sync was down, so its "
            "database is left as it is"
        )
    snapshot.keep_mark(context.store, flag, mark)


def way_back(context):
    """Have all that going back needs on the disk before the database changes (R-DUR-5),
    also by the going back itself.
    A change that goes on may have lost its snapshot to somebody, and goes forward all
    the same, as nothing of it is undone."""
    store = context.store
    there = [path for path in NEEDED if present(store, path)]
    if len(there) < len(NEEDED) and not context.record["failed"]:
        raise HookFailed(
            "There is no snapshot of Sync's database, so it is left as it is"
        )
    try:
        store.flush("the way back", [*there, paths.STATE_DIR])
    except NotFlushed as error:
        raise HookFailed(str(error)) from None


def portal(context, made, image):
    """What ``image`` reads in ``sync.yaml``: the portal's public name, the first of its
    ``allowed_hosts``; and where its maintenance flag is, in the image."""
    what = f"reading the portal's name in {paths.SYNC_YAML}"
    found = hostfiles.read_bootstrap(context.run, made, image, paths.SYNC_YAML, what)
    hosts = found.get("allowed_hosts")
    name = hosts[0] if isinstance(hosts, list) and hosts else None
    if not hostfiles.is_host(name):
        raise HookFailed(f"{paths.SYNC_YAML} has no public name of the portal first")
    return name, found.get("maintenance_file")


def portal_name(context, made, image):
    """The portal's public name, as ``image`` reads ``sync.yaml``."""
    return portal(context, made, image)[0]


def start(context):
    """Have the new release running and healthy, in maintenance mode."""
    store, run = context.store, context.run
    units.network(context)
    hostfiles.trusted_proxies(
        *(store, run, calls.OneOffs(context.run_id), paths.UPDATE_WORK_DIR),
        *(context.target.image, context.note),
    )
    units.start(context)


def _runs(context):
    """The image that Sync's container runs, or None if none does."""
    what = "asking which image Sync runs"
    found = hostfiles.answer(context.run, "running", what).decode("utf-8", "replace")
    return found.strip() or None


def page(context):
    """Sync's own health page, by the portal's name as the release that runs reads it.
    It answers 200 in maintenance mode too. ``--record-running`` has no target here."""
    image = _runs(context)
    if image is None:
        raise HookFailed("Sync does not run")
    name = portal_name(context, calls.OneOffs(context.run_id), image)
    return f"https://{name}{paths.HEALTH_PAGE}"


def _not_well(context, release, behind):
    """``health.problem`` of ``release``, which a silent Sync is asked again for up to a
    minute."""

    def ask(what):
        return calls.result(context.run, "health again", what)

    return health.problem(context, release, _runs(context), ask, behind)


def well(context):
    """Why the new release is not healthy, or no reason. Its maintenance mode is to be
    on: if it is not, somebody turned it off, which the log then says."""
    up = []
    why = _not_well(context, context.target, lambda: up.append(True))
    if why is None and not up:
        context.note(
            "Sync's maintenance mode is off already, so its jobs may have begun before "
            "this update had checked the new release. Somebody may have turned it off."
        )
    return [] if why is None else [why]


def resume(context):
    """Have Sync's jobs go on: lower an update's own flag. Anybody else's stays.

    It fails, so that the update goes back, only if Sync says that the flag is still
    up: nothing has run then. If Sync gives no answer for a minute, jobs may run
    already, and going back would lose what they did. So the update is then done, and
    the log has the command that lowers the flag. One call that failed is no reason to
    go back: it tries twice."""
    for _ in range(2):
        why = _lowered(context)
        if not why:
            return
        found, _ = barrier.Update(context).once("health again")
        if found is None:
            context.note(f"Sync gives no answer just now. {barrier.BY_HAND}")
            return
        if not found.up:
            return
    raise HookFailed(f"Sync's maintenance mode is still on: {why}")


def _lowered(context):
    """Lower the flag, if it is an update's: why that failed, or nothing."""
    reason = drain.flag(context)
    if reason is None:
        return "why it is on could not be read"
    if not barrier.ours(reason):
        context.note(f"{drain.theirs(reason)} No job starts until it is turned off.")
        return ""
    why = drain.lower(context)
    if not why:
        context.note("Sync's maintenance mode is off, so its jobs go on.")
    return why


def serving(context, release):
    """Why what runs cannot be recorded as ``release``, or no reason. An update's flag
    that is still up is one: Sync would count as well, and start no job.

    A start that was cut still owes its restart, for which every other tool of Sync's
    would then refuse. The containers began after the hold was lifted, so on files that
    are installed. All that is missing is the proof that Sync is well, which this is."""
    found = []

    def behind():
        reason = drain.flag(context)
        if reason is not None and not barrier.ours(reason):
            context.note(
                f"{drain.theirs(reason)} No job starts until it is turned off."
            )
            return
        context.note(barrier.BY_HAND)
        found.append(
            f"{barrier.UNREADABLE}: see the log"
            if reason is None
            else "Sync is still in an update's maintenance mode: see the log"
        )

    why = _not_well(context, release, behind)
    if why is not None or found:
        return [*filter(None, [why]), *found]
    store = context.store
    if state.read_pending(store) and hostfiles.unit_image(store) == release.image:
        units.settled(context)
    return []
