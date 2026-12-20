"""The updater and the portal agree on the status file (#3553; HT-R-031).

The portal may not import the updater's code, so ``update_status`` repeats
where the file is and what form it has. And the host half of the upgrade,
a shell script, makes the directory before web is ever given it. Nothing
else would notice one of the three moving without the others.
"""

import json
import re
from datetime import datetime
from pathlib import Path

import pytest
from hosttools.fakeproduct import FILES, RUNNING, Machine

from parishkit.hosttools import engine, statefiles
from parishkit.stewardship import runtime_paths, update_status
from parishkit.stewardship.host import paths, update

ROOT = Path(__file__).resolve().parents[3]
UPGRADE = ROOT / "tools" / "stewardship-upgrade-host.sh"


def test_the_portal_reads_the_file_the_updater_writes():
    assert str(update_status.DIRECTORY) == str(paths.FILES.status_dir)
    assert str(update_status.FILE) == str(paths.FILES.status)
    assert update_status.FORMAT == statefiles.STATUS_FORMAT


def test_the_mounted_directory_holds_the_status_file_alone():
    """Not the state, the records of a change and a hand-off, or a lock."""
    files = paths.FILES
    locks = [paths.DEPLOYMENT_LOCK, paths.INTENT_LOCK, paths.COMMAND_LOCK]
    others = [files.state, files.changing, files.handoff, *locks]
    assert files.status.parent == files.status_dir
    for path in others:
        assert files.status_dir not in path.parents, path


def test_the_portals_group_may_read_it():
    assert paths.STATUS_GID == runtime_paths.APPLICATION_GID
    assert update.parts("1.2.3").module.status_gid == paths.STATUS_GID


def test_the_upgrade_makes_the_directory_as_the_updater_does():
    text = UPGRADE.read_text()
    assert re.findall(r"^updater_dir=(.*)$", text, re.M) == [str(paths.STATE_DIR)]
    mode = f"{statefiles.GROUP_DIRECTORY:04o}"
    made = f'install -d -o 0 -g {paths.STATUS_GID} -m {mode} "$updater_dir/status"'
    assert text.count(f"\n{made}\n") == 1


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run the shared engine over one fake host, a quarter of an hour after
    the last time, with the hooks named in ``stops`` failing, and read its
    status file as Home does."""
    # The engine's fake product has tags of its own.
    tags = update_status.RELEASE.pattern.replace("stewardship", "example")
    monkeypatch.setattr(update_status, "RELEASE", re.compile(tags))
    monkeypatch.setattr(update_status, "VERSION", RUNNING.version)
    machine, path = Machine(), tmp_path / "update-status.json"

    def once(*stops, **options):
        machine.product.raises = {name: engine.HookFailed("not now") for name in stops}
        machine.host.wall.now += 900
        machine.update(gid=paths.STATUS_GID, **options)
        path.write_bytes(machine.host.read(FILES.status))
        checked = json.loads(path.read_bytes())["last_check"]["time"]
        return update_status.read(datetime.fromisoformat(checked), path)

    return once


def test_the_portal_understands_an_update(run):
    """Refused, and abandoned and undone: not updates. Then one that fails and
    is rolled back, which later checks, with nothing to install, a busy site
    or a refusal, still tell of; then the same release, installed."""
    for stop in ("preflight", "backup"):
        found = run(stop)
        assert (found.state, found.updated) == ("known", None)
        assert found.trouble == ("stopped", found.checked, None, None, False)
    failed = run("health")
    assert (failed.updated, failed.done) == (failed.checked, False)
    assert failed.trouble == ("failed", failed.checked, "1.1.0", "health", False)
    for stops, options in (((), {"target": RUNNING}), (("barrier_on",), {})):
        found = run(*stops, **options)
        assert found.checked > failed.checked
        assert (found.updated, found.trouble) == (failed.updated, failed.trouble)
    # Home's line is then the refusal; the alert still sees the failure.
    found = run("preflight")
    stopped = ("stopped", found.checked, None, None, False)
    assert found.troubles == (stopped, failed.trouble)
    found = run()
    assert (found.updated, found.done, found.trouble) == (found.checked, True, None)


def test_the_portal_understands_a_held_site(run):
    """Rolling back fails: held now, and at every later check."""
    held = run("health", "rollback")
    later = run()
    for found in (held, later):
        held_trouble = ("held", None, None, None, False)
        assert (found.trouble, found.done) == (held_trouble, False)
        assert found.updated == held.checked
