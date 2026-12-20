"""Infrastructure-free regressions for the third identity review."""

import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.test import RequestFactory, override_settings

from parishkit.config import ConfigError
from parishkit.stewardship import service_boundaries
from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.service_boundaries import Mount, _kernel_pseudo_mount
from parishkit.stewardship.web.exports import csv_cell
from parishkit.stewardship.web.security import (
    FORWARDED,
    browser_settings,
    resolve_client,
)

from .test_container_isolation import _cleanup_probe


@pytest.mark.parametrize(
    "prefix", ["\ufeff \ufeff", "\u200b", "\u200e", "\x00", "\x00 \ufeff\t"]
)
@pytest.mark.parametrize("formula", ["=1", "+1", "-1", "@SUM(1)"])
def test_ignorable_prefixes_cannot_hide_spreadsheet_formulas(prefix, formula):
    """Mixed control, separator and whitespace prefixes retain safe quoting."""
    assert csv_cell(prefix + formula) == "'" + prefix + formula
    assert csv_cell(prefix + "ordinary") == prefix + "ordinary"


@pytest.mark.parametrize(
    "origin,host",
    [("http://[::1]:8000", "[::1]:8000"), ("https://[2001:db8::1]", "[2001:db8::1]")],
)
def test_ipv6_browser_hosts_keep_django_brackets(origin, host):
    """Valid IPv6 origins are usable through Django's actual Host validation."""
    profile = browser_settings(
        SimpleNamespace(profile=DeploymentProfile.DEVELOPMENT, public_origin=origin)
    )
    with override_settings(**profile):
        assert RequestFactory().get("/", HTTP_HOST=host).get_host() == host


@pytest.mark.parametrize("header", FORWARDED)
def test_untrusted_identity_headers_are_removed(header):
    """No enumerated alternate identity header survives for later middleware."""
    request = RequestFactory().get(
        "/", REMOTE_ADDR="192.0.2.1", **{header: "private-spoof"}
    )
    resolve_client(request)
    assert header not in request.META and str(request.client_address) == "192.0.2.1"
    assert not request.internal_request


@override_settings(
    STEWARDSHIP_PROXY_HOPS=1,
    STEWARDSHIP_TRUSTED_PROXY_NETWORKS=("10.0.0.0/24",),
    STEWARDSHIP_INTERNAL_NETWORKS=("10.0.0.0/24",),
)
def test_known_ingress_peer_without_headers_is_never_internal():
    """Even an overlapping network cannot turn public-proxy traffic internal."""
    request = RequestFactory().get("/metrics", REMOTE_ADDR="10.0.0.2")
    resolve_client(request)
    assert not request.internal_request


# The container's own /dev and /proc, as runc mounts them (#2503): a mask
# is judged against the inventory it came from.
DEV = Mount(Path("/dev"), False, "tmpfs", "/", "tmpfs", "0:104")
PROC = Mount(Path("/proc"), False, "proc", "/", "proc", "0:103")


def masked_directory(target):
    """A runtime's masked directory: a new read-only tmpfs."""
    return Mount(Path(target), True, "tmpfs", "/", "tmpfs", "0:109", True)


def masked_file(target):
    """A runtime's masked file: the container's own /dev/null."""
    return Mount(Path(target), False, "tmpfs", "/null", "tmpfs", DEV.device)


def readonly_proc(target):
    """A runtime's read-only proc path: a bind of the container's own proc."""
    return Mount(
        Path(target), True, "proc", target.removeprefix("/proc"), "proc", PROC.device
    )


def admitted(mount, is_empty=lambda path: True):
    """The pseudo-mount check for one mount within a runtime's inventory; a
    masked directory's live emptiness is supplied, since these paths are not
    real directories here."""
    return _kernel_pseudo_mount(mount, (DEV, PROC, mount), is_empty)


