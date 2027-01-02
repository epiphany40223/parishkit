"""``parishkit-sync-install``, whole: each run through the tool's own ``main`` (tier L).

The machine is the fake host, with the installer's own check of every call, and every
program is a fake of it: no test reaches the accounts, the swap, a service, the network
or a file of the real machine. What one hook leaves is what the next one finds. The
parts' own tests stop each of their operations; here every call, and every line of the
code that leads to an operation, is where a whole run is stopped: by a failure, a
signal, a kill and a power cut. After each, Sync runs as it did or is held, and the
next run finishes (R-DUR-4, 6, 16, 17, 23, R-OTH-19).
"""

import dataclasses
import io
import json
import re
import signal
import sys
from types import SimpleNamespace

import pytest
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.fakefs import PowerCut
from hosttools.fakeprogram import ended
from hosttools.test_platforms import supported
from hosttools.test_supervise import Fake

from parishkit.hosttools import (
    distro,
    download,
    install,
    install_steps,
    layout,
    locks,
    platforms,
    selfupdate,
)
from parishkit.hosttools.durable import leftover_of
from parishkit.hosttools.supervise import Call, Interrupted, Supervisor
from parishkit.sync.host import (
    calls,
    drain,
    install_host,
    install_questions,
    install_setup,
    install_start,
    installer,
    needs,
    oneoff,
    paths,
    preflight,
    release,
    state,
)

from . import test_install_config
from .fakepodman import WELL, Container, Outcome
from .test_hostfiles import ONE, SHIPPED, TWO, ships
from .test_install_config import KEY, SECRET
from .test_install_host import HEADING
from .test_install_server import FSTAB, multipathd
from .test_install_server import boot as swap_at_boot
from .test_install_setup import (
    BOTH,
    CADDY,
    LOOKS,
    MINE,
    NAME,
    OLD,
    OTHER,
    REASONS,
    UNIT,
    Killed,
    Steps,
    keys,
    mine,
    no_health,
    running,
    stops,
)
from .test_update_published import PIN, publish

FILE = "/root/parishkit-sync-install-1.0.0.pyz"
GIVEN = "/root/answers.json"
ANSWERS = ("--yes", "--answers", GIVEN)
PROGRAM = selfupdate.installed_path("sync")
TIMER = f"{PROGRAM.name}.timer"
COSIGN = release.PINNED.url("amd64")
STEPS = range(install_steps.FIRST, install_steps.LAST + 1)
ORDER = ["host_checks", "questions", "fetch", "setup", "first_start", "health"]
ORDER += ["page", "handoff"]
FAILED = Outcome(1, b"it went wrong\n")
# What Ubuntu's server has before the installer is run.
STOCK = {*installer.PROGRAMS.values()} - {"podman"} | {"ca-certificates", "tzdata"}


def page(name):
    return f"https://{name}{paths.HEALTH_PAGE}"


class Machine(Steps):
    """``Steps``, whose kill is the end of the run and not of the server: nothing of
    the run acts any more. ``world`` is what is outside the disk."""

    world = syscalls = None

    def run(self, call):
        if self.cut:
            raise PowerCut("nothing runs any more")
        try:
            return super().run(call)
        except Killed:
            self.kill()
        except Interrupted:
            self.syscalls.handler(signal.SIGTERM)  # As the real one is told of it.
            raise

    def kill(self):
        self.cut = True
        raise PowerCut("killed")

    def extremes(self):
        """Of all that ``reboots`` gives: with the least that the disk can have kept,
        with the most, and with every name, but each file and mode that was not
        flushed come back half done."""
        for names in (self.root.entries, self.root.disk):
            names.pop("run", None)
        nodes = self._nodes()
        files = [n for n in nodes if n.kind == "file" and not n.lock]
        files = [n for n in files if n.content != n.synced]
        others = [n for n in nodes if n.meta() != n.synced_meta]
        kept = {n: len(n.pending) for n in nodes if n.kind == "dir"}
        whole = {n: n.content for n in files}, {n: n.meta() for n in others}
        half = (
            {n: self._outcomes(n)[-1] for n in files},
            {n: self._metas(n)[1] for n in others},
        )
        states = (({}, {}, {}), (kept, *whole), (kept, *half))
        found = [self._rebuilt(*state) for state in states]
        return list({each.snapshot(): each for each in found}.values())

    def _link_count(self, node):
        """As the fake's, by a walk of the running system's names alone: these tests
        ask it some hundred thousand times."""
        count, queue = 0, [self.root]
        while queue:
            for child in queue.pop().entries.values():
                if child.kind == "dir":
                    queue.append(child)
                count += child is node
        return count


