"""What an update of Sync needs of its host: ``NEEDS``, the one list, and the updater's
two systemd units, which the installer and the updater each install (``UNITS``).

The shared tools check it before they change anything, and
``--check-host`` checks it alone (``platforms.Needs``, HT-R-036): the
release of the system, the programs that it does not always carry, or
carries in a version that will not do, and every host an update reaches.
No test can hold the hosts that downloads are redirected to, or Docker
Hub's, to what uses them: a change of registry is to be made here too.
"""

from parishkit.hosttools import platforms, timer
from parishkit.hosttools.platforms import Program

from . import paths

# The oldest Podman Sync's units and one-offs are tested on: Ubuntu 24.04's
# own. Quadlets came with 4.4, but nothing between was ever tried.
PODMAN_FLOORS = ((4, 9, 3),)

PROGRAMS = (
    # Asked by its command, never ``--version``: every Podman call starts
    # with its command (``oneoff.check``). Nothing runs in the background
    # that the question could start.
    Program(
        paths.PODMAN,
        "podman",
        "Sync runs in Podman.",
        version=("version", "--format", "{{.Client.Version}}"),
        pattern=r"([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})(?:\+[0-9A-Za-z.+]*)?",
        floors=PODMAN_FLOORS,
        wanted="Podman 4.9.3 or newer",
    ),
    Program(paths.CURL, "curl", "Every download uses it."),
)

ENDPOINTS = (
    # The list of releases; each release's record, and cosign; and where
    # GitHub redirects a release's downloads.
    "https://api.github.com/",
    "https://github.com/",
    "https://release-assets.githubusercontent.com/",
    # Sync's own image and its signatures, and where GHCR redirects their
    # blobs.
    "https://ghcr.io/",
    "https://pkg-containers.githubusercontent.com/",
    # Docker Hub, for the Caddy image (deploy/sync/caddy-image), and its
    # tokens. The hosts it redirects blobs to are not named: Docker changes
    # them, so a name here could refuse a host that can pull.
    "https://registry-1.docker.io/",
    "https://auth.docker.io/",
    # Sigstore's trust root, which cosign fetches for each verification.
    "https://tuf-repo-cdn.sigstore.dev/",
)

# The one release Sync's tools are tested on (deployment spec, Installer).
RELEASES = (platforms.UBUNTU_2404,)

NEEDS = platforms.Needs("sync", "podman", RELEASES, PROGRAMS, ENDPOINTS)

# How long systemd waits for a run that it stops, in seconds, before it kills it. The
# run first ends the call it makes, which has ten seconds for that, and then undoes a
# hand-over that it has not finished. Going back is not finished then: the engine ends
# it at once and holds Sync for a person, so it needs no longer either.
STOP_LIMIT = 900
UNITS = timer.units("sync", STOP_LIMIT)
