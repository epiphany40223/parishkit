"""cosign, every product's (tier L, #3526): its pinned download and
kept-check, a release's identity, the three calls that verify a
release's image and the one that checks a release asset against its
bundle, given a product's ``Pinned`` and ``Signer``.

Each runs here with a product that is not Sync (``neutral.EXAMPLE``), so
a test that passes only on Sync's paths, words or workflow fails. They
hold every failure of the install and its words (why a cosign is
replaced, each step of its write, a stop, a power cut), so no product's
own tests need to.
Nothing here starts a program: the guard holds every test to that.
"""

import errno
import hashlib
import os
import re
import signal
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import cosign, download, durable
from parishkit.hosttools.layout import CURL
from parishkit.hosttools.supervise import Call, Interrupted

from .fakecurl import Download, scripted
from .fakefs import PowerCut
from .fakehost import FakeHost
from .fakeprogram import Outcome
from .neutral import EXAMPLE

COSIGN, LIB = EXAMPLE.cosign, EXAMPLE.lib_dir
# cosign's temporary file with a fake host's first token.
TEMP = LIB / ".cosign.0000000000000001.tmp"
OLD = b"\x7fELF an older cosign"
BINARY = b"\x7fELF an example's cosign"
PIN = ("amd64", hashlib.sha256(BINARY).hexdigest())
PINNED = cosign.Pinned(
    layout=EXAMPLE,
    home=EXAMPLE.work_dir / "home",
    version="v3.1.6",
    rerun="the updater",
    report="https://github.com/epiphany40223/parishkit/issues",
)
URL = "https://github.com/sigstore/cosign/releases/download/v3.1.6/cosign-linux-amd64"
WORKFLOW = "https://github.com/epiphany40223/parishkit/.github/workflows/release.yml"
SIGNER = cosign.Signer(
    workflow=WORKFLOW,
    tag="example-v",
    release=re.compile(
        r"example-v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})"
    ),
    image=re.compile(r"ghcr\.io/epiphany40223/parishkit/example@sha256:[0-9a-f]{64}"),
)
IMAGE = "ghcr.io/epiphany40223/parishkit/example@sha256:" + "c" * 64
WHO = f"{WORKFLOW}@refs/tags/example-v1.2.3"


def installed(host, pin=PIN, stop=None):
    """``cosign.install`` on ``host`` with ``pin``, ``stop`` asked between
    a hash's chunks: what it said, logged and did, and what it refused
    with (None), or the ``Interrupted`` that ended it."""
    said, logged, done = [], [], []
    try:
        cosign.install(
            PINNED,
            pin,
            host.run,
            host.durable(stop),
            said.append,
            logged.append,
            done.append,
        )
    except cosign.Refused as refusal:
        return said, logged, done, str(refusal)
    except Interrupted as stopped:
        return said, logged, done, stopped
    return said, logged, done, None


def test_the_identity_is_the_workflow_at_the_releases_tag():
    assert SIGNER.identity("1.2.3") == WHO
    assert SIGNER.is_identity(WHO)
    for other in (
        f"{WORKFLOW}@refs/heads/main",
        f"{WORKFLOW}@refs/tags/sync-v1.2.3",
        f"{WORKFLOW}@refs/tags/example-v1.2",
        f"{WORKFLOW}@refs/tags/example-v1.2.3 ",
        WHO.replace("release.yml", "sync-release.yml"),
        WHO.replace("epiphany40223/parishkit", "someone/parishkit"),
        None,
    ):
        assert not SIGNER.is_identity(other), other


def test_the_three_checks_are_the_workflows_own_through_cosigns_descriptor():
    calls = cosign.verify_calls(PINNED, SIGNER, IMAGE, WHO, 7)
    rest = ("--certificate-identity", WHO)
    rest += ("--certificate-oidc-issuer", "https://token.actions.githubusercontent.com")
    rest += (IMAGE,)
    program = "/usr/local/lib/parishkit-example/cosign"
    attest = ("verify-attestation", "--type")
    assert [call.argv for call in calls] == [
        (program, "verify", *rest),
        (program, *attest, "https://slsa.dev/provenance/v1", *rest),
        (program, *attest, "https://spdx.dev/Document/v2.3", *rest),
    ]
    home = (("HOME", "/run/parishkit-example-update/home"),)
    for call in calls:
        assert isinstance(call, Call)
        assert (call.limit, call.grace, call.env) == (300, 10.0, home)
        assert call.quiet and call.program_fd == 7


