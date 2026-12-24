"""Stewardship's checks of a server before it is installed, and what runs
there (tier L, #3662).

``Server`` is a server on the fake host that every check passes, until a
test changes it. Each call must be one of the module's table, and nothing
may be written. That the real programs answer in these words is for a real
server to show.
"""

import ast
import ipaddress
import json
import re
from pathlib import Path, PurePosixPath

import pytest
from hosttools.fakehost import FakeHost
from hosttools.fakeprogram import Outcome, ended

from parishkit import paths as parish_paths
from parishkit.hosttools import distro, hooks, install, layout, records
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.install_steps import NEW, REPAIR, UNFINISHED
from parishkit.stewardship import disk_space, runtime_network, runtime_paths
from parishkit.stewardship.host import (
    before,
    docker,
    install_host,
    needs,
    paths,
    release,
)

REPOSITORY = Path(__file__).resolve().parents[3]
KINDS = (NEW, UNFINISHED, REPAIR)
GIB = 1024**3
PAGE = 4096
IMAGE = f"{release.REPOSITORY}@sha256:{'a' * 64}"
ID, OTHER = "c" * 64, "d" * 64
# Each container's, in their order: a whole site has more than two.
IDS = (ID, OTHER, *(f"{number:064x}" for number in range(40)))
PROJECT = install_host.PROJECT
BRIDGE = "br-0123456789ab"
ROOT, STATE = paths.RUNTIME_ROOT, str(paths.FILES.state)
STATE_FIELDS = {"project": PROJECT}
OURS = "stewardship-v1.30.0"
DATA = ROOT / "run/persistent/postgresql"
# The hooks' calls: the table's, and the shared modules' two.
PATTERNS = {name: docker.pattern(call) for name, call in install_host.CALLS.items()}
SHARED = {
    (str(layout.DPKG_QUERY), *distro.SHOW, *install_host.CONFLICTS): "dpkg",
    (str(paths.DOCKER), *needs.DOCKER.version): "version",
}
UPLOAD = b"*/5 * * * * root docker compose -f x run --rm -T backup-uploader\n"
WORKER = b"15 3 * * * docker compose -f x run --rm backup-worker\n"


def called(argv):
    """The name of the hooks' call ``argv``; None for any other."""
    joined = "\0".join(argv)
    names = [name for name, each in PATTERNS.items() if each.fullmatch(joined)]
    return names[0] if names else SHARED.get(argv)


def socket(address, port, program=None):
    """A line of ``ss``: a listener's, or a connection's to ``address``."""
    users = f' users:(("{program}",pid=7,fd=3))' if program else ""
    return f"LISTEN 0 4096 {address}:{port} 0.0.0.0:*{users}\n"


def session(peer, program="sshd"):
    """A line of ``ss state established``."""
    return f'0 0 203.0.113.5:22 {peer}:51000 users:(("{program}",pid=9,fd=4))\n'


def route(dst, dev="eth0"):
    """A route, as ``ip`` lists one."""
    return {"dst": dst, "dev": dev, "flags": []}