class World:
    """What no run and no boot of the server changes, but by a call: its packages and
    the updater's timer; and what the network answers."""

    def __init__(self, tmp_path):
        self.tmp_path, self.packages = tmp_path, set(STOCK)
        self.timer, self.multipathd = {"UnitFileState": "disabled"}, None
        self.timer["ActiveState"] = "inactive"
        self.pages = {page(name): scripted() for name in (NAME, OTHER)}
        self.health, self.ends, self.opened = dict(WELL), {}, False

    def given_to(self, host):
        """Have ``host`` in this world; return it."""
        host.world = self
        for name in (str(platforms.SSH), str(platforms.SSHD)):
            assert name in host.programs
        host.programs[str(layout.APT_GET)] = self.apt
        host.programs[str(layout.DPKG_QUERY)] = self.dpkg
        host.programs[str(layout.UFW)] = self.ufw
        host.programs[str(layout.SYSTEMCTL)] = self.systemctl
        self.host = host
        # The network.
        publish(host, ONE)
        host.curl.defaults[COSIGN] = scripted(body=fakecosign.BINARY)
        host.curl.defaults |= self.pages
        host.getent.names = {NAME: ["203.0.113.5"], OTHER: ["203.0.113.6"]}
        # What Sync's image does.
        answers = host.podman.answers
        answers["bootstrap"] = self.read_settings
        answers["--keyring-dir"] = test_install_config.creates(host)
        host.podman.healthy = self.health
        # No run reads what is in a key.
        for read in ("fs_read", "fs_pread"):
            guarded = test_install_config.Hook.guarded(None, getattr(host, read))
            setattr(host, read, guarded)
        return host

    # What the image said of each ``sync.yaml``, which the sweeps give it again and
    # again: by its path, owner, mode and content.
    settings = {}

    def read_settings(self, options, words):
        """The image's ``bootstrap``."""
        source = options["--volume"][0].partition(":")[0]
        known = (source, self.host.stat(source), self.host.read(source))
        if known not in self.settings:
            real = test_install_config.bootstrap(self.host, self.tmp_path)
            self.settings[known] = real(options, words)
        return self.settings[known]

    def dpkg(self, argv, call):
        """What dpkg says of each package."""
        names = argv[3:]
        there = [each for each in names if each in self.packages]
        said = "".join(f"{each} installed\n" for each in there)
        gone = [each for each in names if each not in self.packages]
        said += "".join(f"{distro.NOT_FOUND}{each}\n" for each in gone)
        return ended(Outcome(int(bool(gone)), said.encode()), call)

    def apt(self, argv, call):
        """Install packages, Podman's program with its own."""
        new = distro.change(argv)
        self.packages |= set(new)
        if "podman" in new:
            self.host.plant(paths.PODMAN, b"podman", mode=0o755)
        return ended(Outcome(0), call)

    def ufw(self, argv, call):
        """The firewall, which is on, and lists its rules as ufw does."""
        if distro.change(argv) == ():
            self.opened = True
            return ended(Outcome(0, b"Rule added\nRule added (v6)\n"), call)
        assert distro.asks(argv)
        said = "Status: active\n\nTo                         Action      From\n"
        said += "--                         ------      ----\n"
        said += "22/tcp                     ALLOW       Anywhere\n"
        if self.opened:
            said += "80,443/tcp                 ALLOW       Anywhere\n"
            said += "80,443/tcp (v6)            ALLOW       Anywhere (v6)\n"
        return ended(Outcome(0, said.encode()), call)

    def systemctl(self, argv, call):
        """The updater's timer, the other firewalls, and the rest: the fake's."""
        for word, outcome in self.ends.items():
            if word in " ".join(argv):
                return ended(outcome, call)
        if argv[1] == "is-active":
            return ended(Outcome(3, b"inactive\n"), call)
        asked, on = install_steps.timer_calls("sync")
        if argv == on:
            there = {f"{PROGRAM.name}.{kind}" for kind in ("service", "timer")}
            assert there <= set(self.host.names(layout.UNIT_DIR))
            self.timer = {"UnitFileState": "enabled", "ActiveState": "active"}
        if argv in (asked, on):
            said = "".join(f"{name}={value}\n" for name, value in self.timer.items())
            return ended(Outcome(0, said.encode()), call)
        return self.host.systemctl(argv, call)


def new(tmp_path):
    """A server as its owner gets it, with the installer and a file of answers."""
    host = supported(Machine(), {}, ())
    for where in ("/run", "/var/lib", "/usr/local/lib", "/etc/systemd/system", "/root"):
        host.plant_dir(where)
    host.plant_dir(PROGRAM.parent)
    host.plant_dir("/var/log", mode=0o775, gid=102)
    host.plant_fifo("/dev/null", kind="device")
    host.plant("/proc/swaps", HEADING, mode=0o444)
    host.plant("/proc/meminfo", b"MemTotal:        2014312 kB\n", mode=0o444)
    host.plant(paths.FSTAB, FSTAB)
    for program in (paths.CURL, layout.UFW, paths.SYSTEMCTL):
        host.plant(program, mode=0o755)
    host.plant(FILE, b"PK the installer")
    ships(host, ONE, SHIPPED)
    multipathd(host)
    World(tmp_path).given_to(host)
    return answering(host, NAME)


def answering(host, name):
    """``host`` with a file of answers that has ``name``."""
    fields = {"format": 1, "answers": {"public_name": name}}
    host.plant(GIVEN, json.dumps(fields).encode())
    return host


def copy(host):
    """The same server, with Sync started anew, for another run."""
    return booted(host, host.killed())


def booted(host, found):
    """``found``, which a boot found of ``host``, started, in the same world."""
    found.plant_dir(platforms.SYSTEMD_BOOTED)
    found.plant_fifo("/dev/null", kind="device")
    found.plant("/proc/meminfo", b"MemTotal:        2014312 kB\n", mode=0o444)
    for program in (*(platforms.SSH, platforms.SSHD), platforms.TIMEDATECTL):
        found.programs[str(program)] = host.programs[str(program)]
    found.systemctl.others = dict(host.systemctl.others)
    # A test changes its own copy alone.
    found.podman.networks = dict(host.podman.networks)
    found.podman.answers = {}
    world = World(host.world.tmp_path)
    world.packages, world.timer = set(host.world.packages), dict(host.world.timer)
    world.opened = host.world.opened
    world.given_to(found)
    swap_at_boot(found)
    found.systemctl.boot()
    return found


def runs_on(host):
    """``host`` itself once the run on it was killed: what the run held is free."""
    host.cut, host.cut_at, host.at = False, None, None
    host.signalled = False
    host.failures.clear()
    host._handles.clear()
    host.locks.clear()
    return host


def run(host, *arguments, typed=False, hooks=None, version=ONE.version):
    """Run the installer with ``arguments``, by default ``ANSWERS``: its status,
    ``killed`` for a run that was, and all that it said."""
    arguments = arguments or (() if typed else ANSWERS)
    before, said = host.call_check, io.StringIO()
    held = (str(paths.COSIGN),)

    def machine(check, programs):
        """The real machine's place, with the installer's own check of every call."""
        assert check is installer.check and programs == held
        host.call_check, host.syscalls = check, Fake()
        return host, Supervisor(host.syscalls, None, held=programs)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(release, "COSIGN_PINS", {"x86_64": ("amd64", PIN)})
        patched.setattr(install.entry, "start", lambda: None)
        patched.setattr(install.entry, "machine", machine)
        if hooks:
            product = dataclasses.replace(installer.INSTALL, hooks=hooks)
            patched.setattr(installer, "INSTALL", product)
        patched.setattr(sys, "argv", [FILE, *arguments])
        patched.setattr(sys, "stdout", said)
        patched.setattr(sys, "stderr", said)
        try:
            status = installer.main(version)
        except PowerCut:
            status = "killed"
        finally:
            host.call_check = before
    text = said.getvalue()
    log = host.read(paths.INSTALL_LOG) or b""
    assert SECRET.decode() not in text and SECRET not in log
    if status != "killed" and not host.failures:  # A close may be what fails.
        assert not host._handles and not any(host.locks.values()), text
    return status, text


