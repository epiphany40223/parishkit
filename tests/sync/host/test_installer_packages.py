"""The packages Sync needs, installed with apt after the sweep (tier L,
task 7.2b): dpkg-query's answer read strictly (R-REF-10), apt-get's
exact held calls, the bounded wait for apt's locks (R-OTH-9), a stop
mid-call (7.2-Q9), a failed clean only a warning (7.2-Q8), the words
once acquisition has begun (7.2-Q11), and holder mode's apt shapes
(B-3). Each run is held to ``acquired``.
"""

import signal

import pytest
from hosttools.test_supervise import START, Fake, Process

from parishkit.hosttools.supervise import Supervisor, Unfinished
from parishkit.sync.host import installer as tool
from parishkit.sync.host import oneoff, packages, paths

from .fakeapt import HELD, UNOPENED
from .fakepodman import Outcome
from .test_command import widened
from .test_installer import LAUNCHER, NOT_HELD, holder_arguments, installer_holding
from .test_installer import refused as hold_refused
from .test_installer_state import acquired, host_with
from .test_installer_sweep import removals, with_leftovers

NAMES = ("netavark", "curl")
# What the run did, once update has run: updated apt's lists, then tried
# or (once dpkg says so) installed the packages.
UPDATED = "Before this, the installer updated apt's package lists; and"
TRIED = f"{UPDATED} tried to install with apt: netavark, curl."
INSTALLED = f"{UPDATED} installed with apt: netavark, curl."
SAY = "Installing with apt: netavark, curl.\n"
DONE = f"{tool.NOT_YET} {INSTALLED}\n"
FRONTEND = "the lock /var/lib/dpkg/lock-frontend (process 4242, unattended-upgr)"


def missing(*names, status="not-installed"):
    """An installed fake host, its confirmation answered, on which dpkg
    gives ``names`` the status ``status``."""
    host = host_with()
    host.answers = ["yes"]
    for name in names:
        host.apt.installed[name] = status
    return host


def apt_calls(host):
    """apt-get's calls the run made: each program's arguments, its
    environment and its limit."""
    return [(oneoff.program(c), c.env, c.limit) for c in host.calls if c.locks]


@pytest.mark.parametrize("word", sorted(packages.STATUSES))
def test_only_installed_counts_as_installed(word):
    host = missing("curl", status=word)
    if word == "installed":
        assert acquired(host) == f"{tool.NOT_YET}\n" and apt_calls(host) == []
        return
    assert acquired(host, installed=("curl",)) == (
        f"Installing with apt: curl.\n{tool.NOT_YET} {UPDATED} installed with "
        "apt: curl.\n"
    )


def test_apt_installs_only_whats_missing_held_by_its_exact_calls():
    # curl unknown to dpkg: its own line, with status 1 (the fake writes
    # it first, as standard error is unbuffered).
    host = missing("netavark")
    del host.apt.installed["curl"]
    assert acquired(host, installed=NAMES) == SAY + DONE
    head = ("/usr/bin/apt-get", "-o", "DPkg::Lock::Timeout=600")
    install = ("install", "-y", "-q", "--no-install-recommends", "--no-remove", "-o")
    install += ("Dpkg::Options::=--force-confdef", "-o")
    install += ("Dpkg::Options::=--force-confold", *NAMES)
    env = (("DEBIAN_FRONTEND", "noninteractive"), ("NEEDRESTART_SUSPEND", "1"))
    env += (("UCF_FORCE_CONFFOLD", "1"), ("APT_LISTCHANGES_FRONTEND", "none"))
    assert apt_calls(host) == [
        ((*head, "update", "-q"), env, 1500.0),
        ((*head, *install), env, 1500.0),
        (("/usr/bin/apt-get", "-o", "DPkg::Lock::Timeout=0", "clean"), env, 900.0),
    ]


LINES = "".join(f"{name} installed\n" for name in packages.PACKAGES)
CURL = "curl installed\n"