class Server:
    """See the module. ``docker`` is None (not installed), or systemd's word
    for its service; ``ends`` gives another end for a call, by its name in
    the table (``dpkg`` and ``version`` for the shared modules' two)."""

    def __init__(self, docker="active"):
        self.host = FakeHost(call_check=self.check)
        for directory in ("/opt", "/var/lib", "/etc/cron.d"):
            self.host.plant_dir(directory)
        self.host.plant("/etc/crontab", b"17 * * * * root run-parts\n")
        self.docker, self.nftables = docker, "inactive"
        if docker is not None:
            self.host.plant(paths.DOCKER, mode=0o755)
        self.packages = {"docker.io": "config-files"}
        # Each container: its name, image, project, service, whether it runs.
        self.containers, self.engine = [], "29.10.2"
        self.answers = {"migrated": "t\n", "in use": "f\n"}
        self.memory, self.virtual = 8 * GIB, "none"
        self.listening = socket("0.0.0.0", 22, "sshd")
        self.sessions = session("198.51.100.7")
        self.routes = [route("default"), route("203.0.113.0/24")]
        address = {"local": "203.0.113.5", "prefixlen": 24}
        self.addresses = [{}, {"ifname": "eth0", "addr_info": [address]}]
        self.ends, self.notes, self.asked = {}, [], []
        self.state = dict(STATE_FIELDS)
        everything = (paths.DOCKER, layout.SYSTEMCTL, layout.DPKG_QUERY, paths.GETCONF)
        for program in (*everything, paths.DETECT_VIRT, paths.SS, paths.IP):
            self.host.programs[str(program)] = self.program

    def add(self, name, image="nginx", project="", service="", runs=True):
        """Give Docker a container."""
        self.containers.append((name, image, project, service, runs))

    def add_ours(self, service, image=IMAGE, runs=True):
        """Give it one of the installer's site."""
        self.add(f"{PROJECT}-{service}-1", image, PROJECT, service, runs)

    def plant_mark(self, release, install_id="x"):
        """The saved answers of a first install that ``release`` went on with."""
        mark = {"id": install_id, "began": "stewardship-v1.0.0", "release": release}
        fields = {"format": 1, "answers": {}, "install": mark}
        self.host.plant(paths.FILES.answers, json.dumps(fields).encode() + b"\n")

    def plant_database(self):
        """The database's data, as provisioning and PostgreSQL make it."""
        for directory in (DATA, DATA / "18", DATA / "18/docker"):
            self.host.plant_dir(directory, 0o700, 10001, 10001)

    def check(self, call):
        """Only calls of the table, with nothing else given."""
        assert called(call.argv), call.argv
        assert not (call.env or call.locks or call.silent)
        assert 0 < call.limit <= 60

    def program(self, argv, call):
        """Answer a call, by its name in the table."""
        name = called(argv)
        self.asked.append(name)
        if argv[0] == str(paths.DOCKER):
            assert self.docker == "active", "a stopped Docker was asked"
        found = self.ends.get(name)
        if found is None:
            found = getattr(self, "say_" + name.replace(" ", "_"), None)
            found = self.answers[name] if found is None else found(argv)
        if not isinstance(found, Outcome):
            found = Outcome(0, found.encode())
        return ended(found, call)

    def service(self, word):
        """systemd's answer about a service."""
        return Outcome(0 if word == "active" else 3, f"{word}\n".encode())

    def say_awake(self, argv):
        return self.service(self.docker)

    def say_nftables(self, argv):
        return self.service(self.nftables)

    def say_version(self, argv):
        return f"{self.engine}\n"

    def say_storage(self, argv):
        return "overlayfs /var/lib/docker\n"

    def say_containers(self, argv):
        shown = [each for each in self.containers if each[4] or "--all" in argv]
        return "".join("\t".join(each[:4]) + "\n" for each in shown)

    def say_find(self, argv, every=False):
        joined = " ".join(argv)
        return "".join(
            f"{IDS[at]}\n"
            for at, (_, _, project, service, runs) in enumerate(self.containers)
            if f".project={project} " in joined
            and f".service={service} " in joined
            and (runs or every)
        )

    def say_find_all(self, argv):
        return self.say_find(argv, every=True)

    def say_image_of(self, argv):
        return f"{self.containers[IDS.index(argv[-1])][1]}\n"

    def say_dpkg(self, argv):
        unknown = "dpkg-query: no packages found matching"
        lines = [
            f"{name} {self.packages[name]}"
            if name in self.packages
            else f"{unknown} {name}"
            for name in install_host.CONFLICTS
        ]
        missing = set(install_host.CONFLICTS) - set(self.packages)
        return Outcome(int(bool(missing)), "\n".join(lines).encode())

    def say_container(self, argv):
        return Outcome(self.virtual == "none", f"{self.virtual}\n".encode())

    def say_pages(self, argv):
        return f"{self.memory // PAGE}\n"

    def say_page_size(self, argv):
        return f"{PAGE}\n"

    def say_listening(self, argv):
        return self.listening

    def say_sessions(self, argv):
        return self.sessions

    def say_routes(self, argv):
        return json.dumps(self.routes)

    def say_addresses(self, argv):
        return json.dumps(self.addresses)

    def call(self, hook, *inputs):
        """Call a hook as the installer does; nothing may be written."""
        shape = self.host.snapshot()
        context = hooks.Context(
            run_id="run-1",
            running=None,
            target=None,
            state=self.state,
            record={"began": OURS, "release": OURS},
            run=self.host.run,
            report=None,
            note=self.notes.append,
            store=self.host.durable(),
            clock=self.host.now,
        )
        try:
            return hook(context, *inputs)
        finally:
            assert self.host.snapshot() == shape

    def refusals(self, kind=NEW):
        """What ``host_checks`` refuses: each one line, said whole."""
        found = [str(each) for each in self.call(install_host.host_checks, kind)]
        for text in (*found, *self.notes):
            assert text.isprintable() and len(text) <= install.REASON
            assert text.endswith((".", ":"))
        return found

    def refusal(self, kind=NEW):
        """The one thing it refuses."""
        (found,) = self.refusals(kind)
        return found

    def failure(self, kind=NEW):
        """Why the check itself failed."""
        with pytest.raises(HookFailed) as failed:
            self.refusals(kind)
        return str(failed.value)


# A server that will do, and a site that is there.


