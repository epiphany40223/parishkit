"""Downloads by curl, against the fake curl (tier L).

The pinned argument list, whole (R-OTH-8); the builder's guards
(R-REF-14); curl's answer read by its one rule, words then the HTTP
code (R-REF-10), in the words of each class of its statuses; and the
downloaded file read through descriptors. What curl's flags do is
tier P's (``process/test_download.py``). Nothing here starts a program:
the guard holds every test to that.
"""

import contextlib
import dataclasses
import errno
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import download, syscalls
from parishkit.hosttools.supervise import Ended, Interrupted, Result

from .fakecurl import scripted
from .fakefs import token
from .fakehost import FakeHost
from .neutral import EXAMPLE

# A product's places, which the shared download module is given (#3469):
# one not Sync's (``neutral``).
LAYOUT = EXAMPLE
URL = "https://github.com/epiphany40223/parishkit/releases/download/x/release.json"
OUTPUT = LAYOUT.work_dir / "release.json"
LIMIT = 65536
# cosign's download: into the temporary file durable makes beside it.
COSIGN_URL = (
    "https://github.com/sigstore/cosign/releases/download/v3.1.6/cosign-linux-amd64"
)
COSIGN_TEMP = LAYOUT.lib_dir / f".cosign.{token(1)}.tmp"


def fetching(host, *answers):
    """Script ``answers`` and fetch ``URL`` into ``OUTPUT`` on ``host``,
    in its working directory (made if missing); return what was read."""
    host.plant_dir(LAYOUT.work_dir, mode=0o700)
    host.curl.scripted.extend(answers)
    store = host.durable()
    work = store.open_trusted(LAYOUT.work_dir)
    download.fetch(
        LAYOUT, host.run, store, work, "release.json", URL, OUTPUT, LIMIT, 60
    )
    return download.received(LAYOUT, store, work, OUTPUT.name, LIMIT)


def failure(*answers):
    """What a fetch answered so refuses with."""
    with pytest.raises(download.Failed) as raised:
        fetching(FakeHost(), *answers)
    return raised.value


def test_the_call_is_curls_pinned_argument_list_in_the_base_environment():
    call = download.call(LAYOUT, "release.json", URL, OUTPUT, LIMIT, 60)
    assert call.argv == (
        *("/usr/bin/curl", "-q", "--noproxy", "*"),
        *("--proto", "=https", "--proto-redir", "=https"),
        *("--globoff", "--disallow-username-in-url"),
        *("--location", "--max-redirs", "5"),
        *("--max-time", "60", "--connect-timeout", "10"),
        *("--max-filesize", "65536"),
        *("--cacert", "/etc/ssl/certs/ca-certificates.crt"),
        *("--capath", "/dev/null/nonexistent"),
        *("--fail", "--silent", "--show-error"),
        *("-w", "%{http_code}", "-o", "/run/parishkit-example-update/release.json"),
        URL,
    )
    assert (call.limit, call.grace, call.env) == (70, 10.0, ())
    assert syscalls.environment_for(call) == syscalls.BASE_ENVIRONMENT


@pytest.mark.parametrize(
    ("url", "output", "limit", "total"),
    [
        ("http://example.org/x", OUTPUT, 1, 1),
        ("https://", OUTPUT, 1, 1),
        ("https://example.org/a b", OUTPUT, 1, 1),
        ("https://example.org/[1-9]", OUTPUT, 1, 1),
        ("https://example.org/{a,b}", OUTPUT, 1, 1),
        ("https://example.org/a\\b", OUTPUT, 1, 1),
        ("https://example.org/\x1b", OUTPUT, 1, 1),
        ("https://example.org/é", OUTPUT, 1, 1),
        (URL, PurePosixPath("/run/release.json"), 1, 1),
        (URL, LAYOUT.work_dir, 1, 1),
        (URL, LAYOUT.work_dir / "..", 1, 1),
        (URL, LAYOUT.work_dir / "a" / "b", 1, 1),
        (URL, f"{LAYOUT.work_dir}x/y", 1, 1),
        (URL, "/tmp/parishkit-sync-install/release.json", 1, 1),
        ("https://h/" + "x" * 2039, OUTPUT, 1, 1),
        (URL, OUTPUT, 0, 1),
        (URL, OUTPUT, True, 1),
        (URL, OUTPUT, 1, 0),
        (URL, OUTPUT, 1, 901),
        (URL, OUTPUT, 1, 60.0),
    ],
)
def test_the_builder_refuses_what_its_flow_should_never_give(url, output, limit, total):
    with pytest.raises(ValueError):
        download.call(LAYOUT, "x", url, output, limit, total)


