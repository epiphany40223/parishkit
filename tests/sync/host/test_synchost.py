"""Sync's fake host against the real one's interface (tier L).

The host-tooling spec's Testing (The host boundary): Sync's flows get a
``Host`` given Sync's check on the machine and a ``SyncHost`` in tests,
the shared fake host with Sync's check and Sync's fake programs
(``synchost``); the shared fake itself is tested in
``test_fakehost.py``. Here: that Sync's fake answers everything the
real host does and nothing more but its harness's, checks each call as
Sync's tools do, keeps what Podman and dpkg keep across a reboot, and
that each of its fake programs answers as the real one does.
"""

import dataclasses

import pytest
from hosttools import fakecosign
from hosttools.fakehost import FakeHost

from parishkit.hosttools import cosign
from parishkit.hosttools.host import Disk, Host
from parishkit.hosttools.supervise import Call
from parishkit.sync.host import oneoff, paths, release

from . import structure
from .fakepodman import Container, Outcome
from .synchost import HARNESS_ONLY, SyncHost


def public(kind):
    """The public names a class or instance has."""
    return {name for name in dir(kind) if not name.startswith("_")}


def test_syncs_fake_host_has_everything_the_real_one_has():
    assert public(Host) - public(Disk) <= public(SyncHost())


def test_syncs_fake_host_has_nothing_the_real_one_lacks_but_the_harnesss():
    # As the shared fake's (test_fakehost.py), with Sync's fake programs'
    # names in its harness.
    assert public(SyncHost()) - HARNESS_ONLY <= public(Host(oneoff.check))
    assert not HARNESS_ONLY & public(Host(oneoff.check))
    assert public(SyncHost()) >= HARNESS_ONLY


def test_syncs_fake_host_checks_each_call_as_syncs_tools_do_and_reboots_as_itself():
    host = SyncHost(uid=7)
    assert isinstance(host, FakeHost) and host.call_check is oneoff.check
    host.plant_dir("/srv")
    rebooted = host.reboots()
    assert rebooted
    assert {type(r) for r in rebooted} == {SyncHost}
    assert {r.call_check for r in rebooted} == {oneoff.check}
    # A Podman run without the flags it must have is refused before any
    # fake answers it (R-OTH-2).
    with pytest.raises(oneoff.Unsafe):
        host.run(Call("x", (str(paths.PODMAN), "run", "image"), 5, 1))
    assert host.calls == []


def test_podmans_images_and_containers_outlast_a_reboot_none_running():
    # As in /var/lib/containers: a pulled image stays, and so does a
    # one-off a killed host command left (its --rm never ran), Exited.
    host = SyncHost()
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


def test_dpkgs_packages_outlast_a_reboot():
    host = SyncHost()
    host.plant_dir("/srv")
    host.apt.installed["curl"] = "half-configured"
    for after in host.reboots():
        assert after.apt.installed == host.apt.installed
        assert after.apt.installed is not host.apt.installed
        assert after.programs[str(paths.APT_GET)] is after.apt


@pytest.mark.parametrize(
    "argv",
    [
        ("/usr/bin/apt-get", "update"),
        ("/usr/bin/apt-get", "-o", "DPkg::Lock::Timeout=600", "upgrade"),
        ("/usr/bin/dpkg-query", "-W", "curl"),
    ],
)
def test_the_fake_apt_fails_what_it_does_not_model(argv):
    with pytest.raises(AssertionError, match="the fake apt does not model"):
        SyncHost().run(Call("x", argv, 5, 1))


# The fake cosign: the release workflow's three checks, and nothing else.

IMAGE = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "a" * 64
WHO = release.identity("1.2.3")


# cosign's HOME as the installer makes it: (kind, mode, uid, gid).
HOME = ("dir", 0o700, 0, 0)


def cosigned(home=HOME, **settings):
    """A fake host with the fakes' cosign, its HOME planted as ``home``
    says (None: not at all; the working directory is there, root's
    0700, either way), and the three checks of ``IMAGE`` through
    cosign's descriptor, each with ``settings``."""
    host = SyncHost()
    host.plant(paths.COSIGN, fakecosign.BINARY, mode=0o755)
    host.plant_dir(paths.WORK_DIR, mode=0o700)
    if home is not None:
        kind, mode, uid, gid = home
        plant = host.plant_dir if kind == "dir" else host.plant
        plant(paths.COSIGN_HOME, mode=mode, uid=uid, gid=gid)
    fd = host.durable().open_read(paths.COSIGN)
    calls = release.verify_calls(IMAGE, WHO, fd)
    return host, [dataclasses.replace(call, **settings) for call in calls]


