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

cosign (``install_cosign``, task 7.2d2, R-OTH-5, R-DUR-23), which
verifies the release, is pinned by its version and, per machine, by the
sha256 sigstore publishes for it. The one at ``paths.COSIGN`` is kept
only if it hashes to its pin; otherwise curl downloads it into the
temporary file ``Durable.write_by`` makes beside it, and it is hashed
against the pin before it is renamed into place.

cosign's three checks of the release's image (``verify_calls``, task
7.2e, R-OTH-5) are the release workflow's own: its signature, then its
build provenance and SBOM attestations, each for the identity of the
workflow's run of the release's tag (``identity``). Each is run quiet,
as the workflow's ``> /dev/null`` is, with its ``HOME`` under the
working directory, and through the descriptor of the cosign the run
checked, not by its name.

Pure logic over the run and durable store it is given, so all of it is
tested against the fake curl and the fake cosign of the tests' harness.
"""

import contextlib
import errno
import hashlib
import re
import stat

from parishkit.hosttools import download, durable
from parishkit.hosttools.output import reason, shown
from parishkit.hosttools.supervise import Call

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
LIMIT = state.LIMIT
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
# cannot be added without its pin.
COSIGN_VERSION = "v3.1.6"
COSIGN = f"cosign {COSIGN_VERSION}"
COSIGN_URL = (
    "https://github.com/sigstore/cosign/releases/download/{version}/cosign-linux-{arch}"
)
COSIGN_PINS = {
    "x86_64": (
        "amd64",
        "318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6",
    ),
}
# Its download's bounds: at most ``download.COSIGN_LIMIT`` bytes (256
# MiB; v3.1.6's cosign-linux-amd64 is 147,143,814 bytes, its arm64 one
# 137,823,539) within ``download.TOTAL_LIMIT``, 900 s, at which the
# asset needs about 0.16 MB/s (1.3 Mbit/s); 300 s would need about 0.49
# MB/s, which a slow parish link could miss, with no override. Each hash
# of it, of the one there and of the one downloaded, gets ``HASH_LIMIT``
# seconds.
COSIGN_LIMIT = download.COSIGN_LIMIT
COSIGN_TOTAL = download.TOTAL_LIMIT
HASH_LIMIT = 60
# What cosign verifies the release's image against: the release
# workflow's signer and its OIDC issuer (sync-release.yml's SIGNER and
# OIDC_ISSUER, which a test holds these to). A release is signed by the
# workflow's run of its tag (``identity``), never of a branch: the
# rehearsal's, signed from main, is never installed. Then the two
# attestations' types, as the workflow verifies them, and each check's
# limit (the bash installer's) and grace, in seconds.
SIGNER = "https://github.com/epiphany40223/parishkit/.github/workflows/sync-release.yml"
OIDC_ISSUER = "https://token.actions.githubusercontent.com"
IDENTITY = re.compile(re.escape(f"{SIGNER}@refs/tags/") + state.RELEASE.pattern)
PROVENANCE = "https://slsa.dev/provenance/v1"
SBOM = "https://spdx.dev/Document/v2.3"
VERIFY_LIMIT = 300
GRACE = 10.0
# The three checks, in order: how each call is named, and what cosign is
# given before the identity (``verify_calls``).
CHECKS = (
    ("cosign verify", ("verify",)),
    (
        "cosign verify-attestation (build provenance)",
        ("verify-attestation", "--type", PROVENANCE),
    ),
    ("cosign verify-attestation (SBOM)", ("verify-attestation", "--type", SBOM)),
)
# What a write of cosign that failed with an ``OSError`` before its
# rename says, by the stage ``write_by``'s callbacks had marked
# (``unwritten``): before curl was started on the temporary file (its
# create, or its fstat once made), after curl wrote it (its open), while
# the check read it, and after the check passed (the close after the
# flush, or the rename); and what the open says of a link or other file
# at its name then. After curl, the open and the fstat of what it
# opened (the adapter's own, and ``write_by``'s) both come before the
# check: the open's error names the path, as ``os.open``'s and the
# adapter's refusals do, and an fstat's names none (``unwritten``).
STAGES = {
    "made": "could not be made ready for curl",
    "filled": "could not be opened after curl wrote it",
    "opened": "could not be looked at after it was opened",
    "checking": "could not be read",
    "checked": f"could not be closed or renamed to {paths.COSIGN}",
}
OPENED = {
    errno.ELOOP: "is a link now, which is never followed",
    durable.NOT_REGULAR: "is not a regular file now",
}
# What the kept-check says of a directory at cosign's name, which no
# rename replaces, and of a file it could not read through.
IS_DIRECTORY = (
    f"{paths.COSIGN} is a directory, not cosign: look at what it holds and "
    "remove it yourself, then run the installer again."
)
UNCHECKED = (
    f", so it cannot be checked against {COSIGN}'s sha256. Put that right, "
    "then run the installer again."
)
# What the kept-check says of a link or other file at cosign's name,
# whether its look or, should it change between them, its open finds it.
NOT_A_FILE = {
    errno.ELOOP: "it is a link",
    durable.NOT_REGULAR: "it is not a regular file",
}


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
        raise Refused(f"{failed}{hint(failed, missing)}") from None
    try:
        return state.parsed(data, lambda fields: problem(fields, version))
    except ValueError as error:
        raise Refused(
            f"{NAME} of {state.TAG}{version} cannot be used: {error}. This is the "
            f"release's fault, not this host's: report it at {REPORT}."
        ) from None


def hint(failed, missing):
    """What a download that the server answered with an HTTP error adds:
    for 404, ``missing`` (whether what it downloads is published); for
    403 and 429, to try again later."""
    if failed.http == "404":
        return f" {missing}"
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


def identity(version):
    """The identity release ``version``'s image is signed with: the
    release workflow's run of its tag."""
    return f"{SIGNER}@refs/tags/{state.TAG}{version}"