def test_cosigns_call_is_the_same_list_into_its_temporary_file():
    call = download.call(LAYOUT, "cosign", COSIGN_URL, COSIGN_TEMP, 256 << 20, 900)
    assert call.argv == (
        *("/usr/bin/curl", "-q", "--noproxy", "*"),
        *("--proto", "=https", "--proto-redir", "=https"),
        *("--globoff", "--disallow-username-in-url"),
        *("--location", "--max-redirs", "5"),
        *("--max-time", "900", "--connect-timeout", "10"),
        *("--max-filesize", "268435456"),
        *("--cacert", "/etc/ssl/certs/ca-certificates.crt"),
        *("--capath", "/dev/null/nonexistent"),
        *("--fail", "--silent", "--show-error"),
        *("-w", "%{http_code}", "-o"),
        f"/usr/local/lib/parishkit-example/.cosign.{token(1)}.tmp",
        COSIGN_URL,
    )
    # 900 s, TOTAL_LIMIT itself: cosign's total in 7.2d2, about 0.16 MB/s
    # for the 147,143,814-byte asset (N-2 of the independent review).
    assert call.argv[14] == str(download.TOTAL_LIMIT)
    assert (call.limit, call.grace, call.env) == (910, 10.0, ())


def test_only_a_whole_download_is_told_as_one():
    cosigns = download.call(LAYOUT, "x", COSIGN_URL, COSIGN_TEMP, 256 << 20, 900)
    argv = download.call(LAYOUT, "x", URL, OUTPUT, LIMIT, 60).argv
    assert download.downloads(LAYOUT, cosigns.argv)
    assert download.downloads(LAYOUT, argv)
    at = argv.index("-o") + 1
    for other in (
        *((), argv[:-1], argv[:at], (*argv, URL), ("/usr/bin/wget", *argv[1:])),
        (*argv[:at], "/etc/passwd", *argv[at + 1 :]),
        (*argv[:-1], "http://example.org/"),
        (argv[0], "--insecure", *argv[1:]),
        tuple("060" if each == "60" else each for each in argv),
        tuple("99999999999" if each == str(LIMIT) else each for each in argv),
        download.reach_call("reaching", URL).argv,
    ):
        assert not download.downloads(LAYOUT, other), other


@pytest.mark.parametrize(
    ("output", "limit", "where"),
    [
        (COSIGN_TEMP, 256 << 20, LAYOUT.lib_dir),
        (str(COSIGN_TEMP), 1, LAYOUT.lib_dir),
        (OUTPUT, 16 << 20, LAYOUT.work_dir),
        # A name of that form in the working directory is the working
        # directory's, bounded as it is.
        (LAYOUT.work_dir / COSIGN_TEMP.name, 16 << 20, LAYOUT.work_dir),
    ],
)
def test_a_download_goes_into_the_working_directory_or_cosigns_temporary(
    output, limit, where
):
    assert download.directory_of(LAYOUT, "x", output, limit) == where


@pytest.mark.parametrize(
    ("output", "limit"),
    [
        (COSIGN_TEMP, (256 << 20) + 1),
        (COSIGN_TEMP, 0),
        (LAYOUT.cosign, 1),
        (LAYOUT.lib_dir / ".cosign.tmp", 1),
        (LAYOUT.lib_dir / f".state.json.{token(1)}.tmp", 1),
        (LAYOUT.lib_dir / f".cosign.{token(10).upper()}.tmp", 1),
        (LAYOUT.lib_dir / f".cosign.{token(1)[1:]}.tmp", 1),
        (LAYOUT.lib_dir / f".cosign.{token(1)}0.tmp", 1),
        (LAYOUT.lib_dir / "sub" / COSIGN_TEMP.name, 1),
        (f"{LAYOUT.lib_dir}//{COSIGN_TEMP.name}", 1),
        (f"{LAYOUT.lib_dir}/./{COSIGN_TEMP.name}", 1),
        (LAYOUT.lib_dir.parent / COSIGN_TEMP.name, 1),
        (f"{LAYOUT.lib_dir}x/{COSIGN_TEMP.name}", 1),
        # Another directory whose name is as long as LIB_DIR's.
        (f"{str(LAYOUT.lib_dir)[:-1]}X/{COSIGN_TEMP.name}", 1),
        (LAYOUT.work_dir / COSIGN_TEMP.name, (16 << 20) + 1),
    ],
)
def test_nothing_else_is_a_place_a_download_may_go(output, limit):
    with pytest.raises(ValueError):
        download.call(LAYOUT, "x", COSIGN_URL, output, limit, 900)


