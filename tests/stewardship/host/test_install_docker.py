"""Docker installed from Docker's own repository (tier L, #3665).

``Server`` is a server on the fake host, with fakes of apt, dpkg, systemd and
Docker. The package layer is the real one, and every call but its lookups must
be one that the installer's lock holder accepts. No real package manager runs:
that Docker's repository, its key and apt agree is for a real server to show.
"""

import base64
import hashlib
import json
from types import SimpleNamespace

import pytest
from hosttools.fakefs import PowerCut
from hosttools.fakehost import FakeHost
from hosttools.fakeprogram import Outcome, ended

from parishkit.hosttools import distro, hooks, install, layout, platforms
from parishkit.hosttools.hooks import HookFailed
from parishkit.stewardship.host import (
    docker_key,
    install_docker,
    install_host,
    needs,
    paths,
)

NOBLE, RESOLUTE = platforms.UBUNTU_2404, platforms.UBUNTU_2604
FIVE = install_docker.PACKAGES
OWN = paths.DOCKER_SOURCE
DOCKER, SYSTEMCTL = str(paths.DOCKER), str(layout.SYSTEMCTL)
UPDATE, INSTALL = "update", "install"
START = "enable --now docker.service"
# As Docker gave it on its own page for Ubuntu, until 2021.
FINGERPRINT = "9DC8 5822 9FC7 DD38 854A E2D8 8D81 803C 0EBF CD88"
# What the installer's holder reads of Stewardship's ``Install``.
PRODUCT = SimpleNamespace(
    packages={"debian": ("jq",)},
    own_source=FIVE,
    programs=install_docker.PROGRAMS,
    holds=install_docker.holds,
)


class Server:
    """See the module. ``there`` are the packages installed; ``ends`` gives
    another end for a call, by what ``did`` names it."""

    def __init__(self, *there, host=None):
        self.host = host or FakeHost()
        self.there, self.ends = set(), {}
        self.did, self.notes = [], []
        self.starts = {"active": False, "enabled": False}
        self.engine, self.compose = "29.10.2", "5.8.1"
        self.security = ["name=apparmor", "name=seccomp,profile=builtin"]
        # The call the run is killed at, and whether what it ran had ended.
        self.killed_at, self.calls = None, 0
        if host is None:
            for directory in (layout.APT_SOURCES_DIR, "/etc/docker"):
                self.host.plant_dir(directory)
            self.host.plant(paths.GROUPS, b"root:x:0:\nsudo:x:27:pat\n", mode=0o644)
            self.add(there)
        self.programs()

    def programs(self):
        """Give the host its programs."""
        self.host.programs |= {
            str(layout.APT_GET): self.apt,
            str(layout.DPKG_QUERY): self.dpkg,
            SYSTEMCTL: self.systemctl,
            DOCKER: self.docker,
        }

    def add(self, names):
        """Install packages; Debian's start the service they bring."""
        self.there |= set(names)
        if self.there & {"docker-ce", "docker.io"}:
            self.host.plant(paths.DOCKER, mode=0o755)
            self.starts = {"active": True, "enabled": True}

    def source(self, content):
        """Plant this installer's own source."""
        self.host.plant(OWN, content, mode=0o644)

    # The programs.

    def end(self, name, call, usual):
        """Note a call, and end it as ``ends`` says, or as usual."""
        self.did.append(name)
        return ended(self.ends.get(name, usual), call)

    def apt(self, argv, call):
        command = argv[3]
        if command == INSTALL and INSTALL not in self.ends:
            # What it installs comes from the source: it must be there.
            assert self.host.read(OWN)
            self.add(distro.change(argv))
        return self.end(command, call, Outcome())

    def dpkg(self, argv, call):
        lines = [
            f"{name} installed" if name in self.there else f"{distro.NOT_FOUND}{name}"
            for name in argv[3:]
        ]
        status = int(not self.there.issuperset(argv[3:]))
        return ended(Outcome(status, "\n".join(lines).encode()), call)

    def systemctl(self, argv, call):
        if argv[1] == "is-active":
            runs = self.starts["active"]
            word = b"active\n" if runs else b"inactive\n"
            return ended(Outcome(0 if runs else 3, word), call)
        name = " ".join(argv[1:])
        assert name == START
        if name not in self.ends:
            self.starts = {"active": True, "enabled": True}
        return self.end(name, call, Outcome())

    def docker(self, argv, call):
        assert self.starts["active"], "a stopped Docker was asked"
        said = {
            "version": self.engine,
            "compose": self.compose,
            "info": json.dumps(self.security),
        }[argv[1]]
        return self.end(argv[1], call, Outcome(0, f"{said}\n".encode()))

    # Running the hook.

    def run(self, call):
        """One call, which may kill the run before it or after it."""
        number, self.calls = self.calls, self.calls + 1
        if self.killed_at == (number, False):
            raise PowerCut("killed")
        found = self.host.run(call)
        if self.killed_at == (number, True):
            raise PowerCut("killed")
        return found

    def held(self, call):
        """A held call: only what the installer's holder accepts."""
        assert install.accepts(PRODUCT, call.argv, None), call.argv
        assert not call.env or call.argv[0] == str(layout.APT_GET)
        return self.run(call)

    def layer_run(self, call):
        """The package layer's call, held if it changes the server."""
        changes = distro.change(call.argv) is not None
        return (self.held if changes else self.run)(call)

    def runtime(self, release=NOBLE):
        """Call the hook as the installer does."""
        store = self.host.durable()
        clock = SimpleNamespace(now=self.host.clock)
        layer = distro.layer(
            release, self.layer_run, store, SimpleNamespace(syscalls=clock), None
        )
        context = hooks.Context(
            run_id="run-1",
            running=None,
            target=None,
            state={},
            record=None,
            run=self.held,
            report=None,
            note=self.notes.append,
            store=store,
        )
        install_docker.runtime(context, {}, release, layer)
        for text in self.notes:
            assert text.isprintable() and text.endswith(".")

    def failure(self, release=NOBLE, kind=HookFailed):
        """Why the hook failed, said whole in what the installer shows."""
        with pytest.raises(kind) as failed:
            self.runtime(release)
        said = str(failed.value)
        assert said.isprintable() and len(said) <= install.REASON
        return said

    def left(self):
        """All the hook leaves on the server."""
        names = self.host.names(layout.APT_SOURCES_DIR)
        files = {
            name: self.host.read(layout.APT_SOURCES_DIR / name)
            for name in names
            if not name.endswith(".tmp")
        }
        return files, self.there, self.starts


