"""The supported-platform table: the releases ParishKit's host tools run on.

The host-tooling spec's Platforms (docs/specs/host-tooling/spec.md,
Supported set, P-2a and P-18): each ``Release`` is one row, matched by
os-release's ``ID`` and ``VERSION_ID`` exactly (HT-R-001, never
``ID_LIKE``), with the vendor's free support end. The table holds the
releases the tools support today, not every release the spec names: the
first version supports one release, Ubuntu 24.04, the one the existing
installations run (#3527). The others of the spec's set (Ubuntu 26.04,
Debian 13, and RHEL, Rocky Linux and AlmaLinux 10) join with the
installer, the first tool to need them, each with its row here and its
family's words in ``FAMILIES``.

A product names the releases its own tools support, from this table
(Sync's are Ubuntu 24.04's alone), and ``runtime_words`` gives the words
each tool's ``runtime`` checks say of them (``build.Tool.platform``).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Family:
    """What is alike across a family of releases (Debian's, which Ubuntu
    is in, or the RHEL family): how to install Python's standard modules
    there."""

    modules: str


@dataclass(frozen=True)
class Release:
    """One release of the supported set.

    ``os_id`` and ``version`` are os-release's ``ID`` and ``VERSION_ID``,
    matched exactly; ``distribution`` is how messages name the
    distribution ("Ubuntu"), and ``name`` the release ("Ubuntu 24.04");
    ``end`` is the vendor's free support end (P-18), an ISO date;
    ``family`` names its ``FAMILIES`` entry.
    """

    os_id: str
    version: str
    distribution: str
    end: str
    family: str

    @property
    def name(self):
        """The release as messages name it ("Ubuntu 24.04")."""
        return f"{self.distribution} {self.version}"


FAMILIES = {
    "debian": Family(modules="sudo apt-get install python3 libpython3-stdlib"),
}

# Ubuntu 24.04 LTS: standard support until 2029-05-31 (the spec's
# table, checked 2026-12-15).
UBUNTU_2404 = Release("ubuntu", "24.04", "Ubuntu", "2029-05-31", "debian")
SUPPORTED = (UBUNTU_2404,)


def runtime_words(releases):
    """What a tool's ``runtime`` checks say of ``releases``, the releases
    its product supports: the set in words ("Ubuntu 24.04"), and how to
    install Python's standard modules there ("On Ubuntu, install them
    with: ..."), as the two strings ``build.Tool.platform`` takes."""
    supported = " or ".join(release.name for release in releases)
    distributions = " or ".join(
        dict.fromkeys(release.distribution for release in releases)
    )
    commands = " or ".join(
        dict.fromkeys(FAMILIES[release.family].modules for release in releases)
    )
    return supported, f"On {distributions}, install them with: {commands}"
