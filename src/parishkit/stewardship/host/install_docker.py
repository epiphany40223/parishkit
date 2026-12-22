"""Docker for Stewardship, from Docker's own repository (host-tooling spec,
Stewardship, #3665).

``runtime`` is one of the shared installer's hooks (``hosttools.install``).
It leaves Docker installed, new enough, running and started with the server,
or says why not. It removes and upgrades no package, undoes nothing when it
fails, and may be run again after it stopped anywhere. A server with
another Docker is refused before anything is asked (``install_host``), but
for a repair, which leaves Ubuntu's as it is: the updater accepts it.

The package layer makes apt's calls. ``holds`` accepts each other one, all of
which the installer runs under its lock holder. Stewardship's ``Install`` is
to give ``PACKAGES`` as its ``own_source`` and ``LIMIT`` as this hook's.
"""

import dataclasses

from parishkit.hosttools import distro, jsondata, platforms, records
from parishkit.hosttools.durable import unopened_file
from parishkit.hosttools.hooks import HookFailed

from . import docker, needs, paths
from .docker_key import KEY
from .install_host import CRON_LIMIT as GROUPS_LIMIT
from .install_host import ENGINE, named

# What Docker's install page for Ubuntu says to install, and from where:
# https://docs.docker.com/engine/install/ubuntu/ (read 2026-12-22). The
# repository's name of each release is from here, never from the server. The
# updater does not accept 26.04 yet (``needs.RELEASES``).
PACKAGES = (
    *("docker-ce", "docker-ce-cli", "containerd.io"),
    *("docker-buildx-plugin", "docker-compose-plugin"),
)
ADDRESS = "https://download.docker.com/linux/ubuntu"
SUITES = {platforms.UBUNTU_2404: "noble", platforms.UBUNTU_2604: "resolute"}
UBUNTUS = "docker.io"

# How long Docker may take to start, on a repair with the whole site; and the
# whole hook: apt's two calls, each with its wait for a lock, that start, and
# ten minutes for the lookups.
START = 600.0
LIMIT = 2 * (distro.LOCK_WAIT + distro.STEP_LIMIT) + START + 600.0

_SYSTEMCTL, _UNIT = needs.DOCKER.service
_, COMPOSE = needs.PROGRAMS[:2]
# The updater's Compose, with advice for Docker's own packages, as ``ENGINE``.
PLUGIN = dataclasses.replace(
    COMPOSE,
    package="docker-compose-plugin",
    note="To upgrade: sudo apt-get update, then sudo apt-get install --only-upgrade "
    "docker-compose-plugin. The site stays up. If the version stays the same, ask "
    "for help.",
)
CALLS = {
    # Changes nothing when Docker already runs and starts with the server.
    "start": (str(_SYSTEMCTL), "enable", "--now", _UNIT),
    "security": (str(paths.DOCKER), "info", "--format", "{{json .SecurityOptions}}"),
}
PROGRAMS = (paths.DOCKER, paths.SYSTEMCTL)
RESTART = (
    "If Docker is installed already, then restart it (sudo systemctl restart "
    f"{_UNIT}), which also restarts all that runs in it"
)
# The site's services run as fixed users, who own the files they are given.
REMAPPED = (
    'Docker is set to change the users of its containers ("userns-remap"), so '
    "Stewardship's services could not use their own files. If anything else on this "
    "server needs that, use another server. Otherwise take the setting out of "
    f"{paths.DOCKER_CONFIG}, or off Docker's command line. Docker then no longer "
    f"shows the containers and images it had with it. {RESTART}"
)
HELD = frozenset(
    {
        *CALLS.values(),
        (str(_SYSTEMCTL), platforms.SERVICE_ASKED, _UNIT),
        *((str(each.path), *each.version) for each in (ENGINE, COMPOSE)),
    }
)


def holds(argv, store=None):
    """Whether ``argv`` is one of this hook's own calls, each whole
    (``hooks.Module.holds``)."""
    return tuple(argv) in HELD