def source(suite, key=docker_key.KEY):
    """The whole source file, written out."""
    lines = "".join(f" {line or '.'}\n" for line in key.splitlines())
    return (
        "# Written by ParishKit's installer, which replaces any change made here.\n"
        "Types: deb\nURIs: https://download.docker.com/linux/ubuntu\n"
        f"Suites: {suite}\nComponents: stable\nArchitectures: amd64\n"
        f"Signed-By:\n{lines}"
    ).encode()


# The key.


def packets(armoured):
    """Each packet of an armoured key (RFC 4880, 4.2.1 and 6.2), as its tag
    and content, once its checksum (6.1) is proved."""
    lines = armoured.strip().splitlines()
    assert lines[0] == "-----BEGIN PGP PUBLIC KEY BLOCK-----" and lines[1] == ""
    assert lines[-1] == "-----END PGP PUBLIC KEY BLOCK-----"
    data, crc = base64.b64decode("".join(lines[2:-2]), validate=True), 0xB704CE
    for byte in data:
        crc ^= byte << 16
        for _ in range(8):
            crc = (crc << 1) ^ (0x1864CFB if crc & 0x800000 else 0)
    assert lines[-2] == "=" + base64.b64encode(crc.to_bytes(3, "big")).decode()
    found = []
    while data:
        assert data[0] & 0xC0 == 0x80 and data[0] & 3 != 3  # the old format
        start = 1 + (1 << (data[0] & 3))
        end = start + int.from_bytes(data[1:start], "big")
        found.append((data[0] >> 2 & 15, data[start:end]))
        data = data[end:]
    return found


def fingerprint(key):
    """A version 4 key packet's fingerprint (RFC 4880, 12.2)."""
    assert key[0] == 4
    made = hashlib.sha1(b"\x99" + len(key).to_bytes(2, "big") + key)
    return made.hexdigest().upper()


def test_the_key_is_the_one_docker_published_and_no_other():
    found = packets(docker_key.KEY)
    # One main key, its name and signature; one key below it (7EA0A9C3
    # F273FCD8, which signs the repository) and its signature.
    assert [tag for tag, _ in found] == [6, 13, 2, 14, 2]
    assert fingerprint(found[0][1]) == FINGERPRINT.replace(" ", "")
    assert found[1][1] == b"Docker Release (CE deb) <docker@docker.com>"
    assert fingerprint(found[3][1]).endswith("7EA0A9C3F273FCD8")


# What is there already.


@pytest.mark.parametrize(
    ("release", "suite"), [(NOBLE, "noble"), (RESOLUTE, "resolute")]
)
def test_a_server_without_docker_gets_it_from_dockers_repository(release, suite):
    server = Server()
    server.runtime(release)
    assert server.host.read(OWN) == source(suite)
    assert server.there == set(FIVE)
    assert server.did == [UPDATE, INSTALL, START, "version", "compose", "info"]
    first, updates = server.notes
    assert first == f"Installed from Docker's own repository: {', '.join(FIVE)}."
    assert "automatic updates do not update Docker, and nothing will" in updates
    assert "a quiet time when no backup is running: sudo apt-get update" in updates
    assert f"apt-get install --only-upgrade {' '.join(FIVE)}. If the" in updates


