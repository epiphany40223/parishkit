"""The distribution layer: packages and the firewall (tier L, #3611).

Every call the layer makes goes to a fake supervised call (``Runner``)
that answers from a script and records it, over a fake store (what is
installed where) and a fake supervisor (its clock and pause). Nothing
runs a real package manager or firewall: per HT-R-006 only CI's
disposable machines may, and that is the periodic job's part (P-2e).
"""

import json
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import distro, platforms, syscalls
from parishkit.hosttools.distro import ABSENT, LEFT, NO_CHAIN, OPENED, Refused
from parishkit.hosttools.layout import (
    DNF,
    DPKG_QUERY,
    FIREWALL_CMD,
    NFT,
    OS_RELEASE_FALLBACK,
    RPM,
    SYSTEMCTL,
    UFW,
)

from .fakefs import PowerCut
from .fakehost import FakeHost
from .fakeprogram import Outcome, ended

APT_GET = "/usr/bin/apt-get"
PACKAGES = ("podman", "curl")


class Supervisor:
    """The supervisor's clock and pause: a pause moves the clock to its
    end at once, and is recorded."""

    def __init__(self):
        self.time = 1000.0
        self.pauses = []
        self.syscalls = self

    def now(self):
        """The clock."""
        return self.time

    def pause(self, until):
        """Wait until ``until``: at once."""
        self.pauses.append(until)
        self.time = max(self.time, until)


class Runner:
    """A fake supervised call: each call gets the next scripted
    ``Outcome``, moves the clock on by its ``elapsed``, and is recorded;
    a call with no answer left fails the test."""

    def __init__(self, supervisor, outcomes):
        self.supervisor = supervisor
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, call):
        """Answer one call. In every test here ``change`` knows each change
        that the layer makes (#3659), and ``asks`` each lookup (#3685): the
        calls that have a lookup's limit."""
        self.calls.append(call)
        lookup = call.limit == distro.LOOK_LIMIT
        assert (distro.change(call.argv) is None) is lookup, call.argv
        assert distro.asks(call.argv) is lookup, call.argv
        if not self.outcomes:
            raise AssertionError(f"no answer for {call.argv}")
        outcome = self.outcomes.pop(0)
        self.supervisor.time += outcome.elapsed
        return ended(outcome, call)


class Store:
    """The durable store's look at a path: the programs ``present`` are
    there, and ``broken`` ones cannot be looked at."""

    def __init__(self, present=(), broken=()):
        self.present = set(present)
        self.broken = set(broken)

    def lstat(self, path):
        """Look at ``path``."""
        if path in self.broken:
            raise PermissionError(13, "Permission denied")
        if path not in self.present:
            raise FileNotFoundError(2, "No such file or directory")
        return object()


def out(text="", status=0, **how):
    """A program's end: its status and what it wrote."""
    return Outcome(status, text.encode(), **how)


def make(kind, outcomes, present=(), broken=()):
    """A layer of ``kind`` over a scripted runner; return it, the runner
    and the messages it said."""
    supervisor = Supervisor()
    runner = Runner(supervisor, outcomes)
    said = []
    layer = kind(runner, Store(present, broken), supervisor, said.append)
    return layer, runner, said


def argvs(runner):
    """Every call's arguments, in order."""
    return [call.argv for call in runner.calls]


def dpkg(**statuses):
    """dpkg-query's answer for ``PACKAGES``: each one's status word, or
    None for one dpkg does not know (status 1 then)."""
    lines = [
        f"dpkg-query: no packages found matching {name}"
        if word is None
        else f"{name} {word}"
        for name, word in statuses.items()
    ]
    return out("\n".join(lines) + "\n", 1 if None in statuses.values() else 0)


DPKG_CALL = (
    str(DPKG_QUERY),
    "--show",
    "--showformat=${Package} ${db:Status-Status}\\n",
    *PACKAGES,
)


def apt_argv(command, wait, *names):
    """apt-get's arguments for ``command``, as the layer writes them."""
    head = (APT_GET, "-o", f"DPkg::Lock::Timeout={wait}")
    if command == "update":
        return (*head, "update", "-q")
    return (
        *head,
        *("install", "-y", "-q", "--no-install-recommends", "--no-remove"),
        *("-o", "Dpkg::Options::=--force-confdef"),
        *("-o", "Dpkg::Options::=--force-confold"),
        *names,
    )


# ---- Packages: the Ubuntu/Debian family ----


def test_apt_installs_only_what_is_missing_with_its_commands_environment_and_limits():
    layer, runner, said = make(
        distro.Apt,
        [
            dpkg(podman="not-installed", curl="installed"),
            out(),
            out(),
            dpkg(podman="installed", curl="installed"),
        ],
    )
    assert layer.install(PACKAGES) == ("podman",)
    assert argvs(runner) == [
        DPKG_CALL,
        apt_argv("update", 600),
        apt_argv("install", 600, "podman"),
        DPKG_CALL,
    ]
    lookup, update, install, _ = runner.calls
    # Each lookup's limit, and each step's on top of its wait for locks;
    # each call's grace between TERM and KILL.
    assert (lookup.limit, update.limit, install.limit) == (30.0, 1500.0, 1500.0)
    assert {call.grace for call in runner.calls} == {10.0}
    # The fixed locale every child gets (R-OTH-9), and apt's own settings
    # on top; nothing else is inherited (PS-R-002).
    assert syscalls.environment_for(lookup) == syscalls.BASE_ENVIRONMENT
    assert syscalls.environment_for(install) == syscalls.BASE_ENVIRONMENT | {
        "DEBIAN_FRONTEND": "noninteractive",
        "NEEDRESTART_SUSPEND": "1",
        "UCF_FORCE_CONFFOLD": "1",
        "APT_LISTCHANGES_FRONTEND": "none",
    }
    assert syscalls.BASE_ENVIRONMENT["LC_ALL"] == "C.UTF-8"
    assert said == []


