"""cosign: its pinned download, a release's identity and the calls that
verify a release's image.

What every product's tools share of cosign (#3216, #3526), first written
for Sync's installer (``parishkit.sync.host.release``, which keeps Sync's
own values and gives them here). What is a product's own reaches this
module as values: a ``Pinned`` (where its tool keeps cosign, cosign's
``HOME`` while it verifies, the version it pins, what a person runs again
and where to report) and a ``Signer`` (the release workflow, its OIDC
issuer, the release's tag and the product's own image).

cosign (``install``, R-OTH-5, R-DUR-23 of Sync's host-tooling spec;
HT-R-017 of the shared one) is pinned by its version and, per machine, by
the sha256 sigstore publishes for it. The one at ``layout.cosign`` is
kept only if it hashes to its pin; otherwise curl downloads it into the
temporary file ``Durable.write_by`` makes beside it, and it is hashed
against the pin before it is renamed into place.

cosign's three checks of a release's image (``verify_calls``, HT-R-017)
are the release workflows' own: its signature, then its build provenance
and SBOM attestations, each for the identity of the workflow's run of the
release's tag (``Signer.identity``). Each is run quiet, as the workflow's
``> /dev/null`` is, with its ``HOME`` under the working directory, and
through the descriptor of the cosign the run checked, not by its name.
A release asset, such as its ``release.json``, is checked against its
build-provenance bundle the same way (``verify_blob_call``), before
anything in it is read (Verification, step 3).

Pure logic over the run and durable store it is given, so all of it is
tested against the fake curl and a fake cosign.
"""

import errno
import hashlib
import re
import stat
from dataclasses import dataclass

from . import download, durable
from .output import reason, shown
from .supervise import Call

# Where a release's cosign is downloaded from: sigstore's own release.
URL = (
    "https://github.com/sigstore/cosign/releases/download/{version}/cosign-linux-{arch}"
)
# Its download's bounds: at most ``download.COSIGN_LIMIT`` bytes (256
# MiB; v3.1.6's cosign-linux-amd64 is 147,143,814 bytes, its arm64 one
# 137,823,539) within ``download.TOTAL_LIMIT``, 900 s, at which the
# asset needs about 0.16 MB/s (1.3 Mbit/s); 300 s would need about 0.49
# MB/s, which a slow parish link could miss, with no override. Each hash
# of it, of the one there and of the one downloaded, gets ``HASH_LIMIT``
# seconds.
LIMIT = download.COSIGN_LIMIT
TOTAL = download.TOTAL_LIMIT
HASH_LIMIT = 60
# The OIDC issuer of every release workflow's signature (GitHub Actions),
# the two attestations' types as the workflows verify them, and each
# check's limit (Sync's bash installer's) and grace, in seconds.
OIDC_ISSUER = "https://token.actions.githubusercontent.com"
PROVENANCE = "https://slsa.dev/provenance/v1"
SBOM = "https://spdx.dev/Document/v2.3"
VERIFY_LIMIT = 300
GRACE = 10.0
# The limit and grace of showing that a cosign starts (``start_call``),
# together well inside the self-test's own minute (``selfupdate``).
START_LIMIT = 20
START_GRACE = 5.0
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
# flush, or the rename, which ``Pinned.stage`` names with its path); and
# what the open says of a link or other file at its name then. After
# curl, the open and the fstat of what it opened (the adapter's own, and
# ``write_by``'s) both come before the check: the open's error names the
# path, as ``os.open``'s and the adapter's refusals do, and an fstat's
# names none (``unwritten``).
STAGES = {
    "made": "could not be made ready for curl",
    "filled": "could not be opened after curl wrote it",
    "opened": "could not be looked at after it was opened",
    "checking": "could not be read",
}
OPENED = {
    errno.ELOOP: "is a link now, which is never followed",
    durable.NOT_REGULAR: "is not a regular file now",
}
# What the kept-check says of a link or other file at cosign's name,
# whether its look or, should it change between them, its open finds it.
NOT_A_FILE = {
    errno.ELOOP: "it is a link",
    durable.NOT_REGULAR: "it is not a regular file",
}