def test_the_builders_bounds_are_its_own():
    call = download.call(LAYOUT, "x", "https://h/" + "x" * 2038, OUTPUT, 16 << 20, 900)
    assert call.argv[17:19] == ("--max-filesize", "16777216")
    assert (call.argv[14], len(call.argv[-1])) == ("900", 2048)
    # /run is a RAM tmpfs others share (R-PROC-22): 16 MiB at most there.
    with pytest.raises(ValueError, match="a RAM tmpfs others share, is 1 to 16777216"):
        download.call(LAYOUT, "x", URL, OUTPUT, (16 << 20) + 1, 60)


def test_the_places_are_the_layouts_given_and_none_is_no_place():
    # The shared module holds no product's directories (#3469): another
    # product's layout moves both places, and no layout is an error
    # before any call is made, never a download somewhere by default.
    other = dataclasses.replace(
        LAYOUT,
        work_dir=PurePosixPath("/run/other-install"),
        lib_dir=PurePosixPath("/usr/local/lib/other"),
        cosign=PurePosixPath("/usr/local/lib/other/cosign"),
    )
    temp = other.lib_dir / f".cosign.{token(1)}.tmp"
    assert download.directory_of(other, "x", temp, 1) == other.lib_dir
    assert download.directory_of(other, "x", other.work_dir / "a", 1) == other.work_dir
    for output in (OUTPUT, COSIGN_TEMP):
        with pytest.raises(ValueError, match="not a name in /run/other-install"):
            download.call(other, "x", URL, output, 1, 60)
    host = FakeHost()
    for given in (None, LAYOUT.locks):
        for function, *arguments in (
            (download.call, "x", URL, OUTPUT, LIMIT, 60),
            (download.directory_of, "x", OUTPUT, LIMIT),
            (download.name_of, "x", OUTPUT),
            (download.fetch, host.run, host, 3, "x", URL, OUTPUT, 1, 60),
            (download.get, host.run, "x", URL, COSIGN_TEMP, 1, 60),
            (download.received, host, 3, OUTPUT.name, LIMIT),
        ):
            with pytest.raises(TypeError, match="product's layout"):
                function(given, *arguments)
    assert (host.operations, host.curl.calls) == ([], [])


def test_a_200_downloads_and_the_file_is_read_through_descriptors():
    host = FakeHost()
    assert fetching(host, scripted(body=b"{}")) == b"{}"
    assert host.curl.calls == [download.call(LAYOUT, "x", URL, OUTPUT, LIMIT, 60).argv]
    assert fetching(FakeHost(), scripted(body=b"")) == b""


def test_an_earlier_tries_file_is_removed_before_the_call_never_read():
    # A partial file a failed try left (M1): gone before curl runs, so a
    # 200 that wrote nothing refuses rather than read it.
    host = FakeHost()
    host.plant(OUTPUT, b"partial")
    with pytest.raises(download.Failed, match="curl wrote no file at"):
        fetching(host, scripted())
    assert host.read(OUTPUT) is None


def got_cosign(host, *answers):
    """Script ``answers`` and ``get`` cosign into its temporary file,
    which is made first, empty, 0755, as ``durable`` makes it."""
    host.plant(COSIGN_TEMP, mode=0o755)
    host.curl.scripted.extend(answers)
    download.get(LAYOUT, host.run, "cosign", COSIGN_URL, COSIGN_TEMP, 256 << 20, 900)


def test_get_removes_nothing_first_and_curl_writes_the_file_in_place():
    host = FakeHost()
    host.plant(COSIGN_TEMP, mode=0o755)
    inode = host.fs_lstat(COSIGN_TEMP).st_ino
    host.curl.scripted.append(scripted(body=b"cosign"))
    start = len(host.operations)
    download.get(LAYOUT, host.run, "cosign", COSIGN_URL, COSIGN_TEMP, 256 << 20, 900)
    assert "fs_unlink" not in [op[0] for op in host.operations[start:]]
    assert (host.read(COSIGN_TEMP), host.stat(COSIGN_TEMP)) == (
        b"cosign",
        ("file", 0o755, 0, 0),
    )
    assert host.fs_lstat(COSIGN_TEMP).st_ino == inode
    assert host.curl.calls == [
        download.call(LAYOUT, "cosign", COSIGN_URL, COSIGN_TEMP, 256 << 20, 900).argv
    ]


