"""A new updater proved and put in place as real processes (tier P, #3551).

``selfupdate`` with real zipapps that the build tool makes: the installed
side runs one as a run will, with the interpreter and options of a
zipapp's first line, and the new updater's self-test starts the real
cosign. ``tests/hosttools/test_selfupdate.py`` covers the decisions over
the fake host; this shows that the launcher, the platform checks, the one
line, the files' owners and modes and the swap hold on a real Linux host.

The product is a fake one whose files are all in a scratch directory in
``/`` (``trusted``). The zipapps run without the harness, as nothing
could arm it in them: the one child each starts is cosign's ``version``,
and it would signal only that, should it hang.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import hashlib  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import stat  # noqa: E402
import sys  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from hosttools.test_selfupdate import zipapp  # noqa: E402

from parishkit.hosttools import selfupdate, statefiles  # noqa: E402
from parishkit.hosttools.host import Host  # noqa: E402
from parishkit.hosttools.layout import StateFiles  # noqa: E402

# The example's entry module, its files under ``ROOT``.
TOOL = """
import re
import sys
from pathlib import PurePosixPath

from parishkit.hosttools import cosign, hooks, layout, updater

ROOT = PurePosixPath({root!r})
LAYOUT = layout.Layout(
    "Example",
    ROOT / "log" / "update.log",
    "update log",
    layout.LockFiles(ROOT / "a.lock", ROOT / "b.lock", ROOT / "c.lock"),
    ROOT / "work",
    ROOT / "lib",
    ROOT / "lib" / "cosign",
    layout.Secrets(re.compile("example-[0-9a-f]{{20}}"), "[secret removed]"),
)
PINNED = cosign.Pinned(LAYOUT, ROOT / "home", "v3.1.6", "the updater", "nobody")


def main(release):
    parts = updater.Parts(
        hooks.Module(
            "example", LAYOUT, layout.StateFiles(ROOT / "state"), {{}}, "image"
        ),
        None,
        {{"release": "example-v" + release}},
        lambda call: None,
        pinned=PINNED,
        pin=lambda machine: ("amd64", {pin!r}),
    )
    return updater.main(parts, sys.argv[1:], ())
"""


@pytest.fixture
def root(trusted):
    """The example product's directories: the old updater installed, its
    state file, and the real cosign the job has on its ``PATH``."""
    for name, mode in (("sbin", 0o755), ("lib", 0o755), ("state", 0o700)):
        os.mkdir(trusted / name, mode)
    installed = Path(trusted / "sbin" / "example-update")
    installed.write_bytes(b"PK old")
    installed.chmod(0o755)
    shutil.copyfile(shutil.which("cosign"), trusted / "lib" / "cosign")
    os.chmod(trusted / "lib" / "cosign", 0o755)
    return trusted


def tree(root):
    """Every file under ``root``: its mode, owner, time and content."""
    found = {}
    for path in sorted(Path(root).rglob("*")):
        seen = path.lstat()
        data = path.read_bytes() if path.is_file() else None
        found[str(path)] = (seen.st_mode, seen.st_uid, seen.st_mtime_ns, data)
    return found


def prove(machine, root, data):
    """Prove the zipapp ``data`` over the real host; return the store and
    what ``selfupdate.prove`` gives."""
    supervisor, _ = machine
    host = Host(lambda call: None, supervisor)
    store = host.durable(supervisor.check)
    statefiles.write_state(
        store, StateFiles(root / "state"), {"release": "example-v1.0.0"}
    )
    source = root / "taken-out"
    Path(source).write_bytes(data)
    record = {
        "release": "example-v1.1.0",
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    return store, lambda: selfupdate.prove(
        store,
        host.run,
        root / "sbin" / "example-update",
        source,
        record,
        (sys.executable, "-IS"),
        dict(os.environ),
    )


def example(tmp_path, root, pin, extra=""):
    """The example product's real zipapp, pinning cosign at ``pin``."""
    tool = TOOL.format(root=str(root), pin=pin)
    return zipapp(tmp_path, tool=extra + tool)


@pytest.mark.parametrize("moved", [False, True], ids=["its-pin", "another-pin"])
def test_a_real_updater_proves_itself_writing_nothing_and_is_swapped_in(
    machine, root, tmp_path, moved
):
    binary = Path(root / "lib" / "cosign").read_bytes()
    pin = "d" * 64 if moved else hashlib.sha256(binary).hexdigest()
    data = example(tmp_path, root, pin)
    store, run = prove(machine, root, data)
    before, in_run = tree(root), sorted(os.listdir("/run"))
    new, pinned = run()
    assert pinned is not moved
    after = tree(root)
    # The new updater itself, as the installed one must be, and no more
    # (its directory's time aside, which that file's own name changed).
    mode, uid, _, content = after.pop(str(new))
    assert (stat.S_IMODE(mode), uid, content) == (0o755, 0, data)
    sbin = str(root / "sbin")
    assert after.pop(sbin)[:2] == before.pop(sbin)[:2]
    assert after == before
    assert sorted(os.listdir("/run")) == in_run
    installed = root / "sbin" / "example-update"
    supervisor, _ = machine
    selfupdate.swap(store, installed, new, installed, supervisor.check)
    previous = selfupdate.previous_of(installed)
    assert Path(installed).read_bytes() == data
    assert Path(previous).read_bytes() == b"PK old"
    assert sorted(os.listdir(sbin)) == [installed.name, previous.name]
    selfupdate.put_back(store, installed)
    assert Path(installed).read_bytes() == b"PK old"
    for path in (installed, previous):
        found = os.lstat(path)
        assert (found.st_uid, found.st_nlink) == (0, 1)
        assert stat.S_IMODE(found.st_mode) == 0o755


def test_a_real_updater_that_cannot_be_imported_replaces_nothing(
    machine, root, tmp_path
):
    data = example(tmp_path, root, "d" * 64, "import parishkit.hosttools.absent\n")
    _, run = prove(machine, root, data)
    with pytest.raises(selfupdate.Failed, match="exited with status 1") as failed:
        run()
    assert "No module named 'parishkit.hosttools.absent'" in str(failed.value)
    assert str(failed.value).endswith(" Nothing was replaced.")
    sbin = root / "sbin"
    assert os.listdir(sbin) == ["example-update"]
    assert Path(sbin / "example-update").read_bytes() == b"PK old"