class Refused(Exception):
    """cosign, or a release, could not be had or used: the message says
    why. A product's own refusals of its release may be this class too,
    so that its tool catches one class (Sync's ``release.Refused``)."""


@dataclass(frozen=True)
class Pinned:
    """One tool's cosign: ``layout`` (its product's ``layout.Layout``:
    cosign at ``cosign``, in its directory ``lib_dir``), ``home``, the
    directory of root's, 0700, under the working directory that is
    cosign's ``HOME`` while it verifies (so what cosign keeps there goes
    with it, and no file of the host's is read for it), ``version``, the
    cosign release pinned ("v3.1.6"), ``rerun``, what a person runs
    again once a failure is put right ("the installer"), and ``report``,
    where a download that does not match its pin is reported."""

    layout: object
    home: object
    version: str
    rerun: str
    report: str

    @property
    def name(self):
        """cosign as messages name it, with its version."""
        return f"cosign {self.version}"

    @property
    def path(self):
        """Where the tool keeps cosign."""
        return self.layout.cosign

    def url(self, arch):
        """Where cosign for ``arch`` (sigstore's name for it) is
        downloaded from: its pinned release's own asset."""
        return URL.format(version=self.version, arch=arch)

    @property
    def is_directory(self):
        """What the kept-check says of a directory at cosign's name,
        which no rename replaces."""
        return (
            f"{self.path} is a directory, not cosign: look at what it holds "
            f"and remove it yourself, then run {self.rerun} again."
        )

    @property
    def unchecked(self):
        """What follows a file at cosign's name the kept-check could not
        read through."""
        return (
            f", so it cannot be checked against {self.name}'s sha256. Put "
            f"that right, then run {self.rerun} again."
        )

    def stage(self, stage):
        """``STAGES``'s words for ``stage``, and the last one's, after the
        check passed (the close after the flush, or the rename), which
        names cosign's path."""
        if stage == "checked":
            return f"could not be closed or renamed to {self.path}"
        return STAGES[stage]


@dataclass(frozen=True)
class Signer:
    """What a product's releases are signed by: ``workflow``, the release
    workflow's file at its repository (the certificate's identity before
    ``@refs/tags/``), ``tag``, a release tag's prefix ("sync-v"),
    ``release``, the pattern of a whole tag (the prefix and a version),
    and ``image``, the pattern of the product's own image by its digest.
    The OIDC issuer is every workflow's (``OIDC_ISSUER``). A release is
    signed by the workflow's run of its tag, never of a branch."""

    workflow: str
    tag: str
    release: re.Pattern
    image: re.Pattern

    def identity(self, version):
        """The identity release ``version`` is signed with: the release
        workflow's run of its tag."""
        return f"{self.workflow}@refs/tags/{self.tag}{version}"

    def is_identity(self, signed_by):
        """Whether ``signed_by`` is one release's identity, never a
        branch's: the workflow at ``refs/tags/`` and a whole tag."""
        prefix = f"{self.workflow}@refs/tags/"
        return (
            isinstance(signed_by, str)
            and signed_by.startswith(prefix)
            and self.release.fullmatch(signed_by.removeprefix(prefix)) is not None
        )


