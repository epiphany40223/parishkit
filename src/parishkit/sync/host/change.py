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

from . import barrier, calls, drain, health, hostfiles, paths, units

# The limits of these hooks, in seconds, which tests add up. ``units`` has ``start``'s.
LIMITS = {"change": 4600.0, "start": units.LIMITS["start"], "resume": 400.0}
NEEDED = (paths.CHANGING, paths.SNAPSHOT, paths.SNAPSHOT_FOR)


def change(context, target, saved):
    """Have the host's files, the database and the pages' files as ``target`` has them,
    with Sync held and its maintenance mode on."""
    store, run = context.store, context.run
    context.report(migrations="none")
    made = calls.OneOffs(context.run_id)
    name = portal_name(context, made, target.image)
    files = hostfiles.take(run, store, paths.UPDATE_WORK_DIR, target, name).files
    hostfiles.install(
        *(store, run, files),
        *(lambda services: units.stop(context, services), context.note),
    )
    barrier.flag_up(context, made)
    _way_back(context)
    context.report(migrations="partial")
    units.prepare(context, made, target.image)
    context.report(migrations="finished")


def _way_back(context):
    """Have all that going back needs on the disk before the database changes (R-DUR-5).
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


def portal_name(context, made, image):
    """The portal's public name, as ``image`` reads ``sync.yaml``: the first of its
    ``allowed_hosts``."""
    what = f"reading the portal's name in {paths.SYNC_YAML}"
    found = hostfiles.read_bootstrap(context.run, made, image, paths.SYNC_YAML, what)
    hosts = found.get("allowed_hosts")
    name = hosts[0] if isinstance(hosts, list) and hosts else None
    if not hostfiles.is_host(name):
        raise HookFailed(f"{paths.SYNC_YAML} has no public name of the portal first")
    return name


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
    on."""
    why = _not_well(context, context.target, lambda: None)
    return [] if why is None else [why]


def resume(context):
    """Have Sync's jobs go on: lower an update's own flag. Anybody else's stays.

    It fails, so that the update goes back, only if Sync says that the flag is still
    up: nothing has run then. If Sync gives no answer for a minute, jobs may run
    already, and going back would lose what they did. So the update is then done, and
    the log has the command that lowers the flag."""
    reason = drain.flag(context)
    why = "why it is on could not be read"
    if reason is not None:
        if not barrier.ours(reason):
            context.note(
                f"{drain.theirs(reason)} No job starts until it is turned off."
            )
            return
        why = drain.lower(context)
        if not why:
            context.note("Sync's maintenance mode is off, so its jobs go on.")
            return
    found, _ = barrier.Update(context).once("health again")
    if found is None:
        context.note(f"Sync gives no answer just now. {barrier.BY_HAND}")
    elif found.up:
        raise HookFailed(f"Sync's maintenance mode is still on: {why}")


def serving(context, release):
    """Why what runs cannot be recorded as ``release``, or no reason. An update's flag
    that is still up is one: Sync would count as well, and start no job."""
    found = []

    def behind():
        reason = drain.flag(context)
        if reason is not None and not barrier.ours(reason):
            context.note(
                f"{drain.theirs(reason)} No job starts until it is turned off."
            )
            return
        context.note(barrier.BY_HAND)
        found.append("Sync is still in an update's maintenance mode: see the log")

    why = _not_well(context, release, behind)
    return found if why is None else [why, *found]
