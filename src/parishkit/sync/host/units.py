"""Sync held, stopped and started: the one way the hooks do each.

**The hold** (R-DUR-16, ``state``) keeps a container of Sync's that is down from
starting: each of its container units has ``ConditionPathExists=!`` of it, so
neither a boot, nor Caddy's unit, which wants Sync's, nor anybody's start
starts one. It does not end a crash loop: systemd looks at no condition when it
restarts a unit that failed. Only the stop does. A run that is killed or that
fails leaves the hold, until a run ends the work. In this order, each step
flushed before the next:

- ``hold_and_stop``: systemd has no job left for Sync's units (R-PROC-20), and no
  container of theirs has outlived its service; the hold, also an earlier run's, is
  written and flushed (R-DUR-4); the services are stopped; and the call returns once
  they are down and no container of theirs runs. From then on the caller may change
  files and the database. **Going back** it looks for neither, and holds and stops
  at once.
- ``network``: still behind the hold. Podman's network is there for
  ``hostfiles.trusted_proxies``, which the caller calls next.
- ``prepare``: still behind the hold, the database and the pages' files as an image
  has them, by its own commands. The caller has the files in place by then.
- ``start``: ``restart`` joins the pending list; the directory of the updater's status
  file is there, which Sync's unit mounts; what the next boot will run, and
  what says which release that is, is flushed (R-DUR-6); the hold is lifted;
  systemd's count of the services' restarts is reset; they are started; and the
  call returns once the hold is gone and each is active and healthy (R-DUR-17).
  ``restart`` is then cleared.

A cut before the hold is lifted leaves Sync held. One after it leaves files and a
database that belong together, so a boot then starts what is right, on a first
install too, and ``restart`` still says that the work has not ended.

**Every container unit that is installed** is stopped and started, not the pair
by name: a release may have another. One with a name like Sync's that is not
Sync's (``hostfiles``' record does not name it) is too, since it may use Sync's
data: one that does not stop fails the stop. But whether it starts well is not
Sync's to judge, so only a line says that it did not.

Each function takes a hook's ``hooks.Context`` and uses its ``run``, ``store``
and ``note``. Every wait is one held call (the deployment plan's "How the hooks
wait"), which goes on for at most its limit if its tool is killed.
"""

import stat

from parishkit.hosttools import durable
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import shown
from parishkit.hosttools.records import present
from parishkit.hosttools.supervise import said, status

from . import calls, failed, hostfiles, oneoff, paths, state

# The limits of the updater's hooks that start Sync, which a test adds up from every
# call in them (the plan's "The time limits of the hooks that wait").
LIMITS = {"start": 2100.0, "barrier_off": 1800.0}
# The commands of a release's image that come before its start, in this order, and
# what each does, in words.
PREPARE = (
    ("migrate", "prepare its database"),
    ("collectstatic", "put the files of its pages in place"),
)
# What a wait's line begins with, before the services it waits for.
WAITING = "Waiting for "
# What says which release runs, whichever of them is there.
RECORDS = (paths.CHANGING, paths.STATE, paths.FILES.answers)
# How the store says that something could not be done, beside ``OSError``.
UNDONE = (durable.NotFlushed, durable.NotRemoved, durable.Untrusted)
NEEDED = (paths.CADDYFILE, paths.SYNC_YAML, paths.HOST_COMMAND)


def failure(store, reason):
    """The ``HookFailed`` of a step that failed for ``reason``, with what to do
    now by what is there (``state.unfinished``, R-REF-13). During an update it
    says nothing of that: the update goes on to undo itself, and then says it."""
    if present(store, paths.CHANGING):
        return HookFailed(reason)
    try:
        found = state.unfinished(store)
    except state.Refused as refused:
        return HookFailed(reason, advice=str(refused))
    return HookFailed(reason, advice=found[1] if found else "")


def containers(store):
    """The services of the installed container units: Sync's own, and the others
    that have a name of its units' form."""
    found = state.installed_units(store)
    if paths.QUADLET_DIR in found:
        raise failure(store, f"{paths.QUADLET_DIR} cannot be read, or is no directory")
    found = [path for path in found if path.suffix == ".container"]
    if len(found) > oneoff.MOST_SERVICES:
        raise failure(
            store,
            f"{paths.QUADLET_DIR} has more than {oneoff.MOST_SERVICES} containers "
            f"with names that start with {state.UNIT_PREFIX}",
        )
    ours = {*map(str, paths.UNITS), *hostfiles.read_record(store)[0]["files"]}
    return tuple(
        [state.service(path.name) for path in found if (str(path) in ours) is own]
        for own in (True, False)
    )