def tree(host):
    """Every file and directory by its path, but the logs, the locks and the answers'
    file; and without what a write that was cut left beside its file."""
    found = {}

    def walk(at, shape):
        name = at.rpartition("/")[2]
        if at.startswith((str(paths.LOG_DIR), "/run", GIVEN)) or leftover_of(name):
            return
        found[at] = shape[:-1]
        if shape[0] == "dir":
            for each, inside in shape[-1]:
                walk(f"{at.rstrip('/')}/{each}", inside)
        elif shape[0] == "link":
            found[at] = shape

    walk("/", host.snapshot())
    return found


def finished(host):
    """All that a finished install leaves, which has to be right: the disk, what runs,
    Podman's, the accounts, and the timer. The ID of the installation is its own."""
    store = host.durable()
    assert running(host) == BOTH and not state.held(store)
    assert state.read_pending(store) == () and list(keys(host)) == [KEY]
    assert host.stat(paths.WORK_DIR) is None and calls.EXTRACT not in images(host)
    assert host.world.timer == {"UnitFileState": "enabled", "ActiveState": "active"}
    assert host.world.opened and host.podman.flag is None
    files = tree(host)
    for path in (paths.STATE, paths.HOST_FILES, paths.FILES.answers):
        fields = json.loads(host.read(path))
        fields.pop("install_id", None)
        fields["subnets"] = sorted(fields.get("subnets", ()))
        files[str(path)] = fields
    assert "install" not in files[str(paths.FILES.answers)]
    # A cut as one is made can leave it 0700, and a run leaves one that is there as it
    # is: only root uses them.
    for path in map(str, (*paths.MADE_DIRS, paths.LIB_DIR)):
        kind, mode, *owner = files[path]
        assert mode in (0o700, 0o755)
        files[path] = (kind, *owner)
    return (
        *(files, images(host), host.podman.images, host.podman.volumes),
        *(host.podman.networks, host.getent.accounts, host.getent.groups),
        *(host.world.packages, host.systemctl.others),
    )


def images(host):
    """Each container's image."""
    return {name: each.image for name, each in host.podman.containers.items()}


def installed(tmp_path, name=NAME):
    """A server that the whole first install was run on."""
    host = answering(new(tmp_path), name)
    status, said = run(host)
    assert status == 0, said
    return host


@pytest.fixture(scope="module")
def whole(tmp_path_factory):
    """What an install that nothing disturbs leaves, by the portal's name."""
    where = tmp_path_factory.mktemp("whole")
    return {name: finished(installed(where, name)) for name in (NAME, OTHER)}


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    """A server with Sync installed, of which each test takes a copy."""
    return installed(tmp_path_factory.mktemp("base"))


@pytest.fixture
def host(base):
    """Such a copy: Sync runs."""
    made = copy(base)
    made.calls.clear()
    return made


# From the first run to a repair.


def test_a_first_install_goes_through_every_step_to_its_end(tmp_path):
    host = new(tmp_path)
    status, said = run(host)
    assert status == 0, said
    finished(host)
    shown = [int(each) for each in re.findall(r"^Step (\d+) of 15: ", said, re.M)]
    assert shown == [*STEPS]
    fields = json.loads(host.read(paths.STATE))
    sha256 = json.loads(host.curl.defaults[record_url()].body)["updater"]["sha256"]
    assert fields | {"install_id": ""} == {
        **{"release": ONE.tag, "version": ONE.version, "sync_image": ONE.image},
        **{"caddy_image": CADDY, "install_id": ""},
        "updater": {"release": ONE.tag, "sha256": sha256},
    }
    # What updates it from here on.
    assert host.read(PROGRAM) == b"the updater"
    for name, text in needs.UNITS.items():
        assert host.read(layout.UNIT_DIR / name) == text.encode()
    assert (str(layout.UFW), "allow", distro.UFW_PORTS) in held(host)
    assert {"podman", *installer.BESIDE} <= host.world.packages
    # Only a repair looks before its summary at what the later steps will find.
    assert [call.argv for call in host.calls].count((str(layout.UFW), "status")) == 1
    # The words of a first install, in their order.
    at = [
        said.index(words)
        for words in (
            "Every check of the system passed.",
            f"The portal's public name: {NAME}, at 203.0.113.5",
            "Now downloading Sync, unless it is here already.",
            "Preparing Sync's database and pages.",
            f"Trying to open https://{NAME}/health",
            f"Sync {ONE.tag} is installed.",
            "What to do now, in this order:",
            "sudo parishkit-sync setup",
        )
    ]
    assert at == sorted(at)
    assert "othing was changed" not in said.partition("Step 6 of")[2]
    # Its own log, not the updater's.
    assert b'"product": "sync"' in host.read(paths.INSTALL_LOG)
    assert host.stat(paths.UPDATE_LOG) is None


def record_url():
    (found,) = [
        url
        for url in published_urls()
        if url.endswith("/release.json") and ONE.tag in url
    ]
    return found


def published_urls():
    seen = SimpleNamespace(
        curl=SimpleNamespace(defaults={}), cosign=SimpleNamespace(signed={})
    )
    publish(seen, ONE)
    return seen.curl.defaults


def held(host):
    """The calls that ran under a lock holder, in order."""
    return [locks.program(call) for call in host.calls if call.locks]


def test_a_person_types_the_name(tmp_path, whole):
    host = new(tmp_path)
    host.answers = [NAME, "y"]
    status, said = run(host, typed=True)
    assert status == 0, said
    assert len(host.asked) == 2 and finished(host) == whole[NAME]


