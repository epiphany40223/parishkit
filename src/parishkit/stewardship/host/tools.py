"""Stewardship's host tools, as the shared build tool builds them.

Each tool's zipapp carries modules of this package and of the shared one
(``parishkit.hosttools``); ``parishkit.hosttools.build`` composes it.
Like that module, this one runs on a developer's machine or in CI, never
on a host, and is never put in a zipapp. Usage (with ``SOURCE_DATE_EPOCH``
set): ``python -m parishkit.stewardship.host.tools TOOL --release X.Y.Z
--out FILE``.

The updater is built here, and by Stewardship's image build
(deploy/stewardship/Dockerfile), which carries it at
``paths.IMAGE_UPDATER`` for a running updater to take out of a verified
image (HT-R-049, #3582). It is no release asset of its own. The installer
(#3685) is a zipapp of its own, so that neither tool carries what only
the other runs; each release publishes it as a file of its own
(.github/workflows/release.yml, #3689), and no image carries it. Its entry
module is ``installer``, since ``install`` is the shared one's name.
"""

from parishkit.hosttools import build, platforms

from . import needs

HOST = "parishkit.stewardship.host"
SHARED = "parishkit.hosttools"
# The shared package's modules Stewardship's tools carry; every other
# name in a tool's list is this package's.
FROM_SHARED = frozenset(
    {"cosign", "download", "durable", "engine", "entry", "flow", "handoff"}
    | {"distro", "hooks", "host", "https", "install", "install_steps"}
    | {"jsondata", "layout", "locks", "names", "output", "platforms", "policy"}
    | {"questions", "records", "releases", "resolve", "selfupdate"}
    | {"statefiles", "supervise", "syscalls", "timer", "updater", "workdir"}
)
# The one module of neither package that a tool carries: the format of a
# schema fingerprint and its comparison, which the application uses too
# (HT-R-044). It imports only the standard library (``test_imports.py``).
FINGERPRINT = ("parishkit.schema_fingerprint",)
# What each tool's runtime checks say of the systems it is for: the
# releases ``--check-host`` accepts, Ubuntu 24.04 alone today (#3527).
PLATFORM = platforms.runtime_words(needs.NEEDS.releases)


def named(*names):
    """Return full module names for short ones, in the same order: the
    shared package's for ``FROM_SHARED``, this package's for the rest."""
    return tuple(f"{SHARED if name in FROM_SHARED else HOST}.{name}" for name in names)


# Its downloads are curl's (R-OTH-8), so it needs no ``ssl``.
TOOLS: dict[str, build.Tool] = {
    "parishkit-stewardship-update": build.Tool(
        "parishkit-stewardship-update",
        named(
            *("before", "change", "cosign", "docker", "download", "durable"),
            *("engine", "entry", "flow", "handoff", "hooks", "host", "https"),
            *("jsondata", "layout", "locks", "names", "needs", "notice"),
            *("output", "paths", "platforms", "policy", "programs", "published"),
            *("records", "release", "releases", "resolve", "selfupdate"),
            *("schema", "statefiles", "supervise", "syscalls", "timer"),
            *("update", "updater", "workdir"),
        )
        + FINGERPRINT,
        f"{HOST}.update",
        platform=PLATFORM,
    ),
    "parishkit-stewardship-install": build.Tool(
        "parishkit-stewardship-install",
        named(
            *("before", "cosign", "distro", "docker", "docker_key", "download"),
            *("durable", "entry", "flow", "hooks", "host", "https", "install"),
            *("install_cron", "install_docker", "install_end", "install_host"),
            *("install_questions", "install_server", "install_setup"),
            *("install_start", "install_steps", "installer", "jsondata"),
            *("layout", "locks", "names", "needs", "output", "paths"),
            *("platforms", "policy", "programs", "questions", "records"),
            *("release", "releases", "resolve", "selfupdate", "statefiles"),
            *("supervise", "syscalls", "timer", "workdir"),
        ),
        f"{HOST}.installer",
        platform=PLATFORM,
    ),
}


def main(argv=None):
    """Build one of Stewardship's tools (``build.main``)."""
    return build.main(argv, TOOLS, "python -m parishkit.stewardship.host.tools")


if __name__ == "__main__":
    raise SystemExit(main())