def verify_calls(image, signed_by, fd):
    """cosign's three checks of ``image`` for the identity ``signed_by``
    (``CHECKS``), exactly the release workflow's (R-OTH-5): each quiet,
    as its ``> /dev/null``, bounded by ``VERIFY_LIMIT``, with ``HOME``
    ``paths.COSIGN_HOME`` alone on top of the fixed environment, and run
    through ``fd``, the descriptor of the cosign the run checked
    (``Call.program_fd``), ``argv[0]`` still ``paths.COSIGN``.

    ``image`` must be the release's own (``SYNC_IMAGE``), so that cosign
    never reads it as an option (R-OTH-7), and ``signed_by`` a release's
    identity (``IDENTITY``), never a branch's; either refused is
    ``ValueError`` (R-REF-14). So is an ``fd`` that is not a descriptor
    (None would run cosign by its name), as ``Call`` refuses one below 3."""
    if not (isinstance(image, str) and SYNC_IMAGE.fullmatch(image)):
        raise ValueError(f"{shown(str(image))} is not the release's image")
    if not (isinstance(signed_by, str) and IDENTITY.fullmatch(signed_by)):
        raise ValueError(f"{shown(str(signed_by))} is not a release's identity")
    if not isinstance(fd, int):
        raise ValueError(f"cosign's descriptor {fd!r} is not a descriptor")
    named = ("--certificate-identity", signed_by)
    issued = ("--certificate-oidc-issuer", OIDC_ISSUER, image)
    home = (("HOME", str(paths.COSIGN_HOME)),)
    return [
        Call(
            f"{what} of {image}",
            (str(paths.COSIGN), *command, *named, *issued),
            VERIFY_LIMIT,
            GRACE,
            env=home,
            quiet=True,
            program_fd=fd,
        )
        for what, command in CHECKS
    ]


def cosign_url(arch):
    """Where cosign for ``arch`` (sigstore's name for it) is downloaded
    from: its pinned release's own asset."""
    return COSIGN_URL.format(version=COSIGN_VERSION, arch=arch)