@pytest.mark.parametrize(
    ("image", "signed_by", "fd"),
    [
        ("ghcr.io/epiphany40223/parishkit-sync@sha256:" + "c" * 64, WHO, 7),
        ("ghcr.io/epiphany40223/parishkit/example:1.2.3", WHO, 7),
        ("--output-file=/x", WHO, 7),
        (IMAGE, f"{WORKFLOW}@refs/heads/main", 7),
        (IMAGE, f"{WORKFLOW}@refs/tags/sync-v1.2.3", 7),
        (IMAGE, WHO, None),
        (IMAGE, WHO, "7"),
    ],
)
def test_the_checks_refuse_another_image_identity_or_no_descriptor(
    image, signed_by, fd
):
    with pytest.raises(ValueError):
        cosign.verify_calls(PINNED, SIGNER, image, signed_by, fd)


def test_a_cosign_that_hashes_to_its_pin_is_kept_at_the_layouts_place():
    host = FakeHost()
    host.plant(EXAMPLE.cosign, BINARY, mode=0o755)
    said, logged, done, refused = installed(host)
    assert (said, done, refused) == ([], [], None)
    assert logged == [
        "Kept cosign v3.1.6 at /usr/local/lib/parishkit-example/cosign: its "
        "sha256 is its pin's."
    ]
    assert host.curl.calls == []


def test_a_missing_cosign_is_downloaded_into_the_layouts_directory():
    host = FakeHost()
    host.plant_dir(EXAMPLE.lib_dir.parent)
    host.curl.defaults[URL] = scripted(body=BINARY)
    said, _, done, refused = installed(host)
    assert refused is None
    assert said == [f"Downloading cosign v3.1.6 to {EXAMPLE.cosign}."]
    assert done == [
        f"made {EXAMPLE.lib_dir}",
        f"installed cosign v3.1.6 at {EXAMPLE.cosign}",
    ]
    assert host.read(EXAMPLE.cosign) == BINARY
    assert host.stat(EXAMPLE.cosign) == ("file", 0o755, 0, 0)
    assert host.names(EXAMPLE.lib_dir) == ["cosign"]


def test_a_download_that_is_not_its_pin_is_discarded_in_the_tools_words():
    host = FakeHost()
    host.plant_dir(EXAMPLE.lib_dir)
    host.curl.defaults[URL] = scripted(body=b"\x7fELF something else")
    refused = installed(host)[3]
    assert refused.startswith(f"The cosign v3.1.6 downloaded from {URL} does not ")
    assert refused.endswith(
        f"{EXAMPLE.cosign} is as it was. Something between this host and "
        "GitHub may have changed it: run the updater again, and if it happens "
        "again report it at https://github.com/epiphany40223/parishkit/issues."
    )
    assert host.names(EXAMPLE.lib_dir) == []


def test_a_directory_at_cosigns_name_refuses_in_the_tools_words():
    host = FakeHost()
    host.plant_dir(EXAMPLE.cosign)
    assert installed(host)[3] == (
        f"{EXAMPLE.cosign} is a directory, not cosign: look at what it holds "
        "and remove it yourself, then run the updater again."
    )


# Every way the install ends, in words: why a cosign there is replaced,
# each step of the write that can fail, a stop and a power cut. Until the
# rename, what was at cosign's name is as it was.

DOWNLOADING = f"Downloading cosign v3.1.6 to {COSIGN}"
INSTALLED = f"installed cosign v3.1.6 at {COSIGN}"
# A rename's EINVAL, which is NOT_REGULAR's number too: never said as a
# FIFO at the temporary file's name. The system's own words differ.
INVALID = os.strerror(errno.EINVAL)


def host_with(content=None):
    """A fake host with cosign's directory, its download, and a cosign of
    ``content``, root's 0755 (None: none)."""
    host = FakeHost()
    host.plant_dir(LIB)
    host.curl.defaults[URL] = scripted(body=BINARY)
    if content is not None:
        host.plant(COSIGN, content, mode=0o755)
    return host


def unplant(host, path):
    """Remove what is at ``path`` from the fake host, on its disk too."""
    parent = host._lookup(path.parent)
    del parent.entries[path.name]
    parent.disk.pop(path.name, None)