def verify_calls(pinned, signer, image, signed_by, fd):
    """cosign's three checks of ``image`` for the identity ``signed_by``
    (``CHECKS``), exactly the release workflow's (R-OTH-5, HT-R-017):
    each quiet, as its ``> /dev/null``, bounded by ``VERIFY_LIMIT``, with
    ``HOME`` ``pinned.home`` alone on top of the fixed environment, and
    run through ``fd``, the descriptor of the cosign the run checked
    (``Call.program_fd``), ``argv[0]`` still ``pinned.path``.

    ``image`` must be the product's own (``signer.image``), so that cosign
    never reads it as an option (R-OTH-7), and ``signed_by`` a release's
    identity (``Signer.is_identity``), never a branch's; either refused is
    ``ValueError`` (R-REF-14). So is an ``fd`` that is not a descriptor
    (None would run cosign by its name), as ``Call`` refuses one below 3."""
    if not (isinstance(image, str) and signer.image.fullmatch(image)):
        raise ValueError(f"{shown(str(image))} is not the release's image")
    if not signer.is_identity(signed_by):
        raise ValueError(f"{shown(str(signed_by))} is not a release's identity")
    if not isinstance(fd, int):
        raise ValueError(f"cosign's descriptor {fd!r} is not a descriptor")
    named = ("--certificate-identity", signed_by)
    issued = ("--certificate-oidc-issuer", OIDC_ISSUER, image)
    home = (("HOME", str(pinned.home)),)
    return [
        Call(
            f"{what} of {image}",
            (str(pinned.path), *command, *named, *issued),
            VERIFY_LIMIT,
            GRACE,
            env=home,
            quiet=True,
            program_fd=fd,
        )
        for what, command in CHECKS
    ]


def verify_blob_call(pinned, signer, path, bundle, version, fd):
    """cosign's check of an asset of release ``version`` downloaded to
    ``path`` against its build-provenance ``bundle``, for that release's
    exact identity (``signer.identity``, built here from the version the
    caller then reads the asset as, so the two cannot differ), as the
    release workflow's "Verify as a host will" makes it (HT-R-017,
    Verification step 3): ``verify-blob-attestation`` of the provenance
    type, quiet, bounded and run as ``verify_calls``'s are.

    ``path`` and ``bundle`` must each be a file directly in the working
    directory (``pinned.layout.work_dir``), whose names the tool chose,
    so cosign never reads one as an option; ``version`` must make a
    release's identity (``Signer.is_identity``) and ``fd`` a descriptor.
    Any other is ``ValueError`` (R-REF-14)."""
    work = pinned.layout.work_dir
    for given in (path, bundle):
        # A path of the layout's own kind (a string never is), named by
        # the tool, directly in the working directory.
        if not (
            isinstance(given, type(work))
            and given.parent == work
            and given.name not in ("", ".", "..")
        ):
            raise ValueError(f"{shown(str(given))} is not in the working directory")
    signed_by = signer.identity(version) if isinstance(version, str) else None
    if not signer.is_identity(signed_by):
        raise ValueError(f"{shown(str(version))} is not a release's version")
    if not isinstance(fd, int):
        raise ValueError(f"cosign's descriptor {fd!r} is not a descriptor")
    return Call(
        f"cosign verify-blob-attestation of {path}",
        (
            str(pinned.path),
            *("verify-blob-attestation", "--bundle", str(bundle)),
            *("--type", PROVENANCE, "--certificate-identity", signed_by),
            *("--certificate-oidc-issuer", OIDC_ISSUER, str(path)),
        ),
        VERIFY_LIMIT,
        GRACE,
        env=(("HOME", str(pinned.home)),),
        quiet=True,
        program_fd=fd,
    )


def start_call(pinned, fd):
    """The installed cosign's ``version``, run through ``fd`` as
    ``verify_calls``'s are, only to show that it starts: it reaches no
    server, and is given no ``HOME``, so it has nowhere to write."""
    return Call(
        "cosign version",
        (str(pinned.path), "version"),
        START_LIMIT,
        START_GRACE,
        program_fd=fd,
    )


def hint(failed, missing):
    """What a download that the server answered with an HTTP error adds:
    for 404, ``missing`` (whether what it downloads is published); for
    403 and 429, to try again later."""
    if failed.http == "404":
        return f" {missing}"
    if failed.http in ("403", "429"):
        return " GitHub may be limiting this host's requests: try again later."
    return ""