def ask(context, name, what, services):
    """Make the call ``name`` about ``services`` and return how it ended."""
    return calls.result(context.run, name, what, services=" ".join(services))


def wait(context, name, what, services):
    """Make the wait ``name`` for ``services``. Return nothing once it has ended
    well; else why not, in which ``what`` is what a service has not done."""
    ended = ask(context, name, f"waiting for {' '.join(services)}", services)
    if status(ended) == 0:
        return ""
    wrote = (ended.output or b"").decode("utf-8", "replace").strip()
    if not ended.ended.timed_out:
        line = wrote.rpartition("\n")[2]  # Why it gave up.
        return shown(line, 600) if line else said(ended, "the wait")
    lines = [line for line in wrote.splitlines() if line.startswith(WAITING)]
    slow = lines[-1].removeprefix(WAITING).split() if lines else services
    # SERVICE=CONTAINER is a service that is down (``oneoff.DOWN``).
    left = [each.partition("=")[2] for each in slow if "=" in each]
    slow = shown(" ".join(each.partition("=")[0] for each in slow), 600)
    why = f"{slow} {what} within {calls.limit(name):.0f} s"
    if left:
        why += (
            ". systemd has stopped the service, but Podman says that its container "
            f"is still there. Remove it: sudo podman rm --force {shown(left[0])}"
        )
        why += "".join(f" && sudo podman rm --force {shown(each)}" for each in left[1:])
    return why


def must(context, name, what, services):
    """Make the wait ``name``, which fails the hook if it does not end well."""
    if why := wait(context, name, what, services):
        raise failure(context.store, why)


def stop(context, services):
    """Stop ``services`` and wait until they are down, and no container of theirs
    runs; ``hostfiles.install``'s ``stop`` too. systemctl's own status decides
    nothing: a unit that systemd never read cannot be stopped, and is down."""
    if not services:
        return
    began = ask(context, "stop", f"stopping {' '.join(services)}", services)
    why = wait(context, "wait down", "did not stop", services)
    if not why:
        return
    if status(began) != 0:
        why += f". {said(began, 'systemctl')}"
    others = containers(context.store)[1]
    if theirs := [each for each in others if each in why.split()]:
        why += (
            f". Sync's record does not name {', '.join(theirs)}, but something of "
            "that name may use Sync's data. Stop it, and see why it does not stop "
            "when it is asked to"
        )
    raise failure(context.store, why)


def hold_and_stop(context, going_back=False):
    """Have Sync held and down. On a first install, before any unit is there,
    it only places the hold.

    A container that outlived its service would fail the stop, once Sync is held. So
    it is looked for first, and refused with nothing changed.

    ``going_back`` is for a run that undoes its own start: a start job may then
    still run, for longer than the wait for jobs, and may be what has to end. A
    stop cancels it. Sync must not start there, so the hold comes first, and it is
    the stop that finds such a container."""
    store = context.store
    ours, others = containers(store)
    if (ours or others) and not going_back:
        every = [*ours, *others]
        must(context, "wait idle", "still had a job of systemd's", every)
        must(context, "wait clear", "is down, but its container did not go", every)
    try:
        state.place_hold(store)
    except state.Refused as refused:
        raise HookFailed(str(refused)) from None
    stop(context, [*ours, *others])


def do(context, name, what):
    """Have systemctl do the call ``name``, which fails the hook if it fails."""
    ended = calls.result(context.run, name, what)
    if status(ended) != 0:
        raise failure(context.store, f"{what} failed: {said(ended, 'systemctl')}")


def reload(context):
    """Have systemd read the units again, if that is still owed."""
    if "daemon-reload" in state.read_pending(context.store):
        do(context, "reload", "having systemd read the units again")
        state.clear_pending(context.store, "daemon-reload")


def settled(context):
    """Clear what a start that was cut still owes, for a Sync that is well: if the rest
    of its services are up too. Else the installer's repair is to start them, and it
    does so only for what is owed."""
    ours, _ = containers(context.store)
    ended = ask(context, "not active", "looking at Sync's services", ours)
    if status(ended) == 0 and not (ended.output or b"").strip():
        reload(context)
        state.record_pending(context.store, ())
        return
    why = "Not all of Sync's services are up"
    if status(ended) != 0:
        why = (
            f"Whether all of Sync's services are up is not known ({said(ended, 'it')})"
        )
    context.note(
        f"{why}, so a restart is still owed. To start them, run the installer of the "
        "release that runs again."
    )


