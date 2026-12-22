"""What an update of Stewardship needs of its host: ``NEEDS``, the one list,
which ``on`` fits to the server it is checked on.

``--check-host`` checks it (``platforms.CheckHost``; HT-R-036 and
Stewardship's module in docs/specs/host-tooling/spec.md), and
``programs.check_host`` lets through only the calls it makes. It is what
the updater and its host half (tools/stewardship-upgrade-host.sh) use
that a supported release does not always carry, or carries in a version
that will not do.

Tests hold most of it to what uses it
(tests/stewardship/host/test_check_host.py). They cannot hold the hosts
downloads are redirected to or Docker Hub's, which nothing else here
names, and they do not notice when the host half comes to use another
program, or an image comes from another registry: add it here then.
"""

from dataclasses import replace

from parishkit.hosttools import platforms, records
from parishkit.hosttools.platforms import Program

from . import paths

# The Docker Engines an update accepts: with the embedded-DNS fix
# (CVE-2024-29018), and 25 or later, since the health checks'
# start_interval needs it (runtime_topology.PYTHON_HEALTHCHECK): Compose
# refuses to start the services on an older one (#3560). The floors and
# the form of a version are those of the host half's ``engine_fixed``:
# the only suffix is build metadata (``+``), so a pre-release (``-rc1``,
# ``~rc1``) is refused.
DOCKER_FLOORS = ((26, 0, 0), (25, 0, 5))
DOCKER_VERSION = r"([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})(?:\+[0-9A-Za-z.+]*)?"
# Docker's unit, in Docker's own packages and in Ubuntu's. Its socket
# starts a stopped Docker for whoever asks it anything.
DOCKER_SERVICE = (paths.SYSTEMCTL, "docker.service")

TIMEOUT = Program(
    paths.TIMEOUT,
    "coreutils",
    "An update uses it to stop a step that takes too long.",
    version=("--version",),
    pattern=r"timeout \(GNU coreutils\) .+",
    wanted="GNU's timeout",
)

PROGRAMS = (
    Program(
        paths.DOCKER,
        "docker-ce or docker.io",
        "Stewardship runs in Docker.",
        version=("version", "--format", "{{.Server.Version}}"),
        pattern=DOCKER_VERSION,
        floors=DOCKER_FLOORS,
        wanted="Docker Engine 26.0.0 or newer (or 25.0.5 or a later 25)",
        service=DOCKER_SERVICE,
        silent="Its log may say why: sudo journalctl --unit docker.service.",
        note="Older versions either cannot start Stewardship or have a security "
        "fault (CVE-2024-29018) that lets a container that should have no "
        "internet access send data out. On a server that runs Stewardship, "
        "changing Docker's version restarts Docker and stops the site for a "
        'while: do it in a maintenance window, as "Upgrading Docker Engine" in '
        "docs/guides/stewardship-backup-runbook.md says.",
    ),
    # The floor: the first Compose that sends start_interval to Docker. One
    # from 2.20.2 on reads it but drops it, so each service takes a minute
    # to count as healthy, and Docker Engine 29.1.5 refuses its API version
    # (tried in #3560). ``up --wait-timeout`` is older (2.17.0).
    # Compose says its version without asking Docker, but a docker command
    # that finds no plugin might ask, so it too waits for the service.
    Program(
        paths.DOCKER,
        "docker-compose-plugin (with docker-ce) or docker-compose-v2 (with docker.io)",
        "An update stops and starts Stewardship's services with Docker Compose.",
        version=("compose", "version", "--short"),
        pattern=r"v?([0-9]+\.[0-9]+\.[0-9]+)(?:[+~-].*)?",
        floors=((2, 24, 0),),
        wanted="Docker Compose 2.24.0 or newer",
        name="docker compose",
        service=DOCKER_SERVICE,
        note="Older versions start Stewardship slowly, or not at all.",
    ),
    Program(paths.JQ, "jq", "An update reads Docker's answers with it."),
    Program(
        paths.FLOCK,
        "util-linux",
        "An update uses it to wait for a backup copy that is still running.",
    ),
    # Run, not only looked at: it is an alternatives link.
    Program(
        paths.IPTABLES,
        "iptables",
        "An update uses it to check the firewall rule that keeps the backup "
        "containers away from this server.",
        version=("--version",),
        pattern="iptables v.+",
        wanted="A working iptables",
    ),
    TIMEOUT,
    Program(paths.CURL, "curl", "Every download and the site's health check use it."),
    Program(paths.SS, "iproute2", "An update lists this host's open ports with it."),
    Program(paths.IP, "iproute2", "An update reads this host's routes with it."),
)
# The container runtime the timer's run never starts (``timer.Timing``).
DOCKER = PROGRAMS[0]

# Every host an update reaches, and each it is redirected to
# (``platforms.Needs``), but Docker Hub's, below.
ENDPOINTS = (
    # The list of releases; each release's record, and cosign; and where
    # GitHub redirects a release's downloads.
    "https://api.github.com/",
    "https://github.com/",
    "https://release-assets.githubusercontent.com/",
    # Stewardship's own image and its signatures, and where GHCR
    # redirects their blobs.
    "https://ghcr.io/",
    "https://pkg-containers.githubusercontent.com/",
    # Docker Hub, for the PostgreSQL, Valkey and Caddy images, and its
    # tokens. The hosts it redirects blobs to are not named: they are
    # content networks of Docker's choosing, which it changes, so a name
    # here could refuse a host that can pull.
    "https://registry-1.docker.io/",
    "https://auth.docker.io/",
    # Sigstore's trust root, which cosign fetches for each verification.
    # Nothing else of Sigstore's is asked: a signature's proofs (its
    # certificate and its log entry) are kept beside it, on GHCR or in
    # the record's bundle.
    "https://tuf-repo-cdn.sigstore.dev/",
    # Google Drive and its tokens: on Production no update goes on without
    # its backup's off-site copy there (P-8).
    "https://www.googleapis.com/",
    "https://oauth2.googleapis.com/",
)

# The releases an update supports: Ubuntu 24.04 alone, the one its host
# half is tested on, though the supported set has six (#3611). The others
# join once the installer (slice 8) is tested on them: what only a real
# server can show of Ubuntu 26.04 (the spec's supported set), and Docker on
# the RHEL family and the backup networks' INPUT drop there, are still to
# confirm.
RELEASES = (platforms.UBUNTU_2404,)

NEEDS = platforms.Needs("stewardship", "docker", RELEASES, PROGRAMS, ENDPOINTS)


def on(store):
    """``NEEDS``, with the ``timeout`` the host half would run on this server
    (its ``timeout_cmd``, #3563): GNU's ``gnutimeout`` if it is there, else
    ``timeout``. On Ubuntu 26.04 GNU's is in a package of its own, and
    ``coreutils`` brings uutils', so advice to install that would not help.
    Ubuntu 24.04 has no ``gnutimeout``: this equals ``NEEDS`` there."""
    timeout = TIMEOUT
    if records.present(store, paths.GNU_TIMEOUT):
        timeout = replace(timeout, path=paths.GNU_TIMEOUT)
    if platforms.distribution(store, (platforms.UBUNTU_2604,))[1]:
        timeout = replace(timeout, package="gnu-coreutils")
    fitted = (timeout if one is TIMEOUT else one for one in PROGRAMS)
    return replace(NEEDS, programs=tuple(fitted))
