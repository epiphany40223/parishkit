"""The pinned cosign, after release.json (tier L, task 7.2d2): kept where
it is if it hashes to its pin (7.2-Q18), else downloaded, unheld, into
the temporary file ``Durable.write_by`` makes in its directory (made
0755 if missing), hashed against the pin and only then renamed into
place (R-OTH-5, R-DUR-23); every failure in words (N-3), the file there
as it was; what the run did named as it is done (7.2-Q11); and a power
cut anywhere leaving cosign whole, old or new, with at most a leftover
the next run sweeps. Runs of the installer are held to ``acquired``;
the words of each failure of the write itself are read from
``release.install_cosign`` over a fake host.
"""

import errno
import hashlib
import os
import re
import shlex
import signal
from pathlib import PurePosixPath

import pytest
from hosttools.fakecurl import Download, scripted
from hosttools.fakefs import PowerCut
from hosttools.test_supervise import Fake

from parishkit.hosttools import cosign, download, durable
from parishkit.hosttools.supervise import Interrupted, Supervisor
from parishkit.sync.host import installer as tool
from parishkit.sync.host import paths, preflight, release, state

from .fakepodman import Outcome
from .synchost import SyncHost
from .test_installer import (
    COSIGN_URL,
    FAKE_COSIGN,
    FAKE_PIN,
    REPO,
    installer_run,
    log_of,
    pinned,
)
from .test_installer_state import acquired, host_with

COSIGN, LIB = paths.COSIGN, paths.LIB_DIR
# cosign's temporary file with a fake host's first token (a run of the
# installer takes others first: ``temp_of``).
TEMP = LIB / ".cosign.0000000000000001.tmp"
OLD = b"\x7fELF an older cosign"
DOWNLOADING = f"Downloading cosign v3.1.6 to {COSIGN}"
INSTALLED = f"installed cosign v3.1.6 at {COSIGN}"
AS_WAS = f"Nothing of it was kept, and {COSIGN} is as it was."
# A rename's EINVAL, which is NOT_REGULAR's number too: never said as a
# FIFO at the temporary file's name. The system's own words differ.
INVALID = os.strerror(errno.EINVAL)


def ended(host, **harness):
    """``acquired``'s run, confirmed; what it said."""
    host.answers = ["yes"]
    return acquired(host, **harness)


def did(*done):
    """The end of a run that did ``done``, after the interim end."""
    return f"{tool.PORTAL} Before this, the installer {'; and '.join(done)}.\n"


def cosign_calls(host):
    """The calls of curl for cosign."""
    return [argv for argv in host.curl.calls if argv[-1] == COSIGN_URL]


def temp_of(host):
    """The temporary file curl was given for cosign."""
    return PurePosixPath(cosign_calls(host)[0][-2])


def unplant(host, path):
    """Remove what is at ``path`` from the fake host, on its disk too."""
    parent = host._lookup(path.parent)
    del parent.entries[path.name]
    parent.disk.pop(path.name, None)


def test_a_cosign_that_hashes_to_its_pin_is_kept_and_nothing_written():
    host = host_with()
    assert ended(host) == f"{tool.NOT_YET}\n"
    assert cosign_calls(host) == []
    kept = f"Kept cosign v3.1.6 at {COSIGN}: its sha256 is its pin's."
    assert kept in log_of(host)


def test_a_missing_cosign_is_downloaded_checked_and_renamed_into_place():
    host = host_with()
    unplant(host, COSIGN)
    start = len(host.operations)
    out = ended(host, cosign=FAKE_COSIGN)
    assert out == f"{DOWNLOADING}.\n{tool.ENDS_HERE} {did(INSTALLED)}"
    # After release.json's (7.2-Q12); unheld; the call download.call
    # builds, into the temporary file.
    assert [argv[-1] for argv in host.curl.calls] == [
        release.url("1.2.3"),
        COSIGN_URL,
    ]
    assert [call.locks for call in host.calls if call.argv[-1] == COSIGN_URL] == [()]
    temp = temp_of(host)
    assert durable.leftover_of(temp.name) == "cosign" and temp.parent == LIB
    ops = [op for op in host.operations[start:] if "cosign" in str(op[1:])]
    assert ops == [
        ("fs_lstat", COSIGN),
        ("fs_create", temp, 0o755, 0, 0),
        ("fs_open_read", temp),
        ("fs_rename", temp, COSIGN),
    ]
    names = [op[0] for op in host.operations[start:]]
    rename = names.index("fs_rename")
    assert names[rename - 2 : rename + 2] == [
        "fs_fsync",
        "fs_close",
        "fs_rename",
        "fs_flush",
    ]
    assert host.operations[start:][rename + 1] == ("fs_flush", LIB)