def network(context):
    """Have Podman's network up, behind the hold and with Sync down.

    Its service is restarted: systemd calls one active that made the network
    once, also if somebody removed the network since, and starting it then does
    nothing. Restarting it restarts what needs it, so Sync must be down."""
    store = context.store
    if not state.held(store):
        raise failure(store, "Sync is not held, so its network is left as it is")
    ours, others = containers(store)
    if ours or others:
        must(context, "wait down", "did not stop", [*ours, *others])
    reload(context)
    do(context, "restart network", "starting Sync's network")
    service = state.service(calls.NETWORK_UNIT)
    must(context, "wait up", "did not start", [service])


def prepare(context, one_offs, image, more=""):
    """Have ``image`` bring the database and the pages' files to its release, each in
    one of ``one_offs``. ``more`` is what else the caller says to do if that fails.

    All that a command wrote when it failed goes to the log (``failed.whole``). A hook
    has no way to the log alone, so the terminal shows it too."""
    store = context.store
    if not state.held(store):
        reason = "Sync is not held, so its database is left as it is"
        raise failure(store, reason)
    context.note("Preparing Sync's database and pages. This can take some minutes.")
    for name, does in PREPARE:
        ended = one_offs.result(context.run, name, f"having Sync {does}", image=image)
        if status(ended) == 0:
            continue
        if lines := failed.whole(ended):
            begins = (
                "What Sync wrote, for whoever helps you (the reason is at the end):"
            )
            context.note("\n".join([begins, *lines]))
        reason = f"Sync could not {does}: {failed.words(ended, 'it')}"
        refusal = failure(store, reason)
        raise HookFailed(reason, advice=f"{refusal.advice} {more}".strip())


def _status_dir(context):
    """Have the directory of the updater's status file, which Sync's unit mounts: its
    container does not start without it. One without the image's group and 0750 is made
    anew, as Sync might not read in it: a power cut may have left it half made, or
    somebody changed it. So is anything else at its name; a link is never followed. What
    is in it goes too: each run of the updater writes its file anew, and only how the
    last update ended is lost."""
    store, path = context.store, paths.FILES.status_dir
    try:
        found = store.lstat(path)
    except FileNotFoundError:
        pass
    else:
        made = (stat.S_IFDIR | 0o750, 0, paths.ACCOUNT_ID)
        if (found.st_mode, found.st_uid, found.st_gid) == made:
            store.flush("the status file's directory", [path, path.parent])
            return
        context.note(
            f"{path} was not a directory with the owner, group and mode that it needs, "
            "so it is made anew. The next run of the updater writes the file again, "
            "but how the last update ended is no longer in it."
        )
        at = store.open_trusted(path.parent)
        try:
            store.remove_tree_at(at, path.name)
        finally:
            store.close(at)
    store.make_dir(path, 0o750, gid=paths.ACCOUNT_ID)


def start(context):
    """Lift the hold, and have Sync running and healthy."""
    store = context.store
    ours, others = containers(store)
    for unit in hostfiles.CONTAINERS:
        if state.service(unit) not in ours:
            raise failure(store, f"{paths.QUADLET_DIR / unit} is not installed")
    reload(context)
    state.record_pending(store, {*state.read_pending(store), "restart"})
    record = hostfiles.read_record(store)[0]["files"]
    known = {*map(str, paths.UNITS), *record}
    units = [path for path in state.installed_units(store) if str(path) in known]
    there = [path for path in RECORDS if present(store, path)]
    places = [*there, *units, *NEEDED]
    try:
        _status_dir(context)
        store.flush(
            "lifting the hold", [*places, *dict.fromkeys(p.parent for p in places)]
        )
        state.lift_hold(store)
    except (*UNDONE, state.Refused, OSError) as error:
        raise failure(store, f"Sync stays held: {error}") from None
    every = [*ours, *others]
    context.note(
        "Starting Sync and waiting until it is healthy, for at most "
        f"{oneoff.minutes(oneoff.START_LIMIT)} minutes. If this run is killed "
        "meanwhile, the wait goes on without it, and no other run can begin until it "
        "ends."
    )
    # systemd counts a service's restarts since it was last stopped while it ran,
    # so one that runs well, or that was stopped in a crash loop, may have some
    # from before this start. Resetting one that systemd does not know fails,
    # which changes nothing.
    ask(context, "reset failed", "resetting the count of restarts", every)
    began = ask(context, "start", f"starting {' '.join(every)}", every)
    if why := wait(context, "wait healthy", "was not up and healthy", ours):
        if status(began) != 0:
            why += f". {said(began, 'systemctl')}"
        raise failure(store, why)
    if others:
        ended = ask(context, "not active", "looking at the other units", others)
        for each in (ended.output or b"").decode("utf-8", "replace").split():
            context.note(
                f"{shown(each)} is not active. It is not from Sync as its record has "
                "it, so this stops nothing."
            )
    # Nothing else is owed now, whatever a failed look at the list added to it.
    state.record_pending(store, ())