def test_nothing_is_run_but_the_lookup_when_every_package_is_installed():
    layer, runner, _ = make(distro.Apt, [dpkg(podman="installed", curl="installed")])
    assert layer.install(PACKAGES) == ()
    assert argvs(runner) == [DPKG_CALL]


def test_a_package_dpkg_does_not_know_is_missing():
    layer, _, _ = make(distro.Apt, [dpkg(podman=None, curl="config-files")])
    assert layer.missing(PACKAGES) == ("podman", "curl")


LOCK = (
    "E: Could not get lock /var/lib/apt/lists/lock. It is held by process 4321 "
    "(apt-get)\nE: Unable to lock directory /var/lib/apt/lists/\n"
)


def test_a_lock_is_waited_for_said_once_and_each_try_gets_what_is_left():
    layer, runner, said = make(
        distro.Apt,
        [
            dpkg(podman="not-installed", curl="installed"),
            out(LOCK, 100, elapsed=12.0),
            out(LOCK, 100, elapsed=3.0),
            out(),
            out(),
            dpkg(podman="installed", curl="installed"),
        ],
    )
    layer.install(PACKAGES)
    # 12 s, a 5 s pause, 3 s, another pause: what is left of 600 s.
    assert argvs(runner)[1:4] == [
        apt_argv("update", 600),
        apt_argv("update", 583),
        apt_argv("update", 575),
    ]
    assert layer.supervisor.pauses == [1017.0, 1025.0]
    # The install has a whole wait of its own.
    assert argvs(runner)[4] == apt_argv("install", 600, "podman")
    assert said == [
        "apt-get update is waiting for a lock (Could not get lock "
        "/var/lib/apt/lists/lock. It is held by process 4321 (apt-get)); trying "
        "again every 5 s, for up to 600 s."
    ]


def test_a_lock_wait_that_times_out_refuses_naming_the_lock_and_the_time():
    layer, runner, said = make(
        distro.Apt,
        [
            dpkg(podman="not-installed", curl="installed"),
            out(LOCK, 100, elapsed=300.0),
            out(LOCK, 100, elapsed=300.0),
        ],
    )
    with pytest.raises(Refused) as refusal:
        layer.install(PACKAGES)
    # The second try waited for what was left: 600 less 300 and a pause.
    assert argvs(runner)[2] == apt_argv("update", 295)
    assert str(refusal.value) == (
        "apt-get update could not get its lock within 600 s (it waited 605 s): "
        "Could not get lock /var/lib/apt/lists/lock. It is held by process 4321 "
        "(apt-get). Wait for what holds it to finish, then run the installer again."
    )
    assert len(said) == 1


def install_failing(outcome):
    """The refusal of an install that ends as ``outcome``."""
    layer, _, _ = make(
        distro.Apt,
        [dpkg(podman="not-installed", curl="installed"), out(), outcome],
    )
    with pytest.raises(Refused) as refusal:
        layer.install(PACKAGES)
    return str(refusal.value)


def test_a_failed_install_names_the_command_and_quotes_apts_last_lines():
    lines = "".join(f"line {n}\n" for n in range(1, 8)) + "E: Sub-process failed\n"
    said = install_failing(out(lines, 100))
    assert said.startswith(
        " ".join(apt_argv("install", 600, "podman")) + " exited with status 100; "
        "its last lines: line 4 | line 5 | line 6 | line 7 | E: Sub-process failed."
    )
    assert "line 3" not in said
    # dpkg may have run: how to finish its work.
    assert said.endswith(
        "If dpkg had started, its work may be half done: run sudo dpkg "
        "--configure -a, then run the installer again."
    )


def test_an_install_stopped_at_its_limit_says_dpkg_may_be_half_done():
    said = install_failing(out("Unpacking podman\n", timed_out=True, elapsed=1500.0))
    assert "did not finish within its limit (1500 s; it ran 1500 s)" in said
    assert "Unpacking podman." in said
    assert said.endswith(
        "apt-get was stopped before it ended, which can leave dpkg's work half "
        "done: run sudo dpkg --configure -a, then run the installer again."
    )


def test_a_lock_line_with_another_status_is_a_plain_failure():
    layer, _, said = make(
        distro.Apt,
        [dpkg(podman="not-installed", curl="installed"), out(LOCK, 1)],
    )
    with pytest.raises(Refused, match="exited with status 1; its last lines: E: Could"):
        layer.install(PACKAGES)
    assert said == []


def test_a_failed_update_says_to_put_it_right():
    layer, _, _ = make(
        distro.Apt,
        [dpkg(podman="not-installed", curl="installed"), out("E: Release file\n", 100)],
    )
    with pytest.raises(Refused) as refusal:
        layer.install(PACKAGES)
    assert str(refusal.value).endswith(
        "its last lines: E: Release file. Put that right, then run the installer again."
    )


def test_an_update_stopped_at_its_limit_does_not_send_the_operator_to_dpkg():
    # apt-get update runs no dpkg, so nothing of dpkg's can be half done.
    layer, _, _ = make(
        distro.Apt,
        [
            dpkg(podman="not-installed", curl="installed"),
            out("Get:1 http://archive\n", timed_out=True, elapsed=1500.0),
        ],
    )
    with pytest.raises(Refused) as refusal:
        layer.install(PACKAGES)
    said = str(refusal.value)
    assert "did not finish within its limit (1500 s" in said
    assert said.endswith("Put that right, then run the installer again.")
    assert "dpkg" not in said


