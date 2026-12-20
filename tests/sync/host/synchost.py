"""Sync's fake host: the shared fake host with Sync's check and programs.

The host-tooling spec's Testing (The host boundary). ``SyncHost`` is the
shared ``fakehost.FakeHost`` given Sync's check of every call
(``oneoff.check``, as Sync's tools give the real ``Host`` it) and Sync's
fake programs, each arriving with the flows that first run it (Podman,
``fakepodman``, with the host command; getent and systemctl,
``fakegetent`` and ``fakesystemctl``, with the installer; apt-get and
dpkg-query, ``fakeapt``, with its packages; cosign, the shared
``fakecosign``, with
its checks), beside the shared fake's curl. ``HARNESS_ONLY`` adds their
names to the shared fake's.

A reboot keeps what Podman and dpkg keep on disk: Podman's containers,
images and volumes, as a real host keeps them in ``/var/lib/containers``
(an image pulled stays pulled; a container stays, even one whose
``--rm`` never ran because its client was killed, but none runs, as
Podman marks each Exited at boot, so a flow that must refuse a leftover
one-off after a crash still finds it), and dpkg's packages.

This module is part of the fake host's harness, held to the structural
rules.
"""

from hosttools.fakecosign import FakeCosign
from hosttools.fakehost import HARNESS_ONLY as SHARED_HARNESS_ONLY
from hosttools.fakehost import FakeHost

from parishkit.sync.host import oneoff, paths

from .fakeapt import FakeApt
from .fakegetent import FakeGetent
from .fakepodman import Container, FakePodman
from .fakesystemctl import FakeSystemctl

# The shared fake's harness names, and those of Sync's fake programs.
HARNESS_ONLY = SHARED_HARNESS_ONLY | {
    *("podman", "getent", "systemctl", "apt", "cosign")
}


class SyncHost(FakeHost):
    """The shared fake host with Sync's check and Sync's fake programs:
    ``podman``, ``getent``, ``systemctl``, ``apt`` (for apt-get and
    dpkg-query, every package Sync needs installed) and ``cosign``."""

    def __init__(self, uid=0, call_check=oneoff.check):
        super().__init__(uid, call_check)
        self.podman = FakePodman()
        self.getent = FakeGetent()
        self.systemctl = FakeSystemctl()
        self.apt = FakeApt()
        self.cosign = FakeCosign(self.stat, self.place, self.place_dir, self.executed)
        self.programs.update(
            {
                str(paths.PODMAN): self.podman,
                str(paths.GETENT): self.getent,
                str(paths.SYSTEMCTL): self.systemctl,
                str(paths.APT_GET): self.apt,
                str(paths.DPKG_QUERY): self.apt,
                str(paths.COSIGN): self.cosign,
            }
        )

    def _kept(self, rebooted):
        """Carry over to ``rebooted`` Podman's images, volumes and
        containers, each a copy, none running, and dpkg's packages."""
        rebooted.podman.images = set(self.podman.images)
        rebooted.podman.volumes = set(self.podman.volumes)
        rebooted.apt.installed = dict(self.apt.installed)
        rebooted.podman.containers = {
            name: Container(container.image, running=False)
            for name, container in self.podman.containers.items()
        }