@pytest.mark.parametrize("docker", [None, "active"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_good_server_passes_with_nothing_said(kind, docker):
    server = Server(docker)
    assert server.refusals(kind) == []
    assert server.notes == []


def plant_marker(name):
    return lambda server: server.host.plant(ROOT / name, b"{}")


def plant_container(*fields):
    return lambda server: server.add(*fields)


SIGNS = {
    "provisioning begun": (plant_marker(install_host.MARKERS[0]), str(ROOT)),
    "provisioned": (plant_marker(install_host.MARKERS[1]), str(ROOT)),
    "the YAML": (
        lambda server: server.host.plant(paths.DEPLOYMENT_YAML),
        "/etc/parishkit/stewardship-deployment.yaml",
    ),
    "the firewall unit": (
        lambda server: server.host.plant(paths.INPUT_DROP),
        "/etc/systemd/system/stewardship-offline-input-drop.service",
    ),
    "root's crontab": (
        lambda server: server.host.plant("/var/spool/cron/crontabs/root", WORKER),
        "/var/spool/cron/crontabs/root",
    ),
    "a person's crontab": (
        lambda server: server.host.plant("/var/spool/cron/crontabs/a.b", UPLOAD),
        "/var/spool/cron/crontabs/a.b",
    ),
    "the system's crontab": (
        lambda server: server.host.plant("/etc/crontab", b"# x\n" + UPLOAD),
        "/etc/crontab",
    ),
    "a cron.d file": (
        lambda server: server.host.plant("/etc/cron.d/backups", UPLOAD),
        "/etc/cron.d/backups",
    ),
    "our image": (plant_container("a", IMAGE, "", "", False), "Stewardship: a."),
    "our project": (plant_container("b", "x", PROJECT, "web", False), "b."),
    "our service": (plant_container("c", "x", "mine", "mail-dispatch"), "c."),
}


@pytest.mark.parametrize("name", SIGNS)
def test_each_sign_alone_refuses_a_new_server_and_no_other(name):
    plant, words = SIGNS[name]
    server = Server()
    plant(server)
    server.plant_mark(OURS)
    head, sign = server.refusals()
    assert STATE in head and "Do not remove anything named here" in head
    assert "from a copy, or ask for help" in head
    assert words in sign
    for kind in (UNFINISHED, REPAIR):
        assert server.refusals(kind) == []


def test_every_sign_is_named_at_once_and_no_other_advice_is_given():
    # Freeing the ports or removing Docker would take the site down.
    server = Server()
    for plant, _ in SIGNS.values():
        plant(server)
    server.memory, server.packages = GIB, {"docker.io": "installed"}
    server.listening = socket("*", 443, "docker-proxy")
    server.routes = [route("172.29.240.0/24", BRIDGE)]
    found = server.refusals()
    # The two markers are one sign, and so are the containers.
    assert len(found) == 1 + len(SIGNS) - 3
    assert "Docker has containers of Stewardship: a, b, c." in found
    assert "port" not in " ".join(found) and "apt-get" not in " ".join(found)
    assert server.notes == []


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("/etc/cron.d/backups", b"  # 5 * * * * root run backup-worker\n"),
        ("/etc/cron.d/backups", b"5 * * * * root run my-backup-workers\n"),
        # cron skips a name with a dot.
        ("/etc/cron.d/backups.bak", UPLOAD),
    ],
)
def test_what_cron_does_not_run_is_no_sign(path, content):
    server = Server()
    server.host.plant(path, content)
    assert server.refusals() == []


def test_a_runtime_root_that_is_not_empty_has_its_own_message():
    server = Server()
    server.host.plant_dir(ROOT)
    assert server.refusals() == []
    for name in "abcdefg":
        server.host.plant_dir(ROOT / name)
    found = server.refusal()
    assert f"{ROOT} is not empty (it holds a, b, c, d, e and 2 more)" in found
    assert "older ParishKit command-line tools" in found
    assert "do not remove it" in found


@pytest.mark.parametrize(
    "path",
    [
        *(ROOT, "/etc/crontab", "/etc/cron.d", "/etc/cron.d/backups"),
        *("/var/spool/cron/crontabs", "/var/spool/cron/crontabs/root"),
    ],
)
def test_what_cannot_be_read_is_never_taken_as_missing(path):
    server = Server()
    server.host.plant_link(path, "/elsewhere")
    found = server.refusal()
    assert found.startswith(f"{path} is a link, which is never followed, so whether")


def test_a_crontab_too_large_to_read_is_refused():
    server = Server()
    server.host.plant("/etc/cron.d/x", b"#" * (install_host.CRON_LIMIT + 1))
    assert "/etc/cron.d/x is too large to read" in server.refusal()


# Docker, stopped or gone.


@pytest.mark.parametrize("kind", [NEW, UNFINISHED])
@pytest.mark.parametrize("word", ["inactive", "failed"])
def test_a_stopped_docker_is_refused_and_never_asked(word, kind):
    server = Server(word)
    found = server.refusal(kind)
    assert "Docker is installed but not running" in found
    assert "sudo systemctl start docker.service" in found
    assert server.asked == ["awake"]
    # apt stopped with Docker's command there and its service not yet (#3665):
    # finishing that comes before the advice to remove another's command.
    head, podman = found.split("If nobody installed Docker here, ")
    assert head.endswith(
        "Finish it: sudo dpkg --configure -a, then sudo apt-get install docker-ce. "
    )
    assert podman.endswith("After any of these, run the installer again.")
    assert "sudo apt-get remove podman-docker" in podman


def test_signs_are_named_beside_a_stopped_docker():
    server = Server("inactive")
    server.host.plant(paths.DEPLOYMENT_YAML)
    head, sign, stopped = server.refusals()
    assert STATE in head and "settings" in sign and "not running" in stopped


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("word", ["activating", "deactivating"])
def test_a_docker_that_is_just_starting_or_stopping_is_waited_for(word, kind):
    assert "less than a minute" in Server(word).failure(kind)


@pytest.mark.parametrize("kind", [NEW, UNFINISHED])
def test_containers_left_by_a_docker_that_is_gone_are_refused(kind):
    server = Server(None)
    server.host.plant_dir("/var/lib/docker/containers")
    assert server.refusals(kind) == []
    server.host.plant_dir(f"/var/lib/docker/containers/{ID}")
    found = server.refusal(kind)
    assert "containers of an earlier one (1)" in found and "Do not remove them" in found


# A first install that did not finish.


def test_an_unfinished_install_goes_on_while_the_site_is_not_in_use():
    server = Server()
    server.plant_database()
    server.add_ours("postgres", "postgres:18")
    assert server.refusals(UNFINISHED) == []
    # Without its tables yet, the database is not asked what would fail.
    server.answers["migrated"] = "f\n"
    server.ends["in use"] = Outcome(1, b"ERROR:  relation does not exist\n")
    assert server.refusals(UNFINISHED) == []