def test_cosigns_directory_is_made_0755_and_flushed_with_its_parent():
    host = host_with()
    unplant(host, LIB)
    out = ended(host, cosign=FAKE_COSIGN)
    assert out.endswith(did(f"made {LIB}", INSTALLED))
    assert host.stat(LIB) == ("dir", 0o755, 0, 0)
    flushes = [op[1] for op in host.operations if op[0] == "fs_flush"]
    assert [path for path in flushes if path in (LIB, LIB.parent)] == [
        LIB,
        LIB.parent,
        LIB,
    ]


def replace_with(how):
    """Put at cosign's name what ``how`` names, in place of the fakes'."""

    def put(host):
        """Put it there."""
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

    return put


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
    # 7.2-Q18: a 0700 root cosign with its pin's hash would be kept; any
    # other file, a link included (never followed), is replaced.
    host = host_with()
    replace_with(how)(host)
    out = ended(host, cosign=FAKE_COSIGN)
    said = f"{DOWNLOADING}, in place of what is there: {why}.\n"
    assert out == said + f"{tool.ENDS_HERE} {did(INSTALLED)}"
    assert said.strip() in log_of(host)
    if how == "another name":
        assert host.read(LIB / "other") == FAKE_COSIGN
    # Only a regular file that passes every other check is hashed: read
    # through the descriptor its open gave (its fstat's, next).
    ops = host.operations
    at = [i for i, op in enumerate(ops) if op == ("fs_open_read", COSIGN)]
    hashed = at and ("fs_read", ops[at[0] + 1][1]) in [op[:2] for op in ops]
    assert bool(hashed) == (how == "another hash")
    # What the look found no regular file is never opened.
    assert bool(at) == (how not in ("link", "fifo"))


def test_a_0700_cosign_at_its_bound_with_its_pins_hash_is_kept():
    host = host_with()
    host._lookup(COSIGN).mode = 0o700
    host._lookup(COSIGN).size = cosign.LIMIT  # as lstat says
    assert ended(host) == f"{tool.NOT_YET}\n" and cosign_calls(host) == []


def at_open(host, change):
    """Make ``change(host)`` happen just before cosign is opened."""
    real = host.fs_open_read

    def opening(path):
        """Change the host first if ``path`` is cosign's, then open it."""
        if path == COSIGN:
            change(host)
        return real(path)

    host.fs_open_read = opening


def failed_open(number):
    """A change that makes cosign's open fail with ``number``."""

    def fail(host):
        raise OSError(number, os.strerror(number))

    return fail


@pytest.mark.parametrize(
    ("change", "why"),
    [
        # Another file at the name (only root could).
        (lambda h: h.plant(COSIGN, FAKE_COSIGN, mode=0o755), "it changed as"),
        # The same file, another's once open: the open's fields decide.
        (lambda h: setattr(h._lookup(COSIGN), "uid", 1000), "it is not root's"),
        # A link or other file by the open (ELOOP, EINVAL): replaced, as
        # one the look found would be, never refused.
        (failed_open(errno.ELOOP), "it is a link."),
        (failed_open(durable.NOT_REGULAR), "it is not a regular file."),
    ],
)
def test_a_cosign_that_changed_as_it_was_opened_is_replaced(change, why):
    host = host_with()
    at_open(host, change)
    out = ended(host, cosign=FAKE_COSIGN)
    assert out.startswith(f"{DOWNLOADING}, in place of what is there: {why}")


def test_a_directory_put_there_by_the_open_refuses_before_any_download():
    # The open of a directory, no link followed, says NOT_REGULAR too:
    # looked at again, it refuses as the first look does (review 2, L1).
    host = host_with()

    def swap(host):
        """Put a directory at cosign's name (only root could)."""
        unplant(host, COSIGN)
        host.plant(COSIGN / "theirs", b"kept")

    at_open(host, swap)
    # Run directly: the swap is the test's own change, which acquired's
    # look at the tree would count.
    host.answers = ["yes"]
    status, out, _ = installer_run(host)
    is_directory = release.PINNED.is_directory
    assert status == 1 and out.endswith(f"\n{is_directory} {tool.PORTAL}\n")
    assert DOWNLOADING not in out and not host._handles
    assert cosign_calls(host) == [] and host.read(COSIGN / "theirs") == b"kept"