def test_a_call_ended_by_a_signal_says_which():
    said = install_failing(out("Unpacking podman\n", -9))
    assert " was ended by signal 9; its last lines: Unpacking podman." in said
    assert "status -9" not in said


@pytest.mark.parametrize(
    ("ask", "words"),
    [
        (lambda layer: layer.missing(PACKAGES), "/usr/bin/dpkg-query --show"),
        # A link to nothing is "there" to the look before it.
        (lambda layer: layer.open_web(), "/usr/sbin/ufw status could not be run"),
    ],
)
def test_a_program_that_cannot_be_started_refuses(ask, words):
    # The spawn's error, in words, never a traceback.
    layer, _, _ = make(
        distro.Apt,
        [Outcome(raises=FileNotFoundError(2, "No such file or directory"))],
        present=(UFW,),
    )
    with pytest.raises(Refused) as refusal:
        ask(layer)
    assert str(refusal.value).startswith(words)
    assert str(refusal.value).endswith(
        " could not be run: No such file or directory. Put that right, then run "
        "the installer again."
    )


def test_a_package_still_missing_after_a_good_install_refuses():
    layer, _, _ = make(
        distro.Apt,
        [
            dpkg(podman="not-installed", curl="installed"),
            out(),
            out(),
            dpkg(podman="half-configured", curl="installed"),
        ],
    )
    with pytest.raises(Refused) as refusal:
        layer.install(PACKAGES)
    assert str(refusal.value) == (
        "apt-get install ended well, but podman is still not installed. dpkg's "
        "work is not finished: run sudo dpkg --configure -a, then run the "
        "installer again."
    )


@pytest.mark.parametrize(
    "answer",
    [
        out("podman installed\n"),
        out("podman installed\ncurl installed\nother installed\n"),
        out("podman installed\ncurl unknown-word\n"),
        out("podman installed\ncurl installed\n", 1),
        # dpkg's line for a package it does not know comes only with status 1.
        out("dpkg-query: no packages found matching podman\ncurl installed\n"),
        out("", timed_out=True),
    ],
)
def test_dpkgs_answer_is_read_strictly(answer):
    layer, _, _ = make(distro.Apt, [answer])
    with pytest.raises(Refused, match="Could not tell which packages are installed"):
        layer.missing(PACKAGES)


def test_a_package_listed_twice_by_dpkg_refuses():
    layer, _, _ = make(distro.Apt, [out("podman installed\npodman installed\n")])
    with pytest.raises(Refused, match="more than one architecture") as refusal:
        layer.missing(("podman",))
    # How to go on.
    assert str(refusal.value).endswith(
        "Install it for this host's own architecture by hand (sudo apt-get "
        "install podman), and remove the other architecture's copy if nothing "
        "needs it (dpkg -l shows each), then run the installer again."
    )


@pytest.mark.parametrize(
    "names",
    [(), ("curl", "curl"), ("-o",), ("cur l",), ("",), (None,), ("curl\n",)],
)
def test_package_names_are_checked_before_anything_runs(names):
    layer, runner, _ = make(distro.Apt, [])
    with pytest.raises(ValueError):
        layer.install(names)
    assert runner.calls == []


# ---- A package source of the caller's own ----

SOURCES = "/etc/apt/sources.list.d"
OWN_SOURCE = PurePosixPath(f"{SOURCES}/parishkit-example.sources")
ADDRESS = "https://packages.example.com/ubuntu"
SOURCE = (ADDRESS, "noble", "stable", "-----BEGIN-----\n\nabc\n=xyz\n-----END-----\n")
SOURCE_TEXT = b"""\
# Written by ParishKit's installer, which replaces any change made here.
Types: deb
URIs: https://packages.example.com/ubuntu
Suites: noble
Components: stable
Architectures: amd64
Signed-By:
 -----BEGIN-----
 .
 abc
 =xyz
 -----END-----
"""


def with_sources():
    """A fake host with a source of another address, and no
    ``sources.list``, which a server may lack."""
    host = FakeHost()
    host.plant(f"{SOURCES}/ubuntu.sources", b"URIs: http://archive/\n", mode=0o644)
    return host


def add_source(host):
    """Add the source on ``host``; no program may run."""
    return distro.Apt(None, host.durable(), None, None).add_source(OWN_SOURCE, *SOURCE)


def test_a_source_is_written_once_whole_with_its_key_in_it():
    host = with_sources()
    assert add_source(host) is True
    assert host.read(OWN_SOURCE) == SOURCE_TEXT
    # Everyone may read it, as apt's other sources: apt's tools need not be root.
    assert host.stat(OWN_SOURCE) == ("file", 0o644, 0, 0)
    before = len(host.operations)
    assert add_source(host) is False
    assert not [each for each in host.operations[before:] if each[0] == "fs_create"]
    assert host.names(SOURCES) == [OWN_SOURCE.name, "ubuntu.sources"]


@pytest.mark.parametrize(
    "found",
    [
        {"content": SOURCE_TEXT.replace(b"abc", b"abd")},
        {"content": SOURCE_TEXT[:-1]},
        {"content": SOURCE_TEXT, "uid": 1000},
        {"content": SOURCE_TEXT, "mode": 0o666},
    ],
)
def test_a_source_that_differs_or_others_may_change_is_written_again(found):
    host = with_sources()
    host.plant(OWN_SOURCE, **{"mode": 0o644, **found})
    assert add_source(host) is True
    assert host.read(OWN_SOURCE) == SOURCE_TEXT
    assert host.stat(OWN_SOURCE) == ("file", 0o644, 0, 0)


