"""The release itself: ``release.json``, downloaded and checked.

The host-tooling spec's Layout (``release``) and R-OTH-6. Each release
of Sync publishes ``release.json`` beside its installer (the release
workflow writes it): the version, Sync's image by its digest and the
Caddy image it pairs with. The file is untrusted: it is downloaded
(``download``) from its release's own address, built only from the
stamped version (R-OTH-17), read strictly (``state.parsed``: UTF-8,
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

Pure logic over the run and durable store it is given, so all of it is
tested against the fake curl of the tests' harness.
"""

import contextlib
import re

from . import download, paths, state
from .output import shown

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
LIMIT = state.LIMIT
TOTAL = 60
# Its fields, and the one repository its Sync image may be from: the
# release workflow's (sync-release.yml's SYNC_IMAGE, which a test holds
# this to), by its digest alone. So a tag, uppercase hexadecimal and the
# rehearsal's repository are each refused.
FIELDS = ("caddy_image", "sync_image", "version")
SYNC_REPOSITORY = "ghcr.io/epiphany40223/parishkit-sync"
SYNC_IMAGE = re.compile(re.escape(SYNC_REPOSITORY) + "@sha256:[0-9a-f]{64}")


class Refused(Exception):
    """``release.json`` could not be had, or used: the message says why."""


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
                run,
                store,
                work_fd,
                NAME,
                url(version),
                paths.WORK_DIR / NAME,
                LIMIT,
                TOTAL,
            )
            data = download.received(store, work_fd, NAME, LIMIT)
        finally:
            # None there is fine; any other failure is the removal of
            # the working directory's, at cleanup, to say.
            with contextlib.suppress(OSError):
                store.unlink_at(work_fd, NAME)
    except download.Failed as failed:
        raise Refused(f"{failed}{hint(failed, version)}") from None
    try:
        return state.parsed(data, lambda fields: problem(fields, version))
    except ValueError as error:
        raise Refused(
            f"{NAME} of {state.TAG}{version} cannot be used: {error}. This is the "
            f"release's fault, not this host's: report it at {REPORT}."
        ) from None


def hint(failed, version):
    """What a download that the server answered with an HTTP error adds:
    for 404, whether the release is published; for 403 and 429, to try
    again later."""
    if failed.http == "404":
        release = f"{state.TAG}{version}"
        return f" Is {release} published, with its {NAME}? See {PAGE}{release}."
    if failed.http in ("403", "429"):
        return " GitHub may be limiting this host's requests: try again later."
    return ""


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
