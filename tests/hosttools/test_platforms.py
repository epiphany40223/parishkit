"""The supported-platform table and the platform checks (tier L).

Every check against the fake host, passing and failing; each failing
case changes one fact of a healthy host, so it also shows that every
other check still runs and passes (no stop at the first failure). The
product is no real one: its ``Needs`` name a program of no real package
and an endpoint at example.org. The real machine's answers (Ubuntu
24.04's os-release, uname, a GNU program's version) are the tier P
test's, in the CI job's container (tests/sync/host/process).
"""

import io
import itertools
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import layout, platforms, policy, timer
from parishkit.hosttools.layout import (
    OS_RELEASE,
    OS_RELEASE_FALLBACK,
    SELINUX_ENFORCE,
    SSH,
    SSHD,
    SYSTEMD_BOOTED,
    TIMEDATECTL,
)
from parishkit.hosttools.platforms import PASS, REFUSE, WARN, Needs, Program
from parishkit.hosttools.supervise import Interrupted, Supervisor, Unfinished

from .fakecurl import scripted
from .fakefs import Clock
from .fakehost import FakeHost
from .fakeproduct import FILES
from .fakeprogram import Outcome, ended
from .neutral import SECRETS
from .test_policy import DIRECTORY, OWNER, PLACE, at, content
from .test_supervise import Fake

# Releases of no real distribution, for the words of a set of several.
OTHER = platforms.Release("examplix", "9", "Examplix", "2031-01-31", "debian")

UBUNTU = b'PRETTY_NAME="Ubuntu 24.04.1 LTS"\nID=ubuntu\nVERSION_ID="24.04"\n'
# 2026-12-19T12:00:00Z, far from Ubuntu 24.04's end.
NOW = 1_797_681_600
DAY = 86_400
# What a current OpenSSH says: the client's key exchanges, one a line, and
# the server's effective configuration, one key and its value a line.
CLIENT_KEX = "curve25519-sha256\nmlkem768x25519-sha256\nsntrup761x25519-sha512\n"
SERVER = (
    "port 22\n"
    "kexalgorithms mlkem768x25519-sha256,curve25519-sha256\n"
    "pubkeyauthentication yes\n"
)

# Docker Engine's floors for CVE-2024-29018: fixed in 26.0.0, and
# backported to 25.0.5 and 23.0.11 (24 never had the fix).
DOCKER_FLOORS = ((26, 0, 0), (25, 0, 5), (23, 0, 11))
# The product's programs: one whose version is asked of its service, with
# backported floors, and one that need only be there. A distribution's suffix
# (Ubuntu's "+ds1-0ubuntu1~24.04.1") is outside the version's group.
SYSTEMCTL = PurePosixPath("/usr/bin/systemctl")
TOOL = Program(
    PurePosixPath("/usr/bin/exampled"),
    "exampled-ce",
    "The product runs its services with it.",
    version=("version", "--short"),
    pattern=r"([0-9]+\.[0-9]+\.[0-9]+)(?:[+~-][0-9A-Za-z.+~-]*)?",
    floors=DOCKER_FLOORS,
    wanted="exampled 26.0.0 or newer (or 25.0.5 or a later 25, or 23.0.11 or "
    "a later 23)",
    service=(SYSTEMCTL, "exampled.service"),
    silent="Read its log.",
    note="This restarts it.",
)
RUNS = ("is-active", "exampled.service")
PLAIN = Program(
    PurePosixPath("/usr/bin/examplejq"),
    "examplejq",
    "The product's upgrade reads its record with it.",
)
WORDED = Program(
    PurePosixPath("/usr/bin/exampletimeout"),
    "coreutils",
    "Its limits need GNU's.",
    version=("--version",),
    pattern=r"exampletimeout \(GNU coreutils\) .*",
    wanted="GNU's exampletimeout",
)
URL = "https://releases.example.org/"
# The example product supports Ubuntu 24.04 alone, as both products do
# today, so a refusal names one release; the whole set has its own tests.
RELEASES = (platforms.UBUNTU_2404,)
NEEDS = Needs("example", "docker", RELEASES, (TOOL, PLAIN, WORDED), (URL,))


class Answers:
    """A fake program answering each argument list with its ``Outcome``;
    one with no answer fails the test."""

    def __init__(self, answers):
        self.answers = dict(answers)
        self.calls = []

    def __call__(self, argv, call):
        """Answer one call."""
        arguments = tuple(argv[1:])
        self.calls.append(arguments)
        if arguments not in self.answers:
            raise AssertionError(f"no answer for {argv[0]} {arguments}")
        return ended(self.answers[arguments], call)


def answer(text, status=0):
    """A program's end: its status and what it wrote."""
    return Outcome(status, text.encode())


def healthy():
    """A host every check passes: the platform (``supported``), the
    product's programs, and its endpoint answering."""
    programs = {
        TOOL.path: {TOOL.version: answer("27.4.1\n")},
        SYSTEMCTL: {RUNS: answer("active\n")},
        PLAIN.path: {},
        WORDED.path: {
            WORDED.version: answer("exampletimeout (GNU coreutils) 9.4\nmore\n")
        },
    }
    return supported(FakeHost(), programs, (URL,))


def supported(host, programs, urls):
    """``host`` as one every platform check passes: Ubuntu 24.04 (its
    os-release a link to the fallback, as there), started by systemd, no
    SELinux, OpenSSH with a post-quantum key exchange both ways, a
    synchronized clock; with ``programs`` (each path to its answers) and
    each of ``urls`` answering. A product's tests use it too."""
    host.wall = Clock(NOW)
    host.plant_dir(SYSTEMD_BOOTED)
    host.plant(OS_RELEASE_FALLBACK, UBUNTU, mode=0o644)
    host.plant_link(OS_RELEASE, "../usr/lib/os-release")
    own = {
        SSH: {("-Q", "kex"): answer(CLIENT_KEX)},
        SSHD: {("-T",): answer(SERVER)},
        TIMEDATECTL: {
            ("show", "--property=NTPSynchronized", "--value"): answer("yes\n")
        },
    }
    for path, answers in (own | programs).items():
        host.plant(path, b"\x7fELF", mode=0o755)
        host.programs[str(path)] = Answers(answers)
    for url in urls:
        host.curl.defaults[url] = scripted(code=b"200")
    return host


def findings(host, needs=NEEDS, now=NOW):
    """Every check's finding on ``host``, by check name."""
    found = platforms.findings(host.durable(), host.run, now, host.machine(), needs)
    names = [finding.check for finding in found]
    assert len(names) == len(set(names))
    return {finding.check: finding for finding in found}