@pytest.mark.parametrize(
    ("file", "content"),
    [
        ("/etc/apt/sources.list", b"deb [arch=amd64] %s noble stable\n"),
        (f"{SOURCES}/example.list", b"# mine\n  deb %s jammy stable\n"),
        (f"{SOURCES}/example.sources", b"Types: deb\nURIs: %s/\n"),
    ],
)
def test_another_file_that_names_the_address_is_refused(file, content):
    for address in (ADDRESS, ADDRESS.replace("https", "http")):
        host = with_sources()
        host.plant(file, content % address.encode(), mode=0o644)
        before = host.snapshot()
        with pytest.raises(Refused) as refusal:
            add_source(host)
        said = str(refusal.value)
        assert said.startswith(f"{file} already gives apt the address {ADDRESS}. ")
        assert f"sudo mv {file} {file}.disabled. " in said
        assert "put a # before each line of this one" in said
        assert said.endswith("run the installer again.")
        assert host.snapshot() == before


def test_an_entry_turned_off_as_the_refusal_says_is_no_other_source():
    host = with_sources()
    line = f"deb {ADDRESS} noble stable\n".encode()
    host.plant("/etc/apt/sources.list", b"# " + line + b"  #" + line)
    host.plant(f"{SOURCES}/example.list.disabled", line)
    assert add_source(host) is True


@pytest.mark.parametrize(
    ("plant", "why"),
    [
        (lambda host, file: host.plant_link(file, "/srv/x.list"), "is a link"),
        (lambda host, file: host.plant(file, b"#" * 65537), "is too large to read"),
    ],
)
def test_a_source_file_that_cannot_be_read_is_refused(plant, why):
    host = with_sources()
    plant(host, f"{SOURCES}/other.list")
    with pytest.raises(Refused, match=f"other.list {why}.* cannot be known"):
        add_source(host)
    assert host.stat(OWN_SOURCE) is None


def test_a_source_write_cut_short_anywhere_is_finished_by_the_next():
    whole = with_sources()
    add_source(whole)
    for at in range(len(whole.operations)):
        host = with_sources()
        host.cut_at = at
        with pytest.raises(PowerCut):
            add_source(host)
        for found in host.reboots():
            assert found.read(OWN_SOURCE) in (None, SOURCE_TEXT)
            add_source(found)
            assert found.read(OWN_SOURCE) == SOURCE_TEXT


# ---- Packages: the RHEL family ----

RPM_CALL = (str(RPM), "-q", "--queryformat", "%{NAME}\\n", *PACKAGES)
# No -q: dnf 4 says it waits for another's lock at its info level, which
# -q hides.
DNF_CALL = (
    str(DNF),
    *("install", "-y", "--refresh", "--setopt=install_weak_deps=False"),
)


def test_dnf_installs_only_what_is_missing_with_its_command_and_limit():
    layer, runner, _ = make(
        distro.Dnf,
        [
            out("package podman is not installed\ncurl\n", 1),
            out(),
            # One package installed for two architectures is listed twice.
            out("podman\ncurl\ncurl\n"),
        ],
    )
    assert layer.install(PACKAGES) == ("podman",)
    assert argvs(runner) == [RPM_CALL, (*DNF_CALL, "podman"), RPM_CALL]
    lookup, install, _ = runner.calls
    # dnf waits for its own lock: its limit bounds that wait too.
    assert (lookup.limit, install.limit) == (30.0, 1500.0)
    assert {call.grace for call in runner.calls} == {10.0}
    assert syscalls.environment_for(lookup) == syscalls.BASE_ENVIRONMENT
    assert syscalls.environment_for(install) == syscalls.BASE_ENVIRONMENT


@pytest.mark.parametrize(
    "answer",
    [
        out("podman\n"),
        out("podman\ncurl\n", 1),
        out("package podman is not installed\ncurl\n", 0),
        out("podman\npackage podman is not installed\ncurl\n", 1),
        out("podman\ncurl\nerror: rpmdb open failed\n", 1),
        out("podman\ncurl\n", timed_out=True),
    ],
)
def test_rpms_answer_is_read_strictly(answer):
    layer, _, _ = make(distro.Dnf, [answer])
    with pytest.raises(Refused, match="Could not tell which packages are installed"):
        layer.missing(PACKAGES)


def dnf_failing(outcome):
    """The refusal of a dnf install that ends as ``outcome``."""
    layer, _, _ = make(
        distro.Dnf, [out("package podman is not installed\ncurl\n", 1), outcome]
    )
    with pytest.raises(Refused) as refusal:
        layer.install(PACKAGES)
    return str(refusal.value)


def test_a_failed_dnf_install_quotes_dnf():
    said = dnf_failing(
        out("No match for argument: podman\nError: Unable to find a match: podman\n", 1)
    )
    assert said.startswith(
        " ".join((*DNF_CALL, "podman")) + " exited with status 1; its last lines: "
        "No match for argument: podman | Error: Unable to find a match: podman."
    )
    assert said.endswith(
        "check the host with sudo dnf check and put right what it "
        "names, then run the installer again."
    )


# What dnf 4 writes, run without -q, while another dnf holds its lock
# (dnf/lock.py's words; to confirm on a real RHEL 10 image, P-2e).
WAITING = "Updating Subscription Management repositories.\n" + (
    "Waiting for process with pid 77 to finish.\n"
)


def test_a_dnf_lock_wait_that_times_out_says_so():
    said = dnf_failing(out(WAITING, timed_out=True, elapsed=1500.0))
    assert "did not finish within its limit (1500 s; it ran 1500 s)" in said
    assert "Waiting for process with pid 77 to finish." in said
    assert said.endswith(
        "It was waiting for another dnf to finish: wait for that one, then run "
        "the installer again."
    )


