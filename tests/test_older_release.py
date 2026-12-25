"""tools/ci/older_release.py: which release the whole-update test updates from
(#3842), on small repositories of the tests' own; "the network" is a second
repository on the same disk. The update itself runs in CI alone
(tests/stewardship/test_whole_update.py)."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ci_older_release", ROOT / "tools" / "ci" / "older_release.py"
)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

SCRIPT = "tools/stewardship-prune-images.sh"


def git(where, *args):
    """Run git as nobody in particular, with no settings of this machine's."""
    named = ("-c", "user.name=T", "-c", "user.email=t@example.test")
    subprocess.run(
        ["git", *named, *args],
        cwd=where,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null"},
        check=True,
        capture_output=True,
        timeout=20,
    )


def commit(where, manifest, script, tag=None):
    """One commit: the manifest's version, and the clean-up script's text."""
    files = {
        ".release-please-manifest.json": json.dumps({".": manifest, "src": "9.9.9"}),
        SCRIPT: script,
        "src/parishkit/__init__.py": "",
    }
    for name, text in files.items():
        (where / name).parent.mkdir(parents=True, exist_ok=True)
        (where / name).write_text(text)
    git(where, "add", ".")
    git(where, "commit", "--allow-empty", "-m", "a change")
    if tag:
        git(where, "tag", tag)


@pytest.fixture
def published(tmp_path):
    """A repository with two releases, 1.9.0 and 1.10.0, and one change since."""
    where = tmp_path / "published"
    where.mkdir()
    git(where, "init", "--initial-branch=main")
    commit(where, "1.9.0", "nine", "stewardship-v1.9.0")
    commit(where, "1.10.0", "ten", "stewardship-v1.10.0")
    git(where, "tag", "sync-v7.0.0")
    commit(where, "1.10.0", "since")
    return where


def shallow(published, tmp_path):
    """What CI checks out: the last commit alone, and no tag."""
    git(tmp_path, "clone", "--depth=1", "--no-tags", published.as_uri(), "ci")
    return tmp_path / "ci"


def taken(root, tmp_path):
    """What the tool says, and the clean-up it took out, if any."""
    to = tmp_path / "older"
    to.mkdir()
    said = tool.take_out(root, to)
    script = to / SCRIPT
    return said, script.read_text() if script.exists() else list(to.iterdir())


def test_the_newest_release_in_the_history_is_taken(published, tmp_path):
    """Not one that was published after this checkout."""
    git(published, "switch", "--create", "topic")
    git(published, "switch", "main")
    commit(published, "1.11.0", "eleven", "stewardship-v1.11.0")
    git(published, "switch", "topic")
    said, script = taken(published, tmp_path)
    assert (said, script) == ("The older release is stewardship-v1.10.0.", "ten")


def test_without_history_the_manifest_says_which_is_too_new(published, tmp_path):
    """And the checkout gets no ref of it."""
    checkout = shallow(published, tmp_path)
    commit(published, "1.11.0", "eleven", "stewardship-v1.11.0")
    said, script = taken(checkout, tmp_path)
    assert (said, script) == ("The older release is stewardship-v1.10.0.", "ten")
    assert tool.git(checkout, "tag").stdout == b""


def test_a_release_not_tagged_yet_is_passed_over(published, tmp_path):
    """A release pull request's manifest names the release it will make."""
    commit(published, "1.11.0", "eleven")
    said, script = taken(shallow(published, tmp_path), tmp_path)
    assert (said, script) == ("The older release is stewardship-v1.10.0.", "ten")


@pytest.mark.parametrize("kind", [(), ("--annotate", "--message=a release")])
@pytest.mark.parametrize("history", [True, False])
def test_a_release_updates_from_the_one_before(published, tmp_path, history, kind):
    """Its own tag, of either kind, is passed over: CI runs on the tag too."""
    commit(published, "1.11.0", "eleven")
    git(published, "tag", *kind, "stewardship-v1.11.0")
    checkout = published if history else shallow(published, tmp_path)
    said, script = taken(checkout, tmp_path)
    assert (said, script) == ("The older release is stewardship-v1.10.0.", "ten")


@pytest.mark.parametrize("history", [True, False])
def test_nothing_is_taken_when_nothing_of_the_run_is_newer(
    published, tmp_path, history
):
    """A change to anything else is no reason to run it."""
    commit(published, "1.10.0", "ten")
    (published / "README.md").write_text("Words.\n")
    git(published, "add", ".")
    git(published, "commit", "-m", "words")
    checkout = published if history else shallow(published, tmp_path)
    said, left = taken(checkout, tmp_path)
    assert said == "All that a whole update runs is as stewardship-v1.10.0 has it."
    assert left == []


@pytest.mark.parametrize("history", [True, False])
def test_no_release_at_all_is_said(published, tmp_path, monkeypatch, history):
    """A fork without the tags, say: status 1, and why."""
    for version in ("1.9.0", "1.10.0"):
        git(published, "tag", "--delete", f"stewardship-v{version}")
    checkout = published if history else shallow(published, tmp_path)
    monkeypatch.setattr(tool, "ROOT", checkout)
    with pytest.raises(SystemExit) as ended:
        tool.main([str(tmp_path)])
    assert ended.value.code == (
        "No older release to update from: there is no tag of a release before "
        "this checkout"
    )


def test_a_failing_network_is_tried_again_and_shown(published, tmp_path, capsys):
    checkout = shallow(published, tmp_path)
    git(checkout, "remote", "set-url", "origin", str(tmp_path / "gone"))
    with pytest.raises(tool.NoRelease, match="git ls-remote failed"):
        tool.older(checkout)
    assert capsys.readouterr().err.count("git ls-remote origin") == tool.TRIES


def test_a_call_that_hangs_is_ended_and_says_so(tmp_path, monkeypatch, capsys):
    """PS-R-012 and PS-R-014; no process is started here."""

    def hangs(command, *, timeout, **_):
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(tool.subprocess, "run", hangs)
    with pytest.raises(tool.NoRelease):
        tool.git(tmp_path, "fetch", "origin")
    said = f"TIMEOUT: stopped after {tool.LIMIT} s (limit {tool.LIMIT} s)"
    assert capsys.readouterr().err == f"git fetch origin: {said}\n"


def test_all_that_the_run_is_made_of_is_there():
    """A renamed file would otherwise no longer count as a change."""
    assert [path for path in tool.RUN_OF if not (ROOT / path).exists()] == []