def install(pinned, pin, run, store, say, record, done):
    """The pinned cosign at ``pinned.path`` (R-OTH-5, R-DUR-23): kept if
    the file there passes ``unkept``, which ``record`` logs; otherwise its
    directory made if missing (``make_lib``), the download said (``say``,
    with why the file there is replaced), and cosign downloaded through
    ``run``, unheld (7.2-Q10), into the temporary file ``store.write_by``
    makes in ``pinned.layout.lib_dir``, 0755 root's, hashed against
    ``pin`` (``check``) and only then renamed into place. ``pin`` is this
    machine's: sigstore's name for its architecture, and the sha256.

    ``done`` is given each change as it is made, the directory, then
    cosign once it is renamed, for what the run did; a failure after
    either still names it. Every failure is ``Refused``, in words
    (``unwritten``), and until the rename the file there is as it was.
    """
    arch, pin = pin
    url = pinned.url(arch)
    path, lib = pinned.path, pinned.layout.lib_dir
    why = unkept(pinned, store, pin)
    if why is None:
        record(f"Kept {pinned.name} at {path}: its sha256 is its pin's.")
        return
    make_lib(pinned, store, done)
    say(f"Downloading {pinned.name} to {path}{why}.")
    # How far the write got, for its words (``Pinned.stage``), and the
    # temporary file once curl is started on it.
    at = {"stage": "made", "temp": None}

    def fill(temp):
        """curl writes the download into ``temp``, in place."""
        at.update(stage="filled", temp=temp)
        download.get(pinned.layout, run, pinned.name, url, temp, LIMIT, TOTAL)

    def check(reader):
        """Refuse a download whose sha256 is not the pin."""
        at["stage"] = "checking"
        found = sha256(pinned, store, reader)
        if found != pin:
            raise Refused(
                f"The {pinned.name} downloaded from {url} does not have its "
                f"published sha256 (expected {pin}, found {found}): it was "
                f"discarded, and {path} is as it was. Something between this "
                f"host and GitHub may have changed it: run {pinned.rerun} "
                f"again, and if it happens again report it at {pinned.report}."
            )
        at["stage"] = "checked"

    try:
        # The layout's cosign, a name in each product's table of files
        # written atomically (Sync's ``paths.WRITTEN_ATOMICALLY``), so its
        # leftovers are swept by name (R-DUR-26).
        store.write_by(path, fill, check, mode=0o755)
    except durable.NotFlushed as error:
        if error.failed != lib:
            raise Refused(unwritten(pinned, error, at)) from None
        # After the rename: the new cosign is in place, not yet flushed.
        done(f"installed {pinned.name} at {path}")
        raise Refused(
            f"{pinned.name} was installed at {path}, but {lib} could not be "
            f"flushed ({reason(error.error)}), so a power cut could still "
            f"undo that. Run {pinned.rerun} again."
        ) from None
    except download.Failed as failed:
        missing = f"Is {pinned.name} still published at {url}?"
        raise Refused(f"{failed}{hint(failed, missing)} {path} is as it was.") from None
    except (OSError, durable.NotAsMade, durable.TooLarge, durable.TimedOut) as error:
        raise Refused(unwritten(pinned, error, at)) from None
    done(f"installed {pinned.name} at {path}")


def unkept(pinned, store, pin):
    """Why the file at ``pinned.path`` is not kept, as words that follow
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
    ``LIMIT``, and its sha256 the pin. A file that cannot be looked at or
    read, or read in time, or that grows past the bound as it is read,
    refuses (``Refused``)."""
    try:
        try:
            found = store.lstat(pinned.path)
        except FileNotFoundError:
            return ""
        if stat.S_ISDIR(found.st_mode):
            raise Refused(pinned.is_directory)
        if stat.S_ISLNK(found.st_mode):
            why = NOT_A_FILE[errno.ELOOP]
        elif not stat.S_ISREG(found.st_mode):
            why = NOT_A_FILE[durable.NOT_REGULAR]
        else:
            why = opened_unkept(pinned, store, found, pin)
    except (OSError, durable.TooLarge, durable.TimedOut) as error:
        raise Refused(f"{unread(error, pinned.path)}{pinned.unchecked}") from None
    return None if why is None else f", in place of what is there: {why}"