def failing(host, primitive, number, when=lambda *arguments: True):
    """Make ``primitive`` fail with ``number`` when ``when`` says so, as
    the system would: naming the path it was given (an open's), none for
    a descriptor (an fstat's)."""
    real = getattr(host, primitive)

    def fail(*arguments):
        """Fail if ``when`` says so, else do as the primitive does."""
        if when(*arguments):
            path = arguments[0] if isinstance(arguments[0], PurePosixPath) else None
            raise OSError(number, os.strerror(number), path and str(path))
        return real(*arguments)

    setattr(host, primitive, fail)


def before_open(host, change, path=COSIGN):
    """Make ``change(host)`` happen just before ``path`` is opened."""
    real = host.fs_open_read

    def opening(opened):
        """Change the host first if ``opened`` is ``path``, then open it."""
        if opened == path:
            change(host)
        return real(opened)

    host.fs_open_read = opening


def not_installed(why):
    """The refusal of a write that failed before its rename."""
    return (
        f"cosign v3.1.6 could not be installed: {why}. Nothing of it was kept, "
        f"and {COSIGN} is as it was. Run the updater again once that is put right."
    )


def unchecked(why):
    """The refusal of a cosign there that could not be read through."""
    return (
        f"{COSIGN} {why}, so it cannot be checked against cosign v3.1.6's "
        "sha256. Put that right, then run the updater again."
    )


def test_a_download_is_checked_then_renamed_and_its_directory_flushed():
    host = host_with()
    assert installed(host)[2:] == ([INSTALLED], None)
    assert durable.leftover_of(TEMP.name) == "cosign"
    # One unheld call of curl, writing into the temporary file.
    assert [call.locks for call in host.calls] == [()]
    assert host.curl.calls[0][-2:] == (str(TEMP), URL)
    assert [op for op in host.operations if "cosign" in str(op[1:])] == [
        ("fs_lstat", COSIGN),
        ("fs_create", TEMP, 0o755, 0, 0),
        ("fs_open_read", TEMP),
        ("fs_rename", TEMP, COSIGN),
    ]
    names = [op[0] for op in host.operations]
    assert names[-4:] == ["fs_fsync", "fs_close", "fs_rename", "fs_flush"]
    assert host.operations[-1] == ("fs_flush", LIB) and not host._handles


def test_cosigns_directory_is_made_0755_and_flushed_with_its_parent():
    host = host_with()
    unplant(host, LIB)
    assert installed(host)[2:] == ([f"made {LIB}", INSTALLED], None)
    assert host.stat(LIB) == ("dir", 0o755, 0, 0)
    flushes = [op[1] for op in host.operations if op[0] == "fs_flush"]
    assert flushes == [LIB, LIB.parent, LIB]


def put(host, how):
    """Put at cosign's name what ``how`` names, in place of its pin's."""
    node = host._lookup(COSIGN)
    if how == "link":
        unplant(host, COSIGN)
        host.plant_link(COSIGN, "/etc/shadow")
    elif how == "fifo":
        unplant(host, COSIGN)
        host.plant_fifo(COSIGN, mode=0o755)
    elif how == "another name":
        host._lookup(LIB).entries["other"] = node
    elif how == "too large":
        node.size = cosign.LIMIT + 1
    elif how == "another hash":
        node.content = node.synced = OLD
    else:
        setattr(node, *how)


@pytest.mark.parametrize(
    ("how", "why"),
    [
        ("another hash", "its sha256 is not cosign v3.1.6's"),
        ("link", "it is a link"),
        ("fifo", "it is not a regular file"),
        (("uid", 1000), "it is not root's"),
        ("another name", "it has another name too"),
        (("mode", 0o775), "its group or others may write it"),
        (("mode", 0o757), "its group or others may write it"),
        (("mode", 0o644), "it is not executable"),
        (("mode", 0o4755), "it has a setuid, setgid or sticky bit"),
        (("mode", 0o2755), "it has a setuid, setgid or sticky bit"),
        (("mode", 0o1755), "it has a setuid, setgid or sticky bit"),
        ("too large", f"it is larger than {256 << 20} bytes"),
    ],
)
def test_a_cosign_that_is_not_kept_is_replaced_saying_why(how, why):
    host = host_with(BINARY)
    put(host, how)
    said, _, done, refused = installed(host)
    assert said == [f"{DOWNLOADING}, in place of what is there: {why}."]
    assert (done, refused) == ([INSTALLED], None)
    assert host.read(COSIGN) == BINARY
    assert host.stat(COSIGN) == ("file", 0o755, 0, 0)
    if how == "another name":
        assert host.read(LIB / "other") == BINARY
    # What the look found no regular file is never opened, and only a file
    # that passes every other check is hashed, through its own descriptor.
    ops = host.operations
    at = [i for i, op in enumerate(ops) if op == ("fs_open_read", COSIGN)]
    assert bool(at) == (how not in ("link", "fifo"))
    hashed = at and ("fs_read", ops[at[0] + 1][1]) in [op[:2] for op in ops]
    assert bool(hashed) == (how == "another hash")