@pytest.mark.parametrize(
    "outcome",
    [
        Outcome(1, LINES.encode()),
        Outcome(0, LINES.replace(CURL, f"{packages.NOT_FOUND}curl\n").encode()),
        Outcome(1, LINES.replace(CURL, f"{packages.NOT_FOUND}docker\n").encode()),
        Outcome(2, LINES.encode()),
        Outcome(0, LINES.replace(CURL, "").encode()),
        Outcome(0, (LINES + "docker installed\n").encode()),
        Outcome(0, LINES.replace(CURL, "curl Installed\n").encode()),
        Outcome(0, LINES.replace(CURL, "curl installed ok\n").encode()),
        Outcome(timed_out=True),
    ],
)
def test_an_answer_of_dpkg_query_that_cannot_be_read_refuses(outcome):
    host = missing()
    host.apt.scripted["show"] = [outcome]
    out = acquired(host)
    assert out.startswith("Could not tell which of the packages Sync needs are ")
    assert out.endswith(f"). {tool.PORTAL}\n") and apt_calls(host) == []


def test_a_package_listed_twice_refuses_naming_it():
    # A package installed for two architectures, as a multiarch host has.
    host = missing()
    host.apt.scripted["show"] = [Outcome(0, (LINES + CURL).encode())]
    assert acquired(host) == (
        "Could not tell which of the packages Sync needs are installed: "
        "dpkg-query listed curl more than once, as it does for a package "
        f"installed for more than one architecture. {tool.PORTAL}\n"
    )


def test_a_package_apt_leaves_not_installed_refuses_naming_it():
    # apt said it succeeded, but dpkg does not say each is installed: a
    # trigger pending, say. Fail closed, with the way to finish.
    host = missing(*NAMES)
    host.apt.scripted["install"] = [Outcome(0)]
    assert acquired(host) == (
        f"{SAY}apt-get install ended well, but dpkg says netavark, curl are "
        "still not installed, so dpkg's work is not finished: "
        f"{packages.FINISH} {tool.PORTAL} {TRIED}\n"
    )
    assert [argv[3] for argv, _, _ in apt_calls(host)] == ["update", "install"]


@pytest.mark.parametrize(
    ("line", "held"),
    [
        (HELD, FRONTEND),
        # The holder unnamed: ended between apt's reads, or out of sight.
        (
            HELD.removesuffix(" (unattended-upgr)"),
            "the lock /var/lib/dpkg/lock-frontend (process 4242)",
        ),
        (UNOPENED, "the lock /var/lib/apt/lists/lock"),
    ],
)
def test_a_lock_is_waited_for_every_five_seconds_said_once(line, held):
    host = missing(*NAMES)
    host.apt.locked = [line, line]
    supervisor = Supervisor(Fake(), None, held=())
    assert acquired(host, installed=NAMES, supervisor=supervisor) == (
        f"{SAY}apt-get update could not get {held}; trying again every 5 s, "
        f"for up to 600 s.\n{DONE}"
    )
    # Each try waits for what is left; install starts afresh, and clean
    # waits for none.
    calls = apt_calls(host)
    assert [argv[2][20:] for argv, _, _ in calls] == ["600", "595", "590", "600", "0"]
    assert [limit for _, _, limit in calls] == [1500, 1495, 1490, 1500, 900]
    assert supervisor.syscalls.clock == START + 10


def test_a_lock_held_past_the_wait_refuses_naming_it_the_limit_and_the_time():
    host = missing(*NAMES)
    host.apt.locked = [HELD] * 200
    supervisor = Supervisor(Fake(), None, held=())
    assert acquired(host, supervisor=supervisor) == (
        f"{SAY}apt-get update could not get {FRONTEND}; trying again every 5 s, "
        f"for up to 600 s.\napt-get update could not get {FRONTEND} within the "
        "wait for apt's locks (the limit is 600 s; it waited 600 s). "
        f"{packages.AGAIN} {tool.PORTAL}\n"
    )
    calls = apt_calls(host)
    assert len(calls) == 121 and calls[-1][0][2] == "DPkg::Lock::Timeout=0"
    assert supervisor.syscalls.clock == START + 600


@pytest.mark.parametrize(
    ("code", "output"),
    [
        (100, b"E: Could not get lock somewhere else\n"),
        (100, b"E: Unable to locate x\n"),
        # A lock's line, but not apt's status for one.
        (1, f"{HELD}\n".encode()),
        # A process ID longer than Linux's (ten digits at most).
        (100, f"{HELD.replace('4242', '1' * 11)}\n".encode()),
    ],
)
def test_another_failure_refuses_at_once_with_apts_last_five_lines(code, output):
    host = missing(*NAMES)
    lines = b"one\ntwo\n\nthree\nfour\nfive\n" + output
    host.apt.scripted["update"] = [Outcome(code, lines)]
    assert acquired(host) == (
        f"{SAY}apt-get update exited with status {code}. Its last lines: two | "
        f"three | four | five | {output.decode().strip()}. "
        f"{packages.AGAIN} {tool.PORTAL}\n"
    )
    assert len(apt_calls(host)) == 1