def test_a_person_who_says_no_has_an_unchanged_server(tmp_path):
    host = new(tmp_path)
    host.answers = [NAME, "n"]
    before = tree(host)
    status, said = run(host, typed=True)
    assert status == 1 and "Nothing was changed." in said
    assert tree(host) == before and held(host) == []


@pytest.mark.parametrize("arguments", [("--yes",), ANSWERS])
def test_a_repair_with_nothing_to_do_stops_nothing(host, whole, arguments):
    before, started = finished(host), len(host.systemctl.started)
    status, said = run(host, *arguments)
    assert status == 0, said
    assert finished(host) == before == whole[NAME]
    assert len(host.systemctl.started) == started and stops(host) == []
    assert "Sync runs well as this release has it, so it is not stopped." in said
    assert "Sync was not stopped, so there is nothing to start." in said
    assert f"Sync {ONE.tag} is repaired." in said
    assert "The update timer was off" not in said
    for argv in held(host):
        assert not {"install", "update", "pull"} & set(argv[1:5]), argv


@pytest.mark.parametrize("what", REASONS)
def test_a_repair_puts_each_thing_right(host, whole, what):
    change, words = REASONS[what]
    change(host)
    was = keys(host)
    status, said = run(host)
    if what == "the subnet":  # The network that is there is kept.
        assert status == 0 and "10.89.77.0/24" in host.read(paths.SYNC_YAML).decode()
        assert running(host) == BOTH and not state.held(host.durable())
        return
    assert status == 0, said
    assert words in " ".join(said.split()) and "Sync has to stop, since" in said
    assert finished(host) == whole[NAME] and keys(host) == was


def test_a_repair_waits_for_a_job_and_says_so(host, whole):
    host.plant(UNIT, b"# mine\n")
    working(host)
    host.answers = [NAME, "y"]
    status, said = run(host, typed=True)
    assert status == 0 and finished(host) == whole[NAME], said
    words = " ".join(said.split())
    at = [
        words.index(each)
        for each in (
            "If a job runs then, this waits until it has ended",
            "Sync has to stop, since its files differ",
            "A job is running. Waiting until it has ended, for at most 60 minutes.",
            "No job runs any more. Stopping Sync.",
            "Sync's maintenance mode, which a repair turned on, is off again.",
        )
    ]
    assert at == sorted(at)


@pytest.mark.parametrize("turn", [0, 1])
def test_a_repair_that_waits_and_is_told_to_end_changes_nothing(host, turn):
    probe = copy(host)
    probe.calls.clear()
    for each in (host, probe):
        each.plant(UNIT, b"# mine\n")
        working(each)
    status, said = run(probe)
    assert status == 0, said
    waits = [oneoff.DRAIN in call.argv for call in probe.calls]
    before, up = mine(host), running(host)
    host.at, host.how = waits.index(True) + turn, "signal"
    status, said = run(host)
    assert status == 128 + signal.SIGTERM and running(host) == up, said
    assert mine(host) == before and host.podman.flag is None


def test_a_repair_gives_sync_another_name(host, whole):
    answering(host, OTHER)
    status, said = run(host)
    assert status == 0, said
    assert f"Warning: the name changes from {NAME}" in said
    assert finished(host) == whole[OTHER]


def test_a_repair_keeps_the_settings_that_are_somebodys_own(host):
    text = host.read(paths.SYNC_YAML).decode()
    own = text.replace(f"[{NAME}]", f"[{NAME}, inside.example.org]  # mine").encode()
    assert own != text.encode()
    host.plant(paths.SYNC_YAML, own, mode=0o644)
    host.plant(UNIT, b"# mine\n")
    host.plant(MINE, b"[Container]\nImage=example.org/mine\n")
    status, said = run(host)
    assert status == 0, said
    assert host.read(paths.SYNC_YAML) == own
    assert host.read(MINE).startswith(b"[Container]") and host.read(UNIT) != b"# mine\n"


def test_a_repair_turns_the_updates_on_again_and_says_so(host, whole):
    host.world.timer = {"UnitFileState": "disabled", "ActiveState": "inactive"}
    host.fs_unlink(PROGRAM)
    host.fs_unlink(layout.UNIT_DIR / TIMER)
    status, said = run(host)
    assert status == 0 and "The update timer was off" in said, said
    assert finished(host) == whole[NAME] and stops(host) == []


def server_lines(said):
    """The lines of a repair's summary on what else it changes on the server, which
    come before the one on how Sync stops."""
    lines = said.partition("will be repaired. Its data is kept.\n")[2].splitlines()
    ends = lines.index(f"- Sync may stop for some minutes. {install_questions.WAITS}")
    assert lines[ends + 1] == "- Sync's data and its keys are kept."
    (begins,) = (n for n, each in enumerate(lines) if "has no swap in use." in each)
    return lines[begins + 1 : ends]


OPENS = "- TCP ports 80 and 443 are opened in this server's firewall, {}."
TURNS_ON = "- The timer of Sync's updates is off, and is turned on."


def no_packages(host):
    host.world.packages -= {"iptables", "tzdata"}


def no_rule(host):
    host.world.opened = False


def timer_half_on(host):
    host.world.timer["ActiveState"] = "inactive"


def firewalld(host):
    """firewalld runs beside ufw, and nftables is there and off."""
    for program in (layout.FIREWALL_CMD, layout.NFT):
        host.plant(program, mode=0o755)
    host.programs[str(layout.FIREWALL_CMD)] = lambda _, call: ended(Outcome(0), call)
    host.world.ends["is-active firewalld"] = Outcome(0, b"active\n")


def nftables(host):
    """nftables runs too, with a chain that drops all but what it allows."""
    chain = {"family": "inet", "table": "filter", "name": "input"}
    drops = {**chain, "type": "filter", "hook": "input", "policy": "drop"}
    mine = {"family": "inet", "table": "filter", "chain": "input"}
    rules = []

    def nft(argv, call):
        if distro.change(argv) == ():
            rules.append({"rule": {**mine, "comment": distro.MARK}})
            return ended(Outcome(0), call)
        answer = {"nftables": [{"chain": drops}, *rules]}
        return ended(Outcome(0, json.dumps(answer).encode() + b"\n"), call)

    host.plant(layout.NFT, mode=0o755)
    host.programs[str(layout.NFT)] = nft
    host.world.ends["is-active nftables"] = Outcome(0, b"active\n")


