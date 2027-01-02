"""The release fetched, and Sync set up: the shared installer's ``fetch`` and
``setup`` hooks (the host-tooling spec, Setting Sync up).

``fetch`` touches nothing of a Sync that runs: it pulls the release's images, and
takes the host files and the updater out of Sync's own.

``setup`` has three parts, in this order:

- **What only looks**, after the sweep of unfinished files. All that can be refused
  without stopping Sync is refused here. It also says whether Sync must stop.
- **The server itself** (``install_server``), which a running Sync does not notice.
- **Behind the hold:** the keyring, the host files and ``sync.yaml``'s name. A first
  install is always held. A repair is only if something of Sync's differs, is not
  finished or does not run well: otherwise the steps that run go on. Before that, a
  job that runs is waited for (``drain``), also where a first install that was cut had
  got as far as a Sync that runs.

It ends with Sync held, or never stopped, and nothing goes back by itself: the next
run looks at what is there and finishes. ``first_start`` starts a Sync that is held.

Pure logic over the store and the run that the context gives.
"""

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.records import present
from parishkit.hosttools.supervise import Call, said, status

from . import (
    calls,
    drain,
    hostfiles,
    install_config,
    install_server,
    oneoff,
    paths,
    release,
    state,
    units,
)
from .install_questions import NAME

# The limits of these two hooks, which a test adds up from every call in them (the
# deployment plan's "The time limits of the hooks that wait").
LIMITS = {"fetch": 8000.0, "setup": 10900.0}
# The pair's containers, by their units' names.
PAIR = tuple(unit.removesuffix(".container") for unit in hostfiles.CONTAINERS)

CALLS = {
    "network exists": (str(paths.PODMAN), "network", "exists", oneoff.NETWORK),
    "pair health": (
        *(str(paths.PODMAN), "container", "inspect"),
        *("--format", "{{.State.Health.Status}}", *PAIR),
    ),
}
# Podman's words for a container that is not there. Its status is that of any failure.
NO_CONTAINER = b"no such container"
# What the installer's hooks hold, with ``holds``: the tables of its modules, of which
# the updater takes the first alone.
PROGRAMS = tuple(
    dict.fromkeys((*calls.PROGRAMS, *install_server.PROGRAMS, *install_config.PROGRAMS))
)


def holds(argv, store=None):
    """Whether ``argv`` is exactly a call that the installer's hooks make."""
    return (
        tuple(argv) in CALLS.values()
        or calls.holds(argv, store)
        or install_server.holds(argv, store)
        or install_config.holds(argv, store)
    )


def _ask(context, name, what):
    """Make the call ``name`` of ``CALLS``, called ``what``; how it ended."""
    return context.run(Call(what, CALLS[name], oneoff.CALL_LIMIT, oneoff.GRACE))


# Fetching.


def fetch(context, answers, images):
    """Have the release's ``images``, and what Sync's own ships for the host; return
    where its updater is.

    A cut leaves images, and perhaps the container that files are copied out of,
    which the next run removes."""
    target, run = context.target, context.run
    release.compare(target, context.state)
    hostfiles.pull(run, target, release.ARCHITECTURE, images)
    found = hostfiles.take(
        *(run, context.store, paths.WORK_DIR, target),
        *(answers[NAME].value, target.record.updater),
    )
    return found.updater


# Setting up.


