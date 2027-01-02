"""The hooks of Sync's updater, which so far only hands a run over (the host-tooling
spec, The updater).

A release's updater is always another than the one before it, so the shared engine
takes the new updater out of the new release's image and lets it do the update. It
asks this one's hooks only for what comes before that: which release runs, old images
removed, and room for the new ones. Sync goes on meanwhile.

**The one refusal** is ``INSTALLS``, which ``preflight`` asks first of a run that is not
handed over. Behind it are the hooks up to Sync's stop (``barrier``) and the copy of its
database (``snapshot``). Those after that are not written yet: they refuse too, and
make no call.

Nobody can replace this code by itself once a server has it. So nothing here may
refuse a release that a server could take: ``running_release`` answers for a Sync
that is unhealthy or that keeps crashing, and what ``prune`` cannot do is only said.
"""

import re
from pathlib import PurePosixPath

from parishkit.hosttools import hooks
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import SHOWN_LIMIT, reason, shown
from parishkit.hosttools.records import present
from parishkit.hosttools.supervise import said, status

from . import (
    barrier,
    calls,
    hostfiles,
    oneoff,
    paths,
    preflight,
    release,
    snapshot,
    state,
    units,
)

# Whether an updater may install a release itself. Task 15.7 alone changes this, once
# every hook is written and tried.
INSTALLS = False
# The hooks that are not written yet.
REFUSES = ("schema_read", "change", "health", "page")
# Podman's words for a container that has a process. In any other state its service
# tells.
HAS_PROCESS = ("running", "paused", "stopping")
# systemd's states of a service that it keeps running: up, or about to start again.
# Between two restarts it is "deactivating" too, for a moment, as is one that a
# person stops. That one passes as well: the newer updater asks again.
KEPT_UP = ("active", "activating", "deactivating", "reloading")
# Sync's unit, as it is installed, and the line of a unit that names its image.
UNIT = paths.QUADLET_DIR / hostfiles.CONTAINERS[0]
IMAGE_LINE = re.compile(rb"^Image=(.*)$", re.MULTILINE)
# The most releases whose images one run removes (there is one, unless runs were
# cut), and the most that it tries, since one may not go.
MOST_REMOVED, MOST_TRIED = 4, 8
# What a pull needs, in bytes, where Podman first puts what it downloads: one image
# at a time, compressed, of the two that ``preflight.IMAGES`` counts.
STAGED = preflight.IMAGES // 2
# The limits of the hooks that change the host, in seconds. Each is added up from its
# calls by a test; ``change`` makes none yet.
LIMITS = {
    "prune": 2900.0,
    **barrier.LIMITS,
    "barrier_off": units.LIMITS["barrier_off"],
    **snapshot.LIMITS,
    "change": hooks.SHORT,
}


def running_release(context):
    """The image of the Sync that runs: its container's, whatever state that is in.
    Between two restarts there is none, and then it is the installed unit's, while
    systemd keeps the service up. A Sync that is held, or that somebody stopped, is
    refused. (The engine shows 200 characters of a refusal.)"""
    store = context.store
    if state.held(store):
        raise HookFailed(_held(context))
    found = _asked(context, "container", "asking for Sync's container").split()
    runs, image = found if len(found) == 2 else ("", None)
    if runs not in HAS_PROCESS:
        what = "asking systemd for Sync's service"
        kept = _asked(context, "service", what).strip().removeprefix("ActiveState=")
        if kept not in KEPT_UP:
            raise HookFailed(
                "Sync does not run, so there is nothing to update. To start it: sudo "
                f"systemctl start {calls.CONTAINER}.service"
            )
    image = image or _unit_image(store)
    if not release.is_image(image):
        raise HookFailed(f"Sync runs no released image of Sync's: {shown(image, 120)}")
    return image


def _held(context):
    """What to do about a Sync that is held. After an install or a repair that is
    ``state.unfinished``'s, in the log whole if it is too long for the refusal. An
    update that this updater is asked to go on with is for none but a newer one."""
    if context.record is not None:
        what = "An update of Sync did not finish, so it is held stopped."
        return f"{what} Ask for help: {state.HELP}"
    try:
        found = state.unfinished(context.store)
    except state.Refused as refused:
        found = ("An install or repair has not finished", str(refused))
    whole = ". ".join(found or ("Sync was held, and is not any more", "Try again."))
    if len(whole) <= SHOWN_LIMIT:
        return whole.removesuffix(".")  # The engine ends the sentence.
    context.note(whole)
    return "An install or repair of Sync has not finished: the log says what to do"