def test_a_directory_at_cosigns_name_refuses_before_any_download():
    host = host_with()
    unplant(host, COSIGN)
    host.plant(COSIGN / "theirs", b"kept")
    out = ended(host)
    assert out == (
        f"{COSIGN} is a directory, not cosign: look at what it holds and remove "
        f"it yourself, then run the installer again. {tool.PORTAL}\n"
    )
    assert cosign_calls(host) == [] and host.read(COSIGN / "theirs") == b"kept"


def test_a_download_without_its_pins_hash_is_refused_and_discarded():
    host = host_with()
    replace_with("another hash")(host)
    host.curl.defaults[COSIGN_URL] = scripted(body=b"tampered")
    out = ended(host)
    found = hashlib.sha256(b"tampered").hexdigest()
    assert (
        f"The cosign v3.1.6 downloaded from {COSIGN_URL} does not have its "
        f"published sha256 (expected {FAKE_PIN}, found {found}): it was "
        f"discarded, and {COSIGN} is as it was."
    ) in out
    assert f"report it at {release.REPORT}" in out and host.read(COSIGN) == OLD


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (
            scripted(22, code=b"404"),
            f"Is cosign v3.1.6 still published at {COSIGN_URL}?",
        ),
        (scripted(22, code=b"403"), "try again later"),
        (scripted(22, code=b"429"), "try again later"),
        (scripted(6, b"curl: (6) Could not resolve host\n", b"000"), "resolve"),
        (scripted(60, b"curl: (60) SSL certificate problem\n", b"000"), "(TLS)"),
        (scripted(63, code=b"200", body=b"part"), f"larger than {256 << 20} bytes"),
        (scripted(28, code=b"000"), "(900 s in all, 10 s to connect)"),
        (Download(Outcome(timed_out=True)), "did not finish within its limit"),
    ],
)
def test_a_failed_download_ends_in_its_words_the_old_cosign_kept(answer, said):
    host = host_with()
    replace_with("another hash")(host)
    host.curl.defaults[COSIGN_URL] = answer
    out = ended(host)
    assert out.startswith(f"{DOWNLOADING}, in place of what is there: ")
    assert f"Could not download cosign v3.1.6 from {COSIGN_URL}: " in out
    assert said in out and f"{COSIGN} is as it was. {tool.PORTAL}" in out
    assert host.read(COSIGN) == OLD


def test_a_curl_that_did_not_write_in_place_is_refused():
    host = host_with()
    unplant(host, COSIGN)
    host.curl.defaults[COSIGN_URL] = scripted(body=FAKE_COSIGN, fresh=True)
    out = ended(host)
    assert (
        f"cosign v3.1.6 could not be installed: {temp_of(host)} is not as it "
        "was made for curl to write into: it is not the file made for it "
        f"(another program replaced it). {AS_WAS}"
    ) in out
    assert host.stat(COSIGN) is None


def interrupting(host, supervisor, when):
    """Stop the run with SIGTERM at curl's call for cosign (``when`` is
    "curl"), or once a read of cosign's file (``when`` is its path) or
    of its temporary file ("temp") has begun, between its chunks."""
    real_open, curl = host.fs_open_read, host.curl

    def opened(path):
        """Open ``path``, the signal first if it is the one named."""
        if path == when or (when == "temp" and path.name.startswith(".cosign.")):
            supervisor.interrupts.handle(signal.SIGTERM)
        return real_open(path)

    def run(argv, call):
        """Stop curl's call for cosign if named, else answer it."""
        if when == "curl" and argv[-1] == COSIGN_URL:
            supervisor.interrupts.handle(signal.SIGTERM)
            raise Interrupted(signal.SIGTERM)
        return curl(argv, call)

    host.fs_open_read, host.programs[str(paths.CURL)] = opened, run


@pytest.mark.parametrize("when", ["curl", COSIGN, "temp"])
def test_an_interrupt_leaves_cosign_as_it_was_and_names_what_was_done(when):
    host = host_with()
    if when == COSIGN:
        replace_with("another hash")(host)
    else:
        unplant(host, LIB)
    supervisor = Supervisor(Fake(), None, held=())
    interrupting(host, supervisor, when)
    out = ended(host, supervisor=supervisor, status=143)
    stopped = "Stopped by signal 15; cleaning up. "
    # Stopped while the kept-check hashes, nothing is said before it.
    assert out.startswith(stopped if when == COSIGN else f"{DOWNLOADING}.\n{stopped}")
    # The directory made before it is still named.
    assert out.endswith(did(f"made {LIB}") if when != COSIGN else f"{tool.PORTAL}\n")
    assert host.read(COSIGN) == (OLD if when == COSIGN else None)


