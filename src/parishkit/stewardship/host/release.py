"""Stewardship's releases, as the updater finds and verifies them.

The shared host-tooling spec's Resolution, The release record and
Verification. What every product's tools share is in
``parishkit.hosttools``: GitHub's list and the record's reading
(``releases``), cosign's pinned download and its checks (``cosign``).
This module gives them Stewardship's values: its records (``PRODUCT``),
the release workflow that signs them (``SIGNED_BY``), and the cosign the
updater pins and where it keeps it (``PINNED``, ``COSIGN_PINS``).

Each value a test holds to its source of truth: the workflow, the
identity's issuer and cosign's version to .github/workflows/release.yml
(SIGNER, OIDC_ISSUER, COSIGN_VERSION), the image's repository and the
record's fields to tools/ci/release_record.py, which writes the records,
and the tag's prefix to tools/release_tags.py.
"""

import re

from parishkit.hosttools import cosign, releases

from . import paths

# Where a failure that is the release's, not the host's, is reported.
REPORT = "https://github.com/epiphany40223/parishkit/issues"
# Stewardship's release tags (tools/release_tags.py's TAG_PREFIX), and a
# whole one: the prefix and a version, each part at most nine digits, as
# ``releases.VERSION`` reads one.
TAG = "stewardship-v"
RELEASE = re.compile(
    re.escape(TAG) + r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})"
)
# The one repository its own image may be from, by digest alone: the one
# release.yml pushes to (release_record.py's REPOSITORY).
REPOSITORY = "ghcr.io/epiphany40223/parishkit/stewardship"
IMAGE = re.compile(re.escape(REPOSITORY) + "@sha256:[0-9a-f]{64}")

# What signs every release: release.yml's run of the release's tag
# (its SIGNER), never of a branch.
SIGNER = "https://github.com/epiphany40223/parishkit/.github/workflows/release.yml"
SIGNED_BY = cosign.Signer(workflow=SIGNER, tag=TAG, release=RELEASE, image=IMAGE)

# Its records (release_record.py's FIELDS): the product's name, the field
# naming its own image and those naming the images it pins.
PRODUCT = releases.Product(
    name="stewardship",
    signer=SIGNED_BY,
    image_field="stewardship_image",
    paired=("postgres_image", "valkey_image", "caddy_image"),
)

# cosign: the release workflow's version (release.yml's COSIGN_VERSION),
# from sigstore's own release, pinned for each machine (as the kernel
# names it, ``Host.machine``) to its name there and the sha256 its
# cosign_checksums.txt publishes: Sync's pin, as both workflows pin the
# same release (tests/test_host_cosign_pins.py holds the two equal).
# amd64's alone, the one machine the updater supports.
COSIGN_VERSION = "v3.1.6"
COSIGN_PINS = {
    "x86_64": (
        "amd64",
        "318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6",
    ),
}
# Where the updater keeps it, and its HOME while it verifies (``paths``),
# and what a person runs again once a failure is put right.
PINNED = cosign.Pinned(
    layout=paths.LAYOUT,
    home=paths.COSIGN_HOME,
    version=COSIGN_VERSION,
    rerun="the updater",
    report=REPORT,
)


def pin(machine, pins=None):
    """cosign's pin for ``machine`` (``COSIGN_PINS``, or a test's
    ``pins``): sigstore's name for it and the sha256. A machine with none
    is refused (``cosign.Refused``)."""
    found = (COSIGN_PINS if pins is None else pins).get(machine)
    if found is None:
        raise cosign.Refused(
            f"This host's machine is {machine!r}, and the updater pins cosign "
            f"only for {', '.join(sorted(COSIGN_PINS if pins is None else pins))}: "
            "it cannot verify a release here."
        )
    return found