def install_cosign(run, store, machine, say, record, done):
    """The pinned cosign at ``paths.COSIGN`` (R-OTH-5, R-DUR-23): kept if
    the file there passes ``unkept``, which ``record`` logs; otherwise its
    directory made if missing (``make_lib``), the download said (``say``,
    with why the file there is replaced), and cosign downloaded through
    ``run``, unheld (7.2-Q10), into the temporary file ``store.write_by``
    makes in ``paths.LIB_DIR``, 0755 root's, hashed against ``machine``'s
    pin (``check``) and only then renamed into place.

    ``done`` is given each change as it is made, the directory, then
    cosign once it is renamed, for what the run did; a failure after
    either still names it. Every failure is ``Refused``, in words
    (``unwritten``), and until the rename the file there is as it was.
    """
    arch, pin = COSIGN_PINS[machine]
    url = cosign_url(arch)
    why = unkept(store, pin)
    if why is None:
        record(f"Kept {COSIGN} at {paths.COSIGN}: its sha256 is its pin's.")
        return
    make_lib(store, done)
    say(f"Downloading {COSIGN} to {paths.COSIGN}{why}.")
    # How far the write got, for its words (``STAGES``), and the
    # temporary file once curl is started on it.
    at = {"stage": "made", "temp": None}

    def fill(temp):
        """curl writes the download into ``temp``, in place."""
        at.update(stage="filled", temp=temp)
        download.get(paths.LAYOUT, run, COSIGN, url, temp, COSIGN_LIMIT, COSIGN_TOTAL)

    def check(reader):
        """Refuse a download whose sha256 is not the pin."""
        at["stage"] = "checking"
        found = sha256(store, reader)
        if found != pin:
            raise Refused(
                f"The {COSIGN} downloaded from {url} does not have its published "
                f"sha256 (expected {pin}, found {found}): it was discarded, and "
                f"{paths.COSIGN} is as it was. Something between this host and "
                "GitHub may have changed it: run the installer again, and if it "
                f"happens again report it at {REPORT}."
            )
        at["stage"] = "checked"

    try:
        store.write_by(paths.COSIGN, fill, check, mode=0o755)
    except durable.NotFlushed as error:
        if error.failed != paths.LIB_DIR:
            raise Refused(unwritten(error, at)) from None
        # After the rename: the new cosign is in place, not yet flushed.
        done(f"installed {COSIGN} at {paths.COSIGN}")
        raise Refused(
            f"{COSIGN} was installed at {paths.COSIGN}, but {paths.LIB_DIR} "
            f"could not be flushed ({reason(error.error)}), so a power cut "
            "could still undo that. Run the installer again."
        ) from None
    except download.Failed as failed:
        missing = f"Is {COSIGN} still published at {url}?"
        raise Refused(
            f"{failed}{hint(failed, missing)} {paths.COSIGN} is as it was."
        ) from None
    except (OSError, durable.NotAsMade, durable.TooLarge, durable.TimedOut) as error:
        raise Refused(unwritten(error, at)) from None
    done(f"installed {COSIGN} at {paths.COSIGN}")


def unkept(store, pin):
    """Why the file at ``paths.COSIGN`` is not kept, as words that follow
    "Downloading … to PATH" ("" for nothing there), or None if it is kept
    (7.2-Q18).

    It is looked at with no link followed: a link or any other file that
    is not regular is replaced by the rename, never followed, and so is
    one that has become a link or such a file when it is opened (its
    open, with no link followed, says ``ELOOP`` or ``NOT_REGULAR``). A
    directory refuses, as no rename replaces one. A regular file is
    opened, and what its descriptor says decides, so nothing can change
    between a look and the read: the same file (device and inode),
    root's, with one name, no setuid, setgid or sticky bit, writable by
    neither its group nor others, executable by its owner, within
    ``COSIGN_LIMIT``, and its sha256 the pin. A file that cannot be
    looked at or read, or read in time, or that grows past the bound as
    it is read, refuses (``Refused``)."""
    try:
        try:
            found = store.lstat(paths.COSIGN)
        except FileNotFoundError:
            return ""
        if stat.S_ISDIR(found.st_mode):
            raise Refused(IS_DIRECTORY)
        if stat.S_ISLNK(found.st_mode):
            why = NOT_A_FILE[errno.ELOOP]
        elif not stat.S_ISREG(found.st_mode):
            why = NOT_A_FILE[durable.NOT_REGULAR]
        else:
            why = opened_unkept(store, found, pin)
    except (OSError, durable.TooLarge, durable.TimedOut) as error:
        raise Refused(f"{unread(error, paths.COSIGN)}{UNCHECKED}") from None
    return None if why is None else f", in place of what is there: {why}"


def opened_unkept(store, found, pin):
    """``unkept``'s look at the regular file ``lstat`` described as
    ``found``, through its descriptor: why it is not kept, or None. An
    open that finds no regular file looks again, since the open of a
    directory, no link followed, also says ``NOT_REGULAR``: a directory
    put there meanwhile refuses as the first look's does, before any
    download; anything else is replaced. An fstat of the descriptor that
    fails refuses, the descriptor closed."""
    try:
        fd = store.open_read(paths.COSIGN)
    except OSError as error:
        if error.errno not in NOT_A_FILE:
            raise
        if error.errno == durable.NOT_REGULAR and stat.S_ISDIR(
            store.lstat(paths.COSIGN).st_mode
        ):
            raise Refused(IS_DIRECTORY) from None
        return NOT_A_FILE[error.errno]
    try:
        try:
            opened = store.fstat(fd)
        except OSError as error:
            raise Refused(
                f"{paths.COSIGN} {STAGES['opened']} ({reason(error)}){UNCHECKED}"
            ) from None
        faults = (
            (
                (opened.st_dev, opened.st_ino) != (found.st_dev, found.st_ino),
                "it changed as it was opened",
            ),
            (opened.st_uid != 0, "it is not root's"),
            (opened.st_nlink != 1, "it has another name too"),
            (opened.st_mode & 0o7000, "it has a setuid, setgid or sticky bit"),
            (opened.st_mode & 0o022, "its group or others may write it"),
            (not opened.st_mode & 0o100, "it is not executable"),
            (opened.st_size > COSIGN_LIMIT, f"it is larger than {COSIGN_LIMIT} bytes"),
        )
        why = next((why for fault, why in faults if fault), None)
        if why is None and sha256(store, fd) != pin:
            why = f"its sha256 is not {COSIGN}'s"
        return why
    finally:
        store.close(fd)