def test_a_failed_write_into_cosigns_temporary_names_its_directory():
    host = FakeHost()
    with pytest.raises(download.Failed) as raised:
        got_cosign(host, scripted(23, b"curl: (23) Failure writing output\n", b"200"))
    assert str(raised.value) == (
        f"Could not download cosign from {COSIGN_URL}: this host could not "
        f"write the download into {LAYOUT.lib_dir}, or ran short of memory; "
        "curl said: curl: (23) Failure writing output."
    )


@pytest.mark.parametrize("output", [OUTPUT, LAYOUT.work_dir / COSIGN_TEMP.name])
def test_get_never_writes_into_the_working_directory(output):
    # There a download goes through fetch, which removes an earlier
    # try's file first: get would leave it to be read as this one's.
    host = FakeHost()
    host.plant(output, b"partial")
    with pytest.raises(ValueError, match="get writes only cosign's temporary"):
        download.get(LAYOUT, host.run, "x", URL, output, LIMIT, 60)
    assert (host.read(output), host.curl.calls) == (b"partial", [])


def test_get_refuses_as_fetch_does():
    with pytest.raises(download.Failed, match="the server answered HTTP 404") as raised:
        got_cosign(FakeHost(), scripted(22, b"", b"404"))
    assert (raised.value.status, raised.value.http) == (22, "404")
    gone = FileNotFoundError(errno.ENOENT, "No such file or directory")
    with pytest.raises(download.Failed, match="could not run /usr/bin/curl"):
        got_cosign(FakeHost(), scripted(raises=gone))
    with pytest.raises(Interrupted):
        got_cosign(FakeHost(), scripted(raises=Interrupted(15)))


def test_the_fake_curl_writes_over_a_file_at_its_output_as_curl_does():
    host = FakeHost()
    host.plant(OUTPUT, b"older and longer")
    host.curl.scripted.append(scripted(body=b"new"))
    host.run(download.call(LAYOUT, "x", URL, OUTPUT, LIMIT, 60))
    assert host.read(OUTPUT) == b"new"


def test_the_fake_curl_told_fresh_makes_a_file_of_its_own_instead():
    # A curl that did not write in place: what write_by refuses.
    host = FakeHost()
    host.plant(OUTPUT, b"", mode=0o755)
    inode = host.fs_lstat(OUTPUT).st_ino
    host.curl.scripted.append(scripted(body=b"new", fresh=True))
    host.run(download.call(LAYOUT, "x", URL, OUTPUT, LIMIT, 60))
    assert (host.read(OUTPUT), host.stat(OUTPUT)) == (b"new", ("file", 0o644, 0, 0))
    assert host.fs_lstat(OUTPUT).st_ino != inode


@pytest.mark.parametrize(
    "ends", [{"status": 6}, {"raises": FileNotFoundError(errno.ENOENT, "gone")}]
)
def test_a_long_url_is_shown_bounded(ends):
    url = "https://h/" + "x/" * 145
    host = FakeHost()
    host.plant_dir(LAYOUT.work_dir, mode=0o700)
    host.curl.scripted.append(scripted(code=b"000", **ends))
    store = host.durable()
    work = store.open_trusted(LAYOUT.work_dir)
    with pytest.raises(download.Failed, match=r"x/\.\.\. \(300 characters\): "):
        download.fetch(LAYOUT, host.run, store, work, "x", url, OUTPUT, LIMIT, 60)


def test_curl_that_cannot_be_started_refuses_in_words():
    gone = FileNotFoundError(errno.ENOENT, "No such file or directory")
    with pytest.raises(download.Failed) as raised:
        fetching(FakeHost(), scripted(raises=gone))
    assert str(raised.value) == (
        f"Could not download release.json from {URL}: could not run "
        "/usr/bin/curl (No such file or directory)."
    )


@pytest.mark.parametrize(
    ("code", "said"),
    [
        (b"204", "answered HTTP 204, not 200"),
        (b"302", "answered HTTP 302, not 200"),
        (b"200x", "could not be read (200x)."),
        (b"0200", "could not be read (0200)."),
        (b"20", "could not be read (20)."),
        (b"", "could not be read (nothing)."),
        (b"warning\n200", "could not be read (warning\\x0a200)."),
    ],
)
def test_status_0_succeeds_only_with_exactly_200(code, said):
    refused = failure(scripted(code=code))
    assert said in str(refused) and refused.status == 0


