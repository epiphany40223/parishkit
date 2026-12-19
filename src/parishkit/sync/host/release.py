"""The release itself: ``release.json``, downloaded and checked.

The host-tooling spec's Layout (``release``) and R-OTH-6. Each release
of Sync publishes ``release.json`` beside its installer (the release
workflow writes it): the version, Sync's image by its digest and the
Caddy image it pairs with. The file is untrusted: it is downloaded
(``download``) from its release's own address, built only from the
stamped version (R-OTH-17), read strictly (``jsondata.parsed``: UTF-8,
each field once, no NaN), and its shape checked before anything in it
is used (``problem``). Its Sync image is trusted only once cosign has
verified it, and the Caddy image only from that verified image's label
(task 7.2e); here each is held to its form alone, and every value a
message names is shown bounded and plain.

Its Sync image is then compared, by release, with what the host already
says of this release (``compare``): the image the unfinished change
began with, and the image ``state.json`` says is installed. A release
published again with another image is refused either way, with no
override: the release's side of that is #2959.

cosign (``install_cosign``, task 7.2d2, R-OTH-5, R-DUR-23), which
verifies the release, and its three checks of the release's image
(``verify_calls``, task 7.2e) are the shared ``parishkit.hosttools.cosign``
module's (#3526), given Sync's values here: the cosign it pins and where
(``PINNED``), and the release workflow that signs Sync's releases
(``SIGNER``).

Pure logic over the run and durable store it is given, so all of it is
tested against the fake curl and the fake cosign of the tests' harness.
"""

import contextlib
import re

from parishkit.hosttools import cosign, download, jsondata, records
from parishkit.hosttools.output import shown

from . import paths, state

# The repository's pages: a release's (its tag after it), where its
# release.json is downloaded from (``url``), and its issues; each a whole
# literal, which the structural tests read as a URL, not a host path.
NAME = "release.json"
PAGE = "https://github.com/epiphany40223/parishkit/releases/tag/"
URL = "https://github.com/epiphany40223/parishkit/releases/download/{tag}/release.json"
REPORT = "https://github.com/epiphany40223/parishkit/issues"
# The release side of a release published again (task 9.1's --clobber).
REPUBLISHED = "https://github.com/epiphany40223/parishkit/issues/2959"
REPORT_IT = f"Report it at {REPORT}; the release's side of this is {REPUBLISHED}."
# Its limits: the most bytes (no larger than state.json's), and seconds.
LIMIT = records.LIMIT
TOTAL = 60
# Its fields, and the one repository its Sync image may be from: the
# release workflow's (sync-release.yml's SYNC_IMAGE, which a test holds
# this to), by its digest alone. So a tag, uppercase hexadecimal and the
# rehearsal's repository are each refused.
FIELDS = ("caddy_image", "sync_image", "version")
SYNC_REPOSITORY = "ghcr.io/epiphany40223/parishkit-sync"
SYNC_IMAGE = re.compile(re.escape(SYNC_REPOSITORY) + "@sha256:[0-9a-f]{64}")

# cosign: the release workflow's version (sync-release.yml's
# COSIGN_VERSION, which a test holds this to), from sigstore's own
# release, pinned for each machine (as the kernel names it,
# ``Host.machine``) to its name there and the sha256 its
# cosign_checksums.txt publishes. amd64's alone until arm64 is supported
# (#2958): a test holds the keys to ``preflight.MACHINES``, so aarch64
# cannot be added without its pin. The pins are read at each install, so
# a test may give its own.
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
    layout=paths.LAYOUT,
    home=paths.COSIGN_HOME,
    version=COSIGN_VERSION,
    rerun="the installer",
    report=REPORT,
)
COSIGN = PINNED.name
# cosign's download bounds, each hash's time, the OIDC issuer and the
# attestations' types are every product's, so they are read (and
# patched, in a test) as ``cosign.LIMIT`` and the like, never through a
# copy here that a patch would leave unchanged.
#
# What cosign verifies the release's image against: the release
# workflow's signer (sync-release.yml's SIGNER, and its OIDC_ISSUER
# ``cosign.OIDC_ISSUER``, which a test holds these to). A release is
# signed by the workflow's run of its tag (``identity``), never of a
# branch: the rehearsal's, signed from main, is never installed.
SIGNER = "https://github.com/epiphany40223/parishkit/.github/workflows/sync-release.yml"
SIGNED_BY = cosign.Signer(
    workflow=SIGNER, tag=state.TAG, release=state.RELEASE, image=SYNC_IMAGE
)

