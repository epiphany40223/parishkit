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
    {"durable", "entry", "flow", "host", "jsondata", "layout", "locks"}
    | {"output", "questions", "records", "statefiles", "supervise", "syscalls"}
)


# What each tool's runtime checks say of the systems it is for: Sync's
# tools support Ubuntu 24.04 alone.
PLATFORM = platforms.runtime_words((platforms.UBUNTU_2404,))


def named(*names):
    """Return full module names for short ones, in the same order: the
    shared package's for ``FROM_SHARED``, this package's for the rest."""
    return tuple(f"{SHARED if name in FROM_SHARED else HOST}.{name}" for name in names)


# Each tool's pull request adds it here (the updater in 13.1, the
# installer in 14.3). The host command is built into Sync's image
# (deploy/sync/Dockerfile) and installed from it.
TOOLS: dict[str, build.Tool] = {
    "parishkit-sync": build.Tool(
        "parishkit-sync",
        named(
            *("backup", "command", "durable", "entry", "flow", "host"),
            *("jsondata", "layout", "locks", "oneoff", "output", "paths"),
            *("questions", "records", "state", "statefiles", "supervise", "syscalls"),
        ),
        f"{HOST}.command",
        platform=PLATFORM,
    ),
}


def main(argv=None):
    """Build one of Sync's tools (``build.main``)."""
    return build.main(argv, TOOLS, "python -m parishkit.sync.host.tools")


if __name__ == "__main__":
    raise SystemExit(main())
