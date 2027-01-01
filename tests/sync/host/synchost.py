"""Sync's fake host: the shared fake host with Sync's check and programs.

The host-tooling spec's Testing (The host boundary). ``SyncHost`` is the
shared ``fakehost.FakeHost`` given Sync's check of every call
(``oneoff.check``, as Sync's tools give the real ``Host`` it) and Sync's
fake programs, each arriving with the flows that first run it (Podman,
``fakepodman``, with the host command; getent and systemctl,
``fakegetent`` and ``fakesystemctl``, with the installer's checks;
cosign, the shared ``fakecosign``, with the release's; the quadlet
generator, ``fakequadlet``, with the host files), beside the
shared fake's curl. ``HARNESS_ONLY`` adds their names to the shared
fake's.

A reboot keeps what Podman keeps on disk: its containers,
images and volumes, as a real host keeps them in ``/var/lib/containers``
(an image pulled stays pulled; a container stays, even one whose
``--rm`` never ran because its client was killed, but none runs, as
Podman marks each Exited at boot, so a flow that must refuse a leftover
one-off after a crash still finds it).

This module is part of the fake host's harness, held to the structural
rules.
"""

from hosttools.fakecosign import FakeCosign
from hosttools.fakehost import HARNESS_ONLY as SHARED_HARNESS_ONLY
from hosttools.fakehost import FakeHost

from parishkit.sync.host import oneoff, paths

from .fakegetent import FakeGetent
from .fakepodman import Container, FakePodman
from .fakequadlet import FakeQuadlet
from .fakesystemctl import FakeSystemctl

# The shared fake's harness names, and those of Sync's fake programs.
HARNESS_ONLY = SHARED_HARNESS_ONLY | {"podman", "getent", "systemctl", "cosign"}
HARNESS_ONLY |= {"quadlet"}


class SyncHost(FakeHost):
    """The shared fake host with Sync's check and Sync's fake programs:
    ``podman``, ``getent``, ``systemctl``, ``cosign`` and ``quadlet``."""

    def __init__(self, uid=0, call_check=oneoff.check):
        super().__init__(uid, call_check)
        self.podman = FakePodman(plant=self.plant, plant_link=self.plant_link)
        self.getent = FakeGetent()
        self.systemctl = FakeSystemctl()
        self.quadlet = FakeQuadlet(self.names, self.read)
        self.cosign = FakeCosign(self.stat, self.place, self.place_dir, self.executed)
        self.programs.update(
            {
                str(paths.PODMAN): self.podman,
                str(paths.GETENT): self.getent,
                str(paths.SYSTEMCTL): self.systemctl,
                str(paths.COSIGN): self.cosign,
                str(paths.BASH): self.quadlet,
            }
        )

    def _kept(self, rebooted):
        """Carry over to ``rebooted`` Podman's images, volumes and
        containers, each a copy, none running."""
        rebooted.podman.images = set(self.podman.images)
        rebooted.podman.volumes = set(self.podman.volumes)
        rebooted.podman.registry = self.podman.registry
        rebooted.podman.ships = self.podman.ships
        rebooted.podman.networks = self.podman.networks
        rebooted.podman.answers = self.podman.answers
        rebooted.podman.containers = {
            name: Container(container.image, running=False)
            for name, container in self.podman.containers.items()
        }
