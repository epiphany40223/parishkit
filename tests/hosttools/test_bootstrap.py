"""The stamps of the one-command script (HT-R-008, #3215; tier L).

``bootstrap`` puts a release's values into ``bootstrap.sh``. What the script
then does is tested by running it with stand-ins for every program
(``tests/stewardship/test_install_script.py``), which no test here may do.
"""

import dataclasses
import re

import pytest

from parishkit.hosttools import bootstrap, build, cosign, platforms

from .neutral import EXAMPLE

IMAGE = re.compile("ghcr.io/example@sha256:[0-9a-f]{64}")
SCRIPT = bootstrap.Script(
    product="Example",
    tool="parishkit-example-install",
    releases=(platforms.UBUNTU_2404, platforms.UBUNTU_2604),
    signer=cosign.Signer(
        "https://github.com/o/r/release.yml",
        "example-v",
        re.compile(r"example-v[0-9]+\.[0-9]+\.[0-9]+"),
        IMAGE,
    ),
    pinned=cosign.Pinned(EXAMPLE, None, "v9.9.9", "it", "https://example.org/report"),
    pins={"x86_64": ("amd64", "c" * 64)},
)


def test_every_value_is_the_releases():
    found = bootstrap.values(SCRIPT, "1.2.3", b"the installer")
    assert found["INSTALLER"] == "parishkit-example-install-1.2.3.pyz"
    assert found["INSTALLER_URL"].endswith(
        "/example-v1.2.3/parishkit-example-install-1.2.3.pyz"
    )
    assert found["SUPPORTED"] == "ubuntu:24.04:x86_64 ubuntu:26.04:x86_64"
    assert "Ubuntu 26.04" in found["SUPPORTED_WORDS"]
    assert found["COSIGN_URL"].endswith("/v9.9.9/cosign-linux-amd64")
    identity = "https://github.com/o/r/release.yml@refs/tags/example-v1.2.3"
    assert found["SIGNED_BY"] == identity
    text = bootstrap.stamped(bootstrap.TEMPLATE.read_text(), found).decode()
    for value in found.values():
        assert f"='{value}'" in text


def test_what_the_script_cannot_say_is_refused():
    def refused(why, release="1.2.3", **changes):
        """``values`` refuses the example's script with ``changes``."""
        script = dataclasses.replace(SCRIPT, **changes)
        with pytest.raises(ValueError, match=why):
            bootstrap.values(script, release, b"")

    refused("not X.Y.Z", release="1.2")
    refused("minor releases", releases=(platforms.RHEL_10,))
    refused("one machine", pins={})
    refused("one machine", pins={**SCRIPT.pins, "aarch64": ("arm64", "d" * 64)})


@pytest.mark.parametrize(
    ("template", "stamps", "why"),
    [
        ("@A@ @B@", {"A": "a"}, r"differ: \['B'\]"),
        ("@A@", {"A": "a", "B": "b"}, r"differ: \['B'\]"),
        # What would end the quotes, or start something of the shell's.
        *(("@A@", {"A": value}, "not plain") for value in ("", "a'b", "$b", "a\nb")),
    ],
)
def test_a_wrong_stamp_is_refused(template, stamps, why):
    with pytest.raises(ValueError, match=why):
        bootstrap.stamped(template, stamps)


def test_a_value_is_never_a_place_of_its_own():
    # Every place is filled at once, so none is looked for in a value.
    assert bootstrap.stamped("@A@@B@", {"A": "@B@", "B": "b"}) == b"@B@b"


def test_no_zipapp_carries_it():
    assert "bootstrap" in build.NEVER
