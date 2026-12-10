"""The fake host against the real one's interface (tier L).

The host-tooling spec's Testing (The host boundary): the flows get a
``Host`` on the machine and a ``FakeHost`` in tests, so the fake must
answer everything the real one does, deterministically. Constructing the
real ``Host`` touches nothing; its clocks, token and user ID are read
here only to check their forms.
"""

import os
from pathlib import PurePosixPath

from parishkit.sync.host import durable, paths
from parishkit.sync.host.host import Disk, Host

from . import structure
from .fakefs import FakeFilesystem, token
from .fakehost import EPOCH, HARNESS_ONLY, FakeHost
from .fakepodman import Container


def public(kind):
    """The public names a class or instance has."""
    return {name for name in dir(kind) if not name.startswith("_")}


def test_the_fake_host_has_everything_the_real_one_has():
    assert public(Host) - public(Disk) <= public(FakeHost())
    # And every filesystem primitive, so durable can be given either.
    assert public(durable.Filesystem) <= public(FakeHost())


def test_the_fake_host_has_nothing_the_real_one_lacks_but_the_harnesss():
    # A flow that called a harness name (host.read for the store's read)
    # would pass every tier L test and fail on the machine: each such name
    # is listed, so a new one is a decision, and the real host has none.
    assert public(FakeHost()) - HARNESS_ONLY <= public(Host)
    assert not HARNESS_ONLY & public(Host)
    assert public(FakeHost()) >= HARNESS_ONLY


def test_both_hosts_are_filesystems_durable_works_over():
    assert issubclass(Host, Disk) and issubclass(Disk, durable.Filesystem)
    assert issubclass(FakeHost, FakeFilesystem)
    for host in (Host(), FakeHost()):
        store = host.durable()
        assert store.fs is host


def test_the_real_hosts_answers_have_the_forms_the_flows_expect():
    host = Host()
    first, second = host.clock(), host.clock()
    assert second >= first
    assert host.now() > EPOCH
    made = host.token()
    assert durable.leftover_of(f".x.{made}.tmp") == "x"
    assert host.token() != made
    assert host.euid() == os.geteuid()


def test_a_fake_host_is_deterministic():
    runs = []
    for _ in range(2):
        host = FakeHost(uid=7)
        runs.append((host.clock(), host.now(), host.token(), host.euid()))
    assert runs[0] == runs[1] == (100.0, EPOCH, token(1), 7)


def test_durable_over_a_fake_host_uses_its_tokens_and_the_power_cut_model():
    host = FakeHost()
    host.plant_dir("/srv")
    host.durable().write(under_srv(), b"data\n")
    assert host.operations[0] == ("fs_create", under_srv(1), 0o600, 0, 0)
    assert {r.read(under_srv()) for r in host.reboots()} == {b"data\n"}


def test_a_fake_host_reboots_into_fake_hosts():
    host = FakeHost(uid=7)
    host.plant_dir("/srv")
    rebooted = host.reboots()
    assert {type(r) for r in rebooted} == {FakeHost}
    assert {r.euid() for r in rebooted} == {7}


def test_podmans_images_and_containers_outlast_a_reboot_none_running():
    # As in /var/lib/containers: a pulled image stays, and so does a
    # one-off a killed host command left (its --rm never ran), Exited.
    host = FakeHost()
    host.plant_dir("/srv")
    image = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "c" * 64
    left = "parishkit-sync-run-77-00000000000000ff"
    host.podman.images.add(image)
    host.podman.volumes.add("parishkit-sync-data")
    host.podman.containers[left] = Container(image)
    rebooted = host.reboots()
    assert rebooted
    for after in rebooted:
        assert after.podman.images == {image}
        assert after.podman.volumes == {"parishkit-sync-data"}
        assert after.podman.containers == {left: Container(image, running=False)}
        # Copies: the host before the reboot is as it was, and each
        # rebooted host's Podman is its own.
        assert after.podman.containers is not host.podman.containers
        assert after.programs[str(paths.PODMAN)] is after.podman
    assert host.podman.containers[left].running


def test_the_wall_clock_does_not_go_back_across_a_reboot():
    host = FakeHost()
    host.plant_dir("/srv")
    host.wall.now += 3600
    assert {r.now() for r in host.reboots()} == {host.now()}


def test_the_fake_hosts_harness_is_held_to_the_structural_rules():
    # Its modules are among those the structural tests read, under rules of
    # their own: none may hold a host path, write or reach the machine.
    assert {"harness.fakefs", "harness.fakehost"} <= set(structure.modules())
    assert structure.dotted("harness.fakehost") == FakeHost.__module__


def under_srv(number=None):
    """A file under /srv, or its ``number``th temporary name."""
    name = "f" if number is None else f".f.{token(number)}.tmp"
    return PurePosixPath("/srv") / name