def test_a_docker_that_is_all_there_is_used_with_no_source_added():
    # Whoever added its source, or this installer's own if it was deleted:
    # nothing on the server tells which.
    server = Server(*FIVE)
    foreign = b"Types: deb\nURIs: https://download.docker.com/linux/ubuntu\n"
    server.host.plant(layout.APT_SOURCES_DIR / "docker.sources", foreign)
    server.runtime()
    assert server.host.stat(OWN) is None
    assert UPDATE not in server.did and INSTALL not in server.did
    assert server.notes[-1].endswith("If the versions never change, ask for help.")


@pytest.mark.parametrize("name", FIVE)
def test_only_what_is_missing_is_installed(name):
    server = Server(*(each for each in FIVE if each != name))
    server.runtime()
    assert server.there == set(FIVE)
    assert server.notes[0] == f"Installed from Docker's own repository: {name}."
    (call,) = [each for each in server.host.calls if INSTALL in each.argv]
    assert distro.change(call.argv) == (name,)


def test_this_installers_own_source_is_put_right_though_nothing_is_missing():
    server = Server(*FIVE)
    server.source(source("noble", "-----BEGIN-----\n\nold\n"))
    server.runtime()
    assert server.host.read(OWN) == source("noble")
    assert UPDATE not in server.did
    writes = server.host.operation_names().count("fs_create")
    server.runtime()
    assert server.host.operation_names().count("fs_create") == writes


def test_somebody_elses_source_of_docker_is_refused_by_name():
    server = Server("docker-ce", "docker-ce-cli", "containerd.io")
    file = layout.APT_SOURCES_DIR / "docker.list"
    server.host.plant(file, b"deb https://download.docker.com/linux/ubuntu x y\n")
    assert str(file) in server.failure(kind=distro.Refused)
    assert server.host.stat(OWN) is None and server.did == []


def test_a_repair_leaves_ubuntus_docker_as_it_is():
    # Only a repair meets it: ``host_checks`` refuses it on any other server.
    server = Server("docker.io", "docker-compose-v2")
    server.runtime()
    assert server.host.stat(OWN) is None
    assert server.did == [START, "version", "compose", "info"]
    assert server.notes == []
    # Ubuntu's Compose is no package of Docker's: the updater's own advice.
    server.compose = "2.23.9"
    assert needs.PROGRAMS[1].note.removesuffix(".") in server.failure()
    server.engine = "24.0.7"
    assert needs.DOCKER.note.removesuffix(".") in server.failure()


def test_a_release_without_a_repository_of_its_own_is_refused():
    server = Server()
    said = server.failure(platforms.DEBIAN_13)
    assert "Docker on Debian 13. Use a server with Ubuntu 24.04 or Ubuntu 26.04" in said
    assert server.host.stat(OWN) is None and server.did == []


# What goes wrong.


@pytest.mark.parametrize("command", [UPDATE, INSTALL])
def test_a_failed_fetch_says_that_dockers_address_may_be_blocked(command):
    server = Server()
    server.ends[command] = Outcome(100, b"E: Unable to locate package docker-ce\n")
    said = server.failure(kind=distro.Refused)
    assert "E: Unable to locate package docker-ce" in said
    assert "may not be allowed to reach https://download.docker.com/. Ask " in said
    assert said.endswith("to allow it, then run the installer again.")
    assert START not in server.did


def test_a_docker_that_does_not_start_is_a_failure():
    server = Server(*FIVE)
    server.starts = {"active": False, "enabled": True}
    server.ends[START] = Outcome(1, b"Job for docker.service failed.\n")
    said = server.failure()
    assert "Job for docker.service failed." in said
    assert "sudo journalctl --unit docker.service" in said
    assert server.did == [START]


def test_a_stopped_docker_is_started_and_starts_with_the_server():
    server = Server(*FIVE)
    server.starts = {"active": False, "enabled": False}
    server.runtime()
    assert server.starts == {"active": True, "enabled": True}


@pytest.mark.parametrize(
    ("engine", "compose", "words"),
    [
        ("25.0.4", "5.8.1", "docker is 25.0.4, but Docker Engine 26.0.0 or newer"),
        ("26.0.0", "2.23.9", "docker compose is 2.23.9, but Docker Compose 2.24.0"),
        ("26.0.0", "2.23.9", "install --only-upgrade docker-compose-plugin. The site"),
    ],
)
def test_the_versions_are_held_to_the_updaters_own_floors(engine, compose, words):
    server = Server(*FIVE)
    server.engine, server.compose = engine, compose
    assert words in server.failure()
    server.engine, server.compose = "25.0.5", "2.24.0"
    server.runtime()


