"""What Sync's tools know of its releases: who signs them, and cosign.

The data the shared tools are given (task 11.1): the cosign they pin and
where (``PINNED``, ``UPDATE_PINNED``, ``COSIGN_PINS``, R-OTH-5), the release
workflow that signs Sync's releases and the one repository its image may be
from (``SIGNED_BY``, R-OTH-6), and both put together (``PRODUCT``, and each
tool's source of releases, ``INSTALL_SOURCE`` and ``SOURCE``). The shared
``parishkit.hosttools`` modules download ``release.json`` and cosign with
it, and verify.

And one check that the shared tools do not make, for Sync's ``fetch``
hook (task 14.2): a release's image is compared with what the host
already says of that release (``compare``), the image the unfinished
change began with and the image ``state.json`` says is installed. A
release published again with another image is refused either way, with no
override: the release's side of that is #2959.
"""

import dataclasses
import re

from parishkit.hosttools import cosign, releases, resolve
from parishkit.hosttools.output import shown

from . import paths, state

# The release's record, and the repository's issues: a whole literal,
# which the structural tests read as a URL, not a host path.
NAME = "release.json"
REPORT = "https://github.com/epiphany40223/parishkit/issues"
# The release side of a release published again.
REPUBLISHED = "https://github.com/epiphany40223/parishkit/issues/2959"
REPORT_IT = f"Report it at {REPORT}; the release's side of this is {REPUBLISHED}."
# The one repository a release's Sync image may be from: the
# release workflow's (sync-release.yml's SYNC_IMAGE, which a test holds
# this to), by its digest alone. So a tag, uppercase hexadecimal and the
# rehearsal's repository are each refused.
SYNC_REPOSITORY = "ghcr.io/epiphany40223/parishkit-sync"
SYNC_IMAGE = re.compile(re.escape(SYNC_REPOSITORY) + "@sha256:[0-9a-f]{64}")
# The Caddy image a release is tested with, as ``deploy/sync/caddy-image``
# and the image's label name it: by a tag and a digest, from the one
# repository (which a test holds this to). One that moves is changed here.
CADDY_REPOSITORY = "docker.io/library/caddy"
CADDY_IMAGE = re.compile(
    re.escape(CADDY_REPOSITORY)
    + r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?@sha256:[0-9a-f]{64}"
)

# cosign: the release workflow's version (sync-release.yml's
# COSIGN_VERSION, which a test holds this to), from sigstore's own
# release, pinned for each machine (as the kernel names it,
# ``Host.machine``) to its name there and the sha256 its
# cosign_checksums.txt publishes. amd64's alone until arm64 is supported
# (#2958).
COSIGN_VERSION = "v3.1.6"
COSIGN_PINS = {
    "x86_64": (
        "amd64",
        "318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6",
    ),
}
# Where the installer keeps it, and its HOME while it verifies
# (``paths``), and what a person runs again once a failure is put right.
PINNED = cosign.Pinned(
    layout=paths.INSTALL_LAYOUT,
    home=paths.COSIGN_HOME,
    version=COSIGN_VERSION,
    rerun="the installer",
    report=REPORT,
)
UPDATE_PINNED = dataclasses.replace(
    PINNED,
    layout=paths.UPDATE_LAYOUT,
    home=paths.UPDATE_COSIGN_HOME,
    rerun="the updater",
)

# What cosign verifies the release's image against: the release
# workflow's signer (sync-release.yml's SIGNER, and its OIDC_ISSUER
# ``cosign.OIDC_ISSUER``, which a test holds these to). A release is
# signed by the workflow's run of its tag (``Signer.identity``), never of a
# branch: the rehearsal's, signed from main, is never installed.
SIGNER = "https://github.com/epiphany40223/parishkit/.github/workflows/sync-release.yml"
SIGNED_BY = cosign.Signer(
    workflow=SIGNER, tag=state.TAG, release=state.RELEASE, image=SYNC_IMAGE
)

# Sync's releases as the shared tools read their records: its own image's
# field, which is ``state.json``'s too, and the Caddy image it pins; and
# where the installer and the updater each find and verify one.
PRODUCT = releases.Product("sync", SIGNED_BY, "sync_image", ("caddy_image",))
SOURCE = resolve.Source(product=PRODUCT, pinned=UPDATE_PINNED, report=REPORT)
INSTALL_SOURCE = resolve.Source(product=PRODUCT, pinned=PINNED, report=REPORT)

# A release that is refused here and one cosign refuses are one class.
Refused = cosign.Refused


def is_image(image):
    """Whether ``image`` is named as a release's Sync image is."""
    return SYNC_IMAGE.fullmatch(image) is not None


def pin(machine):
    """cosign's name in sigstore's release and its sha256 for this kind of
    machine (``resolve.Downloads``'s ``pin``), or a refusal."""
    if machine not in COSIGN_PINS:
        raise Refused(
            f"Sync has no release for this machine ({shown(machine)}): it runs on "
            f"{', '.join(COSIGN_PINS)} only."
        )
    return COSIGN_PINS[machine]


def compare(image, target, installed, record):
    """Refuse (``Refused``) when ``release.json``'s Sync image ``image``
    for the release ``target`` is not the one the host already has for
    it, compared by release, whatever the options: the unfinished
    change's record (``record``) going to ``target`` began with its
    ``to_image``, and ``state.json`` (``installed``) naming ``target``
    has its ``sync_image``. Either way the release was published again
    with another image, which no run finishes a change on or swaps in
    under the same version (no snapshot is taken for that)."""
    again = f"{target} was published again with another image"
    if record is not None and record["to_release"] == target:
        began = record["to_image"]
        if began != image:
            raise Refused(
                f"The unfinished change to {target} began with the image "
                f"{shown(began)}, but its {NAME} now names {shown(image)}: "
                f"{again} after the change began, and a change is only ever "
                f"finished on the image it began with. {REPORT_IT}"
            )
    if installed is not None and installed["release"] == target:
        kept = installed["sync_image"]
        if kept != image:
            raise Refused(
                f"{paths.STATE} says {target} is installed with the image "
                f"{shown(kept)}, but its {NAME} now names {shown(image)}: "
                f"{again}. The installer never replaces a release's image "
                "under the same version, which would change the portal's code "
                f"with no snapshot taken. {REPORT_IT}"
            )