def setup(context, answers):
    """Have all of Sync's on this server as the release has it, with Sync held if
    anything had to be stopped for it. It has no fields for ``state.json``."""
    store, run, target = context.store, context.run, context.target
    name, work = answers[NAME].value, paths.WORK_DIR
    first = install_server.first(context)
    one_offs = calls.OneOffs(context.run_id)
    # What only looks. The sweep comes first: it is before Sync's own first write.
    hostfiles.sweep(context)
    install_server.volume(context)
    files = hostfiles.taken(store, work, target, name)
    install_config.key_needed(context)
    # Not a look: with another mode the image could not read it below.
    hostfiles.readable_yaml(store, context.note)
    reasons = _reasons(context, one_offs, files, name)
    # The server itself.
    install_server.account(context)
    install_server.directories(context)
    install_server.swap(context)
    install_server.multipathd(context)
    # Sync's own.
    if first or reasons:
        if not first:
            context.note(f"Sync has to stop, since {'; and '.join(reasons)}.")
        drain.hold_and_stop(context)
    else:
        context.note("Sync runs well as this release has it, so it is not stopped.")
    install_config.keyring(context, one_offs, target.image)
    # Before the name: it writes the record, which the name's own needs.
    hostfiles.install(
        *(store, run, files),
        *(lambda services: units.stop(context, services), context.note),
    )
    install_config.portal_name(context, one_offs, work, target.image, name)
    return {}


def _reasons(context, one_offs, files, name):
    """Why Sync must stop, in words; looking only. What ``sync.yaml`` is refused for
    is refused here, before anything is stopped."""
    store = context.store
    found = []
    if state.held(store) or state.read_pending(store):
        found.append("an earlier run did not finish")
    if hostfiles.differences(store, files).needs:
        found.append("its files differ from this release's")
    # Sync's own image reads ``sync.yaml``, also where nothing in it changes: nothing
    # else would before Sync starts.
    image, there = context.target.image, present(store, paths.SYNC_YAML)
    renamed = install_config.name_differs(context, name)
    if renamed:
        install_config.prove_name(context, one_offs, paths.WORK_DIR, image, name)
    else:
        what = f"reading {paths.SYNC_YAML} with Sync's own rules"
        hostfiles.read_bootstrap(context.run, one_offs, image, paths.SYNC_YAML, what)
    if subnet_differs(context, there):
        found.append("its network has another subnet than its settings say")
    if renamed:
        found.append(
            "the portal's name in its settings changes"
            if there
            else f"{paths.SYNC_YAML} is missing"
        )
    if not install_server.first(context) and not _well(context):
        found.append("it is down or not healthy")
    return found


def has_network(context):
    """Whether Podman has Sync's network."""
    what = f"looking for the network {oneoff.NETWORK}"
    ended = _ask(context, "network exists", what)
    if status(ended) not in (oneoff.ABSENT, oneoff.EXISTS):
        raise HookFailed(f"{what} failed: {said(ended, 'podman')}")
    return status(ended) == oneoff.EXISTS


def subnet_differs(context, there):
    """Whether ``sync.yaml``, if it is ``there``, must be written for the subnet of
    Sync's network. A network that Sync could not use is refused, also where the file
    is missing and made later. A network that is missing is made behind the hold, as
    Sync starts."""
    store, run = context.store, context.run
    if not has_network(context):
        return False
    subnet = hostfiles.subnet(run)
    if not there:
        return False
    text = hostfiles.read_yaml(store)
    recorded = hostfiles.read_record(store)[0]["subnets"]
    return hostfiles.edited(text, recorded, subnet)[0] != text


def _well(context):
    """Whether the pair is active and healthy now. One that is still starting is
    not: nobody knows yet whether it will be. No answer is a refusal, so that a
    passing fault of Podman's stops no Sync that runs well."""
    services = [state.service(unit) for unit in hostfiles.CONTAINERS]
    what = "looking at Sync's services"
    down = units.ask(context, "not active", what, services)
    if status(down) != 0:
        raise HookFailed(f"{what} failed: {said(down, 'systemctl')}")
    if (down.output or b"").split():
        return False
    what = "asking Podman whether Sync is healthy"
    ended = _ask(context, "pair health", what)
    if status(ended) == 0:
        return (ended.output or b"").split() == [b"healthy"] * 2
    if NO_CONTAINER in (ended.output or b""):
        return False
    raise HookFailed(
        f"{what} failed: {said(ended, 'podman')}", advice=install_config.THEN
    )