def opened_unkept(pinned, store, found, pin):
    """``unkept``'s look at the regular file ``lstat`` described as
    ``found``, through its descriptor: why it is not kept, or None. An
    open that finds no regular file looks again, since the open of a
    directory, no link followed, also says ``NOT_REGULAR``: a directory
    put there meanwhile refuses as the first look's does, before any
    download; anything else is replaced. An fstat of the descriptor that
    fails refuses, the descriptor closed."""
    try:
        fd = store.open_read(pinned.path)
    except OSError as error:
        if error.errno not in NOT_A_FILE:
            raise
        if error.errno == durable.NOT_REGULAR and stat.S_ISDIR(
            store.lstat(pinned.path).st_mode
        ):
            raise Refused(pinned.is_directory) from None
        return NOT_A_FILE[error.errno]
    try:
        return fault(pinned, store, fd, found, pin)
    finally:
        store.close(fd)


def fault(pinned, store, fd, found, pin):
    """Why the cosign open at ``fd``, which ``lstat`` described as
    ``found``, is not the one to keep and run, or None: it passes
    ``unsafe``, and its sha256 is the pin. A hash that cannot be read, or
    read in time, raises as ``sha256`` does."""
    why = unsafe(pinned, store, fd, found)
    if why is None and sha256(pinned, store, fd) != pin:
        why = not_its_pin(pinned)
    return why


def not_its_pin(pinned):
    """What is wrong with a cosign whose sha256 is not its pin."""
    return f"its sha256 is not {pinned.name}'s"


def unsafe(pinned, store, fd, found):
    """Why root may not run the cosign open at ``fd``, which ``lstat``
    described as ``found``, whatever its sha256, or None: the same file
    (device and inode), root's, with one name, no setuid, setgid or
    sticky bit, writable by neither its group nor others, executable by
    its owner, within ``LIMIT``. An fstat of the descriptor that fails
    refuses (``Refused``)."""
    try:
        opened = store.fstat(fd)
    except OSError as error:
        raise Refused(
            f"{pinned.path} {STAGES['opened']} ({reason(error)}){pinned.unchecked}"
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
        (opened.st_size > LIMIT, f"it is larger than {LIMIT} bytes"),
    )
    return next((why for fault, why in faults if fault), None)


def kept(pinned, store, pin):
    """The kept cosign, open, to run each check through
    (``Call.program_fd``): ``installed``, and its sha256 ``pin``, this
    machine's, as ``install``'s. The caller closes the descriptor.
    Anything else, a file gone or changed since ``install`` kept or wrote
    it included, is ``Refused``, naming what a person runs again, and
    nothing is left open."""
    fd, is_pin = installed(pinned, store, pin)
    if not is_pin:
        store.close(fd)
        raise Refused(cannot_run(pinned, not_its_pin(pinned)))
    return fd


def cannot_run(pinned, why):
    """The refusal of a cosign that may not be run, for ``why``."""
    return f"{pinned.path} cannot be run: {why}. {again(pinned)}"


def again(pinned):
    """What a person runs to have cosign downloaded anew."""
    return f"Run {pinned.rerun} again, which downloads it anew."