CHANGED = {
    "nothing": (lambda host: None, []),
    "packages": (
        no_packages,
        ["- These packages are missing here and are installed: iptables, tzdata."],
    ),
    "the firewall": (no_rule, [OPENS.format("ufw")]),
    "the timer": (timer_half_on, [TURNS_ON]),
    "another firewall": (
        firewalld,
        [OPENS.format("firewalld (if they are not open there yet)")],
    ),
    "nftables": (nftables, [OPENS.format("nftables")]),
}


@pytest.mark.parametrize("what", CHANGED)
def test_a_person_is_told_what_a_repair_changes_on_the_server(host, what):
    change, lines = CHANGED[what]
    change(host)
    before, world = tree(host), frozen(vars(host.world) | {"host": None})
    host.answers = [NAME, "n"]
    status, said = run(host, typed=True)
    assert status == 1 and server_lines(said) == lines, said
    assert tree(host) == before and held(host) == []
    assert frozen(vars(host.world) | {"host": None}) == world
    # And it does just that.
    status, said = run(host)
    assert status == 0 and server_lines(said) == lines, said
    if what != "another firewall":
        assert server_lines(run(host)[1]) == []


@pytest.mark.parametrize(
    "rule",
    [
        "80/tcp                     ALLOW       Anywhere",
        "8080,443/tcp               ALLOW       Anywhere",
        "80,443/tcp                 ALLOW       203.0.113.0/24",
        "80,443/tcp                 DENY        Anywhere",
        "80,443/tcp (v6)            ALLOW       Anywhere (v6)",
    ],
)
def test_another_rule_of_the_firewall_is_not_the_installers(host, rule):
    answer = Outcome(0, f"Status: active\n\n{rule}\n".encode())
    host.programs[str(layout.UFW)] = lambda _, call: ended(answer, call)
    assert server_lines(run(host)[1]) == [OPENS.format("ufw")]


def test_a_timer_that_systemd_does_not_tell_of_is_named(host):
    host.world.ends = {"show --property=UnitFileState": FAILED}
    status, said = run(host)
    assert status == install.STOPPED_STATUS
    line = "- The timer of Sync's updates is turned on, if it is off."
    assert server_lines(said) == [line]


def test_a_firewall_that_cannot_be_asked_refuses_before_any_change(host):
    answer = Outcome(1, b"ERROR: problem running iptables\n")
    host.programs[str(layout.UFW)] = lambda _, call: ended(answer, call)
    assert "Could not tell whether ufw is active" in refused(host)


def test_a_newer_updater_stays(host):
    newer = {"release": TWO.tag, "sha256": "f" * 64}
    content = b"PK the newer updater"
    newer["sha256"] = sha256_of(content)
    host.plant(PROGRAM, content, mode=0o755)
    fields = json.loads(host.read(paths.STATE)) | {"updater": newer}
    host.plant(paths.STATE, json.dumps(fields).encode() + b"\n")
    status, said = run(host)
    assert status == 0 and f"The updater of {TWO.tag} is installed" in said, said
    assert host.read(PROGRAM) == content
    assert json.loads(host.read(paths.STATE))["updater"] == newer


def sha256_of(content):
    return selfupdate.hashlib.sha256(content).hexdigest()


# What changes nothing.


def refused(host, *arguments, **given):
    """A run that must refuse with nothing changed; all that it said."""
    before, up = tree(host), running(host)
    status, said = run(host, *arguments, **given)
    assert status == 1 and "Nothing was changed." in said, said
    assert tree(host) == before and running(host) == up
    assert held(host) == [] and host.stat(paths.WORK_DIR) is None
    return " ".join(said.split())


def other_release(host):
    host.podman.containers["parishkit-sync"].image = TWO.image


def unfinished_update(host):
    fields = {"run_id": "r", "from_release": ONE.tag, "to_release": TWO.tag}
    host.plant(paths.CHANGING, json.dumps(fields).encode() + b"\n")


def lost_state(host):
    host.fs_unlink(paths.STATE)


def one_off(host):
    name = f"{oneoff.PREFIX}12-{'0' * 16}"
    host.podman.containers[name] = Container(ONE.image)


def another_portal(host):
    answering(host, "Not A Name")


REFUSED = {
    "another release runs": (other_release, "--record-running"),
    "an update is not finished": (unfinished_update, str(paths.CHANGING)),
    "state.json is gone": (lost_state, f"{paths.STATE} is missing"),
    "a one-off is left": (one_off, "sudo podman ps --all"),
    "the answer is no name": (another_portal, "it is not a public DNS name"),
}


@pytest.mark.parametrize("what", REFUSED)
def test_a_repair_that_cannot_be_made_changes_nothing(host, what):
    change, words = REFUSED[what]
    change(host)
    assert words in refused(host)


@pytest.mark.parametrize("version", ["0.9.0", "1.0.1"])
def test_only_the_installed_releases_own_installer_repairs(host, version):
    said = refused(host, version=version)
    newer = version == "1.0.1"
    assert ("sudo parishkit-sync-update --now --to sync-v1.0.1" in said) is newer
    assert (f"run the installer of {ONE.tag}" in said) is not newer


def test_a_server_that_will_not_do_is_refused(tmp_path):
    host = new(tmp_path)
    host.listens = [("0.0.0.0:80", [("nginx", 7)])]
    assert "port 80 (nginx)" in refused(host)


def test_the_check_of_the_host_writes_nothing_at_all(tmp_path, base):
    for made, fresh in ((new(tmp_path), True), (copy(base), False)):
        before = made.snapshot()
        status, said = run(made, "--check-host")
        assert status == 0 and made.snapshot() == before and not held(made)
        assert ("This server can be used for Sync." in said) is fresh
        made.listens = [("0.0.0.0:80", [("nginx", 7)])]
        assert run(made, "--check-host")[0] == int(fresh)
        made.architecture = "aarch64"
        assert run(made, "--check-host")[0] == 1
        assert made.snapshot() == before


