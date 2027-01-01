"""The hooks of Sync's updater, which only hands a run over (the host-tooling spec,
The updater).

A release's updater is always another than the one before it, so the shared engine
takes the new updater out of the new release's image and lets it do the update. It
asks this one's hooks only for what comes before that: which release runs, old images
removed, and room for the new ones. Sync goes on meanwhile.

The rest refuse, and make no call: ``preflight``, which the engine asks first when a
run is not handed over, and every hook after it, as a second guard.

Nobody can replace this code by itself once a server has it. So nothing here may
refuse a release that a server could take: ``running_release`` answers for a Sync
that is unhealthy or that keeps crashing, and what ``prune`` cannot do is only said.
"""

import re

from parishkit.hosttools import hooks
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.records import present
from parishkit.hosttools.supervise import said, status

from . import calls, hostfiles, oneoff, paths, preflight, release, state

# Each hook that the engine asks only of a run that is not handed over, or after one
# that installed something.
REFUSES = ("schema_read", "barrier_on", "barrier_off", "backup", "change")
REFUSES += ("health", "page")
# What a container's state says when it has no process: its service tells then.
NO_PROCESS = ("", "created", "exited", "removing", "stopped")
# systemd's states of a service that it keeps running: up, or about to start again.
KEPT_UP = ("active", "activating", "reloading")
# Sync's unit, as it is installed, and the line of it that names the image.
UNIT = paths.QUADLET_DIR / hostfiles.CONTAINERS[0]
IMAGE_LINE = re.compile(rb"^Image=(.*)$", re.MULTILINE)
# The most releases whose images one run removes: there is one, unless runs were cut.
MOST_REMOVED = 4
# The limits of the hooks that change the host, in seconds. ``prune``'s is added up
# from its calls by a test; the others make none.
LIMITS = {
    "prune": 1500.0,
    **dict.fromkeys(("barrier_on", "barrier_off", "backup", "change"), hooks.SHORT),
}


def running_release(context):
    """The image of the Sync that runs: its container's, whatever state that is in.
    Between two restarts there is none, and then it is the installed unit's, while
    systemd keeps the service up. A Sync that is held, or that somebody stopped, is
    refused. (The engine shows 200 characters of a refusal.)"""
    store = context.store
    if state.held(store):
        what = "An install or a repair" if context.record is None else "An update"
        raise HookFailed(
            f"{what} of Sync did not finish, so it is held stopped. Ask for help: "
            f"{state.HELP}"
        )
    found = _asked(context, "container", "asking for Sync's container").split()
    runs, image = found if len(found) == 2 else ("", None)
    if runs in NO_PROCESS:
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


def _asked(context, name, what):
    """What the call ``name`` wrote, as text."""
    return hostfiles.answer(context.run, name, what).decode("utf-8", "replace")


def _unit_image(store):
    """The image that Sync's installed unit names."""
    try:
        found = IMAGE_LINE.findall(store.read(UNIT, hostfiles.TEXT_LIMIT))
    except OSError as error:
        raise HookFailed(f"{UNIT} cannot be read ({reason(error)})") from None
    if len(found) != 1:
        raise HookFailed(f"{UNIT} does not name one image")
    return found[0].decode("utf-8", "replace").strip()


def busy(context):
    """Never: a hand-over interrupts nothing, and the new updater asks for itself."""
    return []


def prune(context, running, target):
    """Remove what earlier runs left: files of cut writes (R-DUR-26), the container
    that files are copied out of, and the images of releases that neither runs nor
    comes. Whatever of it fails is only said: the check of the disk, which follows,
    refuses if it matters."""
    releases = (running, target)
    kept = {image for each in releases for image in (each.image, *each.paired.values())}
    kept |= {context.state.get(field) for field in ("sync_image", hostfiles.CADDY)}
    kept = {_untagged(image) for image in kept if image}
    for part in (
        lambda: _sweep(context),
        lambda: hostfiles.discard(
            context.run, "removing an earlier extraction container"
        ),
        lambda: _remove_images(context, kept),
    ):
        try:
            part()
        except (HookFailed, OSError) as error:
            why = error.reason if isinstance(error, HookFailed) else reason(error)
            context.note(f"{why.rstrip('.')}. The update goes on without that.")


def _sweep(context):
    """``hostfiles.sweep``, once its directories are proved to be root's alone."""
    preflight.trusted_paths(context.store, *paths.OWN_DIRS)
    hostfiles.sweep(context)


def _untagged(image):
    """An image's name as Podman keeps it: of a tag and a digest, the digest."""
    return re.sub(r":[\w.-]+@", "@", image)


def _remove_images(context, kept):
    """Remove the images of other releases than those of ``kept``. Podman itself
    refuses to remove one that a container uses.

    An image of Sync's is known by its name. Caddy's is not: this server may have
    Caddy for something else. So only that goes which an old image of Sync's names,
    and first, so that a run that is cut still finds it."""
    what = "listing Podman's images"
    found = hostfiles.parsed(hostfiles.answer(context.run, "images", what), what)
    try:
        there = {name for image in found for name in image.get("Names") or ()}
        old = sorted(name for name in there - kept if release.is_image(name))
    except (AttributeError, TypeError):
        raise HookFailed(f"{what} gave no names") from None
    for image in old[:MOST_REMOVED]:
        caddy = _untagged(_caddy_of(context, image))
        if caddy in there - kept:
            if not _removed(context, caddy):
                continue
            there.discard(caddy)
        _removed(context, image)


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
    """Remove an image, and say so; whether it is gone."""
    what = f"removing the image {image}"
    ended = calls.result(context.run, "remove image", what, pinned=image)
    if status(ended) != 0:
        context.note(f"{what} failed: {said(ended, 'podman')}. It is left as it is.")
        return False
    context.note(f"Removed {image}: no release here uses it any more.")
    return True


def disk_needs(context, target):
    """Room for the target's images, unless they are here, and the margin, where
    Podman keeps its images. This updater copies no database."""
    wanted = {"sync_image": target.image, **target.paired}
    try:
        pulls = preflight.images_needed(
            lambda image: oneoff.image_exists(context.run, image), True, wanted
        )
    except oneoff.OneOffError as error:
        raise HookFailed(str(error)) from None
    places = (paths.STORAGE_DIR, *paths.STORAGE_DIR.parents)
    where = next(at for at in places if present(context.store, at))
    return {where: preflight.MARGIN + (preflight.IMAGES if pulls else 0)}


def images(context, target):
    """The target's own image, and the Caddy image that its record names."""
    return [target.image, *target.paired.values()]


def preflight_refuses(context, target):
    """Always a refusal: the engine asks only when no newer updater takes over."""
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
    "preflight": preflight_refuses,
    "prune": prune,
    "disk_needs": disk_needs,
    "busy": busy,
    "notify": notify,
    **dict.fromkeys(REFUSES, refuses),
}