def verdicts(found):
    """Each check's verdict."""
    return {check: finding.verdict for check, finding in found.items()}


CHECKS = [
    "Linux, Python, root",
    "Machine",
    "systemd",
    "Release",
    "End of support",
    "SELinux",
    "Post-quantum SSH",
    "Other products",
    "exampled",
    "examplejq",
    "exampletimeout",
    "Clock",
    URL,
]


def test_a_healthy_host_passes_every_check_in_order_and_changes_nothing():
    host = healthy()
    before = host.snapshot()
    found = findings(host)
    assert list(found) == CHECKS
    assert set(verdicts(found).values()) == {PASS}
    assert found["Release"].text == "Ubuntu 24.04"
    assert found["exampled"].text == "exampled 27.4.1"
    assert found[URL].text == "answered HTTP 200"
    # Read-only: the tree is as it was, and nothing but looks was tried.
    assert host.snapshot() == before
    assert set(host.operation_names()) <= {
        "fs_lstat",
        "fs_open_read",
        "fs_read",
        "fs_close",
    }
    # The endpoint was asked for its headers alone, keeping nothing.
    ((*_, url),) = host.curl.calls
    assert url == URL and "--head" in host.curl.calls[0]
    assert host.curl.calls[0][host.curl.calls[0].index("-o") + 1] == "/dev/null"


def test_calls_names_every_call_the_checks_make_and_no_other():
    host = healthy()
    findings(host)
    assert {call.argv for call in host.calls} == platforms.calls(NEEDS)
    assert len(host.calls) == len(platforms.calls(NEEDS))


def change(host, path, content=None, mode=0o644):
    """Replace what is at ``path`` (a file of ``content``, or nothing)."""
    host.durable().remove(path)
    if content is not None:
        host.plant(path, content, mode=mode)


def kex(host, program, text, status=0):
    """Make an OpenSSH program answer its question otherwise."""
    (arguments,) = host.programs[str(program)].answers
    host.programs[str(program)].answers[arguments] = answer(text, status)


def version(host, text, status=0):
    """Make the product's versioned program answer otherwise."""
    host.programs[str(TOOL.path)].answers[TOOL.version] = answer(text, status)


def synchronized(host, text, status=0):
    """Make timedatectl answer otherwise."""
    (arguments,) = host.programs[str(TIMEDATECTL)].answers
    host.programs[str(TIMEDATECTL)].answers[arguments] = answer(text, status)


def gone(host, path):
    """Remove a program."""
    host.durable().remove(path)


