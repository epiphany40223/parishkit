"""The supported-platform table (tier L): its rows and the words each
tool's runtime checks say of a product's releases."""

from parishkit.hosttools import platforms

# Releases of no real distribution, for the words of a set of several.
OTHER = platforms.Release("examplix", "9", "Examplix", "2031-01-31", "debian")


def test_the_first_version_supports_ubuntu_2404_alone():
    # The others of the spec's set join with the installer (#3527).
    assert platforms.SUPPORTED == (platforms.UBUNTU_2404,)
    ubuntu = platforms.UBUNTU_2404
    assert (ubuntu.os_id, ubuntu.version, ubuntu.name) == (
        "ubuntu",
        "24.04",
        "Ubuntu 24.04",
    )
    # Standard support's end (P-18), as the spec's table has it.
    assert ubuntu.end == "2029-05-31"


def test_every_release_has_its_family():
    for release in platforms.SUPPORTED:
        assert release.family in platforms.FAMILIES


def test_the_runtime_words_of_one_release():
    assert platforms.runtime_words((platforms.UBUNTU_2404,)) == (
        "Ubuntu 24.04",
        "On Ubuntu, install them with: sudo apt-get install python3 libpython3-stdlib",
    )


def test_the_runtime_words_of_several_name_each_once():
    supported, install = platforms.runtime_words((platforms.UBUNTU_2404, OTHER))
    assert supported == "Ubuntu 24.04 or Examplix 9"
    # One family's command, said once; each distribution named.
    assert install == (
        "On Ubuntu or Examplix, install them with: "
        "sudo apt-get install python3 libpython3-stdlib"
    )