def test_a_0700_cosign_at_its_bound_with_its_pins_hash_is_kept():
    host = host_with(BINARY)
    host._lookup(COSIGN).mode = 0o700
    host._lookup(COSIGN).size = cosign.LIMIT  # as lstat says
    assert installed(host)[3] is None and host.curl.calls == []


def failed_open(number):
    """A change that makes cosign's open fail with ``number``."""

    def fail(host):
        """Fail as the open would."""
        raise OSError(number, os.strerror(number))

    return fail


@pytest.mark.parametrize(
    ("change", "why"),
    [
        # Another file at the name (only root could).
        (lambda h: h.plant(COSIGN, BINARY, mode=0o755), "it changed as it was opened"),
        # The same file, another's once open: the open's fields decide.
        (lambda h: setattr(h._lookup(COSIGN), "uid", 1000), "it is not root's"),
        # A link or other file by the open (ELOOP, EINVAL): replaced, as
        # one the look found would be, never refused.
        (failed_open(errno.ELOOP), "it is a link"),
        (failed_open(durable.NOT_REGULAR), "it is not a regular file"),
    ],
)
def test_a_cosign_that_changed_as_it_was_opened_is_replaced(change, why):
    host = host_with(BINARY)
    before_open(host, change)
    said, _, done, _ = installed(host)
    assert said == [f"{DOWNLOADING}, in place of what is there: {why}."]
    assert done == [INSTALLED] and not host._handles


def test_a_directory_put_there_by_the_open_refuses_before_any_download():
    # The open of a directory, no link followed, says NOT_REGULAR too:
    # looked at again, it refuses as the first look does.
    host = host_with(BINARY)

    def swap(host):
        """Put a directory at cosign's name (only root could)."""
        unplant(host, COSIGN)
        host.plant(COSIGN / "theirs", b"kept")

    before_open(host, swap)
    assert installed(host) == ([], [], [], PINNED.is_directory)
    assert host.curl.calls == [] and not host._handles
    assert host.read(COSIGN / "theirs") == b"kept"


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (
            scripted(22, code=b"404"),
            f" Is cosign v3.1.6 still published at {URL}? {COSIGN} is",
        ),
        (scripted(22, code=b"403"), " requests: try again later. "),
        (scripted(22, code=b"429"), " requests: try again later. "),
        (scripted(6, b"curl: (6) Could not resolve host\n", b"000"), "resolve"),
        (scripted(60, b"curl: (60) SSL certificate problem\n", b"000"), "(TLS)"),
        (scripted(63, code=b"200", body=b"part"), f"larger than {256 << 20} bytes"),
        (scripted(28, code=b"000"), "(900 s in all, 10 s to connect)"),
        (Download(Outcome(timed_out=True)), "did not finish within its limit"),
    ],
)
def test_a_failed_download_ends_in_its_words_the_old_cosign_kept(answer, why):
    host = host_with(OLD)
    host.curl.defaults[URL] = answer
    _, _, done, refused = installed(host)
    assert refused.startswith(f"Could not download cosign v3.1.6 from {URL}: ")
    assert why in refused and refused.endswith(f" {COSIGN} is as it was.")
    # Only an answer that may mean too many requests is said as one.
    assert ("try again later" in refused) == ("try again later" in why)
    assert done == [] and host.read(COSIGN) == OLD
    assert host.names(LIB) == ["cosign"] and not host._handles