@pytest.mark.parametrize("command", ["update", "install", "clean"])
def test_a_try_stopped_at_its_limit_says_how_to_finish_dpkgs_work(command):
    # Not clean's, a warning only, which runs no dpkg (7.2-Q8); the hint
    # says to run the installer again, in place of the advice. From the
    # install's start, every ending names apt's part.
    host = missing(*NAMES)
    host.apt.scripted[command] = [Outcome(timed_out=True)]
    limit = 900 if command == "clean" else 1500
    stopped = (
        f"apt-get {command} did not finish within its limit ({limit} s; it ran 0 s)."
    )
    if command == "clean":
        assert acquired(host, installed=NAMES) == (
            f"{SAY}Warning: {stopped} apt's package cache is left as it is; "
            f"the run goes on.\n{DONE}"
        )
        return
    tried = f" {TRIED}" if command == "install" else ""
    assert acquired(host) == (
        f"{SAY}{stopped} {packages.STOPPED} {tool.PORTAL}{tried}\n"
    )


STARTED = ("signal", "unwatched", "unexpected")


@pytest.mark.parametrize("case", [*STARTED, "pending", "pause", "clean"])
def test_apt_is_stopped_at_once_and_only_a_started_call_says_to_finish(case):
    # 7.2-Q9 (R-PROC-2): each apt-get call a child of the real
    # supervisor, over its fake Syscalls. Whatever ends install once its
    # child has started (a signal; unwatched; the supervisor's stop for
    # anything unexpected, PS-R-015) adds the hint; a signal already
    # pending before apt-get starts, one in the pause between tries, or
    # one during clean, which runs no dpkg, does not.
    host = missing(*NAMES)
    fake = Fake()
    supervisor = Supervisor(fake, None, held=())

    def during(call):
        """Start each apt-get call as a child, ending as the case says."""
        argv = oneoff.program(call)
        if argv[0] == str(paths.DPKG_QUERY):
            if case == "pending":
                supervisor.interrupts.handle(signal.SIGTERM)
            return
        install = argv[3] == "install"
        stopped = argv[3] == ("clean" if case == "clean" else "install")
        fake.program(Process(runs_for=None if stopped else 1))
        fake.unwatched = install and case == "unwatched"
        if stopped and case in ("signal", "clean"):
            fake.signals_at.append((fake.clock + 1, signal.SIGTERM))
        if install and case == "unexpected":
            fake.fail_ended_once = OSError("waitid failed")
        supervisor.run(call)

    host.apt.during = during
    if case == "pause":
        host.apt.locked = [HELD]
        fake.signals_at.append((START + 3, signal.SIGTERM))
    said = {"unwatched": "", "unexpected": "Stopped: apt-get install failed "}
    said = said.get(case, "Stopped by signal 15; cleaning up. ")
    status = 1 if case in ("unwatched", "unexpected") else 143
    done = NAMES if case == "clean" else ()
    out = acquired(host, supervisor=supervisor, status=status, installed=done)
    tried = f" {TRIED} {packages.STOPPED}" if case in STARTED else ""
    if case == "clean":
        tried = f" {INSTALLED}"
    assert out.endswith(f"{tool.PORTAL}{tried}\n") and said in out
    children = {"pending": 0, "pause": 1, "clean": 3}
    assert len(supervisor.children) == children.get(case, 2)


@pytest.mark.parametrize(
    "outcome",
    [
        # A maintainer script that failed, and a kill for memory.
        Outcome(100, b"E: Sub-process /usr/bin/dpkg returned an error code (1)\n"),
        Outcome(137),
    ],
)
def test_an_install_that_fails_says_how_to_finish_dpkgs_work(outcome):
    # dpkg may have run: only a lock is sure to come before it (7.2-Q9).
    host = missing(*NAMES)
    host.apt.scripted["install"] = [outcome]
    out = acquired(host)
    assert out.startswith(f"{SAY}apt-get install exited with status {outcome.status}.")
    assert out.endswith(f" {packages.HALF} {tool.PORTAL} {TRIED}\n")
    assert packages.AGAIN not in out


