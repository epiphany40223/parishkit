"""Sync's host tools, as the shared build tool builds them.

Each tool's zipapp carries modules of this package and of the shared one
(``parishkit.hosttools``); ``parishkit.hosttools.build`` composes it.
Like that module, this one runs on a developer's machine or in CI, never
on a host, and is never put in a zipapp. Usage (with ``SOURCE_DATE_EPOCH``
set): ``python -m parishkit.sync.host.tools TOOL --release X.Y.Z --out
FILE``.
"""

from parishkit.hosttools import build, platforms

HOST = "parishkit.sync.host"
SHARED = "parishkit.hosttools"
# The shared package's modules Sync's tools carry; every other name in a
# tool's list is this package's.
FROM_SHARED = frozenset(
    {"cosign", "download", "durable", "entry", "flow", "host", "jsondata"}
    | {"layout", "locks", "output", "records", "supervise", "syscalls"}
    | {"workdir"}
)


# What each tool's runtime checks say of the systems it is for: Sync's
# tools support Ubuntu 24.04 alone (the installer's preflight.SYSTEM).
PLATFORM = platforms.runtime_words((platforms.UBUNTU_2404,))


def named(*names):
    """Return full module names for short ones, in the same order: the
    shared package's for ``FROM_SHARED``, this package's for the rest."""
    return tuple(f"{SHARED if name in FROM_SHARED else HOST}.{name}" for name in names)


# Each tool's pull request adds it here (the end-to-end test in 8.1). The
# host command is built into Sync's image (deploy/sync/Dockerfile) and
# installed from it; the installer is a release asset (9.1). Neither
# needs ``ssl``: the installer downloads with curl (R-OTH-8), so B-27's
# check for it, made for an HTTPS client of its own, is gone. Its
# successor is 7.2b's apt step, which installs curl and ca-certificates
# before any download: a host without them gets them, not a refusal.
TOOLS: dict[str, build.Tool] = {
    "parishkit-sync": build.Tool(
        "parishkit-sync",
        named(
            *("backup", "command", "durable", "entry", "flow", "host"),
            *("jsondata", "layout", "locks", "oneoff", "output", "paths"),
            *("records", "state", "supervise", "syscalls"),
        ),
        f"{HOST}.command",
        platform=PLATFORM,
    ),
    "parishkit-sync-install": build.Tool(
        "parishkit-sync-install",
        named(
            *("backup", "cosign", "download", "durable", "entry", "flow"),
            *("host", "installer", "jsondata", "layout", "locks", "oneoff"),
            *("output", "packages", "paths", "preflight", "records"),
            *("release", "state", "supervise", "syscalls", "workdir"),
        ),
        f"{HOST}.installer",
        platform=PLATFORM,
    ),
}


def main(argv=None):
    """Build one of Sync's tools (``build.main``)."""
    return build.main(argv, TOOLS, "python -m parishkit.sync.host.tools")


if __name__ == "__main__":
    raise SystemExit(main())
