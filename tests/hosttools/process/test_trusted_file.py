"""The trust check of a tool's own file, on a real filesystem (tier P).

Every tool proves that only root can change its own zipapp before it
goes on (``Durable.open_trusted_file``, over ``host.Disk``). Its tier L
tests (``test_durable.py``) run it on the fake filesystem; these run it
as root on real files: their owners, modes, second names and links.

Collected only on Linux with PARISHKIT_RUN_HOST_PROCESS_TESTS=1, which
only the sync-process CI job sets. It starts nothing and signals nothing,
and writes only in a scratch directory of its own in ``/``.
"""

from ..tiers import require

require("PARISHKIT_RUN_HOST_PROCESS_TESTS", "tests/hosttools/tiers.py")

import os  # noqa: E402
import shutil  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path, PurePosixPath  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import durable  # noqa: E402
from parishkit.hosttools.host import Disk  # noqa: E402


@pytest.fixture
def placed():
    """A tool's file, root's 0644, in a root's 0755 directory of a
    scratch directory in ``/``, removed afterwards: one the check passes.
    ``tmp_path`` will not do: it is under ``/tmp``, which others write."""
    assert os.geteuid() == 0, "tier P runs as root, as its CI job's container does"
    scratch = tempfile.mkdtemp(prefix="parishkit-hosttools-tierp-", dir="/")
    try:
        os.chmod(scratch, 0o755)
        directory = PurePosixPath(scratch) / "admin"
        os.mkdir(directory)
        os.chmod(directory, 0o755)
        Path(directory / "tool.pyz").write_bytes(b"PK")
        os.chmod(directory / "tool.pyz", 0o644)
        yield directory / "tool.pyz"
    finally:
        shutil.rmtree(scratch)


def store():
    """``Durable`` over the real disk; it writes nothing here."""
    return durable.Durable(Disk(), lambda: "0" * 16, lambda: 0.0)


def refusal(path):
    """What the check says is wrong, and of which file or directory."""
    with pytest.raises(durable.Untrusted) as refused:
        store().open_trusted_file(path)
    assert refused.value.path == path
    return refused.value.component, refused.value.why


def test_a_real_file_only_root_can_change_is_opened(placed):
    fd = store().open_trusted_file(placed)
    try:
        assert os.read(fd, 10) == b"PK"
    finally:
        os.close(fd)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda p: os.chmod(p, 0o664), "is writable by others than root (mode 0664)"),
        (lambda p: os.chmod(p, 0o646), "is writable by others than root (mode 0646)"),
        (lambda p: os.chown(p, 1000, 0), "belongs to user 1000, not root"),
        (lambda p: os.link(p, p.parent / "other"), "has another name too"),
    ],
    ids=["group-writable", "other-writable", "owner", "two-names"],
)
def test_a_real_file_others_can_change_is_refused(placed, change, why):
    change(placed)
    assert refusal(placed) == (placed, why)


def test_a_real_link_at_the_file_or_on_the_way_is_refused(placed):
    link, linked = placed.parent / "link.pyz", placed.parent.parent / "linked"
    os.symlink(placed, link)
    assert refusal(link) == (link, "is a link, which is never followed")
    os.symlink(placed.parent, linked)
    assert refusal(linked / placed.name)[0] == linked


@pytest.mark.parametrize(
    ("mode", "uid", "why"),
    [
        (0o775, 0, "is writable by others than root (mode 0775)"),
        (0o1777, 0, "is writable by others than root (mode 1777)"),
        (0o755, 1000, "belongs to user 1000, not root"),
    ],
)
def test_a_real_directory_others_can_change_is_refused(placed, mode, uid, why):
    os.chown(placed.parent, uid, 0)
    os.chmod(placed.parent, mode)
    assert refusal(placed) == (placed.parent, why)
