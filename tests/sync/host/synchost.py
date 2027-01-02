"""Sync's fake host: the shared fake host with Sync's check and programs.

The host-tooling spec's Testing (The host boundary). ``SyncHost`` is the
shared ``fakehost.FakeHost`` given Sync's check of every call
(``oneoff.check``, as Sync's tools give the real ``Host`` it) and Sync's
fake programs, each arriving with the flows that first run it (Podman,
``fakepodman``, with the host command; getent and systemctl,
``fakegetent`` and ``fakesystemctl``, with the installer's checks;
cosign, the shared ``fakecosign``, with the release's; the quadlet
generator, ``fakequadlet``, with the host files; those that change the server,
``fakeserver``, with what the installer sets up there), beside the
shared fake's curl. ``HARNESS_ONLY`` adds their names to the shared
fake's. Three that only answer are methods here: ``realpath
--canonicalize-missing``, from the fake's links; ``ss -Hltnp``, as iproute2
writes it, from ``listens``, each an address and port with the programs that hold
it (name and process ID); and ``systemd-detect-virt --container``, from
``virtual``, the container's kind or "none". ``odd`` makes the next call of one,
by its path, answer an ``Outcome`` of the test's.

A reboot keeps what Podman keeps on disk: its containers,
images and volumes, as a real host keeps them in ``/var/lib/containers``
(an image pulled stays pulled; a container stays, even one whose
``--rm`` never ran because its client was killed, but none runs, as
Podman marks each Exited at boot, so a flow that must refuse a leftover
one-off after a crash still finds it).

This module is part of the fake host's harness, held to the structural
rules.
"""

from pathlib import PurePosixPath

from hosttools.fakecosign import FakeCosign
from hosttools.fakehost import HARNESS_ONLY as SHARED_HARNESS_ONLY
from hosttools.fakehost import FakeHost
from hosttools.fakeprogram import Outcome, ended

from parishkit.sync.host import oneoff, paths, state

from .fakegetent import FakeGetent
from .fakepodman import Container, FakePodman
from .fakequadlet import FakeQuadlet
from .fakeserver import FakeServer
from .fakesystemctl import FakeSystemctl

# The shared fake's harness names, and those of Sync's fake programs.
HARNESS_ONLY = SHARED_HARNESS_ONLY | {"podman", "getent", "systemctl", "cosign"}
HARNESS_ONLY |= {"quadlet", "listens", "virtual", "odd", "server"}


class SyncHost(FakeHost):
    """The shared fake host with Sync's check and Sync's fake programs:
    ``podman``, ``getent``, ``systemctl``, ``cosign`` and ``quadlet``."""

    def __init__(self, uid=0, call_check=oneoff.check):
        super().__init__(uid, call_check)
        self.podman = FakePodman(plant=self.plant, plant_link=self.plant_link)
        self.getent = FakeGetent()
        self.quadlet = FakeQuadlet(self.names, self.read)
        self.systemctl = FakeSystemctl(
            generate=self._services,
            there=lambda path: self.stat(path) is not None,
            podman=self.podman,
        )
        self.cosign = FakeCosign(
            self.stat, self.place, self.place_dir, self.executed, self.read
        )
        self.listens, self.virtual, self.odd = [], "none", {}
        self.programs.update(
            {
                str(paths.SS): self._ss,
                str(paths.DETECT_VIRT): self._detect_virt,
                str(paths.PODMAN): self.podman,
                str(paths.GETENT): self.getent,
                str(paths.SYSTEMCTL): self.systemctl,
                str(paths.COSIGN): self.cosign,
                str(paths.BASH): self._bash,
                str(paths.REALPATH): self._realpath,
            }
        )
        self.server = FakeServer(self)
        for program in (paths.GROUPADD, paths.USERADD, paths.FALLOCATE):
            self.programs[str(program)] = self.server
        for program in (paths.MKSWAP, paths.SWAPON, paths.LSATTR):
            self.programs[str(program)] = self.server

    def _ss(self, argv, call):
        """What listens on TCP, a line a socket."""
        lines = []
        for address, programs in self.listens:
            other = "[::]:*" if address.startswith("[") else "0.0.0.0:*"
            users = ",".join(f'("{name}",pid={pid},fd=6)' for name, pid in programs)
            users = f" users:({users})" if users else ""
            lines.append(f"LISTEN 0      4096   {address:>18} {other:>13}{users}\n")
        said = Outcome(0, "".join(lines).encode())
        return self._only(argv, call, ("-Hltnp",), said)

    def _detect_virt(self, argv, call):
        """The kind of container this is: status 1 with "none"."""
        said = Outcome(int(self.virtual == "none"), f"{self.virtual}\n".encode())
        return self._only(argv, call, ("--container",), said)

    def _realpath(self, argv, call):
        """A path with its links followed, whatever of it is there."""
        found, left = paths.ROOT, [*PurePosixPath(argv[-1]).parts[1:]]
        while left:
            found /= left.pop(0)
            node = self._lookup(found)
            if node is not None and node.kind == "link":
                to = PurePosixPath(found.parent, node.target)
                found, left = paths.ROOT, [*to.parts[1:], *left]
        known = ("--canonicalize-missing", argv[-1])
        return self._only(argv, call, known, Outcome(0, f"{found}\n".encode()))

    def _only(self, argv, call, known, said):
        """End a call that must have the arguments ``known``: as ``said``."""
        if tuple(argv[1:]) != known:
            raise AssertionError(f"the fake host does not model: {argv}")
        return ended(self.odd.pop(argv[0], said), call)

    def _bash(self, argv, call):
        """Bash, which becomes the quadlet generator or a Podman that reads a file, or
        asks systemctl or Sync."""
        if argv[2] == oneoff.DRAIN:
            return self.podman.drain(argv, call)
        if tuple(argv[: len(oneoff.READING)]) == oneoff.READING:
            reads, *podman = argv[len(oneoff.READING) :]
            assert self.stat(PurePosixPath(reads)) is not None, f"no {reads} to read"
            return self.podman(podman, call)
        asks_systemctl = str(paths.SYSTEMCTL) in argv
        return (self.systemctl.through_bash if asks_systemctl else self.quadlet)(
            argv, call
        )

    def _services(self):
        """The text of each installed unit, by its service's name."""
        if self.stat(paths.QUADLET_DIR) is None:
            return {}
        return {
            state.service(name): self.read(paths.QUADLET_DIR / name).decode()
            for name in sorted(self.names(paths.QUADLET_DIR))
            if state.is_unit(name)
        }

    def _kept(self, rebooted):
        """Carry over to ``rebooted`` Podman's images, volumes and
        containers, each a copy, none running; and the accounts and groups."""
        rebooted.getent.accounts = dict(self.getent.accounts)
        rebooted.getent.groups = dict(self.getent.groups)
        rebooted.server.refuses = set(self.server.refuses)
        rebooted.podman.images = set(self.podman.images)
        rebooted.podman.volumes = set(self.podman.volumes)
        rebooted.podman.registry = self.podman.registry
        rebooted.podman.ships = self.podman.ships
        rebooted.podman.networks = dict(self.podman.networks)
        rebooted.podman.answers = self.podman.answers
        rebooted.podman.flag = self.podman.flag
        rebooted.podman.healthy = dict(self.podman.healthy)
        rebooted.podman.containers = {
            name: Container(container.image, running=False)
            for name, container in self.podman.containers.items()
        }