def test_the_help_and_a_usage_mistake(tmp_path):
    host = new(tmp_path)
    before = host.snapshot()
    status, said = run(host, "--help")
    assert status == 0 and said.startswith("usage: parishkit-sync-install ")
    for words in (ONE.tag, "--yes", "--answers FILE", "--check-host"):
        assert words in said
    assert run(host, "--now")[0] == install.USAGE_STATUS
    assert host.snapshot() == before and not host.calls


def test_the_file_it_runs_from_is_named_as_python_was_given_it(tmp_path):
    """So that the shared run sees a link at it, and refuses it."""
    file, link, seen = tmp_path / "file", tmp_path / "link", []
    file.touch()
    link.symlink_to(file)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(install, "main", lambda *given: seen.extend(given))
        patched.setattr(sys, "argv", [str(link), "--yes"])
        installer.main(ONE.version)
    launcher = ("/usr/bin/python3", "-IS", str(link))
    assert seen == [installer.INSTALL, ONE.tag, ["--yes"], launcher, installer.check]


# Something fails, and the next run finishes.


def no_page(host):
    host.curl.defaults[page(NAME)] = scripted(code=b"503")


def no_certificate(host):
    said = b"curl: (60) no certificate\n"
    host.curl.defaults[page(NAME)] = scripted(60, said=said, code=b"000")


def podman_says(command, outcome=FAILED):
    def change(host):
        host.podman.scripted[command] = [outcome]

    return change


def image_says(command):
    def change(host):
        host.podman.answers[command] = lambda *_: FAILED

    return change


def not_well(host):
    host.world.health["database"] = False


def no_timer(host):
    host.world.ends = {f"--now {TIMER}": FAILED}


STOPPED = {
    # The step, what fails, and words of what is said.
    "the images": (8, podman_says("pull"), "The release's images could not be fetched"),
    "setup": (9, image_says("--keyring-dir"), "The product could not be set up"),
    "the start": (10, image_says("migrate"), "Sync could not prepare its database"),
    "health": (11, not_well, "Sync cannot use its database"),
    "the page": (11, no_page, "its site did not open from here"),
    "no certificate": (11, no_certificate, install_start.PAGE_ADVICE),
    "the timer": (14, no_timer, "urning the update timer on failed"),
}


@pytest.mark.parametrize("what", STOPPED)
def test_a_failure_in_each_step_says_what_to_do(tmp_path, whole, what):
    step, change, words = STOPPED[what]
    host = new(tmp_path)
    change(host)
    status, said = run(host)
    assert status == install.STOPPED_STATUS
    assert words in said and f"stopped at step {step} of 15" in said
    assert "othing was changed" not in said.partition("Step 6 of")[2]
    assert "un the installer again" in said and ".." not in said.replace("...", "")
    # Not installed, and no update runs, until that is recorded.
    assert (host.stat(paths.STATE) is not None) is (step > 13)
    assert host.world.timer["ActiveState"] == "inactive"
    if step == 9 or step == 10:
        assert state.held(host.durable()) and running(host) == set()
    after = copy(host)
    status, said = run(after)
    assert status == 0, said
    assert finished(after) == whole[NAME]


def test_an_update_waits_for_a_first_install_that_did_not_finish(tmp_path):
    # The same release's installer, or a newer one, goes on with it.
    host = new(tmp_path)
    no_page(host)
    run(host)
    after = copy(host)
    said = refused(after, version="0.9.0")
    assert f"An installation of {ONE.tag} did not finish here" in said


# Stopped anywhere.


def damaged(base):
    """A repair with much to do: a unit changed here, one that no release ships, and
    another name for the portal; and a job that runs, which ends as it is waited for."""
    host = copy(base)
    text = host.read(UNIT).replace(b"parishkit-sync\n", b"parishkit-sync-old\n")
    host.plant(OLD, text)
    known = json.loads(host.read(paths.HOST_FILES))
    known["files"][str(OLD)] = [sha256_of(text)]
    host.plant(paths.HOST_FILES, json.dumps(known).encode() + b"\n")
    host.plant(UNIT, host.read(UNIT) + b"# mine\n")
    host.systemctl.boot()
    host.calls.clear()
    working(host)
    return answering(host, OTHER)


def working(host):
    """A job runs in Sync, and ends in the first call that waits for it."""
    host.world.health["steps_running"] = 1
    host.podman.passes = lambda *_: host.world.health.update(steps_running=0)


SCENES = pytest.mark.parametrize("scene", ["new", "repair"])


def a_scene(scene, tmp_path, base):
    """The server of ``scene``, and the name that Sync has once it is finished."""
    return (new(tmp_path), NAME) if scene == "new" else (damaged(base), OTHER)


def as_it_was_or_held(found, before, had, up, booted=True):
    """That Sync runs as it did, or is held, or was let go with the release's own
    files; how it is. A key that was there is there. Only a server that was not
    ``booted`` since may have Sync held and still up: between the hold and the stop,
    with the old files."""
    assert had.items() <= keys(found).items() and len(keys(found)) <= 1
    store = found.durable()
    if state.held(store):
        if running(found) & BOTH:
            assert not booted and mine(found) == before and running(found) <= up
        return "held"
    if mine(found) == before:
        assert running(found) >= up
        return "as it was"
    assert host_files(found) == SHIPPED.keys()
    if state.read_pending(store) == ():
        assert running(found) == BOTH
    return "done"


def host_files(host):
    """The names of Sync's units, its Caddyfile and its command."""
    units = {name for name in host.names(paths.QUADLET_DIR) if state.is_unit(name)}
    there = [paths.CADDYFILE, paths.HOST_COMMAND]
    return units | {path.name for path in there if host.stat(path)}


# What the fakes keep of the past, which no later run can see; and their way to each
# other.
PAST = {"calls", "started", "reloads"}
BESIDE = {"host", "podman"}


def frozen(value):
    """What ``value``, of a fake, holds, to compare: its functions aside."""
    if dataclasses.is_dataclass(value):
        fields = vars(value).items()
        return tuple((n, frozen(v)) for n, v in fields if n not in PAST | BESIDE)
    if isinstance(value, dict):
        return frozenset((name, frozen(each)) for name, each in value.items())
    if isinstance(value, set | frozenset):
        return frozenset(map(frozen, value))
    if isinstance(value, list | tuple):
        return tuple(map(frozen, value))
    return None if callable(value) else value