def runtime(context, answers, platform, layer):
    """Install what is missing of Docker, start it and check it.
    ``platform`` is the server's ``platforms.Release``, ``layer`` its
    package layer."""
    settings_allowed(context.store)
    missing = layer.missing(PACKAGES)
    ubuntus = bool(missing) and not layer.missing((UBUNTUS,))
    # With all of them there but not this installer's source, somebody else
    # chose where they come from.
    ours = records.present(context.store, paths.DOCKER_SOURCE)
    if not ubuntus and (missing or ours):
        install(context, platform, layer)
    start(context)
    for needed in (needs.DOCKER, COMPOSE) if ubuntus else (ENGINE, PLUGIN):
        found = platforms.installed(context.store, context.run, needed)
        if found.verdict != platforms.PASS:
            raise HookFailed(found.text)
    what = "asking Docker how it runs"
    security = docker.answer(context.run, "security", what, table=CALLS)
    if '"name=rootless"' in security:
        raise HookFailed(
            "root's docker command asks a rootless Docker, one that an ordinary "
            "user runs, which Stewardship cannot use. Have it ask the server's own: "
            "sudo docker context use default"
        )
    if '"name=userns"' in security:
        raise HookFailed(REMAPPED)
    if users := members(context.store):
        context.note(
            f"Warning: in the group docker are {named(users)}. Whoever is in it can do "
            "all that root can on this server. To take somebody out: sudo gpasswd "
            "--delete NAME docker."
        )
    if not ubuntus:
        context.note(
            "Ubuntu's automatic updates do not update Docker, and nothing will remind "
            "you. Update it yourself regularly, since updates carry security fixes. "
            "It stops the site for a few minutes, so choose a quiet time when no "
            "backup is running: sudo apt-get update, then sudo apt-get install "
            f"--only-upgrade {' '.join(PACKAGES)}. If the versions never change, ask "
            "for help."
        )


def install(context, platform, layer):
    """Docker's repository as a source of apt's, and its packages that are
    missing."""
    if platform not in SUITES:
        raise HookFailed(
            f"This installer cannot install Docker on {platform.name}. Use a server "
            f"with {' or '.join(each.name for each in SUITES)}"
        )
    source = (ADDRESS, SUITES[platform], "stable", KEY)
    layer.add_source(paths.DOCKER_SOURCE, *source)
    try:
        added = layer.install(PACKAGES)
    except distro.Refused as error:
        # apt's update can end well without a source it could not reach; its
        # install then finds no such package.
        raise distro.Refused(
            f"{error} If apt says here that it could not fetch or find something, "
            "this server may not be allowed to reach "
            "https://download.docker.com/. Ask whoever looks after your network or "
            "its firewall to allow it, then run the installer again."
        ) from None
    if added:
        context.note(f"Installed from Docker's own repository: {', '.join(added)}.")


def start(context):
    """Docker started now and with the server. On a repair this starts the
    site too."""
    what = "starting Docker"
    ended = docker.result(context.run, "start", what, START, table=CALLS)
    if failed := docker.why(ended):
        raise HookFailed(
            f"Docker did not start ({failed}). To see why: sudo systemctl status "
            f"{_UNIT}, and sudo journalctl --unit {_UNIT}. If it is masked: sudo "
            f"systemctl unmask {_UNIT}"
        )


def settings_allowed(store):
    """Refuse settings of Docker's that keep it from the firewall's rules
    (its containers would reach nothing, and nothing them), or that change
    its containers' users."""
    path = paths.DOCKER_CONFIG
    try:
        # Docker takes an empty file for one with no settings.
        text = store.read(path, records.LIMIT).strip() or b"{}"
        settings = jsondata.parsed(text, lambda found: None)
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        opened = not isinstance(error, OSError)
        why = str(error) if opened else f"it {unopened_file(error)}"
        raise HookFailed(
            f"Docker's settings, {path}, cannot be used: {why}. Put the file right (a "
            "comma or a bracket may be missing or left over), or ask whoever wrote it"
        ) from None
    if not isinstance(settings, dict):
        return
    if settings.get("iptables") is False:
        raise HookFailed(
            f'{path} says "iptables": false, which keeps Docker from the firewall '
            f"rules that Stewardship needs. Take that setting out. {RESTART}"
        )
    if settings.get("userns-remap"):
        raise HookFailed(REMAPPED)


def members(store):
    """The users in the group ``docker``."""
    text = store.read(paths.GROUPS, GROUPS_LIMIT).decode("utf-8", "replace")
    groups = [line.split(":") for line in text.splitlines()]
    named_so = [each[3] for each in groups if each[0] == "docker" and len(each) == 4]
    return [user for users in named_so for user in users.split(",") if user]