def test_clean_waits_for_no_lock_and_a_lock_is_its_warning():
    host = missing(*NAMES)
    host.apt.scripted["clean"] = [Outcome(packages.LOCKED, f"{HELD}\n".encode())]
    assert acquired(host, installed=NAMES) == (
        f"{SAY}Warning: apt-get clean could not get {FRONTEND}, and waits for no "
        "lock. apt's package cache is left as it is; the run goes on.\n"
        f"{DONE}"
    )
    assert [argv[3] for argv, _, _ in apt_calls(host)].count("clean") == 1


def test_a_failed_clean_is_a_warning_and_the_run_goes_on():
    host = missing(*NAMES)
    host.apt.scripted["clean"] = [Outcome(1, b"E: busy\n")]
    assert acquired(host, installed=NAMES) == (
        f"{SAY}Warning: apt-get clean exited with status 1. Its last lines: "
        "E: busy. apt's package cache is left as it is; the run goes on.\n"
        f"{DONE}"
    )


def test_an_ending_after_the_install_names_it():
    host = missing(*NAMES)
    host.apt.scripted["clean"] = [Outcome(raises=Unfinished("apt-get clean"))]
    assert acquired(host, installed=NAMES) == f"{SAY}{tool.PORTAL} {INSTALLED}\n"


def test_the_end_names_the_sweeps_removals_and_apts_install_together():
    host, left = with_leftovers()
    host.apt.installed["curl"] = "config-files"
    assert acquired(host, removed=left, installed=("curl",)) == (
        f"Installing with apt: curl.\n{tool.NOT_YET} Before this, the installer "
        f"removed {removals(left)}; and updated apt's package lists; and "
        "installed with apt: curl.\n"
    )


def test_from_acquisitions_start_a_lookup_that_would_not_end_only_looked_no_more():
    host = missing()
    host.apt.scripted["show"] = [Outcome(raises=Unfinished("looking up"))]
    assert acquired(host) == f"{tool.PORTAL}\n"


# Holder mode (B-3): exactly packages.apt_call's shapes.


def test_every_apt_call_the_flow_holds_is_accepted_as_it_was_held():
    host = missing(*NAMES)
    host.apt.locked = [HELD]
    acquired(host, installed=NAMES)
    held = [call for call in host.calls if call.locks]
    assert len(held) == 4
    fake, store = installer_holding(host)
    for call in held:
        arguments = list(call.argv[len(LAUNCHER) :])
        assert tool.held_call(arguments, fake, store).argv == oneoff.program(call)


UPDATE = packages.apt_call("update", 600).argv
INSTALL = packages.apt_call("install", 600, NAMES).argv
NOT_APT = "/usr/bin/apt is not /usr/bin/podman or /usr/bin/apt-get."


@pytest.mark.parametrize(
    ("argv", "why"),
    [
        # Named by its program's name, not its path.
        (
            (*UPDATE, "--allow-unauthenticated"),
            "refuses: apt-get -o DPkg::Lock::Timeout=600 update -q "
            "--allow-unauthenticated is not a call the flow holds.",
        ),
        (widened(UPDATE, 3, "upgrade", drop=1), NOT_HELD),
        ((*UPDATE, "curl"), NOT_HELD),
        (widened(INSTALL, len(INSTALL) - 2, *reversed(NAMES), drop=2), NOT_HELD),
        ((*INSTALL, "docker.io"), NOT_HELD),
        ((*INSTALL, "curl"), NOT_HELD),
        (INSTALL[:-2], NOT_HELD),
        # Without --no-install-recommends, or without --no-remove (an
        # install that may remove what conflicts): by place, so a builder
        # without either fails the exact-argv test, not collection.
        (widened(INSTALL, 6, drop=1), NOT_HELD),
        (widened(INSTALL, 7, drop=1), NOT_HELD),
        (widened(UPDATE, 2, "DPkg::Lock::Timeout=601", drop=1), NOT_HELD),
        (widened(UPDATE, 2, "DPkg::Lock::Timeout=060", drop=1), NOT_HELD),
        (widened(UPDATE, 2, "Dpkg::Lock::Timeout=60", drop=1), NOT_HELD),
        (("/usr/bin/apt-get", "-o"), NOT_HELD),
        (widened(UPDATE, 0, "/usr/bin/apt", drop=1), NOT_APT),
    ],
)
def test_hold_mode_refuses_every_widening_of_apts_shapes(argv, why):
    assert INSTALL[6:8] == ("--no-install-recommends", "--no-remove")
    fake, store = installer_holding(host_with())
    assert why in hold_refused(fake, store, holder_arguments(*argv))