def test_an_unfinished_install_whose_site_is_in_use_is_refused():
    server = Server()
    server.add_ours("postgres", "postgres:18")
    server.answers["in use"] = "t\n"
    server.listening = socket("*", 80, "nginx")
    found = server.refusal(UNFINISHED)
    assert "already in use on this server" in found
    assert f"Put {STATE} back from a copy, or, if there never was one" in found


# A site that was set up before its own install was recorded (#3681).

INSTALL_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
SET_UP = {
    "version": 1,
    "deployment": INSTALL_ID,
    "admin": "admin@example.org",
    "state": "materialized",
}


def set_up(record=SET_UP):
    """A server whose site is in use, begun by this install, with what the
    bootstrap wrote: ``record``, or its bytes; None for no record."""
    server = Server()
    server.add_ours("postgres", "postgres:18")
    server.answers["in use"] = "t\n"
    server.plant_mark(OURS, INSTALL_ID)
    for directory in (ROOT, ROOT / "config", paths.BOOTSTRAPPED.parent):
        server.host.plant_dir(directory, 0o700, 10001, 10001)
    server.host.plant(ROOT / install_host.MARKERS[1], b"{}", uid=10001, gid=10001)
    if record is not None:
        data = record if isinstance(record, bytes) else json.dumps(record).encode()
        server.host.plant(paths.BOOTSTRAPPED, data, 0o600, 10001, 10001)
    return server


def refused_as_ever(server):
    """Whether it is refused in the words of any site in use, and only so."""
    (found,) = server.refusals(UNFINISHED)
    return "already in use on this server" in found and server.notes == []


def test_an_unfinished_install_goes_on_when_its_own_site_was_set_up():
    server = set_up()
    server.listening = socket("*", 443, "docker-proxy")
    server.add_ours("caddy")
    assert server.refusals(UNFINISHED) == []
    (told,) = server.notes
    assert "set up already" in told and "left to finish" in told
    # The images' user could turn a directory of the path into a link.
    read = [
        each[0] for each in server.host.operations if paths.BOOTSTRAPPED.name in each
    ]
    assert read == ["fs_open_read_at"]
    # A new server's checks look at no record: this is somebody's site.
    assert any("seems to be on this server" in each for each in server.refusals(NEW))


@pytest.mark.parametrize(
    "record",
    [
        None,
        {**SET_UP, "deployment": INSTALL_ID.replace("0", "1")},
        {name: SET_UP[name] for name in SET_UP if name != "deployment"},
        {**SET_UP, "deployment": None},
        {**SET_UP, "deployment": [INSTALL_ID]},
        {**SET_UP, "state": "provisioning"},
        {**SET_UP, "state": "retiring_journals"},
        {**SET_UP, "version": 2},
        [SET_UP],
        b"",
        b"null",
        b"\xff",
        json.dumps(SET_UP).encode()[:-1],
        json.dumps(SET_UP).encode()[:-1] + b', "state": "materialized"}',
        json.dumps(SET_UP).encode() + b" " * records.LIMIT,
    ],
)
def test_any_other_record_leaves_a_site_in_use_refused(record):
    assert refused_as_ever(set_up(record))


@pytest.mark.parametrize("at", [paths.BOOTSTRAPPED, paths.BOOTSTRAPPED.parent])
def test_the_record_is_read_through_no_link(at):
    server = set_up(None)
    server.host.plant_dir("/srv")
    server.host.plant("/srv/bootstrap.json", json.dumps(SET_UP).encode())
    if at != paths.BOOTSTRAPPED:
        server.host.fs_rename(str(at), "/srv/old")
    server.host.plant_link(at, "/srv/bootstrap.json" if at.suffix else "/srv")
    assert refused_as_ever(server)


def test_a_record_that_is_no_file_or_has_another_name_is_not_read():
    server = set_up(None)
    server.host.plant_fifo(paths.BOOTSTRAPPED)
    assert refused_as_ever(server)
    server = set_up()
    server.host.fs_link(str(paths.BOOTSTRAPPED), str(ROOT / "again"))
    assert refused_as_ever(server)


def test_a_record_below_a_directory_that_others_may_change_is_not_read():
    server = set_up()
    server.host.plant_dir(ROOT.parent).mode = 0o777
    assert refused_as_ever(server)


def test_a_site_set_up_early_is_still_held_to_every_other_check():
    server = set_up()
    server.plant_mark("stewardship-v1.29.0", INSTALL_ID)
    found = server.refusal(UNFINISHED)
    assert "only that release's installer can finish it" in found
    server = set_up()
    server.sessions = session("172.29.242.9")
    assert "would be cut off" in server.refusal(UNFINISHED)
    # The database is asked first: one that is stopped is refused as ever.
    server = set_up()
    server.containers.clear()
    server.add_ours("postgres", "postgres:18", runs=False)
    assert "docker start" in server.refusal(UNFINISHED) and server.notes == []


@pytest.mark.parametrize("name", ["migrated", "in use"])
@pytest.mark.parametrize(
    "answer",
    [Outcome(2, b"the database system is starting up"), Outcome(timed_out=True), ""],
)
def test_a_database_that_gives_no_answer_is_refused(answer, name):
    server = Server()
    server.add_ours("postgres", "postgres:18")
    server.ends[name] = Outcome(0) if answer == "" else answer
    found = server.refusal(UNFINISHED)
    assert "The database gave no answer" in found
    assert f"sudo docker logs {ID[:12]}" in found