def test_a_curl_that_did_not_write_in_place_is_refused():
    host = host_with()
    host.curl.defaults[URL] = scripted(body=BINARY, fresh=True)
    assert installed(host)[3] == not_installed(
        f"{TEMP} is not as it was made for curl to write into: it is not the "
        "file made for it (another program replaced it)"
    )
    assert host.stat(COSIGN) is None


@pytest.mark.parametrize("when", ["curl", "kept", "downloaded"])
def test_a_stop_leaves_cosign_as_it_was_and_names_what_was_done(when):
    # R-PROC-2: at curl's call, or between the chunks of a hash, of the
    # cosign there or of the one downloaded.
    host = host_with(OLD if when == "kept" else None)
    if when != "kept":
        unplant(host, LIB)
    signalled = []

    def stop():
        """The supervisor's check: stop the run once a signal came."""
        if signalled:
            raise Interrupted(signal.SIGTERM)

    if when == "curl":
        host.curl.defaults[URL] = scripted(raises=Interrupted(signal.SIGTERM))
    else:
        path = COSIGN if when == "kept" else TEMP
        before_open(host, lambda host: signalled.append(True), path)
    said, _, done, stopped = installed(host, stop=stop)
    assert isinstance(stopped, Interrupted) and stopped.signum == signal.SIGTERM
    # The directory made before it is still named.
    assert done == ([] if when == "kept" else [f"made {LIB}"])
    assert said == ([] if when == "kept" else [f"{DOWNLOADING}."])
    assert host.read(COSIGN) == (OLD if when == "kept" else None)
    assert host.names(LIB) == (["cosign"] if when == "kept" else [])
    assert not host._handles


@pytest.mark.parametrize("existing", [True, False])
def test_a_hash_past_its_time_is_refused(existing):
    host = host_with(BINARY if existing else None)
    host.clock.step = 61.0
    refused = installed(host)[3]
    late = "could not be hashed within 60 s (stopped after 61.0 s)"
    if existing:
        assert refused == unchecked(late)
    else:
        assert refused == not_installed(f"the cosign v3.1.6 downloaded {late}")
    assert host.read(COSIGN) == (BINARY if existing else None)
    assert host.names(LIB) == (["cosign"] if existing else [])
    assert not host._handles


def test_a_failed_flush_of_its_directory_after_the_rename_names_it_installed():
    host = host_with()
    failing(host, "fs_flush", errno.EIO, lambda path: path == LIB)
    _, _, done, refused = installed(host)
    assert done == [INSTALLED] and host.read(COSIGN) == BINARY
    assert refused == (
        f"cosign v3.1.6 was installed at {COSIGN}, but {LIB} could not be "
        "flushed (Input/output error), so a power cut could still undo that. "
        "Run the updater again."
    )


@pytest.mark.parametrize(
    ("primitive", "number", "why"),
    [
        (
            "fs_mkdir",
            errno.ENOENT,
            f"could not be made: {LIB.parent} does not exist, though Ubuntu has "
            f"it. Make it (sudo mkdir -m 0755 {LIB.parent}), then run the "
            "updater again.",
        ),
        (
            "fs_mkdir",
            errno.EEXIST,
            "could not be made (File exists). Put that right, then run the "
            "updater again.",
        ),
        (
            "fs_flush",
            errno.EIO,
            "was made, but could not be flushed (Input/output error). Run the "
            "updater again.",
        ),
        (
            "fs_lstat",
            errno.EIO,
            "could not be looked at (Input/output error). Put that right, then "
            "run the updater again.",
        ),
    ],
)
def test_cosigns_directory_that_cannot_be_made_or_flushed_is_said(
    primitive, number, why
):
    host = host_with()
    unplant(host, LIB)
    failing(host, primitive, number, lambda path, *rest: path == LIB)
    # Before any download is said, and what was made is still named.
    made = [f"made {LIB}"] if primitive == "fs_flush" else []
    assert installed(host) == ([], [], made, f"{LIB} {why}")
    assert host.curl.calls == [] and host.stat(COSIGN) is None


def turned(kind):
    """A set-up: curl writes the download in place, then ``kind`` (a link
    or a FIFO) is at the temporary file's name, as only root could put it."""

    def set_up(host, monkeypatch):
        """Give ``host`` that curl."""

        def run(argv, call):
            """Answer curl's call, then put ``kind`` there."""
            ended = host.curl(argv, call)
            unplant(host, TEMP)
            if kind == "link":
                host.plant_link(TEMP, "/etc")
            else:
                host.plant_fifo(TEMP)
            return ended

        host.programs[str(CURL)] = run

    return set_up