@pytest.mark.parametrize(
    "outcome",
    [
        # It got the lock and failed after: not a wait.
        out(WAITING + "Error: Unable to find a match: podman\n", 1, elapsed=40.0),
        # It said it waited, then ended by itself, without timing out.
        out(WAITING, 1, elapsed=40.0),
    ],
)
def test_a_dnf_that_failed_without_timing_out_is_not_said_to_wait(outcome):
    said = dnf_failing(outcome)
    assert "waiting for another dnf" not in said
    assert said.endswith("then run the installer again.")
    assert "sudo dnf check" in said


def test_a_package_rpm_still_does_not_have_after_a_good_install_refuses():
    layer, _, _ = make(
        distro.Dnf,
        [
            out("package podman is not installed\ncurl\n", 1),
            out(),
            out("package podman is not installed\ncurl\n", 1),
        ],
    )
    with pytest.raises(Refused, match="dnf install ended well, but podman is still"):
        layer.install(PACKAGES)


# ---- The firewall (P-20) ----

SYSTEMCTL_ARGV = str(SYSTEMCTL)
IS_ACTIVE = "is-active"


def ruleset(*items):
    """nft's JSON answer holding ``items``, on one line, as nft writes it."""
    return json.dumps({"nftables": [{"metainfo": {"version": "1.1.1"}}, *items]})


def chain(family, table, name, hook="input", kind="filter", policy="drop"):
    """One base chain of nft's answer."""
    return {
        "chain": {
            "family": family,
            "table": table,
            "name": name,
            "handle": 1,
            "type": kind,
            "hook": hook,
            "prio": 0,
            "policy": policy,
        }
    }


def rule(table="filter", name="input", comment="parishkit-web"):
    """One rule of nft's answer for a chain of the inet family."""
    return {
        "rule": {
            "family": "inet",
            "table": table,
            "chain": name,
            "handle": 4,
            "comment": comment,
            "expr": [],
        }
    }


INET_INPUT = chain("inet", "filter", "input")
# What each firewall call gets: the fixed base environment alone, and its
# limit: 30 s to ask, 120 s to change.
LIMITS = {"ask": 30.0, "change": 120.0}


def held_to_limits(runner, changes):
    """Every firewall call in the base environment alone, with its grace,
    and the last ``changes`` of them with a change's limit, the rest a
    lookup's."""
    calls = runner.calls
    for call in calls:
        assert syscalls.environment_for(call) == syscalls.BASE_ENVIRONMENT
        assert call.grace == 10.0
    kinds = ["ask"] * (len(calls) - changes) + ["change"] * changes
    assert [call.limit for call in calls] == [LIMITS[kind] for kind in kinds]


def test_no_firewall_installed_changes_nothing_and_says_so():
    layer, runner, said = make(distro.Apt, [])
    found = layer.open_web()
    assert [(one.firewall, one.state) for one in found] == [
        ("ufw", ABSENT),
        ("firewalld", ABSENT),
        ("nftables", ABSENT),
    ]
    assert runner.calls == []
    assert said == [
        "ufw is not installed (/usr/sbin/ufw).",
        "firewalld is not installed (/usr/bin/firewall-cmd).",
        "nftables is not installed (/usr/sbin/nft).",
        "No active firewall was found on this host, so none was changed. If your "
        "hosting company has a firewall of its own, allow TCP ports 80 and 443 in it.",
    ]


def test_an_inactive_firewall_is_never_turned_on():
    layer, runner, said = make(
        distro.Apt,
        [out("Status: inactive\n"), out("inactive\n", 3), out("inactive\n", 4)],
        present=(UFW, FIREWALL_CMD, NFT),
    )
    found = layer.open_web()
    assert [one.state for one in found] == [LEFT, LEFT, LEFT]
    # Only asked: ufw's status, and systemd of each service.
    assert argvs(runner) == [
        (str(UFW), "status"),
        (SYSTEMCTL_ARGV, IS_ACTIVE, "firewalld.service"),
        (SYSTEMCTL_ARGV, IS_ACTIVE, "nftables.service"),
    ]
    assert said[0] == (
        "ufw is installed but not active, so it was left off: the tools never "
        "turn a firewall on (P-20)."
    )
    assert said[-1].startswith("No active firewall was found")


def test_an_active_ufw_allows_80_and_443():
    layer, runner, said = make(
        distro.Apt,
        [out("Status: active\n\nTo   Action  From\n"), out("Rule added\n")],
        present=(UFW,),
    )
    (ufw, *_) = layer.open_web()
    assert ufw.state == OPENED
    assert argvs(runner) == [(str(UFW), "status"), (str(UFW), "allow", "80,443/tcp")]
    held_to_limits(runner, 1)
    assert said == [
        "ufw is active: TCP 80 and 443 are allowed in it.",
        "firewalld is not installed (/usr/bin/firewall-cmd).",
        "nftables is not installed (/usr/sbin/nft).",
    ]


def test_an_active_firewalld_opens_both_ports_now_and_saved():
    layer, runner, said = make(
        distro.Dnf,
        [out("active\n"), out("success\n"), out("success\n")],
        present=(FIREWALL_CMD,),
    )
    found = layer.open_web()
    assert [one.state for one in found] == [ABSENT, OPENED, ABSENT]
    ports = ("--add-port=80/tcp", "--add-port=443/tcp")
    assert argvs(runner) == [
        (SYSTEMCTL_ARGV, IS_ACTIVE, "firewalld.service"),
        (str(FIREWALL_CMD), *ports),
        (str(FIREWALL_CMD), "--permanent", *ports),
    ]
    held_to_limits(runner, 2)
    assert said[1] == (
        "firewalld is active: TCP 80 and 443 are open in its default zone, now "
        "and after a restart. If this host's public interface is in another "
        "zone, open them there too (sudo firewall-cmd --zone=ZONE "
        "--add-port=80/tcp --add-port=443/tcp, then the same with --permanent)."
    )