def server_state(host):
    """All that the next run can find on ``host``: the disk, without the words of the
    log, and everything that each fake and the world hold. So two stops that leave the
    same have the same next run."""

    def quiet(shape, at=paths.ROOT):
        if shape[0] == "dir":
            inside = tuple((name, quiet(each, at / name)) for name, each in shape[-1])
            return (*shape[:-1], inside)
        logged = shape[0] == "file" and at.parent == paths.LOG_DIR
        return (*shape[:4], *shape[5:]) if logged else shape

    world = {name: each for name, each in vars(host.world).items() if name != "host"}
    fakes = (host.podman, host.systemctl, host.getent, host.server, host.cosign)
    more = (host.quadlet, host.curl, host.space, host.listens, host.odd, world)
    return quiet(host.snapshot()), frozen((*fakes, *more))


@pytest.fixture(scope="module")
def tried():
    """The servers, each as a stop left it, from which the next run has finished: so
    that each different one is tried once, in whichever test it comes first."""
    return set()


def finishes(host, expected, tried, multipathd=True):
    """That the next run finishes; with ``multipathd`` off, if it must be: an install
    goes on without that, and a repair does not turn it off."""
    name = host.read(GIVEN)  # Which ``expected`` this is.
    this = (server_state(host), name, multipathd)
    if this in tried:
        return
    status, said = run(host)
    assert status == 0, said
    disk, *found, others = finished(host)
    right, *wanted, off = expected
    differs = {
        path: (disk.get(path), right.get(path))
        for path in disk | right
        if disk.get(path) != right.get(path)
    }
    assert differs == {}
    assert found == wanted
    assert others == off or not multipathd
    tried.add(this)


@SCENES
@pytest.mark.parametrize("how", ["before", "after", "signal", "fails"])
def test_a_run_stopped_at_any_call(tmp_path, base, whole, tried, scene, how):
    probe, name = a_scene(scene, tmp_path, base)
    assert run(probe)[0] == 0
    numbers, seen = range(len(probe.calls)), set()
    assert len(numbers) > 70
    for number in numbers:
        host, _ = a_scene(scene, tmp_path, base)
        before, had, up = mine(host), keys(host), running(host)
        host.at, host.how = number, how
        status, said = run(host)
        assert (status == "killed") is (how in ("before", "after"))
        if how == "signal":
            assert status == 128 + signal.SIGTERM, said
        # The server runs on; then a boot finds the same disk.
        runs_on(host)
        seen.add(as_it_was_or_held(host, before, had, up, booted=False))
        after = copy(host)
        as_it_was_or_held(after, before, had, up)
        finishes(after, whole[name], tried, status != 0)
        finishes(host, whole[name], tried, status != 0)
    assert seen == {"as it was", "held", "done"}


@SCENES
@pytest.mark.parametrize("how", ["power cut", "failure"])
def test_a_run_stopped_at_any_line(tmp_path, base, whole, tried, scene, how):
    """At each line of the code that leads to an operation, once."""
    probe, name = a_scene(scene, tmp_path, base)
    begin, probe.came_by = len(probe.operations), []
    assert run(probe)[0] == 0
    steps = zip(probe.operations[begin:], probe.came_by, strict=True)
    seen, stopped = set(), set()
    for index, ((operation, *_), lines) in enumerate(steps, begin):
        if lines in stopped or (how == "power cut" and operation in LOOKS):
            continue
        stopped.add(lines)
        host, _ = a_scene(scene, tmp_path, base)
        assert len(host.operations) == begin
        before, had, up = mine(host), keys(host), running(host)
        if how == "failure":
            host.failures[index] = OSError(5, "Input/output error")
        else:
            host.cut_at = index
        status, said = run(host)
        assert (status == "killed") is (how == "power cut"), said
        if how == "failure":
            found = [runs_on(host)]
        else:
            # The parts' own tests try every state between these.
            found = [booted(host, each) for each in host.extremes()]
        for each in found:
            seen.add(as_it_was_or_held(each, before, had, up, how == "power cut"))
            finishes(each, whole[name], tried, status != 0)
    assert seen == {"as it was", "held", "done"}


# The declaration and its tables.


def test_the_declaration_is_whole():
    assert install.defects(installer.INSTALL) == []
    assert installer.INSTALL.tool == "parishkit-sync-install"
    # One lock, and one cosign, with the updater; a log and a place in /run of its own.
    ours, theirs = paths.INSTALL_LAYOUT, paths.UPDATE_LAYOUT
    assert (ours.locks, ours.cosign) == (theirs.locks, theirs.cosign)
    assert ours.log != theirs.log and ours.work_dir != theirs.work_dir


def test_every_program_comes_with_one_of_the_packages():
    asked = {argv[0] for table in installer.LOOKS.values() for argv in table}
    asked |= {str(program) for program in installer.INSTALL.programs}
    asked |= {str(paths.GETENT), str(paths.CURL)}
    assert {str(path) for path in installer.PROGRAMS} == asked
    packages = installer.INSTALL.packages["debian"]
    assert {*installer.PROGRAMS.values(), *installer.BESIDE} == {*packages}
    # Sync's network has names, and Caddy's ports are opened through netavark.
    assert {"netavark", "aardvark-dns", "iptables"} <= {*packages}


def watched(host, asked):
    """The hooks, each of whose calls is added to ``asked`` with its name."""

    def watch(name, function):
        def hook(context, *inputs):
            begin = len(host.calls)
            try:
                return function(context, *inputs)
            finally:
                for call in host.calls[begin:]:
                    asked.add((name, locks.program(call), bool(call.locks)))

        return hook

    return {name: watch(name, each) for name, each in installer.INSTALL.hooks.items()}


def left_on(host):
    """A repair's maintenance mode, whose reason can be read only the second time."""
    name = str(paths.IMAGE_FLAG)

    def once(*_):
        del host.podman.answers[name]
        return Outcome(126, b"no head\n")

    host.podman.flag, host.podman.answers[name] = drain.REASON.format(60), once