def fails(primitive, number):
    """A set-up: ``primitive`` always fails with ``number``."""
    return lambda host, monkeypatch: failing(host, primitive, number)


def close_fails_after_flush(host, monkeypatch):
    """A set-up: the close after a flush reports EIO, its descriptor
    released all the same, as Linux's close does."""
    real = host.fs_close

    def close(fd):
        """Close ``fd``, then fail if it came right after a flush."""
        flushed = host.operations[-1][0] == "fs_fsync"
        real(fd)
        if flushed:
            raise OSError(errno.EIO, os.strerror(errno.EIO))

    host.fs_close = close


@pytest.mark.parametrize(
    ("set_up", "why"),
    [
        (
            fails("fs_create", errno.ENOSPC),
            f"its temporary file in {LIB} could not be made ready for curl (No "
            "space left on device)",
        ),
        (
            # Made, then its fstat failed: discarded, never filled.
            fails("fs_fstat", errno.EIO),
            f"its temporary file in {LIB} could not be made ready for curl "
            "(Input/output error)",
        ),
        (turned("link"), f"{TEMP} is a link now, which is never followed"),
        (turned("fifo"), f"{TEMP} is not a regular file now"),
        (
            fails("fs_open_read", errno.EIO),
            f"{TEMP} could not be opened after curl wrote it (Input/output error)",
        ),
        (
            fails("fs_read", errno.EIO),
            f"{TEMP} could not be read (Input/output error)",
        ),
        (
            fails("fs_fsync", errno.EIO),
            f"{TEMP} could not be flushed to disk (Input/output error)",
        ),
        (
            # The close after the flush: the rename is never tried.
            close_fails_after_flush,
            f"{TEMP} could not be closed or renamed to {COSIGN} (Input/output error)",
        ),
        (
            fails("fs_rename", errno.EINVAL),
            f"{TEMP} could not be closed or renamed to {COSIGN} ({INVALID})",
        ),
        (
            lambda host, patch: patch.setattr(cosign, "LIMIT", len(BINARY) - 1),
            f"the cosign v3.1.6 downloaded is larger than {len(BINARY) - 1} "
            "bytes, which curl's limit should have stopped",
        ),
    ],
    ids=[
        *("create", "fstat", "link", "fifo", "open", "read", "flush", "close"),
        *("rename", "too-large"),
    ],
)
def test_every_failure_of_the_write_is_said_and_leaves_nothing(
    monkeypatch, set_up, why
):
    host = host_with()
    set_up(host, monkeypatch)
    said, _, done, refused = installed(host)
    assert said == [f"{DOWNLOADING}."] and done == []
    assert refused == not_installed(why)
    assert host.names(LIB) == [] and not host._handles


def test_a_cosign_that_grows_past_its_bound_as_it_is_hashed_refuses(monkeypatch):
    # Within the bound by its fstat, past it by what is read: refused,
    # never kept nor replaced (only root could be writing it).
    host = host_with(BINARY)
    monkeypatch.setattr(cosign, "LIMIT", 10)
    host._lookup(COSIGN).size = 10
    assert installed(host)[3] == unchecked("is larger than 10 bytes")
    assert host.read(COSIGN) == BINARY and not host._handles


def failing_fstat_of(host, path, number):
    """Fail the fstat of the descriptor that the open of ``path`` gave,
    and only it, with ``number``."""
    real, given = host.fs_open_read, []

    def opening(opened):
        """Open ``opened``, keeping its descriptor if it is the one."""
        fd = real(opened)
        if opened == path:
            given.append(fd)
        return fd

    host.fs_open_read = opening
    failing(host, "fs_fstat", number, lambda fd: fd in given)


def test_a_cosign_whose_fstat_fails_is_refused_and_closed():
    host = host_with(BINARY)
    failing_fstat_of(host, COSIGN, errno.EIO)
    assert installed(host)[3] == unchecked(
        "could not be looked at after it was opened (Input/output error)"
    )
    assert host.read(COSIGN) == BINARY and not host._handles