def test_a_database_that_is_stopped_is_refused():
    server = Server()
    server.add_ours("postgres", "postgres:18", runs=False)
    assert f"sudo docker start {ID[:12]}" in server.refusal(UNFINISHED)


@pytest.mark.parametrize("runs", [(True, False), (True, True), (False, False)])
def test_of_two_databases_none_is_to_be_started(runs):
    # A second one on the same data would ruin it.
    server = Server()
    for each in runs:
        server.add_ours("postgres", "postgres:18", runs=each)
    found = server.refusal(UNFINISHED)
    assert "2 database containers" in found and "docker start" not in found
    assert "Do not start or remove any of them" in found


@pytest.mark.parametrize("docker", [None, "active"])
def test_a_database_without_its_container_is_refused(docker):
    server = Server(docker)
    # Provisioning makes the directory, which stays empty until it starts.
    server.host.plant_dir(DATA, 0o700, 10001, 10001)
    assert server.refusals(UNFINISHED) == []
    server.plant_database()
    assert f"{DATA} holds a database" in server.refusal(UNFINISHED)


@pytest.mark.parametrize("marker", install_host.MARKERS)
def test_another_release_may_not_go_on_once_provisioning_has_begun(marker):
    server = Server()
    server.plant_mark("stewardship-v1.29.0")
    server.host.plant_dir(ROOT)
    assert server.refusals(UNFINISHED) == []
    server.host.plant(ROOT / marker, b"", uid=10001, gid=10001)
    found = server.refusal(UNFINISHED)
    assert "Download the installer of stewardship-v1.29.0" in found
    assert "Do not remove anything" in found
    # Its release may have the fault that stopped it, or be withdrawn since.
    assert "cannot finish it either, ask for help" in found
    # The installer's own last words are to run it again: not this one.
    assert found.endswith("Do not go on with this installer.")
    # A site in use is told alone, and the same release goes on.
    server.add_ours("postgres", "postgres:18", runs=False)
    assert "docker start" in server.refusal(UNFINISHED)
    server.containers.clear()
    server.plant_mark(OURS)
    assert server.refusals(UNFINISHED) == []


def test_a_root_that_cannot_be_read_stops_an_unfinished_install():
    server = Server()
    server.host.plant_link(ROOT, "/elsewhere")
    (found,) = server.call(install_host.other_release)
    assert str(found).startswith(f"{ROOT} is a link, which is never followed")


# Nobody is cut off.


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "network", ["172.29.240.0/24", "172.29.241.9", "172.29.0.0/16", "172.16.0.0/12"]
)
def test_a_route_into_the_sites_networks_is_refused(network, kind):
    server = Server()
    server.routes.append(route(network, "wg0"))
    found = server.refusal(kind)
    assert "(wg0) overlaps 172.29.24" in found and "cut off" in found


@pytest.mark.parametrize("kind", KINDS)
def test_an_address_in_them_is_refused_once_for_its_interface(kind):
    server = Server()
    address = {"local": "172.29.242.5", "prefixlen": 25}
    server.addresses.append({"ifname": "eth1", "addr_info": [address]})
    assert "172.29.242.0/25 (eth1)" in server.refusal(kind)
    server.routes += [route("172.29.242.0/25", "eth1"), route("172.29.242.5", "eth1")]
    server.refusal(kind)


@pytest.mark.parametrize(
    "network", ["172.29.239.0/24", "172.29.243.0/24", "128.0.0.0/1"]
)
def test_other_routes_pass_and_a_vpns_halves_of_the_default(network):
    server = Server()
    server.routes.append(route(network, "tun0"))
    assert server.refusals() == []


def test_the_sites_own_networks_are_no_overlap_once_it_was_begun():
    server = Server()
    server.routes.append(route("172.29.240.0/24", BRIDGE))
    assert "Docker" in server.refusal()
    assert server.refusals(UNFINISHED) == server.refusals(REPAIR) == []
    # A person's own bridge is none of Docker's.
    server.routes[-1]["dev"] = "br-lan"
    assert "(br-lan)" in server.refusal(UNFINISHED)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    ("peer", "program"),
    [
        ("172.29.242.7", "sshd"),
        ("[::ffff:172.29.240.7]", "sshd"),
        ("172.29.241.7", "sshd-session"),
    ],
)
def test_an_ssh_session_from_the_sites_networks_is_refused(peer, program, kind):
    server = Server()
    server.sessions += session(peer, program)
    found = server.refusal(kind)
    assert "SSH connection" in found and "Connect from another network" in found


@pytest.mark.parametrize("peer", ["172.17.0.9", "[::ffff:172.18.4.9]", "172.19.255.9"])
def test_an_ssh_session_from_dockers_first_ranges_is_refused_before_they_are_taken(
    peer,
):
    server = Server()
    server.sessions = session(peer)
    for kind in (NEW, UNFINISHED):
        assert "SSH connection" in server.refusal(kind)
    # Beside a Docker whose networks are there already, it is safe.
    assert server.refusals(REPAIR) == []
    server.docker = "inactive"
    assert "SSH connection" in server.refusal(REPAIR)