def sha256(store, fd):
    """The sha256 of the file open at ``fd``, read through ``store`` in
    bounded chunks (``Durable.chunks_of``: at most ``COSIGN_LIMIT``
    bytes, within ``HASH_LIMIT`` seconds, ``stop`` between them)."""
    digest = hashlib.sha256()
    for chunk in store.chunks_of(fd, COSIGN_LIMIT, HASH_LIMIT, f"hashing {COSIGN}"):
        digest.update(chunk)
    return digest.hexdigest()


def unread(error, what):
    """Words for a read of ``what`` that failed: past its bound
    (``TooLarge``), its time (``TimedOut``), or the system's reason."""
    if isinstance(error, durable.TooLarge):
        return f"{what} is larger than {error.size} bytes"
    if isinstance(error, durable.TimedOut):
        return (
            f"{what} could not be hashed within {error.limit:.0f} s (stopped "
            f"after {error.elapsed:.1f} s)"
        )
    return f"{what} could not be read ({reason(error)})"


def unwritten(error, at):
    """What a write of cosign that failed before its rename says (N-3):
    the file not as it was made for curl (``NotAsMade``); the download
    past its bound, which curl's should have stopped, or its hash past
    its time; its flush; or an ``OSError``, by the stage ``at`` names
    (``STAGES``), a link or other file at the temporary file's name
    said as such once curl had written it."""
    temp = at["temp"] or f"its temporary file in {paths.LIB_DIR}"
    if isinstance(error, durable.NotAsMade):
        why = f"{temp} is not as it was made for curl to write into: it {error.why}"
    elif isinstance(error, durable.NotFlushed):
        why = f"{temp} could not be flushed to disk ({reason(error.error)})"
    elif isinstance(error, (durable.TooLarge, durable.TimedOut)):
        why = unread(error, f"the {COSIGN} downloaded")
        if isinstance(error, durable.TooLarge):
            why += ", which curl's limit should have stopped"
    else:
        stage = at["stage"]
        if stage == "filled" and error.filename is None:
            stage = "opened"  # an fstat's, not the open's (``STAGES``)
        opened = OPENED.get(error.errno) if stage == "filled" else None
        why = f"{temp} {opened or STAGES[stage]}"
        why += "" if opened else f" ({reason(error)})"
    return (
        f"{COSIGN} could not be installed: {why}. Nothing of it was kept, and "
        f"{paths.COSIGN} is as it was. Run the installer again once that is "
        "put right."
    )


def make_lib(store, done):
    """Make ``paths.LIB_DIR``, 0755 root's, and flush it and its parent,
    if it is missing, telling ``done`` once it is made (``Refused`` if it
    cannot be looked at or made: ``/usr/local/lib`` missing, which Ubuntu
    ships, is said with the command that makes it)."""
    made = f"made {paths.LIB_DIR}"
    try:
        store.lstat(paths.LIB_DIR)
        return
    except FileNotFoundError:
        pass
    except OSError as error:
        raise Refused(
            f"{paths.LIB_DIR} could not be looked at ({reason(error)}). Put "
            "that right, then run the installer again."
        ) from None
    try:
        store.make_dir(paths.LIB_DIR, 0o755)
    except FileNotFoundError:
        parent = paths.LIB_DIR.parent
        raise Refused(
            f"{paths.LIB_DIR} could not be made: {parent} does not exist, though "
            f"Ubuntu has it. Make it (sudo mkdir -m 0755 {parent}), then run the "
            "installer again."
        ) from None
    except durable.NotFlushed as error:
        done(made)
        raise Refused(
            f"{paths.LIB_DIR} was made, but could not be flushed "
            f"({reason(error.error)}). Run the installer again."
        ) from None
    except OSError as error:
        raise Refused(
            f"{paths.LIB_DIR} could not be made ({reason(error)}). Put that "
            "right, then run the installer again."
        ) from None
    done(made)