@pytest.mark.parametrize("number", [errno.EIO, errno.ELOOP])
def test_the_fstat_of_the_download_once_opened_is_said_as_such(number):
    # Never as the open's link or other file, whatever its number.
    host = host_with()
    failing_fstat_of(host, TEMP, number)
    assert installed(host)[3] == not_installed(
        f"{TEMP} could not be looked at after it was opened ({os.strerror(number)})"
    )
    assert host.names(LIB) == [] and not host._handles


def test_an_unreadable_cosign_refuses_naming_it():
    host = host_with(OLD)
    failing(host, "fs_open_read", errno.EIO)
    assert installed(host)[3] == unchecked("could not be read (Input/output error)")
    assert host.curl.calls == [] and host.read(COSIGN) == OLD


@pytest.mark.parametrize("old", [OLD, None])
def test_a_power_cut_anywhere_leaves_cosign_whole_and_the_next_run_pins_it(old):
    # R-DUR-1 and R-DUR-23 across the whole step: every state a reboot
    # finds has the old cosign (or none) or the new one, whole and 0755,
    # and at most one leftover, which its name lets the next run sweep.
    host = host_with(old)
    assert installed(host)[3] is None
    seen, swept = set(), 0
    for index in range(len(host.operations)):
        host = host_with(old)
        host.cut_at = index
        with pytest.raises(PowerCut):
            installed(host)
        for rebooted in host.reboots():
            content = rebooted.read(COSIGN)
            assert content in (old, BINARY), index
            if content == BINARY:
                assert rebooted.stat(COSIGN) == ("file", 0o755, 0, 0), index
            seen.add(content)
            left = [name for name in rebooted.names(LIB) if name != "cosign"]
            assert len(left) <= 1, index
            if not left:
                continue
            swept += 1
            assert durable.leftover_of(left[0]) == "cosign"
            assert rebooted.durable().remove_leftover(LIB / left[0])
            rebooted.curl.defaults[URL] = scripted(body=BINARY)
            assert installed(rebooted)[3] is None
            assert rebooted.read(COSIGN) == BINARY
            assert rebooted.names(LIB) == ["cosign"]
    assert seen == {old, BINARY} and swept


def test_its_bounds_are_the_downloads_own_and_a_minute_for_each_hash():
    assert cosign.TOTAL == download.TOTAL_LIMIT == 900
    assert cosign.LIMIT == download.COSIGN_LIMIT == 256 << 20
    assert cosign.HASH_LIMIT == 60


# cosign's check of a release asset against its bundle (#3526).

ASSET = EXAMPLE.work_dir / "release.json"
BUNDLE = EXAMPLE.work_dir / "release.json.sigstore.json"


def test_an_assets_check_is_the_release_workflows_own():
    call = cosign.verify_blob_call(PINNED, SIGNER, ASSET, BUNDLE, "1.2.3", 9)
    assert call.argv == (
        "/usr/local/lib/parishkit-example/cosign",
        *("verify-blob-attestation", "--bundle", str(BUNDLE)),
        *("--type", "https://slsa.dev/provenance/v1"),
        *("--certificate-identity", WHO),
        *("--certificate-oidc-issuer", "https://token.actions.githubusercontent.com"),
        str(ASSET),
    )
    home = (("HOME", "/run/parishkit-example-update/home"),)
    assert (call.limit, call.grace, call.env) == (300, 10.0, home)
    assert call.quiet and call.program_fd == 9


@pytest.mark.parametrize(
    ("path", "bundle", "version", "fd"),
    [
        ("--output=x", BUNDLE, "1.2.3", 9),
        (ASSET, "release.json.sigstore.json", "1.2.3", 9),
        (EXAMPLE.work_dir, BUNDLE, "1.2.3", 9),
        (EXAMPLE.work_dir / "a" / "release.json", BUNDLE, "1.2.3", 9),
        (ASSET, str(BUNDLE), "1.2.3", 9),
        (ASSET, EXAMPLE.work_dir / "..", "1.2.3", 9),
        (ASSET, PurePosixPath(f"{EXAMPLE.work_dir}x") / "b", "1.2.3", 9),
        # The identity is built from the version, so only a version that
        # is not a whole one can make it wrong.
        (ASSET, BUNDLE, "1.2", 9),
        (ASSET, BUNDLE, "01.2.3", 9),
        (ASSET, BUNDLE, "1.2.3-rc1", 9),
        (ASSET, BUNDLE, "1.2.3\n", 9),
        (ASSET, BUNDLE, "\u0661.2.3", 9),
        (ASSET, BUNDLE, None, 9),
        (ASSET, BUNDLE, "1.2.3", None),
    ],
)
def test_an_assets_check_refuses_what_its_flow_should_never_give(
    path, bundle, version, fd
):
    with pytest.raises(ValueError):
        cosign.verify_blob_call(PINNED, SIGNER, path, bundle, version, fd)