# ``release.json`` that could not be had or used, and cosign that could
# not be installed, refuse alike: one class, ``cosign``'s.
Refused = cosign.Refused


def url(version):
    """Where release ``version``'s ``release.json`` is downloaded from."""
    return URL.format(tag=f"{state.TAG}{version}")


def fetched(run, store, work_fd, version):
    """Release ``version``'s ``release.json``, its fields checked
    (``problem``): downloaded through ``run`` into the working directory
    open at ``work_fd`` (``download.fetch``), read through ``store``
    (``download.received``), and removed by its name whatever happened
    (a failed call's partial file too; none there is fine). A download
    that fails, or a file that is no release's, is ``Refused``."""
    try:
        try:
            download.fetch(
                paths.LAYOUT,
                run,
                store,
                work_fd,
                NAME,
                url(version),
                paths.WORK_DIR / NAME,
                LIMIT,
                TOTAL,
            )
            data = download.received(paths.LAYOUT, store, work_fd, NAME, LIMIT)
        finally:
            # None there is fine; any other failure is the removal of
            # the working directory's, at cleanup, to say.
            with contextlib.suppress(OSError):
                store.unlink_at(work_fd, NAME)
    except download.Failed as failed:
        release = f"{state.TAG}{version}"
        missing = f"Is {release} published, with its {NAME}? See {PAGE}{release}."
        raise Refused(f"{failed}{cosign.hint(failed, missing)}") from None
    try:
        return jsondata.parsed(data, lambda fields: problem(fields, version))
    except ValueError as error:
        raise Refused(
            f"{NAME} of {state.TAG}{version} cannot be used: {error}. This is the "
            f"release's fault, not this host's: report it at {REPORT}."
        ) from None


def problem(fields, version):
    """What is wrong with ``release.json``'s fields for ``version``, or
    None (R-OTH-6): exactly ``FIELDS``, each a string, the version this
    installer's, Sync's image from ``SYNC_REPOSITORY`` by its digest and
    Caddy's an image by its digest (``state.by_digest``)."""
    if not isinstance(fields, dict):
        return "it is not a JSON object"
    if sorted(fields) != list(FIELDS):
        found = shown(", ".join(sorted(fields)))
        return f"its fields are {found or 'none'}, not {', '.join(FIELDS)}"
    if not all(isinstance(value, str) for value in fields.values()):
        return "a field is not a string"
    if fields["version"] != version:
        return f"it is for version {shown(fields['version'])}, not {version}"
    if not SYNC_IMAGE.fullmatch(fields["sync_image"]):
        image = shown(fields["sync_image"])
        return f"sync_image, {image}, is not {SYNC_REPOSITORY} by its digest"
    if not state.by_digest(fields["caddy_image"]):
        return f"caddy_image, {shown(fields['caddy_image'])}, is not by its digest"
    return None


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


def identity(version):
    """The identity release ``version``'s image is signed with: the
    release workflow's run of its tag (``cosign.Signer.identity``)."""
    return SIGNED_BY.identity(version)


def verify_calls(image, signed_by, fd):
    """cosign's three checks of Sync's ``image`` for the identity
    ``signed_by``, run through ``fd``, the descriptor of the cosign the
    run checked (``cosign.verify_calls``, with Sync's cosign and signer):
    an image that is not Sync's own (``SYNC_IMAGE``), an identity that is
    not one of Sync's releases' or an ``fd`` that is not a descriptor is
    ``ValueError``."""
    return cosign.verify_calls(PINNED, SIGNED_BY, image, signed_by, fd)


def cosign_url(arch):
    """Where cosign for ``arch`` (sigstore's name for it) is downloaded
    from: its pinned release's own asset."""
    return PINNED.url(arch)


def install_cosign(run, store, machine, say, record, done):
    """The pinned cosign at ``paths.COSIGN`` for ``machine`` (its pin in
    ``COSIGN_PINS``, read now): kept if it hashes to its pin, else
    downloaded, hashed and renamed into place (``cosign.install``, which
    says what ``say``, ``record`` and ``done`` are given). Every failure
    is ``Refused``."""
    pin = COSIGN_PINS[machine]
    cosign.install(PINNED, pin, run, store, say, record, done)