@pytest.mark.parametrize(
    ("option", "words"),
    [
        ("name=rootless", "sudo docker context use default"),
        # Set on Docker's command line, which its settings do not show.
        ("name=userns", "or off Docker's command line"),
    ],
)
def test_a_docker_that_runs_as_other_users_is_refused(option, words):
    server = Server(*FIVE)
    server.security.append(option)
    assert words in server.failure()


@pytest.mark.parametrize(
    ("content", "words"),
    [
        (b'{"iptables": false}', 'says "iptables": false'),
        (b'{"userns-remap": "default"}', '("userns-remap")'),
        (b'{"iptables": ', "it is not whole JSON"),
        (b"{" + b" " * 65536, "holds more than"),
        (None, "it is a link"),
    ],
)
def test_settings_stewardship_cannot_run_with_are_refused_first(content, words):
    server = Server()
    if content is None:
        server.host.plant_link(paths.DOCKER_CONFIG, "/srv/daemon.json")
    else:
        server.host.plant(paths.DOCKER_CONFIG, content)
    said = server.failure()
    assert words in said and str(paths.DOCKER_CONFIG) in said
    assert server.did == [] and server.host.stat(OWN) is None


@pytest.mark.parametrize(
    "content",
    [b"", b"\n", b"[]", b'{"iptables": true, "userns-remap": ""}', b'{"mtu": 1450}'],
)
def test_other_settings_of_docker_pass(content):
    server = Server()
    server.host.plant(paths.DOCKER_CONFIG, content)
    server.runtime()


def test_who_is_in_the_docker_group_is_said():
    server = Server(*FIVE)
    server.host.plant(paths.GROUPS, b"dockers:x:1:kim\ndocker:x:999:pat,lee\n")
    server.runtime()
    assert server.notes[0].startswith("Warning: in the group docker are pat, lee.")
    server.notes.clear()
    server.host.plant(paths.GROUPS, b"dockers:x:1:kim\ndocker:x:999:\n")
    server.runtime()
    assert not [text for text in server.notes if "in the group" in text]


# Stopped anywhere, and run again.


def test_a_run_killed_anywhere_is_finished_by_the_next():
    whole = Server()
    whole.runtime()
    calls = [(number, ran) for number in range(whole.calls) for ran in (False, True)]
    kills = [("killed_at", at) for at in calls]
    kills += [("cut_at", at) for at in range(len(whole.host.operations))]
    for how, at in kills:
        server = Server()
        setattr(server if how == "killed_at" else server.host, how, at)
        with pytest.raises(PowerCut):
            server.runtime()
        again = Server(host=server.host.killed())
        again.there, again.starts = server.there, server.starts
        again.runtime()
        assert again.left() == whole.left(), (how, at)


# What the installer and other code rely on.


def test_the_holder_accepts_the_hooks_own_calls_and_no_other():
    for argv in install_docker.HELD:
        assert install.accepts(PRODUCT, argv, None)
    for argv in (
        (SYSTEMCTL, "enable", "--now", "ssh.service"),
        (SYSTEMCTL, "disable", "--now", "docker.service"),
        (SYSTEMCTL, "restart", "docker.service"),
        (DOCKER, "info"),
        (DOCKER, "run", "hello-world"),
        (DOCKER, *needs.DOCKER.version, "x"),
        distro.apt_call(INSTALL, 0, ("docker.io",)).argv,
    ):
        assert not install.accepts(PRODUCT, argv, None)


def test_the_hook_fits_the_installers_table():
    assert install.HOOKS["runtime"].changes
    limits = {"runtime": install_docker.LIMIT}
    table = {"runtime": install.HOOKS["runtime"]}
    given = {"runtime": install_docker.runtime}
    assert hooks.hook_problems(table, given, limits) == []
    assert hooks.held_problems(PRODUCT) == []
    apt = distro.apt_call(INSTALL, distro.LOCK_WAIT).limit
    assert 2 * apt + install_docker.START < install_docker.LIMIT


def test_docker_is_told_alike_everywhere():
    # Whole, to its last name: a shorter list would be found in it too.
    assert f"--only-upgrade {' '.join(FIVE)}. That" in install_host.ENGINE.note
    assert not set(FIVE) & set(install_host.CONFLICTS)
    assert install_docker.UBUNTUS in install_host.CONFLICTS
    assert install_docker.COMPOSE.name == "docker compose"
    # Every release that the updater accepts has its repository here.
    assert set(needs.RELEASES) <= set(install_docker.SUITES)