# The kept cosign, open, to run each check through (#3526).


def test_the_kept_cosign_is_open_through_a_descriptor_the_checks_run_by():
    host = FakeHost()
    host.plant(EXAMPLE.cosign, BINARY, mode=0o755)
    store = host.durable()
    fd = cosign.kept(PINNED, store, PIN[1])
    call = cosign.verify_calls(PINNED, SIGNER, IMAGE, WHO, fd)[0]
    assert host.executed(call) == BINARY
    store.close(fd)
    assert not host._handles


def test_a_cosign_swapped_by_its_name_after_the_open_is_never_what_runs():
    # R-OTH-5: what was hashed is what each check runs, whatever is renamed
    # over the name, or removed from it, between the two.
    host = FakeHost()
    host.plant(EXAMPLE.cosign, BINARY, mode=0o755)
    store = host.durable()
    fd = cosign.kept(PINNED, store, PIN[1])
    other = EXAMPLE.cosign.with_name("other")
    host.plant(other, b"\x7fELF theirs", mode=0o755)
    host.fs_rename(other, EXAMPLE.cosign)
    assert host.read(EXAMPLE.cosign) == b"\x7fELF theirs"
    calls = cosign.verify_calls(PINNED, SIGNER, IMAGE, WHO, fd)
    assert {host.executed(call) for call in calls} == {BINARY}
    host.fs_unlink(EXAMPLE.cosign)
    assert {host.executed(call) for call in calls} == {BINARY}
    store.close(fd)


@pytest.mark.parametrize(
    ("plant", "why"),
    [
        (lambda host: None, "could not be opened"),
        (lambda host: host.plant_link(EXAMPLE.cosign, "/bin/true"), "regular file"),
        (lambda host: host.plant(EXAMPLE.cosign, b"other", mode=0o755), "sha256"),
        (lambda host: host.plant(EXAMPLE.cosign, BINARY, mode=0o775), "others may"),
        (lambda host: host.plant(EXAMPLE.cosign, BINARY, uid=5, mode=0o755), "root"),
        (lambda host: host.plant(EXAMPLE.cosign, BINARY, mode=0o644), "executable"),
    ],
)
def test_a_cosign_not_as_kept_is_refused_with_nothing_left_open(plant, why):
    host = FakeHost()
    host.plant_dir(EXAMPLE.lib_dir)
    plant(host)
    with pytest.raises(cosign.Refused) as refused:
        cosign.kept(PINNED, host.durable(), PIN[1])
    assert why in str(refused.value) and str(EXAMPLE.cosign) in str(refused.value)
    assert "run the updater again" in str(refused.value).lower()
    assert not host._handles


# The installed cosign, whatever its version (#3551): a new updater that
# moves the pin starts the old one's once (HT-R-049).


@pytest.mark.parametrize(
    ("binary", "is_pin"), [(BINARY, True), (b"\x7fELF another version", False)]
)
def test_the_installed_cosign_is_open_and_told_from_its_pin(binary, is_pin):
    host = FakeHost()
    host.plant(EXAMPLE.cosign, binary, mode=0o755)
    store = host.durable()
    fd, found = cosign.installed(PINNED, store, PIN[1])
    assert found is is_pin
    call = cosign.start_call(PINNED, fd)
    assert call.argv == (str(EXAMPLE.cosign), "version")
    # Run through the descriptor that was checked, never by its name.
    assert call.program_fd == fd and host.executed(call) == binary
    # Nothing of it is kept, and it has no HOME to write to.
    assert (call.env, call.output, call.locks) == ((), None, ())
    store.close(fd)
    assert not host._handles


def test_an_installed_cosign_others_may_change_is_never_open():
    host = FakeHost()
    host.plant(EXAMPLE.cosign, b"\x7fELF another version", mode=0o775)
    with pytest.raises(cosign.Refused, match="others may write it"):
        cosign.installed(PINNED, host.durable(), PIN[1])
    assert not host._handles