def _asked(context, name, what, **fields):
    """What the call ``name`` wrote, as text."""
    data = hostfiles.answer(context.run, name, what, **fields)
    return data.decode("utf-8", "replace")


def _unit_images(store, unit):
    """The images that an installed unit of Sync's names."""
    try:
        found = IMAGE_LINE.findall(store.read(unit, hostfiles.TEXT_LIMIT))
    except OSError as error:
        raise HookFailed(f"{unit} cannot be read ({reason(error)})") from None
    return [image.decode("utf-8", "replace").strip() for image in found]


def _unit_image(store):
    """The one image that Sync's own unit names."""
    found = _unit_images(store, UNIT)
    if len(found) != 1:
        raise HookFailed(f"{UNIT} does not name one image")
    return found[0]


def busy(context):
    """Why Sync cannot be stopped now (``barrier.busy``), if this may stop it. A
    hand-over interrupts nothing, and the new updater asks for itself."""
    return barrier.busy(context) if INSTALLS else []


def prune(context, running, target):
    """Remove what earlier runs left: files of cut writes (R-DUR-26), the last update's
    snapshot, the container that files are copied out of, and the images of releases
    that neither runs nor comes. Whatever of it fails is only said: the check of the
    disk, which follows, refuses if it matters."""
    for part in (
        lambda: _sweep(context),
        lambda: snapshot.prune(context),
        lambda: hostfiles.discard(
            context.run, "removing an earlier extraction container"
        ),
        lambda: _remove_images(context, _kept(context, running, target)),
    ):
        try:
            part()
        except (HookFailed, OSError) as error:
            _goes_on(context, error)


def _goes_on(context, error):
    """Say what of ``prune`` failed."""
    why = error.reason if isinstance(error, HookFailed) else reason(error)
    context.note(f"{why.rstrip('.')}. The update goes on without that.")


def _sweep(context):
    """``hostfiles.sweep``, once its directories are proved to be root's alone."""
    preflight.trusted_paths(context.store, *paths.OWN_DIRS)
    hostfiles.sweep(context)


def _untagged(image):
    """An image's name as Podman keeps it: of a tag and a digest, the digest."""
    return re.sub(r":[\w.-]+@", "@", image)


def _kept(context, running, target):
    """The images that must stay, as Podman names them: the running release's, the
    target's, those of ``state.json``, and those that the installed units name, which
    Podman never pulls again (``Pull=never``). ``HookFailed`` if they cannot all be
    told, and then none is removed."""
    kept = [image for each in (running, target) for image in images(context, each)]
    kept += [context.state.get(field) for field in ("sync_image", hostfiles.CADDY)]
    for unit in state.installed_units(context.store):
        kept += _unit_images(context.store, unit)
    kept = [image for image in kept if image is not None]
    if not all(isinstance(image, str) for image in kept):
        raise HookFailed(f"{paths.STATE} names an image that is no text")
    return {_untagged(image) for image in kept}


def _remove_images(context, kept):
    """Remove the images of other releases than those of ``kept``. Podman itself
    refuses to remove one that a container uses.

    An image of Sync's is known by its name. Caddy's is not: this server may have
    Caddy for something else. So only that goes which an old image of Sync's names,
    and first, so that a run that is cut still finds it. One that cannot go, or be
    read, does not keep the next from it."""
    what = "listing Podman's images"
    found = hostfiles.parsed(hostfiles.answer(context.run, "images", what), what)
    try:
        there = {name for image in found for name in image.get("Names") or ()}
        old = sorted(name for name in there - kept if release.is_image(name))
    except (AttributeError, TypeError):
        raise HookFailed(f"{what} gave no names") from None
    may_go, removed = there - kept, 0
    for image in old[:MOST_TRIED]:
        if removed == MOST_REMOVED:
            return
        try:
            removed += _release_removed(context, image, may_go)
        except HookFailed as error:
            _goes_on(context, error)


def _release_removed(context, image, may_go):
    """Remove an old image of Sync's, and before it the Caddy image that it names, if
    that is among ``may_go``; whether Sync's is gone."""
    caddy = _untagged(_caddy_of(context, image))
    if caddy in may_go:
        if not _removed(context, caddy):
            return False
        may_go.discard(caddy)
    return _removed(context, image)