# Each case: what it changes on a healthy host, the one check that then
# fails, its verdict, and words its text must have.
CASES = {
    "an arm64 machine": (
        lambda host: setattr(host, "architecture", "aarch64"),
        "Machine",
        REFUSE,
        ["This host is aarch64", "x86_64 only", "Use an x86_64 host"],
    ),
    "no systemd": (
        lambda host: host.plant(SYSTEMD_BOOTED, b""),
        "systemd",
        REFUSE,
        ["not started by systemd", f"{SYSTEMD_BOOTED} is not a directory"],
    ),
    "SELinux enforcing": (
        lambda host: host.plant(SELINUX_ENFORCE, b"1\n", mode=0o644),
        "SELinux",
        REFUSE,
        ["SELinux is enforcing", "SELINUX=disabled in /etc/selinux/config"],
    ),
    "SELinux permissive": (
        lambda host: host.plant(SELINUX_ENFORCE, b"0", mode=0o644),
        "SELinux",
        WARN,
        ["permissive mode", "allowed for now; if", "SELINUX=disabled"],
    ),
    "SELinux's mode unreadable": (
        lambda host: host.plant_fifo(SELINUX_ENFORCE),
        "SELinux",
        REFUSE,
        [f"{SELINUX_ENFORCE} could not be read"],
    ),
    "SELinux's mode unknown": (
        lambda host: host.plant(SELINUX_ENFORCE, b"2\x1b", mode=0o644),
        "SELinux",
        REFUSE,
        ["SELinux's mode could not be read (2\\x1b)"],
    ),
    "no ssh": (
        lambda host: gone(host, SSH),
        "Post-quantum SSH",
        REFUSE,
        ["/usr/bin/ssh is not installed", "openssh-client"],
    ),
    "a classical ssh": (
        lambda host: kex(host, SSH, "curve25519-sha256\n"),
        "Post-quantum SSH",
        REFUSE,
        ["ssh -Q kex lists none of mlkem768x25519-sha256", "OpenSSH 8.9"],
    ),
    "a server whose policy removed them": (
        lambda host: kex(host, SSHD, "kexalgorithms curve25519-sha256\n"),
        "Post-quantum SSH",
        REFUSE,
        ["sshd -T lists none of", "KexAlgorithms"],
    ),
    "a server that cannot say": (
        lambda host: kex(host, SSHD, "Missing privilege separation directory", 255),
        "Post-quantum SSH",
        REFUSE,
        [
            "sshd -T failed (sshd exited with status 255: Missing privilege",
            "/run/sshd",
            "start the SSH server (sudo systemctl start ssh), then run the check",
        ],
    ),
    "another product on Docker": (
        lambda host: host.plant_dir("/var/lib/parishkit-stewardship"),
        "Other products",
        WARN,
        ["Stewardship's tools (/var/lib/parishkit-stewardship)", "advised"],
    ),
    "another product on Podman": (
        lambda host: host.plant_dir("/etc/parishkit-sync"),
        "Other products",
        REFUSE,
        ["Sync's tools (/etc/parishkit-sync)", "Sync runs on podman", "never share"],
    ),
    "the program missing": (
        lambda host: gone(host, TOOL.path),
        "exampled",
        REFUSE,
        ["/usr/bin/exampled is not installed", "runs its services", "exampled-ce"],
    ),
    "a plain program missing": (
        lambda host: gone(host, PLAIN.path),
        "examplejq",
        REFUSE,
        ["/usr/bin/examplejq is not installed", "Install the examplejq package"],
    ),
    "a directory where a program belongs": (
        lambda host: (gone(host, PLAIN.path), host.plant_dir(PLAIN.path)),
        "examplejq",
        REFUSE,
        ["/usr/bin/examplejq is not a program"],
    ),
    "the program too old": (
        lambda host: version(host, "25.0.4\n"),
        "exampled",
        REFUSE,
        [
            "exampled is 25.0.4, but exampled 26.0.0 or newer",
            "Upgrade the exampled-ce package. This restarts it.",
        ],
    ),
    "a series the fix never reached": (
        lambda host: version(host, "24.9.9\n"),
        "exampled",
        REFUSE,
        ["exampled is 24.9.9"],
    ),
    "its version unreadable": (
        lambda host: version(host, "exampled version 27\n"),
        "exampled",
        REFUSE,
        [
            "exampled answered exampled version 27, but exampled 26.0.0",
            "Install a released version of the exampled-ce package. This restarts it.",
        ],
    ),
    "its version not given": (
        lambda host: version(host, "Cannot connect to the daemon\n", 1),
        "exampled",
        REFUSE,
        [
            "exampled did not answer when asked for its version (exampled exited "
            "with status 1: Cannot connect to the daemon)",
            "Read its log.",
        ],
    ),
    "a version said by a program that failed": (
        lambda host: version(host, "27.4.1\n", 1),
        "exampled",
        REFUSE,
        ["did not answer", "(exampled exited with status 1: 27.4.1)"],
    ),
    "a program that cannot be started": (
        lambda host: host.programs[str(WORDED.path)].answers.update(
            {WORDED.version: Outcome(raises=PermissionError(13, "denied"))}
        ),
        "exampletimeout",
        REFUSE,
        [
            f"({WORDED.path} could not be run: ",
            "Install the coreutils package, or reinstall it if it is there.",
        ],
    ),
    "a series the fix never reached, at its newest": (
        lambda host: version(host, "24.0.9\n"),
        "exampled",
        REFUSE,
        ["exampled is 24.0.9", "or 23.0.11 or a later 23"],
    ),
    "not GNU's": (
        lambda host: host.programs[str(WORDED.path)].answers.update(
            {WORDED.version: answer("exampletimeout (BusyBox) 1.36\n")}
        ),
        "exampletimeout",
        REFUSE,
        ["GNU's exampletimeout is needed"],
    ),
    "the clock not synchronized": (
        lambda host: synchronized(host, "no\n"),
        "Clock",
        REFUSE,
        ["The clock is not synchronized", "rtcsync", "timedatectl set-ntp true"],
    ),
    "the clock's answer empty": (
        lambda host: synchronized(host, ""),
        "Clock",
        REFUSE,
        ["could not be told (it answered nothing)"],
    ),
    "the clock's answer not the value alone": (
        lambda host: synchronized(host, "NTPSynchronized=yes\n"),
        "Clock",
        REFUSE,
        ["could not be told (it answered NTPSynchronized=yes)"],
    ),
    "the clock's state unknown": (
        lambda host: synchronized(host, "Failed to connect to bus\n", 1),
        "Clock",
        REFUSE,
        ["could not be told (timedatectl exited with status 1: Failed"],
    ),
    "no timedatectl": (
        lambda host: gone(host, TIMEDATECTL),
        "Clock",
        REFUSE,
        ["/usr/bin/timedatectl is not installed"],
    ),
    "the endpoint unresolved": (
        lambda host: host.curl.scripted.append(
            scripted(6, b"curl: (6) Could not resolve host\n", b"000")
        ),
        URL,
        REFUSE,
        ["could not resolve its name", "DNS", "ask whoever runs the network"],
    ),
    "the endpoint unconnected": (
        lambda host: host.curl.scripted.append(scripted(7, b"", b"000")),
        URL,
        REFUSE,
        ["could not connect", "no proxy"],
    ),
    "the endpoint slow": (
        lambda host: host.curl.scripted.append(scripted(28, b"", b"000")),
        URL,
        REFUSE,
        ["did not answer within 20 s"],
    ),
    "the endpoint's certificate untrusted": (
        lambda host: host.curl.scripted.append(scripted(60, b"", b"000")),
        URL,
        REFUSE,
        ["secure (TLS) connection failed", "intercepts HTTPS"],
    ),
    "curl ended well with no HTTP answer": (
        lambda host: host.curl.scripted.append(scripted(0, b"", b"000")),
        URL,
        REFUSE,
        ["it gave no answer (curl exited with status 0: 000)"],
    ),
    "curl stopped at its limit": (
        lambda host: host.curl.scripted.append(scripted(timed_out=True, code=b"")),
        URL,
        REFUSE,
        ["it gave no answer (it did not finish within its limit)"],
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_each_check_fails_alone_and_every_other_still_runs(case):
    make, check, verdict, words = CASES[case]
    host = healthy()
    make(host)
    found = findings(host)
    assert list(found) == CHECKS
    expected = dict.fromkeys(CHECKS, PASS) | {check: verdict}
    assert verdicts(found) == expected
    for word in words:
        assert word in found[check].text


@pytest.mark.parametrize(
    ("end", "words"),
    [
        (answer("inactive\n", 3), "exampled is not running (exampled.service is inac"),
        (answer("inactive\n", 4), "exampled is not running (exampled.service is inac"),
        (answer("no bus\n", 1), "Whether exampled runs could not be told (systemctl"),
        (Outcome(timed_out=True), "(it did not finish within its limit)"),
    ],
)
def test_a_program_whose_service_is_not_known_to_run_is_never_asked(end, words):
    # Asking could start it: Docker's socket does, and the site with it.
    host = healthy()
    host.programs[str(SYSTEMCTL)].answers[RUNS] = end
    found = findings(host)
    assert verdicts(found) == dict.fromkeys(CHECKS, PASS) | {"exampled": REFUSE}
    assert words in found["exampled"].text
    assert "Start it (sudo systemctl start exampled.service)" in found["exampled"].text
    assert str(TOOL.path) not in {call.argv[0] for call in host.calls}


def test_a_warning_before_the_version_is_not_taken_for_it():
    # A call's standard error comes in the same answer.
    host = healthy()
    version(host, "WARNING: Error loading config file\n27.4.1\n")
    assert findings(host)["exampled"].text == "exampled 27.4.1"


def test_any_http_answer_counts_as_reached():
    host = healthy()
    host.curl.scripted.append(scripted(code=b"401"))
    assert findings(host)[URL].text == "answered HTTP 401"


@pytest.mark.parametrize(
    ("said", "seen"),
    [
        ("25.0.5+dfsg1\n", "exampled 25.0.5"),
        ("23.0.11\n", "exampled 23.0.11"),
        # Ubuntu's own build's suffix stays outside the version.
        ("24.0.7-0ubuntu4.1\n", None),
        ("26.1.3+ds1-0ubuntu1~24.04.1\n", "exampled 26.1.3"),
    ],
)
def test_a_backported_fix_is_accepted_and_a_suffix_is_no_version(said, seen):
    host = healthy()
    version(host, said)
    found = findings(host)["exampled"]
    if seen is None:
        assert found.verdict == REFUSE and "exampled is 24.0.7," in found.text
    else:
        assert (found.verdict, found.text) == (PASS, seen)


# A program whose pattern's group is wider than a version, and whose
# floor has three parts though it says two (as jq says "jq-1.7").
WIDE = Program(
    PurePosixPath("/usr/bin/examplewide"),
    "examplewide",
    "The product reads with it.",
    version=("--version",),
    pattern=r"examplewide-(.+)",
    floors=((1, 7, 0),),
    wanted="examplewide 1.7 or newer",
)


@pytest.mark.parametrize(
    ("said", "verdict", "words"),
    [
        # Two parts at a three-part floor: 1.7 is 1.7.0.
        ("examplewide-1.7", PASS, "examplewide 1.7"),
        ("examplewide-1.6.9", REFUSE, "examplewide is 1.6.9,"),
        # What the group caught is no version: refused, never an error.
        ("examplewide-1.7.1+ds1", REFUSE, "answered examplewide-1.7.1+ds1, but"),
        ("examplewide-1.2.", REFUSE, "answered examplewide-1.2., but"),
    ],
)
def test_a_version_of_another_form_is_compared_or_refused(said, verdict, words):
    host = healthy()
    host.plant(WIDE.path, b"\x7fELF", mode=0o755)
    host.programs[str(WIDE.path)] = Answers({WIDE.version: answer(said + "\n")})
    needs = Needs("example", "docker", RELEASES, (WIDE,))
    found = findings(host, needs)["examplewide"]
    assert found.verdict == verdict
    assert words in found.text


@pytest.mark.parametrize("floors", [((1, "7"),), ("1.7",), ((),), ((1, True),)])
def test_a_floor_is_a_tuple_of_ints(floors):
    with pytest.raises(TypeError, match="a floor is a tuple of ints"):
        Program(PurePosixPath("/usr/bin/x"), "x", "Why.", floors=floors)


def test_an_error_in_one_check_is_its_refusal_and_the_rest_still_run():
    host = healthy()
    host.programs[str(TOOL.path)].answers[TOOL.version] = Outcome(
        raises=RuntimeError("its output could not be read back")
    )
    needs = Needs(
        "example",
        "docker",
        RELEASES,
        (TOOL, PLAIN, WORDED),
        (URL, "http://releases.example.org/"),
    )
    found = findings(host, needs)
    assert list(found) == [*CHECKS, "http://releases.example.org/"]
    refused = {check for check, verdict in verdicts(found).items() if verdict == REFUSE}
    assert refused == {"exampled", "http://releases.example.org/"}
    assert found["exampled"].text.startswith(
        "The check could not be made (its output could not be read back)"
    )
    assert "not a URL curl may be given" in found["http://releases.example.org/"].text


def test_a_lookup_left_running_ends_the_run():
    host = healthy()
    host.programs[str(SSHD)].answers[("-T",)] = Outcome(raises=Unfinished("sshd"))
    with pytest.raises(Unfinished):
        findings(host)


def test_every_failure_is_reported_at_once():
    host = healthy()
    host.architecture = "aarch64"
    host.plant(SYSTEMD_BOOTED, b"")
    gone(host, SSH)
    synchronized(host, "no\n")
    found = findings(host)
    assert [c for c, v in verdicts(found).items() if v == REFUSE] == [
        "Machine",
        "systemd",
        "Post-quantum SSH",
        "Clock",
    ]


@pytest.mark.parametrize(
    ("content", "seen"),
    [
        (b"ID=debian\nVERSION_ID=12\n", "This host is debian 12."),
        (b'ID=ubuntu\nVERSION_ID="22.04"\n', "This host is ubuntu 22.04."),
        # Only ID counts, never ID_LIKE (HT-R-001).
        (b"ID=examplix\nID_LIKE=ubuntu\nVERSION_ID=24.04\n", "examplix 24.04"),
        (b"NAME=x\n", "an unnamed system (no version)"),
    ],
)
def test_another_release_is_refused_and_its_end_is_not_asked(content, seen):
    host = healthy()
    change(host, OS_RELEASE_FALLBACK, content)
    found = findings(host)
    assert "End of support" not in found
    assert found["Release"].verdict == REFUSE
    assert seen in found["Release"].text
    assert "built and tested for Ubuntu 24.04 only" in found["Release"].text
    # SELinux is still checked (its steps by family: the next test).
    assert found["SELinux"].verdict == PASS


# Each family's steps in the SELinux and SSH refusals (HT-R-003), and
# both families' for a host in no row of the supported set.
DEBIAN_STEPS = (
    "To turn it off: set SELINUX=disabled in /etc/selinux/config, then reboot.",
    "newer (the openssh-client and openssh-server packages), and keep",
    "start the SSH server (sudo systemctl start ssh), then",
)
RHEL_STEPS = (
    "To turn it off: sudo grubby --update-kernel ALL --args selinux=0, then reboot.",
    "newer (the openssh-clients and openssh-server packages), and keep",
    "start the SSH server (sudo systemctl start sshd), then",
)
EVERY_FAMILYS_STEPS = (
    "To turn it off: set SELINUX=disabled in /etc/selinux/config, then reboot; "
    "or sudo grubby --update-kernel ALL --args selinux=0, then reboot.",
    "newer (the openssh-client and openssh-server packages, or the "
    "openssh-clients and openssh-server packages), and keep",
    "start the SSH server (sudo systemctl start ssh or sudo systemctl start "
    "sshd), then",
)


def family_steps(content):
    """The SELinux and SSH refusals' text on a healthy host whose release
    is ``content``, with SELinux enforcing and a server that will not
    say its key exchanges, for the example product (Ubuntu 24.04 alone,
    as both products support today)."""
    host = healthy()
    change(host, OS_RELEASE_FALLBACK, content)
    host.plant(SELINUX_ENFORCE, b"1\n", mode=0o644)
    kex(host, SSHD, "Missing privilege separation directory", 255)
    found = findings(host)
    assert found["Release"].verdict == REFUSE
    assert {found["SELinux"].verdict, found["Post-quantum SSH"].verdict} == {REFUSE}
    return found["SELinux"].text + " " + found["Post-quantum SSH"].text


@pytest.mark.parametrize(
    ("content", "steps"),
    [
        # In the supported set, outside the product's releases: its row
        # picks its family's steps alone.
        (b'ID=ubuntu\nVERSION_ID="26.04"\n', DEBIAN_STEPS),
        (b'ID=debian\nVERSION_ID="13"\n', DEBIAN_STEPS),
        (b'ID="rhel"\nVERSION_ID="10.1"\n', RHEL_STEPS),
        (b'ID="rocky"\nVERSION_ID="10.0"\n', RHEL_STEPS),
        # In no row, or unreadable: every family's.
        (b'ID="centos"\nID_LIKE="rhel fedora"\nVERSION_ID="10"\n', EVERY_FAMILYS_STEPS),
        (b'ID=ubuntu\nVERSION_ID="22.04"\n', EVERY_FAMILYS_STEPS),
        (b"x" * (64 * 1024 + 1), EVERY_FAMILYS_STEPS),
    ],
)
def test_outside_the_products_releases_the_steps_are_the_hosts_familys(content, steps):
    text = family_steps(content)
    for words in steps:
        assert words in text


def test_os_release_is_read_as_the_file_first():
    host = healthy()
    change(host, OS_RELEASE, b"ID=examplix\nVERSION_ID=9\n")
    assert "examplix 9" in findings(host)["Release"].text


@pytest.mark.parametrize(
    "plant",
    [
        lambda host: host.durable().remove(OS_RELEASE_FALLBACK),
        lambda host: change(host, OS_RELEASE_FALLBACK, b"x" * (64 * 1024 + 1)),
    ],
)
def test_an_unidentified_system_is_refused(plant):
    host = healthy()
    plant(host)
    found = findings(host)["Release"]
    assert found.verdict == REFUSE
    assert "a system that could not be identified" in found.text


@pytest.mark.parametrize(
    ("days", "verdict", "words"),
    [
        (91, PASS, "Ubuntu 24.04 until 2029-05-31"),
        (90, WARN, "ends on 2029-05-31, in 90 days"),
        (0, WARN, "ends on 2029-05-31, in 0 days"),
        (-1, WARN, "ended on 2029-05-31"),
    ],
)
def test_the_end_is_warned_of_from_90_days_and_never_refused(days, verdict, words):
    # 2029-05-31T00:00:00Z less ``days``, at noon (P-2d).
    now = 1_874_880_000 - days * DAY + DAY // 2
    found = findings(healthy(), now=now)["End of support"]
    assert (found.verdict, words in found.text) == (verdict, True)


@pytest.mark.parametrize(("days", "verdict"), [(0, WARN), (-1, REFUSE)])
def test_an_ended_release_is_refused_where_the_product_is_not_installed(days, verdict):
    # HT-R-005: from the day after the end date, for a first install.
    now = 1_874_880_000 - days * DAY + DAY // 2
    found = platforms.end_of_life(platforms.UBUNTU_2404, now, here=False)
    assert found.verdict == verdict


def test_an_interrupt_during_a_lookup_goes_on():
    host = healthy()
    host.programs[str(SSH)].answers[("-Q", "kex")] = Outcome(raises=Interrupted(15))
    with pytest.raises(Interrupted):
        findings(host)


def test_a_needs_endpoint_must_be_https():
    with pytest.raises(ValueError, match="not a URL curl may be given"):
        platforms.reach(healthy().run, "http://releases.example.org/")


@pytest.mark.parametrize(
    ("version", "floors", "accepted"),
    [
        ((26, 0, 0), DOCKER_FLOORS, True),
        ((29, 1, 0), DOCKER_FLOORS, True),
        ((25, 0, 5), DOCKER_FLOORS, True),
        ((25, 1, 0), DOCKER_FLOORS, True),
        ((25, 0, 4), DOCKER_FLOORS, False),
        # A series between two floors that the fix never reached: the
        # same-major rule alone accepts a backport, and the newest floor,
        # not the oldest, is the one any series meets.
        ((24, 0, 9), DOCKER_FLOORS, False),
        ((24, 9, 9), DOCKER_FLOORS, False),
        ((23, 0, 11), DOCKER_FLOORS, True),
        ((23, 0, 10), DOCKER_FLOORS, False),
        ((22, 9, 9), DOCKER_FLOORS, False),
        # Different lengths compare as if padded with zeros.
        ((1, 7), ((1, 7, 0),), True),
        ((1, 7, 0), ((1, 7),), True),
        ((1, 6, 9), ((1, 7),), False),
        ((1, 0, 0), (), True),
    ],
)
def test_a_version_is_accepted_from_the_newest_floor_or_its_own_series(
    version, floors, accepted
):
    assert platforms.accepted(version, floors) is accepted


def test_the_report_names_each_check_and_the_supported_set():
    host = healthy()
    host.architecture = "aarch64"
    lines, status = platforms.report(findings(host).values(), RELEASES)
    assert status == 1
    assert lines[0] == ("ok: Linux, Python, root: checked before this tool started")
    assert lines[1].startswith("refused: Machine: This host is aarch64.")
    # HT-R-002: the refusal's last line names the supported set.
    assert lines[-1] == (
        "1 of 13 checks refused this host. ParishKit's host tools support "
        "Ubuntu 24.04 (supported until 2029-05-31), on x86_64, booted with "
        "systemd, with SELinux not enforcing, and with an OpenSSH that "
        "offers a post-quantum key exchange. Nothing was changed."
    )


def test_a_report_with_warnings_alone_passes():
    host = healthy()
    host.plant(SELINUX_ENFORCE, b"0", mode=0o644)
    lines, status = platforms.report(findings(host).values(), RELEASES)
    assert (status, lines[-1]) == (
        0,
        "Every check passed, 1 with a warning. Nothing was changed.",
    )


LAYOUT = layout.Layout(
    product="Example",
    log=PurePosixPath("/var/log/parishkit/example-update.log"),
    log_label="update log",
    locks=layout.LockFiles(
        PurePosixPath("/run/parishkit-example-install.lock"),
        PurePosixPath("/run/parishkit-example-install.intent"),
        PurePosixPath("/run/parishkit-example-command.lock"),
    ),
    work_dir=PurePosixPath("/run/parishkit-example-update"),
    lib_dir=PurePosixPath("/usr/local/lib/parishkit-example"),
    cosign=PurePosixPath("/usr/local/lib/parishkit-example/cosign"),
    secrets=SECRETS,
)


def check_host(host, updates=None):
    """Run ``--check-host`` on ``host``, for a product with the update
    policy ``updates`` if given; return its status and output."""
    out, errors = io.StringIO(), io.StringIO()
    run = platforms.CheckHost(
        LAYOUT,
        host,
        Supervisor(Fake(), None, held=()),
        ("/usr/bin/python3", "-IS", "/usr/local/sbin/parishkit-example-update"),
        NEEDS,
        updates,
        terminal=out,
        errors=errors,
    )
    return run.perform(), out.getvalue(), errors.getvalue()


def test_check_host_says_every_result_and_writes_nothing():
    host = healthy()
    host.plant_dir("/var/log")
    host.plant_dir("/run")
    before = host.snapshot()
    status, out, errors = check_host(host)
    assert (status, errors) == (0, "")
    lines = out.splitlines()
    assert len(lines) == len(CHECKS) + 1
    assert lines[-1] == "Every check passed. Nothing was changed."
    # No log, no lock file, nothing else.
    assert host.snapshot() == before


def test_check_host_exits_1_when_a_check_refuses():
    host = healthy()
    gone(host, SSHD)
    status, out, _ = check_host(host)
    assert status == 1
    assert "refused: Post-quantum SSH: /usr/sbin/sshd is not installed" in out
    # A server not installed is to be installed, not started.
    assert "openssh-server packages" in out and "systemctl start" not in out
    assert "checks refused this host" in out.splitlines()[-1]


# The update policy it prints (HT-R-036, P-9; #3639).

FILE_SAYS = f"Update policy (from {PLACE.path}):"
OTHER_SAYS = "Update policy:"
DEFAULT_USED = "the default policy is used"
NIGHTLY = "02:00 and 05:00 (time zone America/New_York)"
INSTALLS = (
    "This policy lets updates install by themselves while the updater's timer is "
    "on. To see whether it is on, run: systemctl is-enabled "
    "parishkit-example-update.timer"
)
LOOKS = "the updater's timer may only look for a new release, once a day."
OFF = "Updates do not install by themselves: "
ON_HOLD = f"{OFF}the campaign hold is on, and it holds every release. For now, {LOOKS}"
WITHDRAWN = ", or none if the running release is withdrawn"
FIX = (
    "To fix this, correct the policy file (or write it again if it is missing), "
    "then run this check again."
)


def with_policy(
    data=None, copy=None, zone="Asia/Tokyo", mode=0o644, uid=OWNER, directory=0o755
):
    """A healthy host with the policy file and its last good copy, each if
    given, and systemd naming ``zone`` as the server's."""
    host = healthy()
    host.programs[str(TIMEDATECTL)].answers[platforms.ZONE_ASKED] = answer(f"{zone}\n")
    if data is not None:
        host.plant_dir(DIRECTORY.parent)
        host.plant_dir(DIRECTORY, mode=directory, uid=OWNER)
        host.plant(PLACE.path, data, mode=mode, uid=uid)
    if copy is not None:
        host.plant(FILES.policy, copy)
    return host


def policy_said(host, where=PLACE):
    """The lines ``--check-host`` prints of the policy on ``host``, having
    shown that it wrote nothing, the last good copy included, and that the
    checks' own lines and exit status are as without a policy; and that
    the server's zone was asked only if the default is what is used."""
    before = host.snapshot()
    plain = check_host(host)
    host.calls.clear()
    status, out, errors = check_host(host, (where, FILES))
    assert host.snapshot() == before and not host._handles
    assert (status, errors) == (plain[0], "")
    assert out.startswith(plain[1])
    lines = out.removeprefix(plain[1]).splitlines()
    asked = platforms.ZONE_CALL in {call.argv for call in host.calls}
    assert asked == any(DEFAULT_USED in line for line in lines)
    return lines


def settings(**changes):
    """The settings' lines, those of ``content()`` with ``changes``."""
    chosen = {
        "Check for new releases": "on",
        "Install updates automatically": "on",
        "Install how often": "at most once a day",
        "Start installing between": NIGHTLY,
        "Wait after a release is published": f"2 days{WITHDRAWN}",
        "Campaign hold": "off",
    }
    changes = {name.replace("_", " "): value for name, value in changes.items()}
    assert set(changes) <= set(chosen)
    return [f"  {name}: {value}" for name, value in (chosen | changes).items()]


HELD = settings(Install_updates_automatically="off, because of the warning above")


def test_a_good_policy_file_is_printed_in_plain_words():
    assert policy_said(with_policy(content())) == [FILE_SAYS, INSTALLS, *settings()]


def test_the_timer_it_names_is_the_products_unit():
    assert INSTALLS.split()[-1] in timer.units(NEEDS.product, 1)


@pytest.mark.parametrize(
    ("changes", "shown"),
    [
        (
            {"cadence": "hourly", "deferral_days": 1},
            {
                "Install_how_often": "at most once an hour",
                "Wait_after_a_release_is_published": f"1 day{WITHDRAWN}",
            },
        ),
        (
            {"cadence": "weekly", "weekday": "sunday", "deferral_days": 0},
            {
                "Install_how_often": "at most once a week, on Sunday",
                "Wait_after_a_release_is_published": "0 days",
            },
        ),
        *(
            (
                {"start": start, "end": "02:00"},
                {
                    "Start_installing_between": f"{start} and 02:00 the next day "
                    "(time zone America/New_York)"
                },
            )
            # Equal times are a whole day.
            for start in ("22:00", "02:00")
        ),
    ],
)
def test_each_cadence_and_window_is_printed(changes, shown):
    lines = policy_said(with_policy(content(**changes)))
    assert lines == [FILE_SAYS, INSTALLS, *settings(**shown)]


@pytest.mark.parametrize(
    "data",
    [
        *(
            content(
                check=check,
                install=install,
                campaign_hold=hold,
                cadence=cadence,
                weekday="sunday",
            )
            for check, install, hold, cadence in itertools.product(
                (True, False), (True, False), (True, False), policy.CADENCES
            )
        ),
        b"{",
    ],
)
def test_the_words_say_what_the_timer_may_do(data):
    # Rule: they promise what ``policy.decide`` allows inside the window
    # (here a Sunday's), no more and no less.
    host = with_policy(data, zone="America/New_York")
    loaded = platforms.update_policy(host.durable(), host.run, PLACE, FILES)
    may = policy.decide(loaded, at("2026-12-20T03:00-05:00"), synchronized=True)
    lines = policy_said(host)
    assert (INSTALLS in lines) == may.install
    looks = any(line.endswith(LOOKS) for line in lines)
    assert looks == (may.check and not may.install)


@pytest.mark.parametrize(
    ("changes", "plain", "shown"),
    [
        (
            {"install": False},
            f"{OFF}installing updates automatically is off. For now, {LOOKS}",
            {"Install_updates_automatically": "off"},
        ),
        (
            {"campaign_hold": True},
            ON_HOLD,
            {"Campaign_hold": "on"},
        ),
        # Held, the updater looks once a day whatever the cadence (P-21).
        (
            {"campaign_hold": True, "cadence": "weekly", "weekday": "friday"},
            ON_HOLD,
            {
                "Campaign_hold": "on",
                "Install_how_often": "at most once a week, on Friday",
            },
        ),
        # ``Loaded.barred`` says nothing of this one.
        (
            {"check": False},
            f"{OFF}checking for new releases is off.",
            {"Check_for_new_releases": "off"},
        ),
    ],
)
def test_a_policy_that_installs_nothing_says_why(changes, plain, shown):
    lines = policy_said(with_policy(content(**changes)))
    assert lines == [FILE_SAYS, plain, *settings(**shown)]


@pytest.mark.parametrize(
    ("given", "why"),
    [
        ({"data": b"{"}, "it is not whole JSON (line 1, column 2)"),
        ({"data": b""}, "it is empty"),
        ({"data": content(), "uid": 1234}, "it belongs to user 1234, not root or"),
        ({"data": content(), "mode": 0o666}, "it is writable by others than its"),
        ({"data": content(), "directory": 0o777}, f"its directory {DIRECTORY} is wr"),
    ],
)
def test_a_damaged_file_is_a_warning_and_its_copy_is_used(given, why):
    found = f"warning: {PLACE.path} cannot be used: {why}"
    lines = policy_said(with_policy(**given, copy=content()))
    assert lines[0] == OTHER_SAYS and lines[1].startswith(found)
    assert lines[1].endswith("; its last good copy is used.")
    assert lines[2:] == [FIX, INSTALLS, *settings()]
    # With no copy nothing is installed, though the default would.
    lines = policy_said(with_policy(**given, zone="America/New_York"))
    assert lines[0] == OTHER_SAYS and lines[1].startswith(found)
    assert lines[1].endswith("nothing is installed until the file is put right.")
    assert lines[2:] == [FIX, f"Until then, {LOOKS}", *HELD]


def test_with_no_file_and_no_copy_the_default_is_said_with_no_warning():
    lines = policy_said(with_policy(zone="America/New_York"))
    missing = (
        f"There is no {PLACE.path}; {DEFAULT_USED}. To choose other settings, "
        "write that file."
    )
    assert lines == [OTHER_SAYS, missing, INSTALLS, *settings()]


def test_with_no_file_its_last_good_copy_is_used_with_a_warning():
    lines = policy_said(with_policy(copy=content()))
    missing = f"warning: There is no {PLACE.path}; its last good copy is used."
    assert lines == [OTHER_SAYS, missing, FIX, INSTALLS, *settings()]
    lines = policy_said(with_policy(copy=b"{", zone="America/New_York"))
    assert lines[1].startswith(f"warning: There is no {PLACE.path}; its last good")
    assert lines[1].endswith("nothing is installed until the file is written again.")
    assert lines[2:] == [FIX, f"Until then, {LOOKS}", *HELD]


@pytest.mark.parametrize(
    ("said", "used"),
    [
        (answer("Asia/Tokyo\n"), "Asia/Tokyo"),
        (answer("Asia/Tokyo\n", 1), None),
        (answer("No/Where\n"), None),
        (Outcome(raises=OSError("it cannot be started")), None),
    ],
)
def test_the_defaults_window_is_in_the_servers_zone_or_utc(said, used):
    host = with_policy()
    host.programs[str(TIMEDATECTL)].answers[platforms.ZONE_ASKED] = said
    zone = used or "UTC, also used when the server's own cannot be told"
    window = f"  Start installing between: 02:00 and 05:00 (time zone {zone})"
    assert window in policy_said(host)


def test_text_from_the_policy_file_is_printed_escaped_and_bounded():
    # Rule: a value read from a file cannot move the cursor or fake a line,
    # and each is cut (``output.shown``); the file's size bounds how many.
    lines = policy_said(with_policy(content(**{"\x1b[2J\nok: fine": 1})))
    assert lines[1] == (
        f"warning: {PLACE.path} has fields not known here, passed over: "
        "\\x1b[2J\\x0aok: fine."
    )
    assert lines[2:] == [INSTALLS, *settings()]
    lines = policy_said(with_policy(content(time_zone="\u202e\n" + "x" * 3000)))
    assert "\\u202e\\x0a" in lines[1] and len(lines[1]) < 600


def test_a_time_zones_name_is_escaped_where_it_is_printed(monkeypatch):
    real = policy._zone
    monkeypatch.setattr(
        policy, "_zone", lambda name: real("UTC" if "\x1b" in name else name)
    )
    out = "\n".join(policy_said(with_policy(content(time_zone="A\x1b[2J"))))
    assert "(time zone A\\x1b[2J)" in out and "\x1b" not in out


def test_without_a_time_zone_database_it_says_that_nothing_is_installed(monkeypatch):
    monkeypatch.setattr(policy, "_zone", lambda name: None)
    assert policy_said(with_policy(content())) == [
        OTHER_SAYS,
        f"warning: This{policy.NO_ZONES.removeprefix('this')}.",
        "Until then, updates do not install by themselves and no new release is "
        "looked for.",
    ]


def test_a_refused_host_is_told_its_policy_and_still_refused():
    host = with_policy(content())
    gone(host, SSHD)
    # It says what the policy allows, not that updates will install.
    assert policy_said(host)[:2] == [FILE_SAYS, INSTALLS]
    assert check_host(host, (PLACE, FILES))[0] == 1


def test_a_product_without_campaigns_is_told_no_hold():
    where = policy.Place(PLACE.path, PLACE.owners)
    lines = policy_said(with_policy(content(campaign_hold=None)), where)
    assert lines == [FILE_SAYS, INSTALLS, *settings()[:-1]]


def test_a_policy_that_cannot_be_read_leaves_the_checks_result(monkeypatch):
    def broken(*arguments):
        """A fault of the reader's own."""
        raise RuntimeError("a fault\x1b[2J")

    monkeypatch.setattr(policy, "read", broken)
    assert policy_said(with_policy(content())) == [
        "warning: The update policy could not be read (a fault\\x1b[2J), so this "
        "check cannot say whether updates install by themselves. The result of the "
        "checks above stands."
    ]


@pytest.mark.parametrize(
    ("ending", "last"),
    [
        (Interrupted(15), "Stopped by signal 15; cleaning up.\n"),
        # The supervisor says this one.
        (Unfinished("timedatectl"), ""),
    ],
)
def test_what_ends_the_run_at_the_policy_loses_no_checks_result(ending, last):
    host = with_policy()
    _, plain, _ = check_host(host)
    asked = Outcome(raises=ending)
    host.programs[str(TIMEDATECTL)].answers[platforms.ZONE_ASKED] = asked
    status, out, _ = check_host(host, (PLACE, FILES))
    # Not the checks' 0; a real signal's is the supervisor's to give.
    assert (status, out) == (1, plain + last)


# The spec's supported-set table (docs/specs/host-tooling/spec.md,
# Supported set), copied: each release, its end (P-18), and whether its
# row marks anything "to confirm" or as an estimate (Rocky Linux's and
# AlmaLinux's are "as RHEL 10"). The copy is not read from the spec,
# which would make every edit of the spec run the host tools' CI jobs:
# change both together.
SPEC_TABLE = {
    "Ubuntu 24.04": ("2029-05-31", False),
    "Ubuntu 26.04": ("2031-05-29", True),
    "Debian 13": ("2028-08-09", True),
    "RHEL 10": ("2030-05-31", True),
    "Rocky Linux 10": ("2030-05-31", True),
    "AlmaLinux 10": ("2030-05-31", True),
}


def test_the_supported_set_is_the_spec_tables():
    # Six rows (P-2a), each with its end and, while the spec's table marks
    # anything to confirm or estimated, its note (#3611).
    assert {
        release.name: (release.end, bool(release.unconfirmed))
        for release in platforms.SUPPORTED
    } == SPEC_TABLE
    assert [release.name for release in platforms.SUPPORTED] == list(SPEC_TABLE)


def test_every_release_has_its_family():
    for release in platforms.SUPPORTED:
        assert release.family in platforms.FAMILIES
    families = {release.name: release.family for release in platforms.SUPPORTED}
    assert {name for name, family in families.items() if family == "rhel"} == {
        "RHEL 10",
        "Rocky Linux 10",
        "AlmaLinux 10",
    }


@pytest.mark.parametrize(
    ("content", "name"),
    [
        (b'ID=ubuntu\nVERSION_ID="24.04"\n', "Ubuntu 24.04"),
        (b'ID=ubuntu\nVERSION_ID="26.04"\n', "Ubuntu 26.04"),
        (b'ID=debian\nVERSION_ID="13"\n', "Debian 13"),
        # The RHEL family's VERSION_ID carries its minor release.
        (b'ID="rhel"\nID_LIKE="fedora"\nVERSION_ID="10.1"\n', "RHEL 10"),
        (b'ID="rocky"\nID_LIKE="rhel fedora"\nVERSION_ID="10.0"\n', "Rocky Linux 10"),
        (b'ID="almalinux"\nVERSION_ID="10.12"\n', "AlmaLinux 10"),
        (b'ID="rhel"\nVERSION_ID="10"\n', "RHEL 10"),
    ],
)
def test_each_supported_release_is_found_by_its_os_release(content, name):
    host = healthy()
    change(host, OS_RELEASE_FALLBACK, content)
    found = findings(host, Needs("example", "docker", platforms.SUPPORTED))
    assert (found["Release"].verdict, found["Release"].text) == (PASS, name)
    assert found["End of support"].verdict == PASS


@pytest.mark.parametrize(
    "content",
    [
        # A minor only where the family carries one, and only digits.
        b'ID=ubuntu\nVERSION_ID="24.04.1"\n',
        b'ID=debian\nVERSION_ID="13.2"\n',
        b'ID="rhel"\nVERSION_ID="10."\n',
        b'ID="rhel"\nVERSION_ID="10.1a"\n',
        b'ID="rhel"\nVERSION_ID="10.1.2"\n',
        b'ID="rhel"\nVERSION_ID="100"\n',
        b'ID="rhel"\nVERSION_ID="9.6"\n',
        b'ID="rhel"\nVERSION_ID="1.0"\n',
        b'ID="rhel"\nVERSION_ID="9.10"\n',
        b'ID="rhel"\nVERSION_ID="10a"\n',
        # The releases P-2a excludes.
        b'ID=ubuntu\nVERSION_ID="22.04"\n',
        b'ID=debian\nVERSION_ID="12"\n',
        # Never by ID_LIKE (HT-R-001).
        b'ID="centos"\nID_LIKE="rhel fedora"\nVERSION_ID="10"\n',
        b'ID="rhel"\n',
    ],
)
def test_a_release_outside_the_set_is_refused(content):
    host = healthy()
    change(host, OS_RELEASE_FALLBACK, content)
    found = findings(host, Needs("example", "docker", platforms.SUPPORTED))
    assert found["Release"].verdict == REFUSE
    named = (
        "Ubuntu 24.04 or Ubuntu 26.04 or Debian 13 or RHEL 10 or Rocky Linux 10 "
        "or AlmaLinux 10"
    )
    assert f"built and tested for {named} only" in found["Release"].text
    assert found["Release"].text.endswith(f"Use a host running {named}.")


RHEL = b'ID="rhel"\nVERSION_ID="10.1"\n'


def test_the_rhel_familys_words_for_selinux_and_ssh():
    host = healthy()
    change(host, OS_RELEASE_FALLBACK, RHEL)
    host.plant(SELINUX_ENFORCE, b"1\n", mode=0o644)
    kex(host, SSHD, "Missing privilege separation directory", 255)
    found = findings(host, Needs("example", "docker", platforms.SUPPORTED))
    assert "sudo grubby --update-kernel ALL --args selinux=0" in found["SELinux"].text
    assert "SELINUX=disabled" not in found["SELinux"].text
    ssh = found["Post-quantum SSH"].text
    assert "the openssh-clients and openssh-server packages" in ssh
    assert "sudo systemctl start sshd" in ssh


def test_the_runtime_words_of_both_families():
    _, install = platforms.runtime_words((platforms.UBUNTU_2404, platforms.RHEL_10))
    assert install == (
        "On Ubuntu or RHEL, install them with: sudo apt-get install python3 "
        "libpython3-stdlib or sudo dnf install python3 python3-libs"
    )


def test_the_runtime_words_of_one_release():
    assert platforms.runtime_words((platforms.UBUNTU_2404,)) == (
        "Ubuntu 24.04",
        "On Ubuntu, install them with: sudo apt-get install python3 libpython3-stdlib",
    )


def test_the_runtime_words_of_several_name_each_once():
    supported, install = platforms.runtime_words((platforms.UBUNTU_2404, OTHER))
    assert supported == "Ubuntu 24.04 or Examplix 9"
    # One family's command, said once; each distribution named.
    assert install == (
        "On Ubuntu or Examplix, install them with: "
        "sudo apt-get install python3 libpython3-stdlib"
    )