@pytest.mark.parametrize("kind", [NEW, UNFINISHED])
def test_an_ssh_session_from_the_servers_own_network_passes(kind):
    # Docker leaves out the ranges the server itself is in.
    server = Server()
    address = {"local": "172.18.5.10", "prefixlen": 20}
    server.addresses.append({"ifname": "eth1", "addr_info": [address]})
    server.sessions = session("172.18.5.2")
    assert server.refusals(kind) == []
    # Not those behind a gateway, nor its own networks.
    server.sessions = session("172.18.16.2")
    server.routes.append(route("172.18.16.0/20", "eth1") | {"gateway": "172.18.5.1"})
    assert "SSH connection" in server.refusal(kind)
    for device in ("docker0", BRIDGE):
        server.addresses[-1] = {"ifname": device, "addr_info": [address]}
        server.sessions = session("172.18.5.2")
        assert "SSH connection" in server.refusal(kind)


@pytest.mark.parametrize(
    "line",
    [
        session("172.29.242.7", "docker-proxy"),
        *(session("172.16.255.9"), session("172.20.0.9")),
        session("[2001:db8::7]"),
        session("[fe80::7]%eth0"),
        # A network drive's, which no program holds.
        "0 0 192.168.1.10:51234 192.168.1.20:2049\n",
    ],
)
def test_other_connections_pass(line):
    server = Server()
    server.sessions = line
    for kind in KINDS:
        assert server.refusals(kind) == []


@pytest.mark.parametrize(
    ("name", "answer"),
    [
        ("routes", "[{]"),
        ("routes", "{}"),
        ("routes", '[{"dst": "somewhere"}]'),
        ("addresses", '[{"addr_info": [{"local": "1.2.3.4"}]}]'),
        ("sessions", "nonsense\n"),
        ("sessions", session("nowhere")),
        ("sessions", Outcome(255)),
    ],
)
def test_networks_that_cannot_be_read_are_a_failure(name, answer):
    server = Server()
    server.ends[name] = answer
    assert server.failure(REPAIR)


# What the server needs.


@pytest.mark.parametrize(
    ("name", "answer", "words"),
    [
        ("awake", Outcome(1, b"no bus\n"), "asking whether Docker runs failed"),
        ("containers", Outcome(1, b"denied"), "listing Docker's containers"),
        ("containers", Outcome(timed_out=True), "listing Docker's containers"),
        ("containers", "a line\n", "listing Docker's containers"),
        ("container", Outcome(1, b"no such option\n"), "a container failed"),
        ("pages", "undefined\n", "gave no size: undefined"),
        ("page size", "undefined\n", "gave no size: undefined"),
        (
            "pages",
            Outcome(raises=FileNotFoundError(2, "No such file")),
            "/usr/bin/getconf could not be run (No such file)",
        ),
        ("dpkg", Outcome(2, b"error\n"), "Could not tell which packages are"),
    ],
)
def test_a_program_that_gives_no_answer_is_a_failure(name, answer, words):
    server = Server()
    server.ends[name] = answer
    assert words in server.failure()


def test_what_is_only_advised_against_is_a_warning():
    server = Server()
    server.add("shop-web-1", "nginx", "shop", "web")
    server.add("shop-postgres-1", "postgres", "shop", "postgres", runs=False)
    server.nftables = "active"
    assert server.refusals() == []
    others, nftables = server.notes
    assert "Warning: " in others and "shop-web-1, shop-postgres-1" in others
    assert "Warning: the nftables service is active" in nftables


def test_too_little_memory_is_refused_and_little_is_a_warning():
    server = Server()
    server.memory = 7 * GIB // 2 - PAGE
    assert "has 3.4 GiB of memory" in server.refusal()
    assert server.notes == []
    server.memory += PAGE
    assert server.refusals() == []
    server.memory = 7 * GIB - PAGE
    assert server.refusals() == []
    assert ["6.9 GiB" in note for note in server.notes] == [False, True]
    server.memory, server.notes = 7 * GIB, []
    assert server.refusals() == []
    assert server.notes == []


@pytest.mark.parametrize("docker", [None, "active"])
def test_too_little_disk_is_refused_once_for_each_filesystem(docker):
    server = Server(docker)
    server.host.mount(PurePosixPath("/var"), 20 * GIB - PAGE)
    found = server.refusal()
    assert "hold /var/lib/docker, /var/lib/containerd has 19.9 GiB free" in found
    server.host.mount(PurePosixPath("/var"), 20 * GIB)
    assert server.refusals() == []
    server.host.mount(PurePosixPath("/opt"), GIB)
    assert f"hold {ROOT} has 1 GiB free" in server.refusal()


def test_the_disk_is_read_where_docker_keeps_its_data():
    server = Server()
    server.host.mount(PurePosixPath("/srv/docker"), GIB)
    server.ends["storage"] = "overlayfs /srv/docker\n"
    assert "hold /srv/docker has 1 GiB free" in server.refusal()


def test_a_disk_that_cannot_be_read_is_refused():
    server = Server(None)
    server.host.plant_link("/var/lib/containerd", "/elsewhere")
    assert "/var/lib/containerd is a link" in server.refusal()


def test_a_container_is_refused():
    server = Server()
    server.virtual = "lxc"
    assert "is a container (lxc)" in server.refusal()