@pytest.mark.parametrize(
    ("outcomes", "words"),
    [
        (
            [out("active\n"), out("Error: INVALID_ZONE\n", 112)],
            "/usr/bin/firewall-cmd --add-port=80/tcp --add-port=443/tcp exited "
            "with status 112; its last lines: Error: INVALID_ZONE.",
        ),
        (
            [out("active\n"), out("success\n"), out("Error: ACCESS_DENIED\n", 1)],
            "/usr/bin/firewall-cmd --permanent --add-port=80/tcp --add-port=443/tcp "
            "exited with status 1; its last lines: Error: ACCESS_DENIED.",
        ),
    ],
)
def test_a_firewalld_change_that_fails_refuses(outcomes, words):
    layer, _, _ = make(distro.Dnf, outcomes, present=(FIREWALL_CMD,))
    with pytest.raises(Refused) as refusal:
        layer.open_web()
    assert str(refusal.value) == (
        f"{words} Put that right, then run the installer again."
    )


@pytest.mark.parametrize(
    ("present", "unit"),
    [((FIREWALL_CMD,), "firewalld.service"), ((NFT,), "nftables.service")],
)
def test_a_firewall_still_starting_refuses_and_is_not_turned_on(present, unit):
    # systemctl is-active says "activating", with status 3, while a unit
    # starts: once up it may filter, so nothing is said of it yet.
    layer, runner, _ = make(distro.Dnf, [out("activating\n", 3)], present=present)
    with pytest.raises(Refused) as refusal:
        layer.open_web()
    assert str(refusal.value) == (
        f"{unit} is still starting (systemd says it is activating), so whether "
        "it will stop TCP 80 and 443 cannot be told yet. Run the installer again "
        "once it is up."
    )
    assert argvs(runner) == [(SYSTEMCTL_ARGV, IS_ACTIVE, unit)]


def test_nftables_beside_an_active_firewalld_says_firewalld_manages_it():
    layer, _, said = make(
        distro.Dnf,
        [out("active\n"), out("success\n"), out("success\n"), out("inactive\n", 3)],
        present=(FIREWALL_CMD, NFT),
    )
    assert [one.state for one in layer.open_web()] == [ABSENT, OPENED, LEFT]
    assert said[2] == (
        "nftables is installed but not active, so it was left off: the tools "
        "never turn a firewall on (P-20). firewalld, which is active, keeps its "
        "own rules in nftables and was opened above."
    )


LIST_CHAINS = (str(NFT), "--json", "list", "chains")


def list_chain(table="filter", name="input"):
    """nft's call listing one chain of the inet family."""
    return (str(NFT), "--json", "list", "chain", "inet", table, name)


def nft_add(table="filter", name="input"):
    """nft's call appending P-20's rule to one chain of the inet family."""
    return (
        str(NFT),
        *("add", "rule", "inet", table, name),
        *("tcp", "dport", "{ 80, 443 }", "accept", "comment", '"parishkit-web"'),
    )


@pytest.mark.parametrize(
    ("kind", "conf"),
    [(distro.Apt, "/etc/nftables.conf"), (distro.Dnf, "/etc/sysconfig/nftables.conf")],
)
def test_an_active_nftables_opens_its_drop_policy_inet_input_chain_alone(kind, conf):
    chains = ruleset(
        INET_INPUT,
        chain("inet", "filter", "output", hook="output"),
        # iptables-nft's table, Docker's: never touched by nft, and its
        # policy accepts, so it is not said either.
        chain("ip", "filter", "INPUT", policy="accept"),
        # Other tools' tables, each accepting what it does not deny: an
        # accept rule there would come before fail2ban's bans.
        chain("inet", "firewalld", "filter_INPUT", policy="accept"),
        chain("inet", "f2b-table", "f2b-chain", policy="accept"),
        chain("inet", "netavark", "INPUT", policy="accept"),
        # Debian's own /etc/nftables.conf accepts: nothing to open.
        chain("inet", "debian", "input", policy="accept"),
    )
    layer, runner, said = make(
        kind,
        [out("active\n"), out(chains), out(ruleset(INET_INPUT)), out()],
        present=(NFT,),
    )
    assert [one.state for one in layer.open_web()] == [ABSENT, ABSENT, OPENED]
    # The chains, then the one chosen, read before anything is added.
    assert argvs(runner) == [
        (SYSTEMCTL_ARGV, IS_ACTIVE, "nftables.service"),
        LIST_CHAINS,
        list_chain(),
        nft_add(),
    ]
    held_to_limits(runner, 1)
    assert said[2] == (
        "nftables is active. An accept rule for TCP 80 and 443 was added at the "
        "end of inet filter input, in its running rules only, until it loads its "
        "rules again, as at a reboot. Add the same rule (tcp dport { 80, 443 } "
        f'accept comment "parishkit-web") to {conf} to keep it. A rule earlier '
        "in the chain that drops or rejects that traffic still comes first."
    )


@pytest.mark.parametrize("table", ["firewalld", "f2b-table", "netavark"])
def test_another_tools_table_is_never_joined_even_when_it_drops(table):
    chains = ruleset(chain("inet", table, "INPUT"))
    layer, runner, said = make(
        distro.Apt, [out("active\n"), out(chains)], present=(NFT,)
    )
    assert layer.open_web()[2].state == NO_CHAIN
    assert argvs(runner)[-1] == LIST_CHAINS
    assert said[2].endswith(
        "These input chains drop what they do not allow and were left alone, so "
        f"they may still stop TCP 80 and 443: inet {table} INPUT. Allow the "
        "ports there if they do."
    )