def test_the_tables_have_every_look_that_the_hooks_make_and_no_other(tmp_path, base):
    """Each hook's looks against its own part of the table, both ways."""
    asked = set()
    full = (1791 * 1024 * 1024, 1)
    for make, change in (
        (lambda: new(tmp_path), None),
        (lambda: new(tmp_path), lambda host: host.plant(paths.PODMAN, mode=0o755)),
        (lambda: copy(base), None),
        # Somebody turned the maintenance mode on.
        (lambda: copy(base), lambda host: setattr(host.podman, "flag", "by hand")),
        # A repair was killed, and the first start cannot read whose the mode is.
        (lambda: copy(base), left_on),
        # Something listens, and the disk is short but for the images.
        (lambda: copy(base), lambda host: host.listens.append(("*:80", [("x", 7)]))),
        (lambda: copy(base), lambda host: host.space.update({0: full})),
    ):
        host = make()
        if change:
            change(host)
        run(host, hooks=watched(host, asked))
    looks = {(hook, argv) for hook, argv, held_ in asked if not held_}
    table = {
        hook: [calls.pattern(argv) for argv in argvs]
        for hook, argvs in installer.LOOKS.items()
    }
    missing = {
        (hook, argv)
        for hook, argv in looks
        if not any(each.fullmatch("\0".join(argv)) for each in table.get(hook, ()))
    }
    # Podman's version, which the platform checks' own code asks; and what the shared
    # steps ask of the server, which a repair's summary asks before them.
    version = (str(paths.PODMAN), *needs.PROGRAMS[0].version)
    timer, _ = install_steps.timer_calls("sync")
    shared = {(hook, argv) for hook, argv in missing if hook == "questions"}
    assert missing - shared == {("host_checks", version)}
    assert all(distro.asks(argv) or argv == timer for _, argv in shared)
    assert {argv[0] for _, argv in shared} == {
        *map(str, (layout.DPKG_QUERY, layout.UFW, layout.SYSTEMCTL))
    }
    unmade = [
        each.pattern
        for hook, patterns in table.items()
        for each in patterns
        if not any(hook == by and each.fullmatch("\0".join(argv)) for by, argv in looks)
    ]
    assert unmade == []
    hooks = {hook for hook, _, held_ in asked if held_}
    assert hooks == {"fetch", "setup", "first_start"}


def unheld(*argv, **more):
    """A call that is not held."""
    return Call("asking", tuple(map(str, argv)), 10, 5.0, **more)


APT = distro.apt_call("update", 600)


def under_locks(call):
    """``call`` as the run makes a held one."""
    argv = ("/usr/bin/python3", "-IS", FILE, locks.HOLD, "it", "10", "5", *call.argv)
    return dataclasses.replace(call, argv=argv, locks=(7, 8))


PULL = unheld(paths.PODMAN, "pull", "--quiet", ONE.image)
LISTENS = unheld(paths.SS, "-Hltnp")
DOWNLOAD = ("a download", "https://github.com/epiphany40223/parishkit/x")
OURS, UPDATERS = (where / "x" for where in (paths.WORK_DIR, paths.UPDATE_WORK_DIR))


def test_each_check_takes_its_calls_as_the_run_makes_them():
    installer.check(LISTENS)
    installer.check(download.call(paths.INSTALL_LAYOUT, *DOWNLOAD, OURS, 1000, 60))
    installer.check(unheld(paths.GETENT, "ahosts", NAME))
    installer.check(under_locks(PULL))
    installer.check(under_locks(APT))
    install_podman = distro.apt_call("install", 600, ("podman", "netavark"))
    installer.check(under_locks(install_podman))


@pytest.mark.parametrize(
    "call",
    [
        # A change that is not held, and a lookup that is.
        *(APT, PULL, unheld(paths.USERADD, "x"), under_locks(LISTENS)),
        # Nobody's call.
        *(unheld(paths.PODMAN, "ps"), under_locks(unheld(paths.PODMAN, "system"))),
        *(unheld(paths.BASH, "-c", "true"), under_locks(unheld(paths.BASH))),
        under_locks(distro.apt_call("install", 600, ("nginx",))),
        unheld(paths.CURL, "https://example.org/"),
        # A download into the updater's directory.
        download.call(paths.UPDATE_LAYOUT, *DOWNLOAD, UPDATERS, 1000, 60),
        # A name that is none.
        *(unheld(paths.GETENT, "ahosts", "--service"), unheld(paths.GETENT, "ahosts")),
        unheld(paths.GETENT, "ahosts", NAME, NAME),
        # The updater's, of an address that it needs.
        unheld(*min(platforms.calls(needs.NEEDS) - installer.SHARED)),
        # A variable more, or less, output that is lost, or a person's terminal.
        dataclasses.replace(LISTENS, terminal=True),
        dataclasses.replace(LISTENS, env=(("A", "b"),)),
        under_locks(dataclasses.replace(APT, env=())),
        dataclasses.replace(LISTENS, silent=True),
        # Another program through the descriptor that is cosign's.
        dataclasses.replace(LISTENS, program_fd=9),
        # A container without the flags that each one has.
        under_locks(unheld(paths.PODMAN, "run", "--rm", ONE.image)),
    ],
    ids=lambda call: " ".join(call.argv[-3:]),
)
def test_a_call_that_is_not_the_installers_is_refused(call):
    with pytest.raises(oneoff.Unsafe):
        installer.check(call)


def test_the_hooks_limits_are_those_that_their_own_tests_add_up():
    limits = installer.INSTALL.limits
    assert limits == {**install_setup.LIMITS, **install_start.LIMITS}
    assert limits.keys() == {"fetch", "setup", "first_start"}
    assert installer.INSTALL.hooks["host_checks"] is install_host.host_checks
    assert preflight.CADDY in installer.LOOKS["host_checks"][-1]


def test_a_podman_that_does_not_answer_stops_no_healthy_sync(host):
    no_health(host)
    host.calls.clear()
    status, said = run(host)
    assert status == install.STOPPED_STATUS and running(host) == BOTH
    assert "The data is kept." in said and stops(host) == []