@pytest.mark.parametrize(
    "mount",
    [
        PROC,
        Mount(Path("/dev/pts"), False, "devpts", "/", "devpts"),
        Mount(Path("/sys/fs/cgroup"), True, "cgroup2", "/", "cgroup"),
        Mount(Path("/dev/shm"), False, "tmpfs", "/", "shm"),
        readonly_proc("/proc/sys"),
        masked_file("/proc/kcore"),
        masked_directory("/sys/firmware"),
        masked_directory("/sys/devices/system/cpu/cpu12/thermal_throttle"),
    ],
)
def test_kernel_mount_groups_have_exact_positive_and_negative_cases(mount):
    """Every group rejects altered filesystem, source and mount-root metadata."""
    assert admitted(mount)
    for change in (
        {"filesystem": "foreign"},
        {"source": "foreign"},
        {"root": "/foreign"},
    ):
        assert not admitted(replace(mount, **change))
    if str(mount.target) in {
        "/proc/sys",
        "/sys/firmware",
        "/sys/devices/system/cpu/cpu12/thermal_throttle",
    }:
        assert not admitted(replace(mount, read_only=False))


@pytest.mark.parametrize("admit", ["admit_online_service", "admit_update_notice"])
def test_online_root_refused_before_mount_access(monkeypatch, admit):
    """Root admission does not depend on a Docker opt-in or local host identity."""
    monkeypatch.setattr(service_boundaries.os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        service_boundaries, "kernel_mounts", lambda: pytest.fail("read mounts")
    )
    with pytest.raises(ConfigError, match="root"):
        getattr(service_boundaries, admit)(None)


@pytest.mark.parametrize("body_failed", [False, True])
def test_disposable_cleanup_preserves_existing_failure(monkeypatch, body_failed):
    """Cleanup still runs all three actions, but never masks the original failure."""
    runner = Mock(side_effect=subprocess.TimeoutExpired("synthetic", 15))
    monkeypatch.setattr(subprocess, "run", runner)
    if body_failed:
        with pytest.warns(UserWarning, match="cleanup failed"):
            _cleanup_probe("synthetic", "synthetic-volume", body_failed=True)
    else:
        with pytest.raises(subprocess.TimeoutExpired):
            _cleanup_probe("synthetic", "synthetic-volume", body_failed=False)
    assert runner.call_count == 3


@pytest.mark.parametrize(
    "mount",
    [
        # Unlisted paths: a mask is recognized by its shape, wherever the
        # host's hardware or Docker release puts one (#2503).
        masked_directory("/proc/asound"),
        masked_directory("/proc/some_new_device"),
        masked_directory("/sys/devices/virtual/some_sensor"),
        masked_file("/proc/some_counter"),
        readonly_proc("/proc/asound"),
        readonly_proc("/proc/some/nested"),
    ],
)
def test_masks_are_admitted_by_shape_at_unlisted_paths(mount):
    """Each of the three mask shapes is admitted below /proc or /sys."""
    assert admitted(mount)


@pytest.mark.parametrize(
    "mount",
    [
        # Writable masked directory, or a writable read-only-proc bind.
        replace(masked_directory("/proc/asound"), read_only=False),
        replace(readonly_proc("/proc/asound"), read_only=False),
        # A read-only bind of a writable tmpfs: the host's /run (with the
        # Docker socket) or /dev/shm, or a tmpfs volume. Same type, source
        # and root as a mask; only the filesystem's own flag differs.
        replace(masked_directory("/sys/kernel/security"), super_read_only=False),
        # A "null" file from another tmpfs, or another (the host's) proc.
        replace(masked_file("/sys/kernel/x"), device="0:200"),
        replace(masked_file("/proc/meminfo"), device=""),
        replace(readonly_proc("/proc/meminfo"), device="0:3"),
        # The whole of proc, or another proc directory, at a subpath.
        Mount(Path("/proc/asound"), True, "proc", "/", "proc", PROC.device),
        Mount(Path("/proc/asound"), True, "proc", "/sys", "proc", PROC.device),
        # A proc bind below /sys, even with a matching root.
        Mount(Path("/sys/x"), True, "proc", "/sys/x", "proc", PROC.device),
        # A tmpfs that is not a mask: another root, or another source.
        Mount(Path("/proc/asound"), True, "tmpfs", "/data", "tmpfs", "0:9", True),
        Mount(Path("/proc/asound"), True, "tmpfs", "/", "/dev/shm", "0:9", True),
        # Host binds and other filesystems.
        Mount(Path("/proc/asound"), True, "ext4", "/", "/dev/sda1", "8:1", True),
        Mount(Path("/sys/firmware"), True, "devtmpfs", "/null", "udev", "0:5"),
        Mount(Path("/sys/devices/x"), True, "sysfs", "/devices/x", "sysfs", "0:6"),
        # The same shapes outside /proc and /sys.
        masked_file("/etc/passwd"),
        masked_directory("/srv/data"),
        Mount(Path("/run/x"), True, "proc", "/x", "proc", PROC.device),
        # Not strictly below the trees.
        masked_directory("/sys"),
    ],
)
def test_near_masks_and_other_trees_are_refused(mount):
    """Only the exact mask shapes below /proc or /sys are admitted."""
    assert not admitted(mount)