def test_an_accept_policy_input_chain_is_left_as_it_is():
    chains = ruleset(chain("inet", "filter", "input", policy="accept"))
    layer, runner, said = make(
        distro.Apt, [out("active\n"), out(chains)], present=(NFT,)
    )
    assert layer.open_web()[2].state == NO_CHAIN
    assert len(runner.calls) == 2
    assert said[2] == (
        "nftables is active, but has no inet input chain that drops what it does "
        "not allow outside another tool's table (firewalld's, fail2ban's or "
        "netavark's, which are never changed), so no rule was added. If its "
        "rules stop TCP 80 and 443, allow them in /etc/nftables.conf."
    )
    # It is an active firewall, so the "none active" line is not said.
    assert not said[-1].startswith("No active firewall")


def test_of_two_chains_only_the_one_without_the_rule_gets_it():
    chains = ruleset(INET_INPUT, chain("inet", "own", "in"))
    layer, runner, said = make(
        distro.Apt,
        [
            out("active\n"),
            out(chains),
            out(ruleset(INET_INPUT, rule(), rule(comment="other"))),
            # A mark on another chain's rule is not this chain's.
            out(ruleset(chain("inet", "own", "in"), rule())),
            out(),
        ],
        present=(NFT,),
    )
    assert layer.open_web()[2].state == OPENED
    assert argvs(runner)[2:] == [
        list_chain(),
        list_chain("own", "in"),
        nft_add("own", "in"),
    ]
    assert "was added at the end of inet own in, in its running" in said[2]
    assert "inet filter input already had the rule (parishkit-web)." in said[2]


def test_a_chain_already_opened_is_not_opened_again():
    layer, runner, said = make(
        distro.Apt,
        [out("active\n"), out(ruleset(INET_INPUT)), out(ruleset(INET_INPUT, rule()))],
        present=(NFT,),
    )
    assert layer.open_web()[2].state == OPENED
    assert len(runner.calls) == 3
    assert said[2] == (
        "nftables is active. inet filter input already had the rule (parishkit-web)."
    )


def test_drop_policy_chains_of_other_families_are_left_and_named():
    chains = ruleset(
        INET_INPUT,
        chain("ip", "filter", "INPUT"),
        chain("ip6", "filter", "INPUT"),
        chain("ip", "nat", "PREROUTING", hook="prerouting", kind="nat"),
    )
    layer, _, said = make(
        distro.Apt,
        [out("active\n"), out(chains), out(ruleset(INET_INPUT)), out()],
        present=(NFT,),
    )
    assert layer.open_web()[2].state == OPENED
    assert said[2].endswith(
        "These input chains drop what they do not allow and were left alone, so "
        "they may still stop TCP 80 and 443: ip filter INPUT, ip6 filter INPUT. "
        "Allow the ports there if they do."
    )


def test_nfts_warnings_are_kept_apart_from_its_answer():
    # The run writes standard error to the same file: only the JSON line
    # is read.
    noisy = "Warning: table ip filter is managed by iptables-nft\n" + (
        ruleset(INET_INPUT) + "\n"
    )
    layer, runner, _ = make(
        distro.Apt,
        [out("active\n"), out(noisy), out(ruleset(INET_INPUT, rule()))],
        present=(NFT,),
    )
    assert layer.open_web()[2].state == OPENED
    assert len(runner.calls) == 3


@pytest.mark.parametrize(
    "answer",
    [
        out("not json"),
        out(""),
        out(ruleset(INET_INPUT) + "\n" + ruleset(INET_INPUT)),
        out(json.dumps({"other": []})),
        out(json.dumps({"nftables": ["x"]})),
        out(ruleset(chain("inet", "filter", "input; flush ruleset"))),
        out(ruleset(chain("inet", "-x", "input"))),
        out(ruleset(chain("inet", ["filter"], "input"))),
    ],
)
def test_nftables_rules_that_cannot_be_read_refuse_and_add_nothing(answer):
    layer, runner, _ = make(distro.Apt, [out("active\n"), answer], present=(NFT,))
    with pytest.raises(Refused, match="nftables' rules could not be read"):
        layer.open_web()
    assert len(runner.calls) == 2


@pytest.mark.parametrize(
    "answer",
    [out("Error: No such file or directory\n", 1), out("not json")],
)
def test_a_chosen_chain_that_cannot_be_read_refuses_and_adds_nothing(answer):
    chains = ruleset(INET_INPUT, chain("inet", "own", "in"))
    layer, runner, _ = make(
        distro.Apt,
        [out("active\n"), out(chains), out(ruleset(INET_INPUT)), answer],
        present=(NFT,),
    )
    with pytest.raises(Refused, match="nftables' rules could not be read"):
        layer.open_web()
    # Both chains read, nothing added.
    assert argvs(runner)[-1] == list_chain("own", "in")


def test_an_nft_rule_that_cannot_be_added_refuses_with_the_rule_to_add():
    layer, _, _ = make(
        distro.Apt,
        [
            out("active\n"),
            out(ruleset(INET_INPUT)),
            out(ruleset(INET_INPUT)),
            out("Error: syntax error, unexpected input\n", 1),
        ],
        present=(NFT,),
    )
    with pytest.raises(Refused) as refusal:
        layer.open_web()
    assert str(refusal.value) == (
        " ".join(nft_add()) + " exited with status 1; its last lines: Error: "
        "syntax error, unexpected input. Add the rule by hand (sudo nft add rule "
        "inet filter input 'tcp dport { 80, 443 } accept comment "
        '"parishkit-web"\'), and to /etc/nftables.conf, or put right what nft '
        "names, then run the installer again."
    )