def test_the_fake_cosign_answers_each_check_signed_or_not_and_keeps_a_cache():
    host, calls = cosigned()
    issuer = cosign.OIDC_ISSUER
    host.cosign.signed[IMAGE] = {
        (fakecosign.SIGNATURE, WHO, issuer),
        (cosign.PROVENANCE, WHO, issuer),
        (cosign.SBOM, release.identity("1.2.4"), issuer),
    }
    results = [host.run(call) for call in calls]
    assert [result.ended.status for result in results] == [0, 0, 1]
    said = f"\nVerification for {IMAGE} --\nThe following checks were performed"
    assert results[0].output.startswith(said.encode())
    assert results[2].output.startswith(b"Error: no matching attestations: ")
    host.cosign.signed[IMAGE] = {(fakecosign.SIGNATURE, WHO, "https://other")}
    assert host.run(calls[0]).output.startswith(b"Error: no matching signatures: ")
    assert host.cosign.calls == [call.argv for call in calls] + [calls[0].argv]
    # Sigstore's trust root, under HOME, as cosign keeps it: its own
    # directories root's 0755, its file root's 0644.
    cache = paths.COSIGN_HOME.joinpath(*fakecosign.CACHE)
    assert host.read(cache) == b'{"signed": {}}\n'
    assert host.stat(cache) == ("file", 0o644, 0, 0)
    for directory in (cache.parent, cache.parent.parent, cache.parents[2]):
        assert host.stat(directory) == ("dir", 0o755, 0, 0)
    host.cosign.scripted.append(Outcome(timed_out=True))
    assert host.run(calls[1]).ended.timed_out


@pytest.mark.parametrize(
    "argv",
    [
        ("verify", IMAGE),
        ("verify", "--certificate-oidc-issuer", cosign.OIDC_ISSUER)
        + ("--certificate-identity", WHO, IMAGE),
        ("verify", "--timeout", "1m", "--certificate-identity", WHO)
        + ("--certificate-oidc-issuer", cosign.OIDC_ISSUER, IMAGE),
        ("verify", "--certificate-identity", WHO)
        + ("--certificate-oidc-issuer-regexp", ".*", IMAGE),
        ("verify-attestation", "--type", "spdxjson", "--certificate-identity", WHO)
        + ("--certificate-oidc-issuer", cosign.OIDC_ISSUER, IMAGE),
        ("sign", "--yes", IMAGE),
    ],
)
def test_the_fake_cosign_fails_what_it_does_not_model(argv):
    host, (call, *_) = cosigned()
    with pytest.raises(AssertionError, match="the fake cosign does not model"):
        host.run(dataclasses.replace(call, argv=(str(paths.COSIGN), *argv)))


@pytest.mark.parametrize(
    "home",
    [None, ("dir", 0o755, 0, 0), ("dir", 0o700, 10001, 0), ("file", 0o700, 0, 0)],
)
def test_the_fake_cosign_needs_a_home_of_roots_alone(home):
    host, (call, *_) = cosigned(home)
    host.cosign.signed[IMAGE] = {(fakecosign.SIGNATURE, WHO, cosign.OIDC_ISSUER)}
    for env in (call.env, ()):
        result = host.run(dataclasses.replace(call, env=env))
        assert result.ended.status == 1 and b"$HOME" in result.output
    assert host.names(paths.WORK_DIR) == ([] if home is None else ["home"])


def test_the_fake_cosign_is_stopped_for_its_output_unless_quiet():
    host, (call, *_) = cosigned(quiet=False)
    host.cosign.signed[IMAGE] = {(fakecosign.SIGNATURE, WHO, cosign.OIDC_ISSUER)}
    assert host.run(call).ended.overflowed


def test_the_fake_cosign_runs_only_as_the_fakes_cosign_it_was_opened_as():
    host, (call, *_) = cosigned()
    host.cosign.signed[IMAGE] = {(fakecosign.SIGNATURE, WHO, cosign.OIDC_ISSUER)}
    host.place(paths.COSIGN, b"\x7fELF another", mode=0o755, fresh=True)
    # Through the descriptor, the file checked; by its name, the other.
    assert host.run(call).ended.status == 0
    by_name = host.run(dataclasses.replace(call, program_fd=None))
    assert by_name.ended.status == 126 and b"cannot execute" in by_name.output