def _caddy_of(context, image):
    """The Caddy image that an image of Sync's names, or nothing."""
    what = f"reading what {image} is"
    data = hostfiles.answer(context.run, "inspect", what, pinned=image)
    try:
        named = hostfiles.parsed(data, what)[0]["Config"]["Labels"][
            hostfiles.CADDY_LABEL
        ]
    except (LookupError, TypeError):
        return ""
    return named if isinstance(named, str) and release.is_caddy(named) else ""


def _removed(context, image):
    """Remove an image, and say so; whether it is gone by this name. Of one that
    somebody gave another name too, Podman takes only this name."""
    what = f"removing the image {image}"
    ended = calls.result(context.run, "remove image", what, pinned=image)
    if status(ended) != 0:
        context.note(f"{what} failed: {said(ended, 'podman')}. It is left as it is.")
        return False
    if re.search(rb"^Deleted: ", ended.output or b"", re.MULTILINE):
        context.note(f"Removed {image}: no release here uses it any more.")
    else:
        context.note(f"{image} has another name on this server, so its data stays.")
    return True


def disk_needs(context, target):
    """Room for the target's images, unless they are here, and the margin, where
    Podman keeps its images; and for what a pull downloads first, where Podman puts
    that. And for the snapshot, if this updater may install: one that hands over
    makes none, and the new one asks for itself."""
    wanted = {"sync_image": target.image, **target.paired}
    try:
        pulls = preflight.images_needed(
            lambda image: oneoff.image_exists(context.run, image), True, wanted
        )
    except oneoff.OneOffError as error:
        raise HookFailed(str(error)) from None
    images_at, staged_at = _podmans_places(context)
    needs = {images_at: preflight.MARGIN + (preflight.IMAGES if pulls else 0)}
    if pulls:
        # No margin of its own: on one filesystem the two needs are added up.
        needs[staged_at] = needs.get(staged_at, 0) + STAGED
    if INSTALLS:
        for at, size in snapshot.needs(context, images_at).items():
            needs[at] = needs.get(at, 0) + size
    return needs


def _podmans_places(context):
    """Where Podman keeps its images, and where a pull first puts what it downloads,
    each as the engine can open it: with no link in it, which somebody may have put
    there when a disk was full, and the deepest directory of it that there is."""
    what = "asking Podman where it keeps images"
    found = hostfiles.parsed(hostfiles.answer(context.run, "podman info", what), what)
    store = found.get("store") if isinstance(found, dict) else None
    if not isinstance(store, dict) or not store.get("graphRoot"):
        raise HookFailed(f"{what} gave no answer")
    return [
        _real(context, where)
        for where in (
            store["graphRoot"],
            store.get("imageCopyTmpDir") or str(paths.STAGING_DIR),
        )
    ]


def _real(context, where):
    """The directory ``where`` with its links followed, or the deepest above it that
    there is."""
    what = "looking where Podman keeps images"
    try:
        answer = _asked(context, "real path", what, place=where)
    except ValueError:
        raise HookFailed(f"Podman keeps images at no plain path: {where}") from None
    found = PurePosixPath(answer.removesuffix("\n"))
    places = (found, *found.parents)
    return next(at for at in places if present(context.store, at))


def images(context, target):
    """The target's own image, and the Caddy image that its record names."""
    return [target.image, *target.paired.values()]


def may_install(context, target):
    """A refusal, unless an updater may install a release itself; then why the update
    would fail. The engine asks only when no newer updater takes over."""
    if INSTALLS:
        return snapshot.refusals(context) or barrier.preflight(context, target)
    return [
        "this updater only hands a run over to the updater of a newer release, and "
        f"{shown(target.tag, 40)} has none newer than this one",
        f"nothing was changed; ask for help: {state.HELP}",
    ]


def refuses(context, *inputs):
    """What every hook of a change does here."""
    raise HookFailed("This updater changes nothing of Sync's itself")


def notify(context, notice):
    """Tell nobody, and say so: a later release's updater has the way to."""
    raise HookFailed("This updater has no way to tell anybody: see the update log")


HOOKS = {
    "running_release": running_release,
    "images": images,
    "preflight": may_install,
    "prune": prune,
    "disk_needs": disk_needs,
    "busy": busy,
    "barrier_on": barrier.barrier_on,
    "quiesce": barrier.quiesce,
    "backup": snapshot.backup,
    "barrier_off": barrier.barrier_off,
    "notify": notify,
    **dict.fromkeys(REFUSES, refuses),
}