@pytest.mark.parametrize("existing", [True, False])
def test_a_hash_past_its_time_is_refused(existing):
    host = host_with()
    if not existing:
        unplant(host, COSIGN)
    real = host.fs_open_read

    def slow(path):
        """Open ``path``, the clock first made slow if it is cosign's."""
        if path == COSIGN or path.name.startswith(".cosign."):
            host.clock.step = 61.0
        return real(path)

    host.fs_open_read = slow
    out = ended(host)
    what = COSIGN if existing else "the cosign v3.1.6 downloaded"
    assert f"{what} could not be hashed within 60 s (stopped after 61.0 s)" in out
    assert host.read(COSIGN) == (FAKE_COSIGN if existing else None)


def failing(host, primitive, number, when=lambda *arguments: True):
    """Make ``primitive`` fail with ``number`` when ``when`` says so."""
    real = getattr(host, primitive)

    def fail(*arguments):
        """Fail if ``when`` says so, as the system would: naming the
        path a primitive was given (an open's), none for a descriptor
        (an fstat's); otherwise do as the primitive does."""
        if when(*arguments):
            path = arguments[0] if isinstance(arguments[0], PurePosixPath) else None
            raise OSError(number, os.strerror(number), path and str(path))
        return real(*arguments)

    setattr(host, primitive, fail)


def test_a_failed_flush_of_cosigns_directory_after_its_rename_names_it_installed():
    host = host_with()
    unplant(host, COSIGN)
    failing(host, "fs_flush", errno.EIO, lambda path: path == LIB)
    out = ended(host, cosign=FAKE_COSIGN)
    assert (
        f"cosign v3.1.6 was installed at {COSIGN}, but {LIB} could not be flushed "
        "(Input/output error), so a power cut could still undo that. Run the "
        f"installer again. {did(INSTALLED)}"
    ) in out


@pytest.mark.parametrize(
    ("primitive", "number", "said"),
    [
        ("fs_mkdir", errno.ENOENT, f"{LIB} could not be made: {LIB.parent} does "),
        ("fs_mkdir", errno.EEXIST, f"{LIB} could not be made (File exists). Put "),
        ("fs_flush", errno.EIO, f"{LIB} was made, but could not be flushed (Input"),
        ("fs_lstat", errno.EIO, f"{LIB} could not be looked at (Input/output "),
    ],
)
def test_cosigns_directory_that_cannot_be_made_or_flushed_is_said(
    primitive, number, said
):
    # N-6: a missing /usr/local/lib passes the trust walk, and refuses
    # here, in words of its own; each before any "Downloading" is said.
    host = host_with()
    unplant(host, LIB)
    failing(host, primitive, number, lambda path, *rest: path == LIB)
    out = ended(host)
    assert out.startswith(said) and host.stat(COSIGN) is None
    assert out.endswith(
        did(f"made {LIB}") if primitive == "fs_flush" else f"{tool.PORTAL}\n"
    )
    if number == errno.ENOENT:
        assert f"Make it (sudo mkdir -m 0755 {LIB.parent}), then run" in out


# Every failure of write_by in words (N-3), read from install_cosign
# over a fake host, with nothing there yet.


def cosigned(host, stop=None):
    """``release.install_cosign`` on ``host`` for x86_64, pinned to the
    fakes' cosign; what it said, logged and did, and what it raised."""
    said, logged, done = [], [], []
    with pinned():
        try:
            release.install_cosign(
                host.run,
                host.durable(stop),
                "x86_64",
                said.append,
                logged.append,
                done.append,
            )
        except release.Refused as refusal:
            return said, logged, done, str(refusal)
    return said, logged, done, None


def bare():
    """A fake host with cosign's directory and its download, no cosign."""
    host = SyncHost()
    host.plant_dir(LIB)
    host.curl.defaults[COSIGN_URL] = scripted(body=FAKE_COSIGN)
    return host