def call(host, program, *arguments):
    """Run ``program`` with ``arguments`` on the fake host; return its
    status and output."""
    result = host.run(Call("x", (str(program), *arguments), 5, 1))
    return result.ended.status, result.output


def test_the_fake_getent_answers_by_name_or_number_and_2_for_no_entry():
    host = SyncHost()
    assert host.machine() == host.architecture == "x86_64"
    host.getent.accounts["parishkit-sync"] = (10001, 10002)
    host.getent.groups["staff"] = 50
    entry = (0, b"parishkit-sync:x:10001:10002:::\n")
    assert call(host, paths.GETENT, "passwd", "10001") == entry
    assert call(host, paths.GETENT, "passwd", "parishkit-sync") == entry
    assert call(host, paths.GETENT, "group", "50") == (0, b"staff:x:50:\n")
    assert call(host, paths.GETENT, "group", "staff") == (0, b"staff:x:50:\n")
    # A key of digits is a number only, as glibc's getent reads it.
    host.getent.accounts["777"] = (5, 5)
    assert call(host, paths.GETENT, "passwd", "5")[0] == 0
    for database, key in (("passwd", "777"), ("passwd", "staff"), ("group", "9")):
        assert call(host, paths.GETENT, database, key) == (2, b"")
    listed = b"parishkit-sync:x:10001:10002:::\n777:x:5:5:::\n"
    assert call(host, paths.GETENT, "passwd") == (0, listed)
    assert call(host, paths.GETENT, "group") == (0, b"staff:x:50:\n")
    # A name's addresses, three lines each as glibc writes them, the
    # name on the first; 2 for a name it has none for.
    host.getent.names = {"a.example.org": ["2001:db8::7", "203.0.113.7"]}
    assert call(host, paths.GETENT, "ahosts", "a.example.org") == (
        0,
        b"2001:db8::7     STREAM a.example.org\n2001:db8::7     DGRAM  \n"
        b"2001:db8::7     RAW    \n203.0.113.7     STREAM \n"
        b"203.0.113.7     DGRAM  \n203.0.113.7     RAW    \n",
    )
    assert call(host, paths.GETENT, "ahosts", "b.example.org") == (2, b"")
    for unmodelled in (("ahosts",), ("hosts", "a.example.org"), ("passwd", "a", "b")):
        with pytest.raises(AssertionError, match="does not model"):
            call(host, paths.GETENT, *unmodelled)


def test_the_fake_systemctl_lists_jobs_one_a_line_and_nothing_for_none():
    host = SyncHost()
    listing = ("list-jobs", "--no-legend", "--no-pager")
    assert call(host, paths.SYSTEMCTL, *listing) == (0, b"")
    asked = []
    host.systemctl.during = asked.append
    host.systemctl.jobs = [
        (12, "a.service", "start", "running"),
        (7, "b.timer", "stop", "waiting"),
    ]
    listed = b"    12 a.service start running\n     7 b.timer stop waiting\n"
    host.systemctl.finish_after = 2
    assert call(host, paths.SYSTEMCTL, *listing) == (0, listed)
    assert call(host, paths.SYSTEMCTL, *listing) == (0, listed)
    assert asked == host.calls[1:]
    assert call(host, paths.SYSTEMCTL, *listing) == (0, b"")
    # is-active --quiet: by its status alone, 3 for any unit not active.
    host.systemctl.active = {"a.service"}
    assert call(host, paths.SYSTEMCTL, "is-active", "--quiet", "a.service") == (0, b"")
    assert call(host, paths.SYSTEMCTL, "is-active", "--quiet", "b.service") == (3, b"")
    for unmodelled in (
        ("list-jobs",),
        ("list-jobs", "--no-legend"),
        ("is-active", "x"),
        ("is-active", "--quiet"),
        ("is-active", "--quiet", "a.service", "b.service"),
    ):
        with pytest.raises(AssertionError, match="does not model"):
            call(host, paths.SYSTEMCTL, *unmodelled)


def test_the_fake_hosts_harness_is_held_to_the_structural_rules():
    # Its modules are among those the structural tests read, under rules of
    # their own: none may hold a host path, write or reach the machine.
    harness = {"harness.fakefs", "harness.fakehost", "harness.synchost"}
    assert harness <= set(structure.modules())
    assert structure.dotted("harness.fakehost") == FakeHost.__module__
    assert structure.dotted("harness.synchost") == SyncHost.__module__
