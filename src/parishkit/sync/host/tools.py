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
    {"cosign", "distro", "download", "durable", "engine", "entry", "flow", "handoff"}
    | {"hooks", "host", "https", "install", "install_steps", "jsondata", "layout"}
    | {"locks", "names", "output"}
    | {"platforms", "policy", "questions", "records", "releases", "resolve"}
    | {"selfupdate", "statefiles", "supervise", "syscalls", "timer", "updater"}
    | {"workdir"}
)
# The one module of neither package that a tool carries: the format of a schema
# fingerprint and its comparison, which the application uses too (HT-R-044). It imports
# only the standard library (``test_imports.py``).
FINGERPRINT = ("parishkit.schema_fingerprint",)

# What each tool's runtime checks say of the systems it is for: Sync's
# tools support Ubuntu 24.04 alone.
PLATFORM = platforms.runtime_words((platforms.UBUNTU_2404,))


def named(*names):
    """Return full module names for short ones, in the same order: the
    shared package's for ``FROM_SHARED``, this package's for the rest."""
    return tuple(f"{SHARED if name in FROM_SHARED else HOST}.{name}" for name in names)


# The host command and the updater are built into Sync's image
# (deploy/sync/Dockerfile) and installed from it. The installer is no part of an
# image: it is an asset of each release (deploy/sync/release_assets.py). Its module
# is ``installer``, since ``install`` is the shared one's name.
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
    "parishkit-sync-update": build.Tool(
        "parishkit-sync-update",
        named(
            *("back", "backup", "barrier", "before", "calls", "change"),
            *("cosign", "download", "drain", "health"),
            *("durable", "engine", "entry", "failed", "flow", "handoff", "hooks"),
            *("host", "hostfiles"),
            *("https", "jsondata", "layout", "locks", "names", "needs", "notice"),
            *("oneoff", "output", "paths", "platforms", "policy", "preflight"),
            *("published", "questions", "records", "release", "releases", "resolve"),
            *("schema", "selfupdate", "snapshot", "state", "statefiles", "supervise"),
            *("syscalls", "timer", "units", "update", "updater", "workdir"),
        )
        + FINGERPRINT,
        f"{HOST}.update",
        platform=PLATFORM,
    ),
    "parishkit-sync-install": build.Tool(
        "parishkit-sync-install",
        named(
            *("calls", "cosign", "distro", "download", "drain", "durable", "entry"),
            *("failed", "flow", "health", "hooks", "host", "hostfiles", "https"),
            *("install",),
            *("install_config", "install_host", "install_questions"),
            *("install_server", "install_setup", "install_start", "install_steps"),
            *("installer", "jsondata", "layout", "locks", "names", "needs", "oneoff"),
            *("output", "paths", "platforms", "policy", "preflight", "questions"),
            *("records", "release", "releases", "resolve", "selfupdate", "state"),
            *("statefiles", "supervise", "syscalls", "timer", "units", "workdir"),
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
