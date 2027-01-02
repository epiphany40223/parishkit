"""Every call Sync's installer and updater hooks hold, in one table, and
the one way to make them.

``CALLS`` gives each call's whole argument list, ``<field>`` standing for
a value of the form ``FIELDS`` gives it. ``argv`` fills one in, and
``holds`` (``hooks.Module.holds``) reads the same table, so what the
hooks run and what a lock holder accepts cannot differ: no other Podman
command, option or image gets through. Each later task adds the calls of
its hooks here. The host command's own calls are not here: what its
holder accepts is ``command.flow_holds``, which this never widens.

Those that ask the image something are the deployment spec's "The image's
commands for the host", and ``NOT_YET`` and ``UNKNOWN`` their statuses.
"""

import re

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Call, Interrupted, Unfinished, status

from . import oneoff, paths, release, state

# Sync's container, as its unit names it (deploy/sync/host).
CONTAINER = "parishkit-sync"
# What the image's own commands answer beside 0, a wrong call (2) and a
# failure (1, and every other status): steps still run ("idle"); an older release
# that does not know the command or the event; a database, or a copy of one, of a
# newer release; and a database that needs ``migrate`` first ("check database").
NOT_YET = 3
UNKNOWN = 4
NEWER = 5
MIGRATE_FIRST = 6
# The one container that files are copied out of, never started and always by
# this name, so that the next run finds what a killed one left (R-PROC-11); no
# one-off's name, which a run refuses to start beside.
EXTRACT = "parishkit-sync-extract"
# The tools' working directories, and what ``hostfiles`` makes in one: the
# image's host files as copied, its updater, the units for the dry run, and
# the new bootstrap file.
WORK_DIRS = (paths.WORK_DIR, paths.UPDATE_WORK_DIR)
COPIED, UPDATER, UNITS, YAML = "host", "updater", "units", "sync.yaml"


def _one_of(*places):
    """The pattern of any one of these paths."""
    return "|".join(re.escape(str(place)) for place in places)


FIELDS = {
    "name": oneoff.NAME.pattern,
    # Sync's own image, from the one repository its releases are signed for.
    "image": release.SYNC_IMAGE.pattern,
    # Either image of a release, and no other: Sync's own, or the Caddy image
    # that its label names, by a tag and a digest.
    "pinned": f"{release.SYNC_IMAGE.pattern}|{release.CADDY_IMAGE.pattern}",
    # Why maintenance is on: printable ASCII, as the image would cut it, and
    # nothing that could be read as an option.
    "reason": r"[!-,.-~][ -~]{0,199}",
    "copied": _one_of(*(work / COPIED for work in WORK_DIRS)),
    "updater": _one_of(*(work / UPDATER for work in WORK_DIRS)),
    "units": _one_of(*(work / UNITS for work in WORK_DIRS)),
    # The bootstrap file a one-off reads: the one installed, or the new one.
    "yaml": _one_of(paths.SYNC_YAML, *(work / YAML for work in WORK_DIRS)),
    # Services of Sync's units, in one argument: a wait looks at all of them.
    "services": oneoff.SERVICES,
    # Where a release's record may say its updater is in the image.
    "zipapp": re.escape(str(paths.IMAGE_SHARE)) + paths.PLAIN,
    # Where Podman says that it keeps something: a whole path of one line.
    "place": r"\x2f[^\x00-\x1f\x7f]{0,1023}",
}
FIELD = re.compile("<([a-z]+)>")

_PODMAN = str(paths.PODMAN)
_INSIDE = (_PODMAN, "exec", CONTAINER)
_HEALTH = (*_INSIDE, "python3", "-m", "parishkit.sync.healthcheck")
# The volumes and bootstrap file ``smoke.sh`` tries the one-offs' commands with.
_MOUNTS = (
    *("--volume", f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}"),
    *("--volume", f"{oneoff.STATIC_VOLUME}:{paths.IMAGE_STATIC}"),
    *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
)


def one_off_call(*arguments, options=(), mounts=_MOUNTS):
    """A one-off of Sync's image, hardened as every one is, with no network
    and the ``mounts``: no command of ``CALLS`` needs the keyring (R-OTH-4)."""
    return (
        *(_PODMAN, "run", *oneoff.REQUIRED["run"], "--name", "<name>"),
        *(*oneoff.HARDENED, *options, "--network", "none"),
        *(*mounts, "<image>", *arguments),
    )


_SYSTEMCTL = (str(paths.SYSTEMCTL), "--no-block")
NETWORK_UNIT = f"{oneoff.NETWORK}.network"