def turned(kind):
    """A curl that writes the download in place, then puts ``kind`` (a
    link or a FIFO) at the temporary file's name, as only root could."""

    def run(argv, call):
        """Answer curl's call, then put ``kind`` at the temporary's name."""
        host = run.host
        ended = host.curl(argv, call)
        unplant(host, TEMP)  # the first token's
        if kind == "link":
            host.plant_link(TEMP, "/etc")
        else:
            host.plant_fifo(TEMP)
        return ended

    return run


def close_fails_after_flush(host):
    """Make the close after a flush report EIO, its descriptor released
    all the same, as Linux's close does."""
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
            lambda h, m: failing(h, "fs_create", errno.ENOSPC),
            f"its temporary file in {LIB} could not be made ready for curl (No "
            "space left on device)",
        ),
        (
            # Made, then its fstat failed: discarded, never filled.
            lambda h, m: failing(h, "fs_fstat", errno.EIO),
            f"its temporary file in {LIB} could not be made ready for curl "
            "(Input/output error)",
        ),
        ("link", f"{TEMP} is a link now, which is never followed"),
        ("fifo", f"{TEMP} is not a regular file now"),
        (
            lambda h, m: failing(h, "fs_open_read", errno.EIO),
            f"{TEMP} could not be opened after curl wrote it (Input/output error)",
        ),
        (
            lambda h, m: failing(h, "fs_read", errno.EIO),
            f"{TEMP} could not be read (Input/output error)",
        ),
        (
            lambda h, m: failing(h, "fs_fsync", errno.EIO),
            f"{TEMP} could not be flushed to disk (Input/output error)",
        ),
        (
            # The close after the flush: the rename is never tried.
            lambda h, m: close_fails_after_flush(h),
            f"{TEMP} could not be closed or renamed to {COSIGN} (Input/output error)",
        ),
        (
            lambda h, m: failing(h, "fs_rename", errno.EINVAL),
            f"{TEMP} could not be closed or renamed to {COSIGN} ({INVALID})",
        ),
        (
            # The bound is the shared module's (``cosign.LIMIT``).
            lambda h, m: m.setattr(cosign, "LIMIT", len(FAKE_COSIGN) - 1),
            f"the cosign v3.1.6 downloaded is larger than {len(FAKE_COSIGN) - 1} "
            "bytes, which curl's limit should have stopped",
        ),
    ],
)
def test_every_failure_of_the_write_is_said_and_leaves_nothing(
    monkeypatch, set_up, why
):
    host = bare()
    if set_up in ("link", "fifo"):
        run = turned(set_up)
        run.host = host
        host.programs[str(paths.CURL)] = run
    else:
        set_up(host, monkeypatch)
    said, _, done, refused = cosigned(host)
    assert said == [f"{DOWNLOADING}."] and done == []
    assert refused == f"cosign v3.1.6 could not be installed: {why}. {AS_WAS} " + (
        "Run the installer again once that is put right."
    )
    assert host.stat(COSIGN) is None
    assert host.names(LIB) == []
    assert not host._handles


def test_a_downloads_hash_past_its_time_is_said():
    host = bare()
    host.clock.step = 61.0
    refused = cosigned(host)[3]
    assert refused.startswith(
        "cosign v3.1.6 could not be installed: the cosign v3.1.6 downloaded "
        "could not be hashed within 60 s (stopped after 61.0 s). "
    )


def test_a_cosign_that_grows_past_its_bound_as_it_is_hashed_refuses(monkeypatch):
    # Within the bound by its fstat, past it by what is read: refused,
    # never kept nor replaced (only root could be writing it).
    host = bare()
    host.plant(COSIGN, FAKE_COSIGN, mode=0o755)
    monkeypatch.setattr(cosign, "LIMIT", 10)
    host._lookup(COSIGN).size = 10
    assert cosigned(host)[3] == (
        f"{COSIGN} is larger than 10 bytes, so it cannot be checked against "
        "cosign v3.1.6's sha256. Put that right, then run the installer again."
    )
    assert host.read(COSIGN) == FAKE_COSIGN and not host._handles


def failing_fstat_of_open(host, opens, number=errno.EIO):
    """Fail the fstat of the descriptor the open of a path ``opens``
    says gave, and only it, with ``number``."""
    real, given = host.fs_open_read, []

    def opening(path):
        """Open ``path``, keeping its descriptor if it is the one."""
        fd = real(path)
        if opens(path):
            given.append(fd)
        return fd

    host.fs_open_read = opening
    failing(host, "fs_fstat", number, lambda fd: fd in given)