# Every status of each class, written out, and what its class says.
TLS = (
    "the secure (TLS) connection failed, or the server's certificate is not "
    "one this host's certificate authorities (/etc/ssl/certs/ca-certificates.crt) "
    "trust, as when a proxy or firewall intercepts HTTPS"
)
REDIRECTED = "it was redirected more than 5 times, or to an address that is not HTTPS"
LOST = "the connection failed before the whole file came"
CLASSES = [
    (6, "this host could not resolve the server's name; check its DNS settings"),
    (
        7,
        "this host could not connect to the server; check that it reaches the "
        "internet over HTTPS directly (the installer uses no proxy)",
    ),
    (
        28,
        "it did not finish within its time limits (60 s in all, 10 s to "
        "connect); curl gave up after 0.0 s",
    ),
    *((status, TLS) for status in (35, 51, 53, 54, 58, 59, 60, 77, 83, 90, 91)),
    (22, "the server answered HTTP 404"),
    (1, REDIRECTED),
    (47, REDIRECTED),
    (63, "it is larger than 65536 bytes"),
    *(
        (
            status,
            f"this host could not write the download into {LAYOUT.work_dir}, "
            "or ran short of memory",
        )
        for status in (23, 26, 27)
    ),
    *((status, LOST) for status in (16, 18, 52, 55, 56, 92)),
    (2, "curl failed with status 2"),
    (99, "curl failed with status 99"),
]


@pytest.mark.parametrize(("status", "words"), CLASSES)
def test_each_curl_status_says_its_class_and_curls_own_first_line(status, words):
    code = b"404" if status == 22 else b"000"
    said = f"curl: ({status}) what curl said\nmore\n".encode()
    refused = failure(scripted(status, said, code))
    assert str(refused) == (
        f"Could not download release.json from {URL}: {words}; curl said: "
        f"curl: ({status}) what curl said."
    )
    assert (refused.status, refused.http) == (status, code.decode())


def test_curls_own_timeout_says_its_limits_and_the_time_it_took():
    # R-PROC-1: what, the limit and the elapsed time, for curl's own 28.
    ended = Result(Ended(28, 10.04), b"curl: (28) Failed to connect\n000")
    assert str(download.refusal(ended, "x", URL, LIMIT, 45, LAYOUT.work_dir)) == (
        f"Could not download x from {URL}: it did not finish within its time "
        "limits (45 s in all, 10 s to connect); curl gave up after 10.0 s; "
        "curl said: curl: (28) Failed to connect."
    )


def test_curls_line_is_shown_bounded_and_plain_and_a_code_it_lacks_is_said():
    refused = failure(scripted(22, b"\x1b[2J" + b" x" * 150 + b"\n", b""))
    assert (
        "the server answered with an HTTP error (its code could not be read); "
        "curl said: \\x1b[2J x x"
    ) in str(refused)
    assert "... (304 characters)." in str(refused)
    assert str(failure(scripted(6, b"", b"000"))).endswith("DNS settings.")
    # Exactly three digits last: a fourth before them is no code.
    assert failure(scripted(22, b"curl: (22) x\n", b"1404")).http is None


@pytest.mark.parametrize(
    ("ends", "said"),
    [
        ({"timed_out": True}, "it did not finish within its limit"),
        ({"overflowed": True}, "it wrote more output than its limit"),
        ({"status": -9}, "curl was ended by signal 9"),
    ],
)
def test_a_call_stopped_or_signalled_says_so(ends, said):
    refused = failure(scripted(**{"status": 0, **ends}))
    assert said in str(refused)


def test_an_interrupt_goes_on():
    with pytest.raises(Interrupted):
        fetching(FakeHost(), scripted(raises=Interrupted(15)))


def received(plant, limit=LIMIT):
    """What ``received`` gives for what ``plant(host)`` put in the work
    directory at ``got``, or the refusal's words."""
    host = FakeHost()
    host.plant_dir(LAYOUT.work_dir, mode=0o700)
    plant(host, LAYOUT.work_dir / "got")
    work = host.durable().open_trusted(LAYOUT.work_dir)
    try:
        return download.received(LAYOUT, host.durable(), work, "got", limit)
    except download.Failed as refused:
        return str(refused)