@pytest.mark.parametrize(
    ("outcomes", "present", "words"),
    [
        ([out("ERROR: problem running iptables\n", 1)], (UFW,), "whether ufw is"),
        ([out("Status: unknown\n")], (UFW,), "whether ufw is active"),
        ([out("Failed to connect to bus\n", 1)], (FIREWALL_CMD,), "firewalld.service"),
        ([out("", timed_out=True)], (NFT,), "did not finish within its limit (30 s"),
        (
            [out("Status: active\n"), out("ERROR: Bad port\n", 1)],
            (UFW,),
            "/usr/sbin/ufw allow 80,443/tcp exited with status 1; its last lines: "
            "ERROR: Bad port. Put that right, then run the installer again.",
        ),
        ([out("active\n"), out("", 1)], (NFT,), "rules could not be read"),
    ],
)
def test_a_firewall_that_cannot_be_asked_or_changed_refuses(outcomes, present, words):
    layer, _, _ = make(distro.Apt, outcomes, present=present)
    with pytest.raises(Refused) as refusal:
        layer.open_web()
    assert words in str(refusal.value)


def test_a_program_that_cannot_be_looked_at_refuses():
    layer, runner, _ = make(distro.Apt, [], broken=(UFW,))
    with pytest.raises(Refused, match="/usr/sbin/ufw could not be looked at"):
        layer.open_web()
    assert runner.calls == []


# ---- What the layer changes, for the lock holder ----

DNF_ARGV = distro.dnf_call(("podman", "curl")).argv


@pytest.mark.parametrize(
    ("argv", "installs", "half"),
    [
        (apt_argv("update", 600), (), ""),
        (apt_argv("install", 0, *PACKAGES), PACKAGES, distro.APT_HALF),
        (DNF_ARGV, PACKAGES, distro.DNF_HALF),
        (nft_add(), (), ""),
    ],
)
def test_a_change_names_what_it_installs(argv, installs, half):
    assert distro.change(argv) == installs
    assert distro.half_done(argv) == half


@pytest.mark.parametrize(
    "argv",
    [
        (APT_GET,),
        apt_argv("install", 600),
        apt_argv("install", 600, "podman", "podman"),
        apt_argv("install", 600, "--allow-downgrades"),
        apt_argv("install", 6000, "podman"),
        (*apt_argv("update", 600), "podman"),
        (APT_GET, "-o", "DPkg::Lock::Timeout=600", "remove", "podman"),
        ("/tmp/apt-get", *apt_argv("install", 600, "podman")[1:]),
        DNF_ARGV[:-2],
        (*DNF_ARGV, "--allowerasing"),
        (str(UFW), "disable"),
        (str(FIREWALL_CMD), "--reload"),
        (str(NFT), "flush", "ruleset"),
        (str(NFT), *("add", "rule", "inet")),
        # A table of another tool's, another family's, and a name that nft
        # would read as more than one.
        nft_add("firewalld"),
        tuple("ip" if part == "inet" else part for part in nft_add()),
        nft_add(name="input; flush ruleset"),
        (*nft_add(), "drop"),
    ],
)
def test_any_other_call_is_no_change_of_the_layers(argv):
    assert distro.change(argv) is None and distro.half_done(argv) == ""
    assert not distro.asks(argv)


SHOWN = (str(DPKG_QUERY), *distro.SHOW)


@pytest.mark.parametrize(
    "argv",
    [
        *((), SHOWN, (*SHOWN, "--admindir=x"), (*SHOWN, "podman", "podman")),
        (str(DPKG_QUERY), "--listfiles", "podman"),
        (str(UFW), "status", "verbose"),
        (str(SYSTEMCTL), "is-active", "ssh.service"),
        list_chain()[:-1],
        (*list_chain(), "more"),
        list_chain(name="input; flush ruleset"),
        tuple("ip" if part == "inet" else part for part in list_chain()),
    ],
)
def test_any_other_call_is_no_lookup_of_the_layers(argv):
    assert not distro.asks(argv)


# ---- The family, from the platform check ----


@pytest.mark.parametrize(
    ("content", "kind"),
    [
        (b'ID=ubuntu\nVERSION_ID="24.04"\n', distro.Apt),
        (b'ID=debian\nVERSION_ID="13"\n', distro.Apt),
        (b'ID="rhel"\nID_LIKE="fedora"\nVERSION_ID="10.1"\n', distro.Dnf),
        (b'ID="almalinux"\nVERSION_ID="10.0"\n', distro.Dnf),
    ],
)
def test_the_layer_is_the_family_the_platform_check_found(content, kind):
    host = FakeHost()
    host.plant(OS_RELEASE_FALLBACK, content, mode=0o644)
    finding, release = platforms.distribution(host.durable(), platforms.SUPPORTED)
    assert finding.verdict == platforms.PASS
    chosen = distro.layer(release, None, None, None, None)
    assert type(chosen) is kind
    # Chosen from the release alone: nothing was run to probe the host.
    assert host.calls == []


def test_every_supported_family_has_a_layer_and_no_other_is_guessed():
    for release in platforms.SUPPORTED:
        assert release.family in distro.LAYERS
    assert set(distro.LAYERS) == set(platforms.FAMILIES)
    other = platforms.Release("examplix", "9", "Examplix", "2031-01-31", "examplix")
    with pytest.raises(ValueError, match="Examplix 9's family .examplix. has no"):
        distro.layer(other, None, None, None, None)