@pytest.mark.parametrize("kind", [NEW, UNFINISHED])
@pytest.mark.parametrize("address", ["0.0.0.0", "*", "[::]", "127.0.0.1", "[::1%lo]"])
def test_each_port_in_use_is_refused_with_what_holds_it(address, kind):
    server = Server()
    server.listening += socket(address, 443, "nginx") + socket(address, 80)
    server.listening += socket(address, 8080, "other")
    http, https = server.refusals(kind)
    assert "TCP port 80 is in use by an unnamed program." in http
    assert "TCP port 443 is in use by nginx." in https
    assert server.refusals(REPAIR) == []


@pytest.mark.parametrize("program", ["sshd", "systemd"])
def test_a_port_that_ssh_holds_is_never_just_to_be_stopped(program):
    server = Server()
    server.listening = socket("*", 443, program)
    found = server.refusal()
    assert "Do not just stop it" in found and "disable" not in found


@pytest.mark.parametrize("program", ["docker-proxy", "dockerd"])
def test_the_sites_own_caddy_may_hold_the_ports_after_a_stopped_install(program):
    server = Server()
    server.listening = socket("0.0.0.0", 80, program)
    assert "container of another application" in server.refusal(UNFINISHED)
    server.add_ours("caddy", "caddy")
    assert server.refusals(UNFINISHED) == []
    # Another program beside it is not its own.
    server.listening += socket("127.0.0.1", 80, "nginx")
    assert f"{program}, nginx" in server.refusal(UNFINISHED)


@pytest.mark.parametrize("name", install_host.CONFLICTS)
def test_packages_that_docker_cannot_be_installed_beside_are_refused(name):
    server = Server()
    server.packages = {name: "installed"}
    for kind in (NEW, UNFINISHED):
        found = server.refusal(kind)
        assert f"sudo apt-get remove {name}." in found
        assert "If containers are left, the installer stops again" in found
        # Of a site that was begun, the containers must stay.
        assert (f"Leave those whose names begin with {PROJECT}" in found) == (
            kind == UNFINISHED
        )
    # The updater accepts Ubuntu's Docker, so a site on it is left alone.
    assert server.refusals(REPAIR) == []


def test_all_those_packages_are_named_in_one_message():
    server = Server()
    server.packages = dict.fromkeys(install_host.CONFLICTS, "installed")
    assert "docker.io, docker-compose, " in server.refusal(UNFINISHED)


def test_docker_as_a_snap_is_refused():
    server = Server(None)
    server.host.plant_link(paths.SNAP_DOCKER, "/usr/bin/snap")
    assert "sudo snap remove docker" in server.refusal()


def test_an_older_docker_is_refused():
    server = Server()
    server.engine = "24.0.7"
    found = server.refusal()
    assert "docker is 24.0.7, but Docker Engine 26.0.0 or newer" in found
    assert "sudo apt-get install --only-upgrade docker-ce " in found
    # Neither the package that is refused, nor a page a server does not have.
    assert "docker.io package" not in found and "runbook" not in found
    # Ubuntu's own is to be removed, not upgraded.
    server.packages = {"docker.io": "installed"}
    assert "apt-get remove docker.io" in server.refusal()


def test_what_the_server_lacks_is_said_at_once():
    server = Server()
    server.memory, server.packages = GIB, {"runc": "installed"}
    server.listening = socket("*", 80, "apache2")
    server.sessions = session("172.29.240.7")
    server.host.mount(PurePosixPath("/var"), GIB)
    assert len(server.refusals()) == 5


# The running release.


def running(server):
    return server.call(install_host.running_release)


@pytest.mark.parametrize("docker", [None, "inactive", "failed", "active"])
def test_nothing_runs(docker):
    server = Server(docker)
    server.add_ours("web", runs=False)
    server.add_ours("worker")
    assert running(server) is None


def test_the_image_that_web_runs_is_the_running_release():
    server = Server()
    # The project is state.json's, whatever a new site's would be.
    server.state = {"project": "parish"}
    server.add("parish-web-1", IMAGE, "parish", "web")
    assert running(server) == IMAGE


@pytest.mark.parametrize(
    ("images", "docker", "words"),
    [
        ((IMAGE, IMAGE), "active", "2 web containers"),
        (("nginx",), "active", "runs nginx, which is no released image"),
        ((f"{release.REPOSITORY}:latest",), "active", "no released image"),
        ((IMAGE,), "activating", "just starting"),
    ],
)
def test_what_is_no_one_release_is_a_failure(images, docker, words):
    server = Server(docker)
    for image in images:
        server.add_ours("web", image)
    with pytest.raises(HookFailed, match=words):
        running(server)


# The names and numbers that other code owns.


def test_the_table_holds_no_call_that_changes_anything():
    changing = {"start", "stop", "rm", "run", "up", "pull", "restart", "enable"}
    for argv in (*install_host.CALLS.values(), *SHARED):
        assert changing.isdisjoint(argv)
        assert "exec" not in argv or "default_transaction_read_only=on" in " ".join(
            argv
        )
    assert not called((str(paths.DOCKER), "ps"))
    assert not called((*install_host.CALLS["pages"], "x"))


def test_every_call_of_the_table_is_made():
    server = Server()
    server.add_ours("postgres", "postgres:18")
    server.listening = socket("*", 80, "docker-proxy")
    server.refusals(UNFINISHED)
    server.containers = []
    server.refusals(NEW)
    server.add_ours("web")
    running(server)
    assert set(server.asked) == {*install_host.CALLS, "dpkg", "version"}