def test_the_download_is_read_whole_up_to_its_limit_and_refused_past_it():
    assert received(lambda host, at: host.plant(at, b"x" * 10), limit=10) == b"x" * 10
    assert received(lambda host, at: host.plant(at)) == b""
    assert received(lambda host, at: None) == (
        f"curl wrote no file at {LAYOUT.work_dir}/got."
    )
    assert received(lambda host, at: host.plant(at, b"x" * 11), limit=10) == (
        f"The download {LAYOUT.work_dir}/got is larger than 10 bytes, which "
        "curl's limit should have stopped."
    )


@pytest.mark.parametrize(
    ("plant", "said"),
    [
        (
            lambda host, at: host.plant_link(at, "/etc/shadow"),
            "a link, which is never followed.",
        ),
        (lambda host, at: host.plant_fifo(at), "is not a regular file."),
        (lambda host, at: host.plant(at, uid=1000), "not root's alone"),
        (
            lambda host, at: (host.plant(at), host.fs_link(at, at.parent / "also")),
            "not root's alone, with one name",
        ),
    ],
)
def test_the_download_is_refused_unless_root_s_alone_and_regular(plant, said):
    assert said in received(plant)


@pytest.mark.parametrize(
    ("at", "said"),
    [
        (0, "could not be opened (I/O error)."),
        (1, "could not be read (I/O error)."),
        (2, "could not be read (I/O error)."),
    ],
)
def test_a_failed_open_or_read_says_why(at, said):
    # Operations from the open: fs_open_read_at, fs_fstat, fs_read.
    host = FakeHost()
    host.plant(LAYOUT.work_dir / "got")
    work = host.durable().open_trusted(LAYOUT.work_dir)
    host.failures[len(host.operations) + at] = OSError(errno.EIO, "I/O error")
    with pytest.raises(download.Failed) as raised:
        download.received(LAYOUT, host.durable(), work, "got", LIMIT)
    assert str(raised.value) == f"The download {LAYOUT.work_dir}/got {said}"


def test_fetch_never_writes_cosigns_temporary_file():
    # The other way from get's: cosign's temporary file is durable's,
    # made fresh for curl to write in place, never removed by fetch.
    host = FakeHost()
    host.plant(COSIGN_TEMP, b"made", mode=0o755)
    host.plant_dir(LAYOUT.work_dir, mode=0o700)
    store = host.durable()
    work = store.open_trusted(LAYOUT.work_dir)
    start = len(host.operations)
    with pytest.raises(ValueError, match=f"not a name in {LAYOUT.work_dir}"):
        download.fetch(
            LAYOUT, host.run, store, work, "x", URL, COSIGN_TEMP, 256 << 20, 900
        )
    assert "fs_unlink_at" not in [op[0] for op in host.operations[start:]]
    assert (host.read(COSIGN_TEMP), host.curl.calls) == (b"made", [])


def test_a_call_its_guards_refuse_removes_nothing_first():
    host = FakeHost()
    host.plant(OUTPUT, b"partial")
    store = host.durable()
    work = store.open_trusted(LAYOUT.work_dir)
    with pytest.raises(ValueError):
        download.fetch(
            LAYOUT, host.run, store, work, "x", URL, OUTPUT, (16 << 20) + 1, 60
        )
    assert (host.read(OUTPUT), host.curl.calls) == (b"partial", [])


def test_a_failed_removal_of_an_earlier_tries_file_says_why():
    host = FakeHost()
    host.plant(OUTPUT, b"partial")
    store = host.durable()
    work = store.open_trusted(LAYOUT.work_dir)
    host.failures[len(host.operations)] = OSError(errno.EROFS, "Read-only")
    with pytest.raises(download.Failed) as raised:
        download.fetch(LAYOUT, host.run, store, work, "x", URL, OUTPUT, LIMIT, 60)
    assert str(raised.value) == (
        f"Could not download x from {URL}: could not remove an earlier try's "
        f"file {OUTPUT} (Read-only)."
    )
    assert host.curl.calls == []


@pytest.mark.parametrize(
    ("size", "limit", "asked"),
    [
        (150_000, 200_000, [65536, 65536, 65536, 50_001]),
        (150_000, 100_000, [65536, 34_465, 0]),
    ],
)
def test_the_download_is_read_in_chunks_never_more_than_one_past(size, limit, asked):
    # Each read allocates what it asks: 64 KiB at most, never the limit.
    host = FakeHost()
    host.plant(LAYOUT.work_dir / "got", b"x" * size)
    work = host.durable().open_trusted(LAYOUT.work_dir)
    with contextlib.suppress(download.Failed):
        download.received(LAYOUT, host.durable(), work, "got", limit)
    reads = [op[2] for op in host.operations if op[0] == "fs_read"]
    assert reads == asked