def test_a_kept_cosigns_fstat_that_fails_refuses_and_closes_it():
    host = bare()
    host.plant(COSIGN, FAKE_COSIGN, mode=0o755)
    failing_fstat_of_open(host, lambda path: path == COSIGN)
    assert cosigned(host)[3] == (
        f"{COSIGN} could not be looked at after it was opened (Input/output "
        "error), so it cannot be checked against cosign v3.1.6's sha256. Put "
        "that right, then run the installer again."
    )
    assert host.read(COSIGN) == FAKE_COSIGN and not host._handles


@pytest.mark.parametrize("number", [errno.EIO, errno.ELOOP])
def test_the_fstat_of_the_download_once_opened_is_said_as_such(number):
    # Never as the open's link or other file, whatever its number (N-4).
    host = bare()
    failing_fstat_of_open(host, lambda path: path.name.startswith(".cos"), number)
    assert cosigned(host)[3] == (
        f"cosign v3.1.6 could not be installed: {TEMP} could not be looked at "
        f"after it was opened ({os.strerror(number)}). {AS_WAS} Run the "
        "installer again once that is put right."
    )
    assert host.names(LIB) == [] and not host._handles


def test_an_unreadable_cosign_refuses_naming_it():
    host = bare()
    host.plant(COSIGN, OLD, mode=0o755)
    failing(host, "fs_open_read", errno.EIO)
    assert cosigned(host)[3] == (
        f"{COSIGN} could not be read (Input/output error), so it cannot be "
        "checked against cosign v3.1.6's sha256. Put that right, then run the "
        "installer again."
    )


@pytest.mark.parametrize("existing", [True, False])
def test_a_power_cut_anywhere_leaves_cosign_whole_and_the_next_run_pins_it(existing):
    # R-DUR-1 and R-DUR-23 across the whole step: every state a reboot
    # finds has the old cosign (or none) or the new one, whole and 0755;
    # a leftover is swept and the next run installs the pinned cosign.
    def fresh():
        """A bare host, with the old cosign if ``existing``."""
        host = bare()
        if existing:
            host.plant(COSIGN, OLD, mode=0o755)
        return host

    host = fresh()
    assert cosigned(host)[3] is None
    count = len(host.operations)
    allowed, seen, swept = {OLD if existing else None, FAKE_COSIGN}, set(), 0
    for index in range(count):
        host = fresh()
        host.cut_at = index
        with pytest.raises(PowerCut):
            cosigned(host)
        for rebooted in host.reboots():
            content = rebooted.read(COSIGN)
            assert content in allowed, index
            if content == FAKE_COSIGN:
                assert rebooted.stat(COSIGN) == ("file", 0o755, 0, 0), index
            seen.add(content)
            store = rebooted.durable()
            left, other = state.leftovers(store, {COSIGN})
            assert other == [] and len(left) <= 1, index
            if not left:
                continue
            swept += 1
            assert store.remove_leftover(left[0])
            rebooted.curl.defaults[COSIGN_URL] = scripted(body=FAKE_COSIGN)
            assert cosigned(rebooted)[3] is None
            assert rebooted.read(COSIGN) == FAKE_COSIGN
            assert rebooted.names(LIB) == ["cosign"]
    assert seen == allowed and swept


# The pin.


def test_the_pin_is_the_workflows_release_for_every_supported_machine():
    workflow = (REPO / ".github/workflows/sync-release.yml").read_text()
    assert (
        re.search(r"\n  COSIGN_VERSION: (\S+)\n", workflow)[1] == release.COSIGN_VERSION
    )
    # arm64's waits for #2958; aarch64 is not supported without its pin.
    assert set(release.COSIGN_PINS) == set(preflight.MACHINES)
    assert all(
        re.fullmatch("[0-9a-f]{64}", pin) for _, pin in release.COSIGN_PINS.values()
    )
    assert release.COSIGN_PINS["x86_64"] == (
        "amd64",
        "318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6",
    )
    assert release.cosign_url("amd64") == (
        "https://github.com/sigstore/cosign/releases/download/v3.1.6/cosign-linux-amd64"
    )
    # 900 s (N-2), its bound download's own, and a minute for each hash.
    assert cosign.TOTAL == download.TOTAL_LIMIT == 900
    assert cosign.LIMIT == download.COSIGN_LIMIT == 256 << 20
    assert cosign.HASH_LIMIT == 60
    assert durable.leftover_of(TEMP.name) == "cosign"
    assert PurePosixPath(COSIGN) == PurePosixPath(
        "/usr/local/lib/parishkit-sync/cosign"
    )