def test_the_networks_are_the_deployments_own():
    default = runtime_network.RuntimeNetwork()
    ours = tuple(map(str, install_host.RANGES))
    assert ours == (default.backend, default.proxy, default.offline)
    first = [ipaddress.ip_network(f"172.{part}.0.0/16") for part in (17, 18, 19)]
    assert list(ipaddress.collapse_addresses(first)) == sorted(
        install_host.DOCKER_FIRST
    )


def test_the_paths_the_project_and_the_database_are_a_real_sites():
    # The golden file is the whole Compose file of an ordinary site.
    golden = json.loads(
        (
            REPOSITORY / "tests/stewardship/fixtures/production-compose.golden.json"
        ).read_text(encoding="utf-8")
    )
    postgres = golden["services"]["postgres"]
    (data,) = [
        each["source"]
        for each in postgres["volumes"]
        if each["target"] == "/var/lib/postgresql"
    ]
    assert data == str(paths.DATABASE_DATA) == str(DATA)
    assert str(ROOT) == str(parish_paths.runtime_root({}))
    assert golden["name"] == PROJECT
    assert postgres["environment"]["POSTGRES_DB"] == install_host.DATABASE
    user = postgres["environment"]["POSTGRES_USER"]
    assert user in install_host.CALLS["in use"]
    services = {*install_host.OWN_SERVICES, "web", "caddy", "postgres"}
    assert services <= set(golden["services"])


def test_the_markers_and_the_databases_question_are_the_sites_own():
    source = (
        REPOSITORY / "src/parishkit/stewardship/runtime_provisioning.py"
    ).read_text(encoding="utf-8")
    begun, done = install_host.MARKERS
    assert f'pending = root / "{begun}"' in source
    assert done == runtime_paths.PROVISIONING_RECORD
    models = REPOSITORY / "src/parishkit/stewardship/accounts/setup_install_models.py"
    assert f'db_table = "{install_host.SETUP}"' in models.read_text(encoding="utf-8")
    script = (REPOSITORY / "tools/stewardship-dev-deploy.sh").read_text(
        encoding="utf-8"
    )
    assert f"SELECT EXISTS (SELECT 1 FROM {install_host.SETUP})" in script


def test_the_record_of_a_site_that_is_set_up_is_the_bootstraps_own():
    # Its module loads the database's driver, so its text is read.
    source = (REPOSITORY / "src/parishkit/stewardship/bootstrap.py").read_text(
        encoding="utf-8"
    )
    fields = '"version": 1,\n "deployment": str(self.deployment_id),\n "admin": '
    assert fields in re.sub(r"\n +", "\n ", source)
    last = (
        'write_private(marker, _json(identity.document() | {"state": "materialized"}))'
    )
    assert source.index(last) > source.index(
        "_retire_journals(layout, identity, lease)"
    )


def test_the_paths_are_those_the_tools_and_the_runbook_use():
    script = (REPOSITORY / "tools/stewardship-upgrade.sh").read_text(encoding="utf-8")
    assert f"${{STEWARDSHIP_YAML:-{paths.DEPLOYMENT_YAML}}}" in script
    script = (REPOSITORY / "tools/stewardship-upgrade-host.sh").read_text(
        encoding="utf-8"
    )
    assert f"input_drop_unit={paths.INPUT_DROP.name}\n" in script
    # The names of cron's files that its own block skips.
    (skipped,) = set(re.findall(r"\*\[!([^]]+)\]\*\) continue", script))
    assert install_host.CRON_NAME.pattern == f"[{skipped}]+"


def test_the_two_hooks_are_the_installers():
    for hook in (install_host.host_checks, install_host.running_release):
        assert not install.HOOKS[hook.__name__].changes
    # The updater's own fails when nothing runs, which a repair puts right.
    server = Server()
    with pytest.raises(HookFailed):
        server.call(before.Before().running_release)


# What the shared installer adds to a refusal (#3686).


def test_a_refusal_that_says_to_wait_or_to_ask_for_help_has_its_own_advice():
    """Else the shared "Put that right. Then run the installer again." would
    follow it. Read from the source: each statement of the hooks with such
    words names ``advice``, but for a note, and what makes no refusal."""
    words = re.compile(r"for help|\b[Ww]ait\b|\b(?:ASK|THEN|MOVE|LATER)\b")
    simple, seen = (ast.Raise, ast.Return, ast.Expr, ast.Assign, ast.AugAssign), 0
    for path in Path(install_host.__file__).parent.glob("install_*.py"):
        text = path.read_text()
        for function in ast.parse(text).body:
            if getattr(function, "name", "") in ("see", "inner", "steps"):
                continue  # One is an advice's text, two are handoff's lines.
            for each in ast.walk(function):
                said = ast.get_source_segment(text, each) or ""
                if not isinstance(function, ast.FunctionDef) or not (
                    isinstance(each, simple) and words.search(said)
                ):
                    continue
                if not said.startswith(('"""', "context.note(")):
                    assert "advice" in said, f"{path.name}: {said}"
                    seen += 1
    assert seen > 20


def test_a_new_site_does_not_start_with_the_warning():
    """What the installer accepts leaves room for the images on any disk (#3768)."""
    left = install_host.DISK - disk_space.UPDATE_IMAGES
    for total in (20, 40, 100, 134, 500, 4000):
        assert disk_space.disk_state(total * disk_space.GB, left) is None
