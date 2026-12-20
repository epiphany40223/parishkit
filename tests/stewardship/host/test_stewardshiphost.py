"""Stewardship's fake host against the real one's interface, and the
updater's check of every call (tier L).

The updater's flow gets a ``Host`` given ``programs.check`` on the
machine and a ``StewardshipHost`` in tests (``stewardshiphost``): the
shared fake host with that check and the shared fake cosign. Here: that
it answers everything the real host does and nothing more but its
harness's, and that the check lets through curl and the pinned cosign
alone, and only cosign through a held descriptor.
"""

import hashlib

import pytest
from hosttools import fakecosign

from parishkit.hosttools import cosign
from parishkit.hosttools.host import Disk, Host
from parishkit.hosttools.supervise import Call
from parishkit.stewardship.host import paths, programs, release

from .stewardshiphost import HARNESS_ONLY, StewardshipHost


def public(kind):
    """The public names a class or instance has."""
    return {name for name in dir(kind) if not name.startswith("_")}


def test_its_fake_host_has_everything_the_real_one_has_and_only_its_harness_more():
    host = StewardshipHost()
    assert public(Host) - public(Disk) <= public(host)
    assert public(host) - HARNESS_ONLY <= public(Host(programs.check))
    assert not HARNESS_ONLY & public(Host(programs.check))
    assert public(host) >= HARNESS_ONLY


def test_its_fake_host_checks_each_call_as_the_updater_does_and_reboots_as_itself():
    host = StewardshipHost(uid=7)
    assert host.call_check is programs.check
    host.plant_dir("/srv")
    rebooted = host.reboots()
    assert rebooted and {type(r) for r in rebooted} == {StewardshipHost}
    with pytest.raises(programs.Unsafe, match="runs only"):
        host.run(Call("x", ("/usr/bin/docker", "ps"), 5, 1))
    assert host.calls == []


@pytest.mark.parametrize(
    "argv", [("/usr/bin/curl", "-q"), (str(paths.COSIGN), "version")]
)
def test_the_check_lets_curl_and_the_pinned_cosign_through(argv):
    programs.check(Call("x", argv, 5, 1))


@pytest.mark.parametrize(
    "argv",
    [
        ("/usr/bin/docker", "compose", "up"),
        ("/usr/local/bin/curl", "-q"),
        ("curl", "-q"),
        ("/usr/local/lib/parishkit-sync/cosign", "verify"),
        ("/bin/sh", "-c", "curl"),
    ],
)
def test_the_check_refuses_every_other_program(argv):
    with pytest.raises(programs.Unsafe):
        programs.check(Call("x", argv, 5, 1))


def test_only_the_pinned_cosign_may_run_through_a_held_descriptor():
    programs.check(Call("x", (str(paths.COSIGN), "verify"), 5, 1, program_fd=9))
    with pytest.raises(programs.Unsafe, match="held descriptor"):
        programs.check(Call("x", ("/usr/bin/curl", "-q"), 5, 1, program_fd=9))


def test_the_fake_cosign_checks_an_asset_against_its_bundle():
    host = StewardshipHost()
    record, bundle = paths.WORK_DIR / "release.json", paths.WORK_DIR / "b.json"
    host.plant_dir(paths.COSIGN_HOME, mode=0o700)
    host.plant(paths.COSIGN, fakecosign.BINARY, mode=0o755)
    who = release.SIGNED_BY.identity("1.2.3")
    host.plant(record, b'{"a": 1}')
    host.plant(bundle, fakecosign.bundle(b'{"a": 1}', who))
    store = host.durable()
    pin = hashlib.sha256(fakecosign.BINARY).hexdigest()
    fd = cosign.kept(release.PINNED, store, pin)
    call = cosign.verify_blob_call(
        release.PINNED, release.SIGNED_BY, record, bundle, "1.2.3", fd
    )
    assert host.run(call).ended.status == 0
    # Another release's identity, or other bytes, are refused.
    other = cosign.verify_blob_call(
        release.PINNED, release.SIGNED_BY, record, bundle, "1.2.4", fd
    )
    assert host.run(other).ended.status == 1
    host.place(record, b'{"a": 2}', truncate=True)
    assert host.run(call).ended.status == 1
    store.close(fd)