def _every(verb):
    """systemctl's ``verb`` of several services in one call, without waiting,
    so that systemd orders them: bash makes them separate arguments."""
    return (*oneoff.SYSTEMCTL_ALL, verb, "<services>")


CALLS = {
    # The update flag, made and removed as the image's user (R-OTH-11); and both
    # while the container is stopped. Raised so, one that is up keeps its reason.
    "maintenance on": (*_INSIDE, "parishkit-sync", "maintenance", "on", "<reason>"),
    "maintenance off": (*_INSIDE, "parishkit-sync", "maintenance", "off"),
    "maintenance on stopped": one_off_call("maintenance", "on", "--keep", "<reason>"),
    "maintenance off stopped": one_off_call("maintenance", "off"),
    "health": (*_HEALTH, "--json"),
    "idle": (*_HEALTH, "--idle"),
    # Why the flag is up. Sync itself knows where ``sync.yaml`` has its file.
    "flag": (*_INSIDE, "parishkit-sync", "maintenance", "reason"),
    # The running job waited for (``drain``): first the flag raised and ``/health``
    # asked; then a turn of the wait, the same again. That leaves the flag as it is if
    # it is somebody else's.
    "drain begin": (*oneoff.DRAINING, oneoff.LOWER, "0", "<reason>"),
    "drain": (*oneoff.DRAINING, oneoff.LOWER, str(oneoff.TURN)),
    "drain theirs": (*oneoff.DRAINING, oneoff.LEAVE, str(oneoff.TURN)),
    # A Sync that gave no answer asked again, until it gives one.
    "health again": (*oneoff.DRAINING, oneoff.ASK_ONLY, str(oneoff.PATIENCE)),
    # By digest alone. Quiet, since its progress is no answer.
    "image exists": (_PODMAN, "image", "exists", "<pinned>"),
    "pull": (_PODMAN, "pull", "--quiet", "<pinned>"),
    # What an image is, before a file of it is used; then the files, copied
    # out of a container that is never started.
    "inspect": (_PODMAN, "image", "inspect", "<pinned>"),
    "create": (
        *(_PODMAN, "create", *oneoff.REQUIRED["create"], "--pull=never"),
        *("--name", EXTRACT, "--network", "none", "<image>"),
    ),
    "copy files": (
        *(_PODMAN, "cp", f"{EXTRACT}:{paths.IMAGE_HOST_CONTENTS}", "<copied>"),
    ),
    "copy updater": (_PODMAN, "cp", f"{EXTRACT}:<zipapp>", "<updater>"),
    "discard": (_PODMAN, "rm", "--force", EXTRACT),
    "dry run": (*oneoff.DRY_RUN, str(paths.GENERATOR), "<units>"),
    "reload": (str(paths.SYSTEMCTL), "daemon-reload"),
    # Starting and stopping (``units``): none waits for systemd itself, and each
    # wait is a loop that asks.
    "stop": _every("stop"),
    "reset failed": _every("reset-failed"),
    "start": _every("start"),
    "restart network": (*_SYSTEMCTL, "restart", state.service(NETWORK_UNIT)),
    "wait idle": (*oneoff.WAITS["idle"], "<services>"),
    "wait clear": (*oneoff.WAITS["clear"], "<services>"),
    "wait down": (*oneoff.WAITS["down"], "<services>"),
    "wait up": (*oneoff.WAITS["up"], "<services>"),
    "wait healthy": (*oneoff.WAITS["healthy"], "<services>"),
    "not active": (*oneoff.NOT_ACTIVE, "<services>"),
    "network": (_PODMAN, "network", "inspect", oneoff.NETWORK),
    # It reads the one file it is given, so it has no volume.
    "bootstrap": one_off_call(
        "bootstrap", mounts=("--volume", f"<yaml>:{paths.IMAGE_SYNC_YAML}:ro")
    ),
    # Into the directory that ``snapshot`` makes for it, and no other. It is only
    # ever put back here, and then nobody should have to sign in again.
    "backup": one_off_call(
        *("backup", "--keep-sessions", str(paths.IMAGE_BACKUP / paths.DATABASE)),
        mounts=(
            *("--volume", f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}"),
            *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
            *("--volume", f"{paths.SNAPSHOT_WORK}:{paths.IMAGE_BACKUP}"),
        ),
    ),
    # Out of the directory that ``snapshot`` makes for it, which it can only read.
    "restore": one_off_call(
        *("restore", str(paths.IMAGE_RESTORE / paths.DATABASE)),
        mounts=(
            *("--volume", f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}"),
            *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
            *("--volume", f"{paths.RESTORING}:{paths.IMAGE_RESTORE}:ro"),
        ),
    ),
    # The same, but it only looks whether the image can use that copy, and so can
    # only read everything.
    "restore check": one_off_call(
        *("restore", "--check", str(paths.IMAGE_RESTORE / paths.DATABASE)),
        mounts=(
            *("--volume", f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}:ro"),
            *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
            *("--volume", f"{paths.RESTORING}:{paths.IMAGE_RESTORE}:ro"),
        ),
    ),
    # The same look at Sync's own copy, of which root's snapshot is made.
    "snapshot check": one_off_call(
        *("restore", "--check", str(paths.IMAGE_RESTORE / paths.DATABASE)),
        mounts=(
            *("--volume", f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}:ro"),
            *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
            *("--volume", f"{paths.SNAPSHOT_WORK}:{paths.IMAGE_RESTORE}:ro"),
        ),
    ),
    "migrate": one_off_call("migrate"),
    # It only reads; but a file beside the database is needed for that, which SQLite
    # makes if Sync does not run.
    "schema": one_off_call(
        "schema-fingerprint",
        mounts=(
            *("--volume", f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}"),
            *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
        ),
    ),
    # Whether Sync would start on its database; the same mounts for the same reason.
    "check database": one_off_call(
        "check-database",
        mounts=(
            *("--volume", f"{oneoff.DATA_VOLUME}:{paths.IMAGE_DATA}"),
            *("--volume", f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro"),
        ),
    ),
    # Without --noinput Django asks before it writes into a directory that is
    # not empty, as it is at every update, and a held call has no input.
    "collectstatic": one_off_call("collectstatic", "--noinput"),
    # The event is in ``paths.EVENT``, which bash opens as its input.
    "host event": (
        *(*oneoff.READING, str(paths.EVENT)),
        *one_off_call("host-event", options=("--interactive",)),
    ),
    "one-offs": (
        *(_PODMAN, "ps", "--all", "--filter", f"name=^{oneoff.PREFIX}"),
        *("--format", "{{.Names}}"),
    ),
    "remove": (_PODMAN, "rm", "--force", "<name>"),
    # The image of Sync's own container, if it runs, as its unit names it. Podman
    # leaves out a tag beside a digest: Sync's image has none, but Caddy's may.
    "running": (
        *(_PODMAN, "ps", "--sync", "--filter", f"name=^{CONTAINER}$"),
        *("--format", "{{.Image}}"),
    ),
    # The same of its container in whatever state, and that state; and what systemd
    # says of its service, which has no container between two restarts.
    "container": (
        *(_PODMAN, "ps", "--all", "--sync", "--filter", f"name=^{CONTAINER}$"),
        *("--format", "{{.State}} {{.Image}}"),
    ),
    "service": (
        *(str(paths.SYSTEMCTL), "show", "--property=ActiveState"),
        f"{CONTAINER}.service",
    ),
    # The images that Podman has, and one removed: without --force, which would
    # take a container that uses it along.
    "images": (_PODMAN, "image", "ls", "--format", "json"),
    "remove image": (_PODMAN, "image", "rm", "<pinned>"),
    # Where Podman keeps images and what it downloads, among much else; and such a
    # path with every link in it followed, also if its end is not there.
    "podman info": (_PODMAN, "info", "--format", "json"),
    "real path": (str(paths.REALPATH), "--canonicalize-missing", "<place>"),
}
# Each call's limit in seconds, if not a short call's: the deployment plan's
# "The time limits of the hooks that wait" adds them up.
LIMITS = {
    "pull": oneoff.PULL_LIMIT,
    **dict.fromkeys(("backup", "restore", "restore check"), 1800.0),
    **dict.fromkeys(("snapshot check", "migrate", "collectstatic"), 1800.0),
    # Each of the pair's units has 45 s to stop (``TimeoutStopSec``), and Sync's
    # stops after Caddy's.
    "wait down": 90.0,
    "wait healthy": oneoff.START_LIMIT,
    "remove image": 120.0,
    # A turn, and time for its last questions on a slow server.
    **dict.fromkeys(("drain", "drain theirs"), oneoff.TURN + 65.0),
    "health again": oneoff.PATIENCE + 65.0,
}


def limit(name):
    """The call ``name``'s limit, in seconds."""
    return LIMITS.get(name, oneoff.CALL_LIMIT)


# The programs of these calls (``hooks.Module.programs``).
PROGRAMS = (paths.PODMAN, paths.BASH, paths.SYSTEMCTL, paths.REALPATH)


def pattern(arguments):
    """The pattern of a call's arguments, joined by NULs, which none can
    hold."""
    parts = FIELD.split("\0".join(arguments))
    return re.compile(
        "".join(
            f"(?:{FIELDS[text]})" if part % 2 else re.escape(text)
            for part, text in enumerate(parts)
        )
    )


PATTERNS = tuple(pattern(arguments) for arguments in CALLS.values())


def holds(argv, store=None):
    """Whether ``argv`` is exactly one of ``CALLS``, each field's value of
    its form (``hooks.Module.holds``; it reads nothing of the host)."""
    joined = "\0".join(argv)
    return any(each.fullmatch(joined) for each in PATTERNS)


def filled(name, arguments, fields):
    """``arguments`` of the call ``name`` with their ``fields`` filled in:
    exactly those they have, each held to its form, or ``ValueError``."""
    wanted = {field for argument in arguments for field in FIELD.findall(argument)}
    if wanted != fields.keys():
        raise ValueError(f"{name}: its fields are {sorted(wanted)}, not {[*fields]}")
    for field, value in fields.items():
        if not isinstance(value, str) or not re.fullmatch(FIELDS[field], value):
            raise ValueError(f"{name}: not a valid {field}: {value!r}")
    return tuple(
        FIELD.sub(lambda found: fields[found[1]], argument) for argument in arguments
    )


def argv(name, /, table=None, **fields):
    """The call ``name`` of ``table`` (``CALLS``, unless a tool has one of its own
    beside it) with its ``fields`` filled in (``filled``)."""
    return filled(name, (CALLS if table is None else table)[name], fields)


def inside(name, /, table=None, **fields):
    """What the call ``name`` of ``table`` (as for ``argv``) runs in the
    container, or gives the image's entry point: the smoke test
    (``deploy/sync/smoke.sh``) takes it from here, so it tries what the hooks
    ask."""
    arguments = (CALLS if table is None else table)[name]
    start = CONTAINER if CONTAINER in arguments else "<image>"
    return filled(name, arguments[arguments.index(start) + 1 :], fields)


def result(run, name, what, /, **fields):
    """Make the call ``name`` through ``run`` (``hooks.Context.run``),
    called ``what`` in messages, and return how it ended."""
    return run(Call(what, argv(name, **fields), limit(name), oneoff.GRACE))


class OneOffs:
    """One run's one-off containers (R-OTH-1, R-PROC-10), each named by the
    run's ID and its number in the run.

    The hooks of a run share one object, made at the first that needs it, so
    no two that one process makes have the same name. Each call is given its
    hook's own ``run``, which has that hook's limit.

    A run that hands over to a newer updater keeps its ID, and the new
    process counts from 1 again, so it may use a name that the old one used.
    That is safe: ``result`` returns only once its one-off is gone, and
    raises if it could not remove it. Should one be left all the same, the
    new one does not start, and the old is left and named."""

    def __init__(self, run_id):
        self.run_id, self.made = run_id, 0

    def result(self, run, name, what, /, **fields):
        """Make the call ``name`` in a one-off of its own, and return how it
        ended.

        Unless it ended cleanly (``--rm`` then removed it) its client may
        have left it running, so it is removed by its exact name;
        ``HookFailed`` if that fails, or if a container has the name
        already, which is not this one's and so is left. After a signal, or
        a call that could not be stopped, nothing more is started: the next
        run looks for one-offs before it changes anything.
        """
        self.made += 1
        one_off = oneoff.name(self.made, self.run_id)
        try:
            ended = result(run, name, what, name=one_off, **fields)
        except (Interrupted, Unfinished):
            raise
        except Exception:
            self.remove(run, one_off)
            raise
        if oneoff.name_taken(ended, one_off):
            raise HookFailed(
                f"{what} did not start: a container named {one_off} exists "
                "already, which this call did not make. It is left as it is."
            )
        if status(ended) != 0:
            self.remove(run, one_off)
        return ended

    def remove(self, run, one_off):
        """Remove the one-off ``one_off``; one already gone is removed."""
        try:
            oneoff.remove(run, one_off)
        except oneoff.OneOffError as error:
            raise HookFailed(
                f"{error} It may still be running. Remove it by hand: "
                f"sudo podman rm --force {one_off}"
            ) from None
