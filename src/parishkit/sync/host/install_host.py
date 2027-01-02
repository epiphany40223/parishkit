"""Whether Sync can be installed or repaired on this server, and what runs there.

``host_checks`` and ``running_release`` are two of the shared installer's hooks
(``hosttools.install``; the host-tooling spec, The installer). Both only look.

**A lost installation comes first.** On a server with no ``state.json``, Sync may
be there all the same. What the other checks advise (free port 80, remove that
account) would then take it down, so this refusal is said alone (R-REF-2), as that
of a ``state.json`` which Sync's tools cannot use is on a repair. A Stewardship
site is said alone too, since freeing its ports would take that down. So is
each of the others of the first five: a directory that another account can change, a
one-off that may still write, and a job of systemd's that is not done. Each of those
makes what comes after it unsure. All the rest are said together.
"""

from dataclasses import replace

from parishkit.hosttools import records
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.install_steps import NEW, REPAIR, UNFINISHED
from parishkit.hosttools.output import shown
from parishkit.hosttools.supervise import said, status

from . import calls, oneoff, paths, preflight, release, state, units


def running_release(context):
    """The image that Sync's container runs, as its unit names it (Podman would
    leave out a tag beside the digest, and Sync's image has none); None when
    none runs (Sync is down, held, or has no Podman), which a repair puts
    right. An image that no release can have is a failure."""
    if not records.present(context.store, paths.PODMAN):
        return None
    what = "asking which image Sync runs"
    ended = calls.result(context.run, "running", what)
    if status(ended) != 0:
        raise HookFailed(f"Podman gave no answer about {what}: {said(ended, 'podman')}")
    found = (ended.output or b"").decode("utf-8", "replace").split()
    if not found:
        return None
    if len(found) > 1 or not release.is_image(found[0]):
        raise HookFailed(
            f"Sync's container runs {shown(' '.join(found))}, which is no released "
            "image of Sync's by its digest",
            advice="Find out who started it, or ask for help. Then run the installer "
            "again.",
        )
    return found[0]


def host_checks(context, kind):
    """The reasons not to install on this server, or not to repair it; none if
    there are none. What is only advised against goes to ``context.note``.

    ``kind`` is what the installer found (HT-R-013). A ``NEW`` server may hold
    nothing of Sync's, an ``UNFINISHED`` one only what a first install makes. A
    ``REPAIR`` is not held to what only a new server must have."""
    store = context.store
    has_podman = records.present(store, paths.PODMAN)
    memory = table(store, paths.MEMORY)

    def look(call):
        """Make a lookup, in the short time that each has here."""
        limit = min(call.limit, preflight.LOOK_LIMIT)
        return context.run(replace(call, limit=limit, grace=preflight.LOOK_GRACE))

    def exists(image):
        """Whether Podman has the image."""
        return oneoff.image_exists(look, image)

    alone = (
        lambda: preflight.trusted_paths(store, *paths.OWN_DIRS),
        lambda: installation(store, look, kind, has_podman),
        lambda: going_back(store),
        lambda: kind != REPAIR and preflight.stewardship(store),
        lambda: has_podman and one_offs(look),
        lambda: kind == NEW or jobs(context),
    )
    together = (
        lambda: preflight.null(store),
        lambda: preflight.account(look),
        lambda: preflight.subordinate(store),
        lambda: preflight.ports(look, caddy=kind != NEW and has_podman),
        lambda: kind != REPAIR and has_podman and preflight.podman(store, look),
        lambda: kind == NEW and preflight.container(look),
        lambda: kind == NEW and preflight.memory(memory, context.note),
        lambda: preflight.swap_line(store, table(store, paths.SWAPS)),
        lambda: preflight.disk(
            store,
            read=table(store, paths.SWAPS),
            exists=exists,
            podman=has_podman,
            installed=context.state,
            again=kind == UNFINISHED,
        ),
    )
    for check in alone:
        if found := refusal(check):
            return [found]
    return [found for check in together if (found := refusal(check))]


def refusal(check):
    """What ``check`` refuses the server for, or None."""
    try:
        check()
    except HookFailed as refused:
        return refused
    except state.OwnWays as refused:
        return preflight.Refused(refused.why, refused.advice)
    except oneoff.OneOffError as error:  # Podman gave no clear answer.
        return preflight.Refused(str(error))
    return None


def table(store, path):
    """What reads the kernel's table at ``path``, up to a limit: None if this
    kernel has none."""

    def read(limit):
        try:
            return store.read(path, limit)
        except FileNotFoundError:
            return None

    return read


def installation(store, look, kind, has_podman):
    """Refuse a server that holds an installation whose ``state.json`` is gone
    (``state.lost``), or, on a repair, is not one that Sync's own tools can use: the
    shared installer does not hold it to their rules (``state.read_state``).
    Podman is asked for the data volume only if nothing else shows an
    installation: it may keep its volumes elsewhere (B-5)."""
    marks = (*state.installed_units(store), preflight.VOLUME)
    if kind == REPAIR:
        if state.installed_state(store, marks) is None:
            raise preflight.Refused(
                f"{paths.STATE} was there when this run began, and now it is gone",
                "Find out what removed it. Put back the copy of it you keep with your "
                "backups (root's, mode 0600), then run this again. With no copy, stop "
                f"here and ask for help: {state.HELP}",
            )
        return
    found = state.lost(store, marks)
    asks = found is None and kind == NEW and has_podman
    if asks and oneoff.volume_exists(look, oneoff.DATA_VOLUME):
        found = state.lost(store, found=[f"the volume {oneoff.DATA_VOLUME}"])
    if found is not None:
        raise preflight.Refused(*found)


def going_back(store):
    """Refuse while going back is not finished or not recorded, as the host command
    does (R-REF-11). ``state.json`` then names the newer release, and its installer
    would put that one's files over the older release's database. And it would lift
    the hold: Sync would run on a backup whose going back was cut, until somebody
    went on with it, which would put the backup over all that came since."""
    if found := state.going_back(store):
        raise preflight.Refused(*found)


def one_offs(look):
    """Refuse while a one-off container of Sync's is there (R-LCK-12)."""
    if found := oneoff.listing(look):
        raise preflight.Refused(*oneoff.left(found))


def jobs(context):
    """Refuse while systemd still has a job for one of Sync's units, once it was
    waited for (R-PROC-20): a run that was killed can leave one, which would start
    or stop Sync in the middle of this one."""
    found = state.installed_units(context.store)
    if found == [paths.QUADLET_DIR]:
        raise preflight.Refused(f"Could not list Sync's units in {paths.QUADLET_DIR}")
    if len(found) > oneoff.MOST_SERVICES:
        raise preflight.Refused(
            f"{paths.QUADLET_DIR} has {len(found)} units with names that start with "
            f"{state.UNIT_PREFIX}, more than this installer takes"
        )
    services = [state.service(path.name) for path in found]
    if not services:
        return
    still = "still had a job of systemd's"
    if why := units.wait(context, "wait idle", still, services):
        raise preflight.Refused(
            why,
            "Run the installer again once sudo systemctl list-jobs shows no job for "
            "Sync's units.",
        )