def installed(pinned, store, pin):
    """The cosign at ``pinned.path``, open, and whether its sha256 is
    ``pin``: looked at and opened with no link followed, and held, through
    that descriptor, to ``unsafe``, so what runs through it is the file
    this read, whatever its name holds by then. One of another version is
    no failure here: a new updater that moves the pin meets the old one's
    (HT-R-049). The caller closes the descriptor; anything else is
    ``Refused``, and nothing is left open."""
    path = pinned.path
    try:
        found = store.lstat(path)
        if not stat.S_ISREG(found.st_mode):
            raise Refused(f"{path} is not a regular file now. {again(pinned)}")
        fd = store.open_read(path)
    except OSError as error:
        raise Refused(
            f"{path} could not be opened ({reason(error)}). {again(pinned)}"
        ) from None
    try:
        why = unsafe(pinned, store, fd, found)
        is_pin = why is None and sha256(pinned, store, fd) == pin
    except (OSError, durable.TooLarge, durable.TimedOut) as error:
        store.close(fd)
        raise Refused(f"{unread(error, path)}{pinned.unchecked}") from None
    except BaseException:
        store.close(fd)
        raise
    if why is not None:
        store.close(fd)
        raise Refused(cannot_run(pinned, why))
    return fd, is_pin


def sha256(pinned, store, fd):
    """The sha256 of the file open at ``fd``, read through ``store`` in
    bounded chunks (``Durable.chunks_of``: at most ``LIMIT`` bytes,
    within ``HASH_LIMIT`` seconds, ``stop`` between them)."""
    digest = hashlib.sha256()
    for chunk in store.chunks_of(fd, LIMIT, HASH_LIMIT, f"hashing {pinned.name}"):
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


def unwritten(pinned, error, at):
    """What a write of cosign that failed before its rename says (N-3):
    the file not as it was made for curl (``NotAsMade``); the download
    past its bound, which curl's should have stopped, or its hash past
    its time; its flush; or an ``OSError``, by the stage ``at`` names
    (``Pinned.stage``), a link or other file at the temporary file's
    name said as such once curl had written it."""
    temp = at["temp"] or f"its temporary file in {pinned.layout.lib_dir}"
    if isinstance(error, durable.NotAsMade):
        why = f"{temp} is not as it was made for curl to write into: it {error.why}"
    elif isinstance(error, durable.NotFlushed):
        why = f"{temp} could not be flushed to disk ({reason(error.error)})"
    elif isinstance(error, (durable.TooLarge, durable.TimedOut)):
        why = unread(error, f"the {pinned.name} downloaded")
        if isinstance(error, durable.TooLarge):
            why += ", which curl's limit should have stopped"
    else:
        stage = at["stage"]
        if stage == "filled" and error.filename is None:
            stage = "opened"  # an fstat's, not the open's (``STAGES``)
        opened = OPENED.get(error.errno) if stage == "filled" else None
        why = f"{temp} {opened or pinned.stage(stage)}"
        why += "" if opened else f" ({reason(error)})"
    return (
        f"{pinned.name} could not be installed: {why}. Nothing of it was kept, "
        f"and {pinned.path} is as it was. Run {pinned.rerun} again once that "
        "is put right."
    )


def make_lib(pinned, store, done):
    """Make ``pinned.layout.lib_dir``, 0755 root's, and flush it and its
    parent, if it is missing, telling ``done`` once it is made
    (``Refused`` if it cannot be looked at or made: ``/usr/local/lib``
    missing, which Ubuntu ships, is said with the command that makes
    it)."""
    lib, again = pinned.layout.lib_dir, f"run {pinned.rerun} again"
    made = f"made {lib}"
    try:
        store.lstat(lib)
        return
    except FileNotFoundError:
        pass
    except OSError as error:
        raise Refused(
            f"{lib} could not be looked at ({reason(error)}). Put that right, "
            f"then {again}."
        ) from None
    try:
        store.make_dir(lib, 0o755)
    except FileNotFoundError:
        parent = lib.parent
        raise Refused(
            f"{lib} could not be made: {parent} does not exist, though Ubuntu "
            f"has it. Make it (sudo mkdir -m 0755 {parent}), then {again}."
        ) from None
    except durable.NotFlushed as error:
        done(made)
        raise Refused(
            f"{lib} was made, but could not be flushed ({reason(error.error)}). "
            f"Run {pinned.rerun} again."
        ) from None
    except OSError as error:
        raise Refused(
            f"{lib} could not be made ({reason(error)}). Put that right, then {again}."
        ) from None
    done(made)