# cosign's three checks (task 7.2e): the release workflow's own.

IMAGE = f"{release.SYNC_REPOSITORY}@sha256:" + "b" * 64
WHO = release.identity("1.2.3")


def workflow_checks():
    """The release workflow's "Verify as the installer will" step's
    commands before its ``if``, continuations joined, read as text."""
    workflow = (REPO / ".github/workflows/sync-release.yml").read_text()
    step = workflow.split("- name: Verify as the installer will\n", 1)[1]
    body = []
    for line in step.split("run: |\n", 1)[1].splitlines():
        if not line.startswith(" " * 10):
            break
        body.append(line.strip())
    commands = "\n".join(body).replace("\\\n", " ").splitlines()
    assert commands[3].startswith("if ")
    return commands[:3]


def test_the_three_checks_are_the_workflows_own_commands_quiet_and_held():
    named = {
        "cosign": str(COSIGN),
        "${IDENTITY}": WHO,
        "${OIDC_ISSUER}": cosign.OIDC_ISSUER,
        "${REFERENCE}": IMAGE,
    }
    calls = release.verify_calls(IMAGE, WHO, 7)
    expected = []
    for command in workflow_checks():
        # Each drops its standard output, as each call is quiet.
        assert command.endswith(" > /dev/null")
        words = shlex.split(command.removesuffix(" > /dev/null"))
        expected.append(tuple(named.get(word, word) for word in words))
    assert [call.argv for call in calls] == expected
    assert [call.what for call in calls] == [
        f"cosign verify of {IMAGE}",
        f"cosign verify-attestation (build provenance) of {IMAGE}",
        f"cosign verify-attestation (SBOM) of {IMAGE}",
    ]
    home = (("HOME", "/run/parishkit-sync-install/home"),)
    for call in calls:
        assert (call.quiet, call.program_fd, call.env) == (True, 7, home)
        assert (call.limit, call.grace, call.locks) == (300, 10, ())
    assert paths.COSIGN_HOME == paths.WORK_DIR / "home"


def test_the_identity_is_the_workflows_run_of_the_releases_tag():
    workflow = (REPO / ".github/workflows/sync-release.yml").read_text()
    assert re.search(r"\n  SIGNER: (\S+)\n", workflow)[1] == release.SIGNER
    assert re.search(r"\n  OIDC_ISSUER: (\S+)\n", workflow)[1] == cosign.OIDC_ISSUER
    # The push's identity, in "Name the image and its signer".
    pushed = 'identity="${SIGNER}@refs/tags/${GITHUB_REF_NAME}"'
    assert f"\n            {pushed}\n" in workflow
    assert WHO == (
        "https://github.com/epiphany40223/parishkit/.github/workflows/"
        "sync-release.yml@refs/tags/sync-v1.2.3"
    )
    assert release.identity("10.0.7").endswith("@refs/tags/sync-v10.0.7")
    assert cosign.OIDC_ISSUER == "https://token.actions.githubusercontent.com"


@pytest.mark.parametrize(
    ("image", "signed_by", "fd"),
    [
        (f"{release.SYNC_REPOSITORY}:1.2.3", WHO, 7),
        (f"{release.SYNC_REPOSITORY}-rehearsal@sha256:" + "b" * 64, WHO, 7),
        (f"{IMAGE}x", WHO, 7),
        ("--output-file=/etc/passwd", WHO, 7),
        (None, WHO, 7),
        (IMAGE, WHO.replace("/tags/", "/heads/"), 7),
        (IMAGE, f"{release.SIGNER}@refs/heads/main", 7),
        (IMAGE, WHO.replace("epiphany40223", "someone"), 7),
        (IMAGE, WHO.replace("sync-v", "v"), 7),
        (IMAGE, f"{WHO}.4", 7),
        (IMAGE, f"x{WHO}", 7),
        (IMAGE, None, 7),
        (IMAGE, WHO, None),
        (IMAGE, WHO, "7"),
        (IMAGE, WHO, 2),
        (IMAGE, WHO, True),
    ],
)
def test_the_checks_refuse_another_image_identity_or_descriptor(image, signed_by, fd):
    with pytest.raises(ValueError):
        release.verify_calls(image, signed_by, fd)