def test_masks_need_the_inventory_they_came_from():
    """Without the container's own /dev and /proc, no file or proc mask
    can be proved, so none is admitted."""
    for mount in (masked_file("/proc/kcore"), readonly_proc("/proc/sys")):
        assert not _kernel_pseudo_mount(mount, (mount,), lambda path: True)


def test_a_masked_directory_must_be_empty():
    """A filled tmpfs switched to read-only has the same mountinfo shape as a
    mask; only its live contents tell them apart (#2503)."""
    mount = masked_directory("/sys/kernel/security")
    assert not admitted(mount, is_empty=lambda path: False)
    seen = []
    admitted(mount, is_empty=lambda path: seen.append(path) or True)
    assert seen == [mount.target]


def test_the_live_emptiness_check(tmp_path):
    """Empty directories pass; any entry, a file or an unreadable path fail."""
    assert service_boundaries._empty_directory(tmp_path)
    (tmp_path / "data").write_text("x")
    assert not service_boundaries._empty_directory(tmp_path)
    assert not service_boundaries._empty_directory(tmp_path / "data")
    assert not service_boundaries._empty_directory(tmp_path / "missing")


# The /proc, /sys and /dev lines of a container's mountinfo on a host with
# a sound driver (Docker Engine 29.10.1, #2503); mount IDs renumbered.
CAPTURED = (
    Path(__file__).parent / "fixtures" / "docker-29-sound-host-mountinfo.txt"
).read_text()


def test_a_captured_runtime_table_is_admitted_whole():
    """Every kernel mount Docker gave a real container passes, /proc/asound
    included, and the parser reads each device and filesystem flag."""
    mounts = service_boundaries.parse_mounts(CAPTURED)
    by_target = {str(mount.target): mount for mount in mounts}
    assert by_target["/proc/asound"].device == "0:109"
    assert by_target["/proc/asound"].super_read_only
    assert not by_target["/proc/kcore"].super_read_only
    assert by_target["/proc/kcore"].device == by_target["/dev"].device
    for mount in mounts:
        assert _kernel_pseudo_mount(mount, mounts, lambda path: True), mount


@pytest.mark.parametrize(
    "line",
    [
        # A read-only bind of the host's /run: the mount is read-only but
        # its filesystem is not.
        "300 1 0:25 / /sys/kernel/security ro,relatime - tmpfs tmpfs rw,size=1g\n",
        # A null file from another tmpfs (a volume), not the container's /dev.
        "301 1 0:200 /null /sys/kernel/x rw - tmpfs tmpfs rw\n",
        # The host's proc, not the container's.
        "302 1 0:22 /meminfo /proc/meminfo ro - proc proc rw\n",
    ],
)
def test_parsed_bypasses_are_refused(line):
    """The earlier review's bypasses, as the kernel would print them."""
    mounts = service_boundaries.parse_mounts(CAPTURED + line)
    assert not _kernel_pseudo_mount(mounts[-1], mounts, lambda path: True)


def test_the_separator_is_found_after_the_fixed_columns():
    """A "-" among the first six columns (here the root) is not the end of
    the optional fields; the old whole-line lookup read "/x" as the
    filesystem type."""
    parsed = service_boundaries.parse_mounts("1 0 0:1 - /x ro - tmpfs tmpfs ro\n")
    assert parsed[0].filesystem == "tmpfs" and parsed[0].super_read_only
    with pytest.raises(ConfigError, match="invalid"):
        service_boundaries.parse_mounts("1 0 0:1 / /x ro shared:1 tmpfs tmpfs ro\n")
