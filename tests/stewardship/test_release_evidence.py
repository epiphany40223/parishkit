"""The release evidence rule, tools/stewardship-ops/release_evidence.py (#662).

release.yml and release.sh both ask this script which full CI run decides
a release; these tests pin its closed docs-safe allowlist and how it picks
the deciding run.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from .source_scope import tracked_paths

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "release_evidence", ROOT / "tools" / "stewardship-ops" / "release_evidence.py"
)
evidence = importlib.util.module_from_spec(SPEC)
# No __pycache__ in tools/stewardship-ops: other tests read every file there.
_write_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
try:
    SPEC.loader.exec_module(evidence)
finally:
    sys.dont_write_bytecode = _write_bytecode


@pytest.mark.parametrize(
    "path",
    [
        "docs/guides/stewardship-operator-scripts.md",
        "docs/specs/stewardship/operations/spec.md",
        "docs/README.md",
        "AGENTS.md",
        "CLAUDE.md",
    ],
)
def test_docs_safe_paths(path):
    """Markdown under docs/ and the root agent instructions are docs-safe."""
    assert evidence.docs_safe(path)


@pytest.mark.parametrize(
    "path",
    [
        # The image and package metadata include README.md.
        "README.md",
        # send-report.sh runs this guide's SQL.
        "docs/guides/stewardship-mail-send-report.md",
        # A test input (traceability), not Markdown.
        "docs/development/stewardship-acceptance.yaml",
        "docs/guides/image.png",
        "docs/guides/NOTES.MD",
        "docs",
        "docs.md",
        "scripts/pk-stewardship/README.md",
        "tools/stewardship-ops/README.md",
        "src/parishkit/stewardship/DECISIONS.md",
        "tests/README.md",
        "deploy/stewardship/README.md",
        ".github/workflows/release.yml",
        ".github/workflows/notes.md",
        "pyproject.toml",
        "requirements/stewardship.txt",
        "requirements/dev.txt",
        "deploy/stewardship/Dockerfile",
        "src/parishkit/stewardship/schema/migrations/0008_x.sql",
        "RELEASE_NOTES.md",
        "LICENSE",
    ],
)
def test_everything_else_is_not_docs_safe(path):
    """The allowlist is closed: anything a build, test or tool reads is out."""
    assert not evidence.docs_safe(path)


def run(number, sha, title="CI (jobs: all)", event="workflow_dispatch", **state):
    """A run as gh run list reports it."""
    return {
        "databaseId": number,
        "headSha": sha,
        "displayTitle": title,
        "event": event,
        "status": state.get("status", "completed"),
        "conclusion": state.get("conclusion", "success"),
        "attempt": state.get("attempt", 1),
    }


TREES = {
    "same": [],
    "docs": ["docs/guides/x.md", "CLAUDE.md"],
    "code": ["docs/guides/x.md", "src/parishkit/x.py"],
    "gone": None,
}


def select(runs):
    """The deciding run's id and docs-path count, against the TREES diffs."""
    chosen = evidence.select(runs, "tag", lambda base, target: TREES[base])
    return chosen and (chosen[0]["databaseId"], len(chosen[1]))


def test_identical_and_docs_only_trees_qualify():
    """An identical tree or a docs-only difference makes a run evidence."""
    assert select([run(1, "same")]) == (1, 0)
    assert select([run(2, "docs")]) == (2, 2)


def test_other_differences_never_qualify():
    """A non-docs path anywhere in the difference is skipped."""
    assert select([run(3, "code")]) is None
    assert select([run(3, "code"), run(1, "same")]) == (1, 0)


@pytest.mark.parametrize(
    "title", ["CI (jobs: affected)", "CI", "", "CI (jobs: all) ", "ci (jobs: all)"]
)
def test_only_a_run_named_ci_jobs_all_counts(title):
    """A partial or differently named run is never evidence (#626)."""
    assert select([run(5, "same", title=title)]) is None


@pytest.mark.parametrize("event", ["push", "pull_request", "schedule"])
def test_only_a_dispatch_counts(event):
    """A run from another event is never evidence."""
    assert select([run(6, "same", event=event)]) is None


@pytest.mark.parametrize("product", sorted(evidence.FULL_RUN_TITLES))
def test_a_pull_request_run_is_never_a_full_run(product):
    """A pull request's run tests Chromium alone (#2788), so it never counts.

    Even named like a full run, only a workflow_dispatch of ci.yml is one,
    and only a dispatch runs every browser engine.
    """
    for title in evidence.FULL_RUN_TITLES[product]:
        pr_run = {"displayTitle": title, "event": "pull_request"}
        assert not evidence.is_full_run(pr_run, product)
        assert evidence.is_full_run(pr_run | {"event": "workflow_dispatch"}, product)


def test_two_scenarios_are_never_evidence(monkeypatch):
    """A run with two of the eight operational scenarios is refused (#4127),
    and so is one without compose-core's two long steps (#4271).

    Only a pull request's run may be so short, and none is evidence, whatever
    its name. In any other run stewardship-compose fails
    (test_quality_paths.py's
    test_only_a_ready_pull_request_passes_with_two_scenarios and
    test_only_a_pull_request_decided_two_passes_without_the_long_steps), which
    fails Stewardship's evidence although every other job passed.
    """
    assert select([run(7, "same", event="pull_request")]) is None
    assert "stewardship-compose" in evidence.REQUIRED_JOBS["stewardship"]
    record = jobs_record(("stewardship-compose", "failure"))
    assert conclusion_of(monkeypatch, record)[0] == "failure"


def test_an_unreadable_newer_run_decides():
    """A newer full run whose commit cannot be read is not skipped.

    It might be a newer failure on the same tree, so it decides (callers
    refuse it); an older unreadable run behind a qualifying one does not.
    """
    chosen = evidence.select([run(4, "gone"), run(1, "same")], "tag", TREES.get)
    assert chosen == (run(4, "gone"), None)
    assert select([run(1, "same"), run(4, "gone")]) == (1, 0)


def test_the_newest_full_run_of_a_commit_decides():
    """A newer failed full run on the same commit withdraws an older success."""
    runs = [run(8, "same", conclusion="failure"), run(7, "same")]
    assert select(runs) == (8, 0)
    # A newer pending run decides too (the caller waits for it).
    runs = [run(9, "docs", status="in_progress", conclusion=""), run(7, "same")]
    assert select(runs) == (9, 2)
    # A newer affected run on the commit is ignored.
    runs = [run(10, "same", title="CI (jobs: affected)"), run(7, "same")]
    assert select(runs) == (7, 0)


def git(cwd, *args):
    """Run git quietly in cwd; return its stripped stdout."""
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    ).stdout.strip()


def checkout_with_remote(tmp_path):
    """A clone of an empty bare repository; the remote decides readability."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(work))
    return work


def test_differing_paths_lists_both_sides_of_a_rename(tmp_path):
    """A move out of docs/ shows its new, non-docs path; renames are off."""
    work = checkout_with_remote(tmp_path)
    (work / "docs").mkdir()
    (work / "docs" / "a.md").write_text("text\n" * 20)
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "one")
    base = git(work, "rev-parse", "HEAD")
    (work / "tools").mkdir()
    git(work, "mv", "docs/a.md", "tools/a.md")
    git(work, "commit", "-q", "-m", "two")
    git(work, "push", "-q", "origin", "main")
    paths = evidence.differing_paths(str(work), "origin", base, "HEAD")
    assert sorted(paths) == ["docs/a.md", "tools/a.md"]


def test_identical_tree_under_another_sha_has_no_differences(tmp_path):
    """A train head and main's merge of it: different commits, one tree."""
    work = checkout_with_remote(tmp_path)
    (work / "src.py").write_text("x = 1\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "train head")
    train = git(work, "rev-parse", "HEAD")
    git(work, "commit", "-q", "--allow-empty", "-m", "merge on main")
    main = git(work, "rev-parse", "HEAD")
    git(work, "push", "-q", "origin", "main")
    assert train != main
    assert evidence.differing_paths(str(work), "origin", train, main) == []


def test_an_unfetchable_commit_is_unreadable_and_logged(tmp_path, capsys):
    """A commit neither the checkout nor its remote holds reads as None."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(work))
    git(work, "commit", "-q", "--allow-empty", "-m", "one")
    git(work, "push", "-q", "origin", "main")
    missing = "1" * 40
    assert evidence.differing_paths(str(work), "origin", missing, "HEAD") is None
    assert f"cannot fetch {missing} from origin" in capsys.readouterr().err


def test_covers_applies_the_evidence_rule_to_two_local_commits(tmp_path, capsys):
    """covers asks select's tree rule alone, of commits the checkout holds (#2659).

    No remote is asked: merge-train.sh judges commits it has just fetched.
    """
    work = checkout_with_remote(tmp_path)
    base = commit_files(work, "base")
    tolerated = commit_files(
        work, "sync and docs", "src/parishkit/sync/a.py", "docs/guides/a.md"
    )
    untolerated = commit_files(work, "stewardship", "src/parishkit/stewardship/a.py")
    argv = ["covers", "--checkout", str(work), "--evidence", base]
    assert evidence.main([*argv, "--commit", base]) == 0
    assert capsys.readouterr().out == "0\n"
    assert evidence.main([*argv, "--commit", tolerated]) == 0
    assert capsys.readouterr().out == "2\n"
    assert evidence.main([*argv, "--commit", untolerated]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "src/parishkit/stewardship/a.py" in captured.err
    assert "src/parishkit/sync/a.py" not in captured.err
    # For Sync, Stewardship's own paths are the tolerated ones; for "all"
    # (a train landing on main), only docs-safe paths are.
    assert evidence.covers(str(work), tolerated, untolerated, "sync") == 1
    assert evidence.covers(str(work), base, tolerated, "all") is None
    # A commit git cannot read is no cover, and says why, with its own
    # status: a failed comparison is not a change the rule refuses.
    assert evidence.main([*argv, "--commit", "1" * 40]) == evidence.UNCOMPARED_STATUS
    assert "cannot compare" in capsys.readouterr().err
    with pytest.raises(RuntimeError):
        evidence.covers(str(work), base, "1" * 40)


def test_covers_exits_4_on_any_unexpected_exception(monkeypatch, capsys):
    """A traceback must not exit 1, which merge-train reads as a tree change."""

    def boom(*args, **kwargs):
        raise ValueError("unexpected")

    monkeypatch.setattr(evidence, "covers", boom)
    argv = ["covers", "--checkout", ".", "--evidence", "a", "--commit", "b"]
    assert evidence.main(argv) == evidence.UNCOMPARED_STATUS
    assert "cannot compare" in capsys.readouterr().err


def test_a_call_past_its_limit_is_logged_and_raised(capsys):
    """A timeout kills the call's process group and says what, limit, elapsed."""
    with pytest.raises(evidence.TimedOut):
        evidence.limited("a slow call", 1, ["sh", "-c", "sleep 30 & sleep 30"])
    err = capsys.readouterr().err
    assert "timed out: a slow call (limit 1 s, elapsed 1 s)" in err


def test_select_exits_3_on_a_timeout(monkeypatch):
    """The command-line exit status for a timeout is 3, as lib.sh's."""

    def slow(*_args):
        raise evidence.TimedOut("gh run list")

    monkeypatch.setattr(evidence, "list_runs", slow)
    assert evidence.main(["select", "--repo", "o/r", "--commit", "abc"]) == 3


def test_fast_tests_are_what_each_products_ci_job_runs(monkeypatch):
    """FAST_TESTS["sync"] is ci.yml's sync-tests command (#2208), with the
    paths that job's `tests` collects under Sync's settings named (#2743)."""
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    (run,) = [
        step["run"]
        for step in workflow["jobs"]["sync-tests"]["steps"]
        if step.get("name") == "Sync tests"
    ]
    # Two lanes run it (#4553), the second with the whole of `tests` but the
    # first's paths (tests/test_ci_affected.py): together, all of `tests`.
    (line,) = [line for line in run.splitlines() if "python -m pytest" in line]
    command = line[line.index("python -m pytest") : line.index(" 2>&1")].split()
    assert command[3:6] == ['"$@"', "--basetemp", '"${RUNNER_TEMP:?}/sync-tests-$name"']
    command[3:6] = ["tests"]
    assert command[:3] == ["python", "-m", "pytest"]
    settings = f"--ds={evidence.PRODUCT_SETTINGS['sync']}"
    assert settings in command
    ci = [arg for arg in command[3:] if arg != settings]
    fast = list(evidence.FAST_TESTS["sync"])

    def split(args):
        """(paths, options): the arguments that name a path in the checkout,
        then the rest, each in order."""
        paths = [arg for arg in args if (ROOT / arg).exists()]
        return paths, [arg for arg in args if arg not in paths]

    ci_paths, ci_options = split(ci)
    fast_paths, fast_options = split(fast)
    # The same options in the same order; only --ds may sit elsewhere.
    assert fast_options == ci_options
    # CI names `tests`, which tests/conftest.py limits under Sync's settings
    # to tests/sync, tests/hosttools and SYNC_SHARED_TESTS; the re-check
    # names exactly those, so it runs nothing else.
    assert ci_paths == ["tests"]
    conftest_spec = importlib.util.spec_from_file_location(
        "release_evidence_conftest", ROOT / "tests" / "conftest.py"
    )
    conftest = importlib.util.module_from_spec(conftest_spec)
    conftest_spec.loader.exec_module(conftest)
    assert fast_paths == [
        path.relative_to(ROOT).as_posix()
        for path in (
            conftest.SYNC_TESTS,
            conftest.HOSTTOOLS_TESTS,
            *conftest.SYNC_SHARED_TESTS,
        )
    ]
    # And those are the only entries of tests/ that the conftest's collection
    # limit lets into a Sync run, so a widened limit cannot drift either.
    monkeypatch.setenv("DJANGO_SETTINGS_MODULE", evidence.PRODUCT_SETTINGS["sync"])
    collected = sorted(
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "tests").iterdir()
        if conftest.elsewhere(path) is None
    )
    assert collected == sorted(fast_paths)
    # Every listed product's settings module exists.
    for settings in evidence.PRODUCT_SETTINGS.values():
        assert (ROOT / "src" / (settings.replace(".", "/") + ".py")).is_file()
    (boundary,) = [args for args in evidence.RECHECK if args[0] == "pytest"]
    assert "tests/test_import_boundary.py" in boundary
    assert (ROOT / "tests/test_import_boundary.py").is_file()


@pytest.mark.parametrize(
    ("paths", "others"),
    [
        ([], []),
        (["docs/guides/x.md", "README.md"], []),
        (["src/parishkit/sync/x.py", "tests/sync/test_x.py"], ["sync"]),
        (["src/parishkit/stewardship/x.py"], []),
        # Statements' own workflow tests its changes (#3413).
        (["src/parishkit/statements/x.py", "tests/statements/test_x.py"], []),
        (["src/parishkit/statements/x.py", "src/parishkit/sync/x.py"], ["sync"]),
    ],
)
def test_changed_products_names_only_other_products_own_paths(paths, others):
    """Only paths select may ignore as another product's own count (#2208)."""
    assert evidence.changed_products("stewardship", paths) == others


def test_recheck_commands_run_ruff_the_boundary_and_the_fast_tests():
    """The re-check is ruff, the import-boundary test, then each product's tests.

    Only the other product's fast tests are owned by it (they warn); the
    rest block a release (#2208).
    """
    commands = evidence.recheck_commands("stewardship", ["sync"], "py")
    assert [owner for *_, owner in commands] == [None, None, None, "sync"]
    assert [argv for _, argv, _ in commands] == [
        ["py", "-m", "ruff", "check", "."],
        ["py", "-m", "ruff", "format", "--check", "."],
        [
            "py",
            "-m",
            "pytest",
            "tests/test_import_boundary.py",
            "-p",
            "no:cacheprovider",
            "-q",
            "--ds=parishkit.stewardship.settings.test",
        ],
        [
            "py",
            "-m",
            "pytest",
            *evidence.FAST_TESTS["sync"],
            "--ds=parishkit.sync.settings.test",
        ],
    ]
    assert commands[0][0] == "ruff check ."
    # A product with no fast tests fails closed (a Sync release, #2209).
    with pytest.raises(RuntimeError, match="no fast tests are defined for stewardship"):
        evidence.recheck_commands("sync", ["stewardship"], "py")


def run_recheck(
    monkeypatch,
    paths,
    failing=(),
    trees=("t1", "t1"),
    dirty="",
    ran=None,
    envs=None,
    product="stewardship",
):
    """Run recheck with faked git and commands; return (result, commands run).

    It runs as if isolated (#2839) unless the test has replaced
    evidence.isolated itself; ran and envs, when given, collect each check's
    command and environment.
    """
    ran = [] if ran is None else ran
    envs = [] if envs is None else envs

    def fake(what, limit, command, cwd=None, stream=False, env=None):
        if command[3:] == ["status", "--porcelain"]:
            return subprocess.CompletedProcess(command, 0, dirty, "")
        if command[:2] == ["git", "-C"]:
            assert command[3:] == ["rev-parse", "HEAD^{tree}", "T^{tree}"]
            return subprocess.CompletedProcess(command, 0, "\n".join(trees), "")
        # Checks run in the checkout, each limited, their output streamed.
        assert cwd == "checkout" and limit == evidence.RECHECK_SECONDS and stream
        ran.append(command)
        envs.append(env)
        status = 1 if what in failing else 0
        return subprocess.CompletedProcess(command, status, None, None)

    if evidence.isolated is REAL_ISOLATED:
        monkeypatch.setattr(evidence, "isolated", lambda *args: True)
    monkeypatch.setattr(evidence, "limited", fake)
    monkeypatch.setattr(evidence, "differing_paths", lambda *args: paths)
    # Covered by its own tests below.
    monkeypatch.setattr(evidence, "require_pinned_ruff", lambda *args: None)
    result = evidence.recheck("checkout", "origin", "C", "T", product, "py")
    return result, ran


@pytest.mark.parametrize(
    ("pin", "answer", "status", "message"),
    [
        ("ruff==0.16.6 \\\n", "ruff 0.16.6\n", 0, None),
        (
            "ruff==0.16.6\n",
            "ruff 0.16.5\n",
            0,
            "has ruff 0.16.5, but T pins ruff==0.16.6",
        ),
        ("ruff==0.16.6\n", "", 1, "has ruff (none), but T pins ruff==0.16.6"),
        ("django==5\n", "ruff 0.16.6\n", 0, "no pin in requirements/dev.txt"),
        (None, "ruff 0.16.6\n", 0, "no pin in requirements/dev.txt"),
    ],
)
def test_recheck_requires_the_trees_pinned_ruff(tmp_path, pin, answer, status, message):
    """The re-check's ruff must be the one validate installed for that tree.

    Another version may format the same tree differently.
    """
    (tmp_path / "requirements.txt").write_text("-c requirements/dev.txt\n")
    if pin is not None:
        (tmp_path / "requirements").mkdir()
        (tmp_path / "requirements" / "dev.txt").write_text(pin)
    asked = []

    def run(what, limit, command):
        asked.append(command)
        return subprocess.CompletedProcess(command, status, answer, "")

    if message is None:
        evidence.require_pinned_ruff(str(tmp_path), "T", "py", run)
    else:
        with pytest.raises(RuntimeError, match=re.escape(message)) as refused:
            evidence.require_pinned_ruff(str(tmp_path), "T", "py", run)
        assert "reinstall requirements" in str(refused.value)
    assert asked == [["py", "-m", "ruff", "--version"]]


@pytest.mark.parametrize(
    ("files", "message"),
    [
        # Two pins: which one validate installed cannot be known.
        (
            {
                "requirements.txt": "-c requirements/dev.txt\n",
                "requirements/dev.txt": "ruff==0.16.6\nruff==0.16.5\n",
            },
            "pins ruff==(2 pins in requirements/dev.txt)",
        ),
        # requirements.txt's constraint names the lock, whichever it is.
        (
            {
                "requirements.txt": "-c requirements/stewardship.txt\n-e .[dev]\n",
                "requirements/stewardship.txt": "ruff==0.16.6\n",
                "requirements/dev.txt": "ruff==0.16.5\n",
            },
            None,
        ),
        (
            {
                "requirements.txt": "-c requirements/dev.txt\n-e .[dev]\n",
                "requirements/stewardship.txt": "ruff==0.16.6\n",
                "requirements/dev.txt": "ruff==0.16.5\n",
            },
            "T pins ruff==0.16.5",
        ),
        (
            {"requirements.txt": "-c requirements/other.txt\n"},
            "pins ruff==(no pin in requirements/other.txt)",
        ),
        # No requirements.txt: refused, never guessed.
        (
            {"requirements/dev.txt": "ruff==0.16.6\n"},
            "cannot read requirements.txt",
        ),
    ],
)
def test_recheck_reads_ruff_from_the_trees_constraint_lock(tmp_path, files, message):
    """The pin comes from the lock requirements.txt constrains CI to, and
    must be the only one there."""
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)

    def run(what, limit, command):
        return subprocess.CompletedProcess(command, 0, "ruff 0.16.6\n", "")

    if message is None:
        evidence.require_pinned_ruff(str(tmp_path), "T", "py", run)
    else:
        with pytest.raises(RuntimeError, match=re.escape(message)):
            evidence.require_pinned_ruff(str(tmp_path), "T", "py", run)


@pytest.mark.parametrize(
    ("text", "lock"),
    [
        ("# CI's lock\n-c requirements/dev.txt\n-e .[dev]\n", "requirements/dev.txt"),
        ("--constraint requirements/dev.txt\n", "requirements/dev.txt"),
        ("--constraint=requirements/dev.txt\n", "requirements/dev.txt"),
        ("-c=requirements/dev.txt\n", "requirements/dev.txt"),
        ("-c\trequirements/dev.txt\n", "requirements/dev.txt"),
        ("-c requirements/dev.txt  # the dev lock\n", "requirements/dev.txt"),
        ("-c requirements/dev.txt\n-c requirements/stewardship.txt\n", None),
        ("-c requirements/dev.txt\n--constraint other.txt\n", None),
        ("-c\n", None),
        ("-c \n", None),
        ("--constraint=\n", None),
        ("-c # no path\n", None),
        ("-c two words.txt\n", None),
        ("-e .[dev]\n", None),
    ],
)
def test_ruff_lock_needs_exactly_one_constraint(tmp_path, text, lock):
    """Every spelling of one constraint is read; none, two or an empty or
    unreadable path is refused with a RuntimeError, never a fallback."""
    (tmp_path / "requirements.txt").write_text(text)
    if lock is not None:
        assert evidence.ruff_lock(str(tmp_path)) == lock
    else:
        with pytest.raises(RuntimeError, match="exactly one constraint lock"):
            evidence.ruff_lock(str(tmp_path))


def test_the_repositorys_ruff_pin_is_readable():
    """The lock requirements.txt names holds the one ruff pin recheck reads."""
    assert evidence.ruff_lock(ROOT) == "requirements/dev.txt"
    text = (ROOT / "requirements/dev.txt").read_text()
    assert len(re.findall(r"^ruff==[0-9][0-9.]*", text, re.MULTILINE)) == 1


def test_recheck_runs_nothing_without_another_products_paths(monkeypatch):
    """Docs-safe differences alone run no re-check."""
    result, ran = run_recheck(monkeypatch, ["docs/guides/x.md"])
    assert result == ([], []) and ran == []


def test_recheck_runs_every_check_for_a_sync_change(monkeypatch):
    """A Sync path runs every check in the checkout and names what ran."""
    result, ran = run_recheck(
        monkeypatch, ["docs/guides/x.md", "src/parishkit/sync/a.py"]
    )
    assert len(ran) == 4
    assert result == (
        [what for what, *_ in evidence.recheck_commands("stewardship", ["sync"], "py")],
        [],
    )


@pytest.mark.parametrize("product", ["stewardship", "sync"])
def test_recheck_runs_the_whole_tree_checks_for_a_statements_change(
    monkeypatch, product
):
    """Statements has no fast tests (#3413), but ruff and the import-boundary
    test read its files, so its change alone runs them, and needs no
    isolation."""
    monkeypatch.setattr(evidence, "isolated", lambda *args: False)
    result, ran = run_recheck(
        monkeypatch, ["src/parishkit/statements/pdf.py"], product=product
    )
    expected = [what for what, *_ in evidence.recheck_commands(product, [], "py")]
    assert len(ran) == len(evidence.RECHECK) == 3
    assert result == (expected, [])


def test_recheck_only_warns_when_another_products_fast_tests_fail(monkeypatch):
    """A red Sync suite never refuses a Stewardship release (#2208).

    Every check still runs; recheck names Sync as failed, and the warning
    says whose code may be broken.
    """
    sync = next(
        what
        for what, _, owner in evidence.recheck_commands("stewardship", ["sync"], "py")
        if owner == "sync"
    )
    ran, failed = run_recheck(monkeypatch, ["src/parishkit/sync/a.py"], (sync,))[0]
    assert len(ran) == 4 and failed == ["sync"]
    assert evidence.fast_tests_warning(failed) == (
        "Sync's fast tests failed on this tag; its code in parishkit.sync, "
        "which this release does not ship, may be broken"
    )
    assert evidence.fast_tests_warning([]) == ""


@pytest.mark.parametrize(
    ("paths", "failing", "trees", "message"),
    [
        (
            ["src/parishkit/sync/a.py"],
            ("ruff format --check .",),
            ("t1", "t1"),
            "re-check failed",
        ),
        (None, (), ("t1", "t1"), "cannot compare C with T"),
        (["src/parishkit/sync/a.py"], (), ("t1", "t2"), "does not hold T's tree"),
        (
            ["src/parishkit/sync/a.py", "src/parishkit/stewardship/b.py"],
            (),
            ("t1", "t1"),
            "C is no stewardship evidence for T: src/parishkit/stewardship/b.py",
        ),
        (["tools/ci/affected.py"], (), ("t1", "t1"), "no stewardship evidence"),
        (
            ["src/parishkit/sync/a.py"],
            ("ruff check .",),
            ("t1", "t1"),
            "re-check failed on T: ruff check .",
        ),
        (
            ["src/parishkit/sync/a.py"],
            (
                "pytest tests/test_import_boundary.py -p no:cacheprovider -q "
                "--ds=parishkit.stewardship.settings.test",
            ),
            ("t1", "t1"),
            "re-check failed on T: pytest tests/test_import_boundary.py",
        ),
    ],
)
def test_recheck_refuses(monkeypatch, paths, failing, trees, message):
    """A failed ruff or boundary check, an unreadable diff or a different
    checkout refuses."""
    with pytest.raises(RuntimeError, match=message):
        run_recheck(monkeypatch, paths, failing, trees)


def test_recheck_refuses_a_dirty_checkout(monkeypatch):
    """Uncommitted or untracked files would be checked in the tag's place."""
    with pytest.raises(RuntimeError, match="uncommitted or untracked files"):
        run_recheck(monkeypatch, ["src/parishkit/sync/a.py"], dirty="?? x.py\n")


# The real predicate, kept before any test replaces it.
REAL_ISOLATED = evidence.isolated


def load_root_conftest():
    """tests/conftest.py as a module, for its ContainerOnlyGate."""
    spec = importlib.util.spec_from_file_location(
        "release_evidence_root_conftest", ROOT / "tests" / "conftest.py"
    )
    conftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conftest)
    return conftest


def test_isolated_is_the_container_only_gates_predicate():
    """recheck's isolated() answers as ContainerOnlyGate.isolated() (#2839).

    release_evidence.py cannot import that conftest, so it repeats the
    predicate; this keeps the two in step.
    """
    gate = load_root_conftest().ContainerOnlyGate
    assert gate.VARIABLE == evidence.CONTAINER_VARIABLE
    for platform in ("linux", "darwin", "win32"):
        for value in (None, "1", "0", "true", "", " 1"):
            environ = {} if value is None else {gate.VARIABLE: value}
            assert REAL_ISOLATED(platform, environ) == (
                gate(platform, environ).isolated()
            ), (platform, value)
    assert REAL_ISOLATED("linux", {gate.VARIABLE: "1"})


@pytest.mark.parametrize(
    ("platform", "environ", "refused"),
    [
        ("darwin", {"PARISHKIT_CONTAINER_TESTS": "1"}, True),
        ("darwin", {}, True),
        ("linux", {}, True),
        ("linux", {"PARISHKIT_CONTAINER_TESTS": "true"}, True),
        ("linux", {"PARISHKIT_CONTAINER_TESTS": "1"}, False),
    ],
)
def test_recheck_runs_sync_fast_tests_only_isolated(
    monkeypatch, platform, environ, refused
):
    """Sync's fast tests run only on Linux with PARISHKIT_CONTAINER_TESTS=1.

    Anywhere else (a releaser's Mac) the re-check refuses before running any
    check, saying how to release instead (#2839).
    """
    monkeypatch.setattr(
        evidence, "isolated", lambda *args: REAL_ISOLATED(platform, environ)
    )
    ran = []
    paths = ["src/parishkit/sync/a.py"]
    if refused:

        def no_ruff_probe(*_args):
            """The refusal comes before the ruff version probe too."""
            pytest.fail("the ruff probe ran before the refusal")

        monkeypatch.setattr(evidence, "require_pinned_ruff", no_ruff_probe)
        with pytest.raises(RuntimeError) as raised:
            run_recheck(monkeypatch, paths, ran=ran)
        message = str(raised.value)
        assert "only on Linux with PARISHKIT_CONTAINER_TESTS=1" in message
        assert "release a commit whose own full CI run is the evidence" in message
        assert "dispatch a full run" in message
        assert ran == []
    else:
        run_recheck(monkeypatch, paths, ran=ran)
        assert len(ran) == len(evidence.RECHECK) + 1
        assert "--ds=parishkit.sync.settings.test" in ran[-1]


def test_recheck_without_sync_paths_never_asks_for_isolation(monkeypatch):
    """Docs-safe differences run no re-check, so nothing is refused."""
    monkeypatch.setattr(evidence, "isolated", lambda *args: False)
    assert run_recheck(monkeypatch, ["docs/guides/x.md"]) == (([], []), [])


LEAKS = {
    "PARISHKIT_RUN_SYNC_IMAGE_TESTS": "1",
    "PARISHKIT_RUN_SYNC_BROWSER_TESTS": "1",
    "PARISHKIT_SYNC_BROWSER_ENGINES": "webkit",
    "SYNC_IMAGE": "registry.invalid/sync@sha256:" + "0" * 64,
    "SYNC_IMAGE_RUNTIME": "docker",
    "GITHUB_ACTIONS": "true",
    "PYTEST_ADDOPTS": "--co",
    "PYTEST_PLUGINS": "evil",
    "DJANGO_SETTINGS_MODULE": "parishkit.stewardship.settings.production",
    "VIRTUAL_ENV": "/venv",
}
KEPT = {
    "PATH": "/venv/bin:/usr/bin:/bin",
    "HOME": "/home/releaser",
    "TMPDIR": "/tmp/r",
    "PYTHONPATH": "/tree/src",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "LC_CTYPE": "C.UTF-8",
}


@pytest.mark.parametrize(
    ("platform", "container", "kept"),
    [
        ("darwin", "1", KEPT),
        ("linux", None, KEPT),
        ("linux", "1", {**KEPT, "PARISHKIT_CONTAINER_TESTS": "1"}),
    ],
)
def test_child_env_keeps_only_what_the_checks_need(platform, container, kept):
    """The re-check's environment drops everything but CHILD_VARIABLES and
    LC_*; PARISHKIT_CONTAINER_TESTS survives only where isolated (#2839)."""
    environ = {**KEPT, **LEAKS}
    if container is not None:
        environ["PARISHKIT_CONTAINER_TESTS"] = container
    assert evidence.child_env(environ, platform) == kept


def test_every_fast_test_product_runs_only_isolated(monkeypatch):
    """Every FAST_TESTS product is refused off isolation, not just Sync, so a
    product added later cannot run on a releaser's Mac by default."""
    monkeypatch.setattr(evidence, "isolated", lambda *args: False)
    for product in evidence.FAST_TESTS:
        with pytest.raises(RuntimeError, match=f"would run {product}'s fast tests"):
            evidence.require_isolation([product], "T")
    evidence.require_isolation([], "T")


def test_recheck_runs_every_check_in_the_scrubbed_environment(monkeypatch):
    """Each check gets child_env(), never this process's environment (#2839)."""
    for name, value in {**LEAKS, **KEPT}.items():
        monkeypatch.setenv(name, value)
    envs = []
    run_recheck(monkeypatch, ["src/parishkit/sync/a.py"], envs=envs)
    assert len(envs) == len(evidence.RECHECK) + 1
    for env in envs:
        assert env == evidence.child_env()
        assert not set(LEAKS) & set(env)
        assert {name: env[name] for name in KEPT} == KEPT


def test_rechecks_ruff_is_validates_ruff():
    """RECHECK's ruff commands are exactly ci.yml's validate ruff steps."""
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    runs = [step.get("run", "") for step in workflow["jobs"]["validate"]["steps"]]
    ruff = [args for args in evidence.RECHECK if args[0] == "ruff"]
    assert len(ruff) == 2
    for args in ruff:
        assert f"python -m {' '.join(args)}" in runs, args


# The real retry pause, read at import: the autouse no_probe_pause fixture
# sets it to 0 in every test.
REAL_PROBE_RETRY_SECONDS = evidence.PROBE_RETRY_SECONDS


def test_recheck_worst_case_fits_inside_the_steps_limit(monkeypatch, tmp_path):
    """Every inner limit fires before release.yml's step.

    Drive recheck down its slowest path (every probe hung and GitHub's API
    asked, the evidence commit's own fetch hung once, every check run) and
    add up the limits it asks for:
    that is the longest recheck can take before an inner limit names the
    hung call. It must fit inside the step's timeout-minutes.
    """
    import yaml

    budget = []
    probes, fetches = [], []
    (tmp_path / "requirements.txt").write_text("-c requirements/dev.txt\n")
    (tmp_path / "requirements").mkdir()
    (tmp_path / "requirements" / "dev.txt").write_text("ruff==1.0\n")

    def fake(what, limit, command, cwd=None, stream=False, env=None):
        budget.append(limit)
        args = command[3:] if command[:2] == ["git", "-C"] else command
        if args[:2] == ["rev-parse", "HEAD^{tree}"]:
            return subprocess.CompletedProcess(command, 0, "t\nt", "")
        if command[1:] == ["-m", "ruff", "--version"]:
            return subprocess.CompletedProcess(command, 0, "ruff 1.0\n", "")
        if args[:1] == ["fetch"] and "--filter=tree:0" in args:
            probes.append(command)
            raise evidence.TimedOut(what)
        if args[:1] == ["fetch"]:
            fetches.append(command)
            if len(fetches) == 1:
                raise evidence.TimedOut(what)
        if args[:2] == ["remote", "get-url"]:
            return subprocess.CompletedProcess(command, 0, f"{GITHUB}\n", "")
        if command[0] == "gh":
            return subprocess.CompletedProcess(command, 0, "C\n", "")
        if args[:1] == ["cat-file"]:
            return subprocess.CompletedProcess(command, 1, "", "")
        if args[:1] == ["diff-tree"]:
            return subprocess.CompletedProcess(
                command, 0, "src/parishkit/sync/a.py\0", ""
            )
        return subprocess.CompletedProcess(command, 0, "", "")

    sleeps = []
    monkeypatch.setattr(evidence, "PROBE_RETRY_SECONDS", REAL_PROBE_RETRY_SECONDS)
    monkeypatch.setattr(evidence, "limited", fake)
    monkeypatch.setattr(evidence.time, "sleep", sleeps.append)
    monkeypatch.setattr(evidence, "isolated", lambda *args: True)
    ran, _ = evidence.recheck(str(tmp_path), "origin", "C", "T", "stewardship", "py")
    assert len(probes) == evidence.PROBE_ATTEMPTS
    checks = len(evidence.RECHECK) + 1
    assert len(ran) == checks
    assert budget.count(evidence.RECHECK_SECONDS) == checks
    assert budget.count(evidence.GH_SECONDS) == 1
    assert len(fetches) == evidence.PROBE_ATTEMPTS
    assert sleeps == [REAL_PROBE_RETRY_SECONDS] * 2 * (evidence.PROBE_ATTEMPTS - 1)
    assert REAL_PROBE_RETRY_SECONDS > 0
    # One call can pass its limit, and its stop adds the grace and the reap.
    worst = sum(budget) + sum(sleeps) + evidence.GRACE_SECONDS + evidence.REAP_SECONDS
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    (step,) = [
        step
        for step in release["jobs"]["validate"]["steps"]
        if step.get("id") == "recheck"
    ]
    assert worst < step["timeout-minutes"] * 60


def test_the_shell_grace_outlasts_the_tools_own_stop():
    """lib.sh gives an ops_job call (release_evidence.py, ci-watch.sh) a
    grace longer than this tool's stop of its command (TERM, the grace,
    KILL, the reap) and than a nested script's own grace, so the inner stop
    ends before the outer KILL could leave its command running (PS-R-013)."""
    import re

    lib = (ROOT / "tools/stewardship-ops/lib.sh").read_text()

    def setting(name):
        """A lib.sh setting's whole-number value."""
        return int(re.search(rf"^{name}=(\d+)$", lib, re.M).group(1))

    nested = setting("OPS_NESTED_GRACE_SECONDS")
    assert nested > evidence.GRACE_SECONDS + evidence.REAP_SECONDS
    assert nested > setting("OPS_GRACE_SECONDS")
    assert "local status=0 OPS_GRACE_SECONDS=$OPS_NESTED_GRACE_SECONDS" in lib


def test_limited_kills_a_streamed_command_past_its_limit(capfd):
    """A streamed check past its limit is killed, logged and raised.

    Its output went straight to stderr, so the timeout must not wait on
    pipes it never made; the partial output stays visible.
    """
    import time

    start = time.monotonic()
    with pytest.raises(evidence.TimedOut, match=r"slow \(limit 1 s, elapsed \d+ s\)"):
        evidence.limited(
            "slow",
            1,
            [
                sys.executable,
                "-c",
                "print('partial', flush=True); import time; time.sleep(60)",
            ],
            stream=True,
        )
    assert time.monotonic() - start < 30
    err = capfd.readouterr().err
    assert "partial" in err and "timed out: slow (limit 1 s" in err


def test_limited_streams_a_commands_output(capfd):
    """A streamed command's output reaches stderr as it runs, not the result."""
    result = evidence.limited(
        "echo", 30, [sys.executable, "-c", "print('progress')"], stream=True
    )
    assert result.returncode == 0 and result.stdout is None
    captured = capfd.readouterr()
    assert "progress" in captured.err and "progress" not in captured.out


def wait_gone(pid, deadline):
    """Wait until process pid no longer exists, failing past deadline."""
    import time

    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        assert time.monotonic() < deadline, f"command {pid} survived"
        time.sleep(0.05)


def require_runnable_stand_ins(directory):
    """Skip unless a stand-in program written to directory can run.

    The Compose test container mounts /tmp noexec (as test_ops_scripts and
    test_local_script note), so a stand-in there cannot run; the other CI
    jobs still run these tests.
    """
    probe = directory / "probe"
    probe.write_text("#!/bin/sh\nexit 0\n")
    probe.chmod(0o755)
    try:
        subprocess.run([str(probe)], check=True)
    except PermissionError:
        pytest.skip("the temporary directory cannot run stand-in programs")


@pytest.mark.parametrize("signum", ["SIGHUP", "SIGTERM", "SIGINT"])
def test_a_stopped_script_kills_the_command_it_runs(tmp_path, signum):
    """SIGHUP, SIGTERM or SIGINT to the script stops the command limited() runs.

    PS-R-016. limited() runs each command in its own session, which no such
    signal reaches; release.sh's ops_limited TERMs this process, and a
    re-check's check must not outlive it (or the worktree it runs in). This
    runs the real entry point: recheck's first git call is a stand-in that
    sleeps.
    """
    import signal
    import time

    number = getattr(signal, signum)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    require_runnable_stand_ins(bin_dir)
    pidfile = tmp_path / "git.pid"
    git = bin_dir / "git"
    git.write_text(
        "#!/bin/sh\n"
        f'echo $$ >"{pidfile}.tmp"\n'
        f'mv "{pidfile}.tmp" "{pidfile}"\n'
        "exec sleep 60\n"
    )
    git.chmod(0o755)
    # -B: loading the module must not leave a __pycache__ in tools/.
    script = subprocess.Popen(
        [
            sys.executable,
            "-B",
            SPEC.origin,
            "recheck",
            "--evidence",
            "a" * 40,
            "--commit",
            "b" * 40,
            "--checkout",
            str(tmp_path),
        ],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 30
    while not pidfile.exists():
        if script.poll() is not None:
            # It ended before running the stand-in: say how, not "1 is None".
            pytest.fail(f"recheck exited {script.returncode}: {script.stderr.read()}")
        assert time.monotonic() < deadline, "the stand-in git never started"
        time.sleep(0.05)
    pid = int(pidfile.read_text())
    script.send_signal(number)
    _, err = script.communicate(timeout=30)
    assert script.returncode == 128 + number, err
    assert "stopped the running command" in err
    wait_gone(pid, deadline)


# A process group number above every system's PID limit, so no real
# process has it (PS-R-017).
FAKE_PID = 2**30 + 7


class FakeProcess:
    """A Popen stand-in for the stop tests: nothing real is started.

    ``ends_at`` is the fake clock time at which the leader ends (None:
    never, as a command that ignores TERM); ``reaps`` is whether wait()
    can reap it after KILL.
    """

    def __init__(self, clock, ends_at=None, reaps=True):
        self.pid = FAKE_PID
        self.returncode = None
        self.stdout = self.stderr = None
        self.clock = clock
        self.ends_at = ends_at
        self.reaps = reaps
        self.waits = []

    def ended(self):
        """Whether the fake leader has ended by now on the fake clock."""
        return self.ends_at is not None and self.clock.now >= self.ends_at

    def poll(self):
        """Popen.poll for a platform without os.waitid: the fake's state."""
        return self.returncode

    def wait(self, timeout=None):
        """Reap, as Popen.wait does, unless this fake never ends."""
        self.waits.append((self.clock.now, timeout))
        if not self.reaps:
            raise subprocess.TimeoutExpired("fake", timeout)
        self.returncode = -9
        return self.returncode


class FakeClock:
    """time.monotonic and time.sleep for the stop tests."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        """The fake time."""
        return self.now

    def sleep(self, seconds):
        """Advance the fake time instead of sleeping."""
        self.now += seconds


@pytest.fixture
def stubbed(monkeypatch):
    """Stub every kill path and process start for the stop tests (PS-R-017).

    os.killpg records (time, group, signal); os.kill and Popen fail the test;
    the clock is fake; leader_ended reads the fake process, unless a test
    replaces it. Returns (clock, sent).
    """
    import signal

    clock = FakeClock()
    sent = []

    def killpg(pgid, signum):
        """Record a group signal; refuse any group the test did not fake."""
        assert pgid == FAKE_PID, f"refused: killpg({pgid}, {signum})"
        sent.append((clock.now, pgid, signal.Signals(signum).name))

    def refuse(*args, **kwargs):
        """Fail the test: nothing real may be signalled or started here."""
        pytest.fail(f"a real signal or process start: {args!r}")

    monkeypatch.setattr(evidence.os, "killpg", killpg)
    monkeypatch.setattr(evidence.os, "kill", refuse)
    monkeypatch.setattr(evidence.subprocess, "Popen", refuse)
    monkeypatch.setattr(evidence.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(evidence.time, "sleep", clock.sleep)
    monkeypatch.setattr(evidence, "leader_ended", lambda process: process.ended())
    monkeypatch.setattr(evidence, "PENDING", None)
    monkeypatch.setattr(evidence, "STARTING", False)
    monkeypatch.setattr(evidence, "STOPPING", False)
    return clock, sent


def test_stop_sends_kill_only_after_the_grace(stubbed):
    """A command that ignores TERM gets KILL after the grace, then is reaped.

    PS-R-013, PS-R-015: TERM to the group, GRACE_SECONDS, KILL to the
    group, then a reap bounded at REAP_SECONDS.
    """
    clock, sent = stubbed
    start = clock.now
    process = FakeProcess(clock)
    assert evidence.stop_group(process, "a call") is True
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]
    (term_at, _, _), (kill_at, _, _) = sent
    assert term_at == start
    assert kill_at >= start + evidence.GRACE_SECONDS
    assert kill_at < start + evidence.GRACE_SECONDS + 1
    assert process.waits == [(kill_at, evidence.REAP_SECONDS)]
    assert evidence.STOPPING is False


def test_stop_kills_the_group_when_the_leader_ends_on_term(stubbed):
    """A leader that ends on TERM cuts the grace short; KILL still goes to
    its group before the reap, for a member that ignored TERM (PS-R-013)."""
    clock, sent = stubbed
    process = FakeProcess(clock, ends_at=clock.now)
    assert evidence.stop_group(process, "a call") is True
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]
    assert sent[1][0] - sent[0][0] < 1
    assert len(process.waits) == 1


def test_stop_sends_nothing_to_a_reaped_command(stubbed):
    """Once Popen has reaped the leader, nothing goes to its group (PS-R-009)."""
    clock, sent = stubbed
    process = FakeProcess(clock)
    process.returncode = 0
    assert evidence.stop_group(process, "a call") is True
    assert sent == [] and process.waits == []


def test_stop_sends_nothing_when_the_leader_was_reaped_unseen(stubbed, monkeypatch):
    """A leader reaped before Popen set returncode (a signal between its
    wait and that) gets no signal: waitid says it is gone (PS-R-009)."""
    clock, sent = stubbed

    def gone(_process):
        raise ChildProcessError(10, "No child processes")

    monkeypatch.setattr(evidence, "leader_ended", gone)
    err = []
    monkeypatch.setattr(evidence, "note", err.append)
    assert evidence.stop_group(FakeProcess(clock), "a call") is False
    assert sent == []
    assert "reaped before it could be stopped" in err[0]


def test_stop_reports_a_group_that_will_not_end(stubbed, monkeypatch):
    """A leader still there REAP_SECONDS after KILL is left unreaped and
    reported; it is never signalled again (PS-R-015)."""
    clock, sent = stubbed
    err = []
    monkeypatch.setattr(evidence, "note", err.append)
    process = FakeProcess(clock, reaps=False)
    assert evidence.stop_group(process, "git fetch") is False
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]
    assert process.returncode is None
    assert "git fetch: its process group did not end 5 s after KILL" in err[0]


@pytest.mark.parametrize(
    "pid", [0, 1, -1, "own pid", "own group"], ids=lambda value: str(value)
)
def test_signal_group_refuses_forbidden_groups(stubbed, pid):
    """No signal to group 1 or less, this process's PID or its group
    (PS-R-008); the recording killpg would fail the test if one were sent."""
    clock, sent = stubbed
    process = FakeProcess(clock)
    process.pid = {"own pid": os.getpid(), "own group": os.getpgrp()}.get(pid, pid)
    assert evidence.signal_group(process, 15) is False
    assert sent == []


def limited_with(monkeypatch, clock, communicate):
    """Make the real limited() start a FakeProcess whose communicate() is
    given; returns the fake process and the stop_group calls, in order."""
    process = FakeProcess(clock)
    process.communicate = lambda timeout=None: communicate(process, timeout)
    stops = []
    real_stop_group = evidence.stop_group

    def recording_stop_group(proc, what, unreaped=False):
        """Note the call, then run the real stop over the stubs."""
        stops.append(what)
        return real_stop_group(proc, what, unreaped=unreaped)

    monkeypatch.setattr(evidence.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(evidence, "stop_group", recording_stop_group)
    return process, stops


def test_a_timeout_is_recorded_before_the_stop(stubbed, monkeypatch):
    """Past its limit the call is logged (what, limit, elapsed) and named to
    the operator script first, then its group is stopped TERM, grace, KILL,
    and TimedOut is raised (PS-R-014, PS-R-013)."""
    clock, sent = stubbed
    order = []
    monkeypatch.setattr(evidence, "log", order.append)
    monkeypatch.setattr(evidence, "name_stopped", lambda _: order.append(len(sent)))

    def hangs(process, timeout):
        clock.now += timeout
        raise subprocess.TimeoutExpired("git", timeout)

    process, stops = limited_with(monkeypatch, clock, hangs)
    with pytest.raises(evidence.TimedOut, match=r"git fetch \(limit 60 s"):
        evidence.limited("git fetch", 60, ["git", "fetch"])
    assert order == ["timed out: git fetch (limit 60 s, elapsed 60 s)", 0]
    assert stops == ["git fetch"]
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]


def test_a_stopped_call_is_named_to_the_script_that_asks(
    stubbed, monkeypatch, tmp_path, capsys
):
    """Past its limit each call adds one clean line to
    RELEASE_EVIDENCE_STOPPED, whatever a server put in it, for lib.sh's
    ops_lookup (#3478); its limit and times always stay. A file that cannot
    be written changes nothing, and without the setting (as in CI) there is
    none."""
    clock, sent = stubbed

    def hangs(process, timeout):
        clock.now += timeout
        said = b"fatal: \x1b[31m\nhttps://user:hunter2@example.invalid/\nunfini"
        raise subprocess.TimeoutExpired("git", timeout, stderr=said)

    named = tmp_path / "stopped"
    monkeypatch.setattr(evidence.time, "gmtime", lambda: time.struct_time([0] * 9))
    for setting in (str(named), str(named), str(tmp_path), None):
        if setting is None:
            monkeypatch.delenv("RELEASE_EVIDENCE_STOPPED")
        else:
            monkeypatch.setenv("RELEASE_EVIDENCE_STOPPED", setting)
        sent.clear()
        limited_with(monkeypatch, clock, hangs)
        with pytest.raises(evidence.TimedOut):
            evidence.limited("git fetch of \x1b[2J\ntoken=bad", 60, ["git"])
        assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]
        assert "release_evidence: timed out: git fetch of " in capsys.readouterr().err
    record, again = named.read_text().splitlines()
    assert again == record
    times = "(limit 60 s, elapsed 60 s), stopped at 00:00:00Z"
    assert record.startswith(f"git fetch of [2J *** {times}; it had written: ")
    assert record.isprintable() and "hunter2" not in record
    assert [path.name for path in tmp_path.iterdir()] == ["stopped"]


@pytest.mark.parametrize("signame", ["SIGHUP", "SIGINT", "SIGTERM"])
def test_a_signal_mid_call_stops_the_command(stubbed, monkeypatch, signame):
    """HUP, INT or TERM during the wait stops the command's group and exits
    with 128 plus the signal (PS-R-016, PS-R-013)."""
    import signal

    clock, sent = stubbed
    signum = getattr(signal, signame)
    err = []
    monkeypatch.setattr(evidence, "note", err.append)

    def interrupted(process, timeout):
        evidence.stop(signum, None)

    process, stops = limited_with(monkeypatch, clock, interrupted)
    with pytest.raises(SystemExit) as stopped:
        evidence.limited("ruff check .", 600, ["ruff"])
    assert stopped.value.code == 128 + signum
    assert stops == ["ruff check ."]
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]
    assert err == [f"stopped by signal {signum}; stopped the running command"]


def test_a_signal_after_the_wait_reaped_sends_nothing(stubbed, monkeypatch):
    """A signal that lands once communicate() has reaped the command (before
    limited() returns) sends nothing to its group (PS-R-009) and still
    exits with 128 plus its number."""
    import signal

    clock, sent = stubbed
    monkeypatch.setattr(evidence, "note", lambda message: None)

    def reaped_then_signalled(process, timeout):
        process.returncode = 0
        evidence.stop(signal.SIGTERM, None)

    process, stops = limited_with(monkeypatch, clock, reaped_then_signalled)
    with pytest.raises(SystemExit) as stopped:
        evidence.limited("git rev-parse", 60, ["git"])
    assert stopped.value.code == 128 + signal.SIGTERM
    assert stops == ["git rev-parse"] and sent == []


def test_a_later_signal_does_not_cut_a_stop_short(stubbed, monkeypatch):
    """A Ctrl-C during a timeout's grace is recorded, not raised: KILL and
    the reap still happen, then the run exits 130 (PS-R-016)."""
    import signal

    clock, sent = stubbed
    monkeypatch.setattr(evidence, "log", lambda message: None)
    real_sleep = clock.sleep

    def sleep_then_interrupt(seconds):
        """The first grace slice brings a Ctrl-C."""
        if evidence.PENDING is None:
            evidence.stop(signal.SIGINT, None)
        real_sleep(seconds)

    monkeypatch.setattr(evidence.time, "sleep", sleep_then_interrupt)

    def hangs(process, timeout):
        raise subprocess.TimeoutExpired("git", timeout)

    process, _ = limited_with(monkeypatch, clock, hangs)
    with pytest.raises(SystemExit) as stopped:
        evidence.limited("git fetch", 60, ["git", "fetch"])
    assert stopped.value.code == 128 + signal.SIGINT
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]
    assert process.returncode is not None
    # A second signal after the first is a no-op, never an exit of its own.
    assert evidence.stop(signal.SIGTERM, None) is None


def test_handle_signals_catches_hup_int_and_term(monkeypatch):
    """The entry point catches HUP, INT and TERM with stop(), and puts
    SIGCHLD back to its default so no command is reaped behind Popen's back
    (PS-R-016, PS-R-003, PS-R-009)."""
    import signal

    installed, masks = handled(monkeypatch)
    # A signal blocked at start is unblocked, and commands get an empty mask.
    assert masks == [(signal.SIG_SETMASK, set())]
    assert installed == [
        (signal.SIGCHLD, signal.SIG_DFL),
        (signal.SIGHUP, evidence.stop),
        (signal.SIGINT, evidence.stop),
        (signal.SIGTERM, evidence.stop),
    ]


def handled(monkeypatch, ignored=()):
    """Run handle_signals() with the signal state stubbed.

    Signals in ``ignored`` read as "ignore", the rest as default. Returns
    the handlers it set, in order, and the masks it set; pytest's own signal
    state is never changed.
    """
    sig = evidence.signal
    installed, masks = [], []
    monkeypatch.setattr(
        sig, "signal", lambda signum, handler: installed.append((signum, handler))
    )
    monkeypatch.setattr(
        sig, "getsignal", lambda n: sig.SIG_IGN if n in ignored else sig.SIG_DFL
    )
    monkeypatch.setattr(
        sig, "pthread_sigmask", lambda how, mask: masks.append((how, set(mask)))
    )
    evidence.handle_signals()
    return installed, masks


def test_handle_signals_resets_signals_ignored_at_start(monkeypatch):
    """PS-R-003 (#2891): a signal ignored when the tool started, such as QUIT
    or HUP under nohup, is set back to its default before any command
    starts; SIGPIPE and SIGXFSZ, which Python ignores itself and Popen
    resets in each child, are left alone. A caught signal ignored at start
    (HUP) still ends with stop(), and nothing is set to "ignore"."""
    sig = evidence.signal
    ignored = {sig.SIGQUIT, sig.SIGUSR1, sig.SIGHUP, sig.SIGPIPE, sig.SIGXFSZ}
    installed, _ = handled(monkeypatch, ignored)
    defaults = {n for n, handler in installed if handler == sig.SIG_DFL}
    assert defaults == {sig.SIGQUIT, sig.SIGUSR1, sig.SIGHUP, sig.SIGCHLD}
    assert dict(installed)[sig.SIGHUP] == evidence.stop
    assert not {sig.SIGPIPE, sig.SIGXFSZ} & {n for n, _ in installed}
    assert sig.SIG_IGN not in {handler for _, handler in installed}


def test_reset_signals_is_the_twin_of_preflights():
    """reset_signals() here and in tools/stewardship-preflight.py stay equal.

    Both tools are standalone scripts, so the few lines are duplicated
    rather than shared; their bodies (docstrings aside) must not drift.
    """
    import ast

    def body(path):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        [function] = [
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "reset_signals"
        ]
        return [ast.dump(statement) for statement in function.body[1:]]

    ours = body(ROOT / "tools" / "stewardship-ops" / "release_evidence.py")
    assert ours, "reset_signals() has no body after its docstring"
    assert ours == body(ROOT / "tools" / "stewardship-preflight.py")


# Run as a program by the test below: with "setup", ignore QUIT, INT and
# CHLD and block USR1, then exec itself, so the run inherits them across
# exec as the tool would from its parent; with "run", load
# release_evidence.py, call its handle_signals() as the entry point does,
# and start a grandchild that reports every signal not at its default and
# its signal mask.
#
# The grandchild skips SIGPIPE and SIGXFSZ (Python ignores them itself),
# SIGKILL and SIGSTOP (never ignorable) and any signal getsignal() cannot
# report (None). Python installs its own SIGINT handler only when SIGINT was
# at its default at exec, so that handler counts as the default; an
# inherited "ignore" would show as SIG_IGN instead.
SIGNAL_DRIVER = """\
import json, os, signal, subprocess, sys
from importlib.util import module_from_spec, spec_from_file_location

PROBE = '''
import json, signal
skip = {signal.SIGPIPE, signal.SIGXFSZ, signal.SIGKILL, signal.SIGSTOP}
not_default = []
for signum in sorted(signal.valid_signals() - skip):
    handler = signal.getsignal(signum)
    if signum == signal.SIGINT and handler is signal.default_int_handler:
        continue
    if handler is not None and handler != signal.SIG_DFL:
        not_default.append(int(signum))
print(json.dumps({
    "not_default": not_default,
    "mask": sorted(signal.pthread_sigmask(signal.SIG_BLOCK, [])),
}))
'''

tool, mode = sys.argv[1], sys.argv[2]
if mode == "setup":
    signal.signal(signal.SIGQUIT, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR1})
    os.execv(sys.executable, [sys.executable, "-I", __file__, tool, "run"])
sys.dont_write_bytecode = True
spec = spec_from_file_location("release_evidence", tool)
evidence = module_from_spec(spec)
spec.loader.exec_module(evidence)
at_start = {
    "quit_ignored": signal.getsignal(signal.SIGQUIT) == signal.SIG_IGN,
    "int_ignored": signal.getsignal(signal.SIGINT) == signal.SIG_IGN,
    "chld_ignored": signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN,
    "usr1_blocked": signal.SIGUSR1 in signal.pthread_sigmask(signal.SIG_BLOCK, []),
}
evidence.handle_signals()
child = subprocess.run(
    [sys.executable, "-I", "-c", PROBE],
    capture_output=True, text=True, timeout=30, check=True,
)
print(json.dumps({
    "at_start": at_start,
    "int_caught": signal.getsignal(signal.SIGINT) is evidence.stop,
    "grandchild": json.loads(child.stdout),
}))
"""


def test_commands_start_with_signals_at_default_and_an_empty_mask(tmp_path):
    """PS-R-003 (#2891): started with QUIT, INT and CHLD ignored and USR1
    blocked, the tool's entry handling gives the commands it starts every
    signal at its default and an empty mask, and still catches INT with
    stop().

    Only the test's own child and grandchild run, and nothing is signalled:
    subprocess.run's timeout is the only stop, of its own unreaped child.
    """
    driver = tmp_path / "driver.py"
    driver.write_text(SIGNAL_DRIVER, encoding="utf-8")
    tool = ROOT / "tools" / "stewardship-ops" / "release_evidence.py"
    result = subprocess.run(
        [sys.executable, "-I", str(driver), str(tool), "setup"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    # The setup took: otherwise the checks below would prove nothing.
    assert report["at_start"] == {
        "quit_ignored": True,
        "int_ignored": True,
        "chld_ignored": True,
        "usr1_blocked": True,
    }
    assert report["int_caught"] is True
    assert report["grandchild"] == {"not_default": [], "mask": []}


def test_a_signal_while_a_command_starts_stops_it_once_started(stubbed, monkeypatch):
    """A signal inside Popen (before limited() has the process) waits for it.

    stop() only records it while STARTING; limited() then stops the command
    it just started, TERM then KILL to its group, and exits (PS-R-016).
    """
    import signal

    clock, sent = stubbed
    monkeypatch.setattr(evidence, "note", lambda message: None)
    monkeypatch.setattr(evidence, "STARTING", True)
    evidence.stop(signal.SIGTERM, None)
    assert evidence.PENDING == signal.SIGTERM
    monkeypatch.setattr(evidence, "STARTING", False)

    def never_waited(process, timeout):
        pytest.fail("limited() waited for a command it should have stopped")

    limited_with(monkeypatch, clock, never_waited)
    with pytest.raises(SystemExit) as stopped:
        evidence.limited("sleep", 60, ["sleep", "60"])
    assert stopped.value.code == 128 + signal.SIGTERM
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]


def test_a_signal_while_the_timeout_is_logged_still_stops(stubbed, monkeypatch):
    """A signal that lands while the timeout record is written still stops
    the group, TERM then KILL, and exits with 128 plus it (PS-R-016)."""
    import signal

    clock, sent = stubbed
    err = []
    monkeypatch.setattr(evidence, "note", err.append)
    monkeypatch.setattr(evidence, "log", lambda m: evidence.stop(signal.SIGTERM, None))

    def hangs(process, timeout):
        raise subprocess.TimeoutExpired("git", timeout)

    limited_with(monkeypatch, clock, hangs)
    with pytest.raises(SystemExit) as stopped:
        evidence.limited("git fetch", 60, ["git", "fetch"])
    assert stopped.value.code == 128 + signal.SIGTERM
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]
    assert err == [f"stopped by signal {signal.SIGTERM}; stopped the running command"]


def test_a_broken_stderr_does_not_skip_the_stop(stubbed, monkeypatch):
    """A timeout record that cannot be written changes nothing: the group is
    stopped and TimedOut still carries what, the limit and the elapsed time
    (PS-R-014)."""
    clock, sent = stubbed

    def broken(message):
        raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(evidence, "log", broken)

    def hangs(process, timeout):
        clock.now += timeout
        raise subprocess.TimeoutExpired("git", timeout)

    limited_with(monkeypatch, clock, hangs)
    with pytest.raises(evidence.TimedOut, match=r"^git fetch \(limit 60 s, elapsed 60"):
        evidence.limited("git fetch", 60, ["git", "fetch"])
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]


def test_without_waitid_a_reaped_leader_is_not_signalled(stubbed, monkeypatch):
    """Where os.waitid is missing (macOS before Python 3.13), poll() finds a
    leader already reaped or exited, and nothing is sent (PS-R-009)."""
    clock, sent = stubbed
    monkeypatch.delattr(evidence.os, "waitid", raising=False)
    process = FakeProcess(clock)
    process.poll = lambda: 0
    assert evidence.stop_group(process, "a call") is True
    assert sent == []


def test_without_waitid_a_timeout_still_stops_the_group(stubbed, monkeypatch):
    """A timeout leaves the leader unreaped (Popen raises TimeoutExpired
    before reaping), so even without os.waitid the group gets TERM then KILL:
    a helper that outlived an exited leader is still ended (PS-R-013). The
    poll() check, which would reap the leader first, is skipped."""
    clock, sent = stubbed
    monkeypatch.delattr(evidence.os, "waitid", raising=False)
    process = FakeProcess(clock)

    def no_poll():
        pytest.fail("poll() must not run on the timeout path")

    process.poll = no_poll
    evidence.stop_group(process, "git fetch", unreaped=True)
    assert [name for _, _, name in sent] == ["SIGTERM", "SIGKILL"]


@pytest.mark.skipif(not hasattr(os, "waitid"), reason="needs os.waitid")
def test_leader_ended_looks_without_reaping():
    """The real leader_ended(): False while the leader runs, True once it
    exits (still unreaped, so Popen can reap it), ChildProcessError once
    reaped (PS-R-009). The child is never signalled."""
    process = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read()"],
        stdin=subprocess.PIPE,
    )
    try:
        assert evidence.leader_ended(process) is False
        process.stdin.close()
        deadline = time.monotonic() + 30
        while not evidence.leader_ended(process):
            assert time.monotonic() < deadline, "the child never exited"
            time.sleep(0.05)
        assert process.returncode is None
    finally:
        if process.stdin and not process.stdin.closed:
            process.stdin.close()
        process.wait(timeout=30)
    assert process.returncode == 0
    with pytest.raises(ChildProcessError):
        evidence.leader_ended(process)


def test_recheck_refuses_a_command_that_cannot_start(monkeypatch):
    """A missing --python or --checkout is a named refusal, not a traceback."""

    def missing(*_args, **_kwargs):
        """limited() for a program that does not exist."""
        raise FileNotFoundError(2, "No such file or directory", "python9")

    monkeypatch.setattr(evidence, "limited", missing)
    with pytest.raises(RuntimeError, match="cannot run git rev-parse"):
        evidence.recheck(
            "/nowhere", "origin", "a" * 40, "b" * 40, "stewardship", "python9"
        )


def test_recheck_command_prints_what_ran(monkeypatch, capsys):
    """It prints what ran, then the warning; past a limit, what timed out.

    A refusal exits 1, a timeout 3 with the logged description on stdout.
    """
    argv = ["recheck", "--evidence", "C", "--commit", "T"]
    monkeypatch.setattr(evidence, "recheck", lambda *args: (["a", "b"], []))
    assert evidence.main(argv) == 0
    assert capsys.readouterr().out == "a; b\n\n"
    monkeypatch.setattr(evidence, "recheck", lambda *args: (["a"], ["sync"]))
    assert evidence.main(argv) == 0
    assert capsys.readouterr().out == f"a\n{evidence.fast_tests_warning(['sync'])}\n"
    monkeypatch.setattr(evidence, "recheck", lambda *args: ([], []))
    assert evidence.main(argv) == 0
    assert capsys.readouterr().out == ""
    described = "ruff check . (limit 600 s, elapsed 601 s)"
    for error, status, out in (
        (RuntimeError("no"), 1, ""),
        (evidence.TimedOut(described), 3, f"timed out: {described}\n"),
    ):

        def fail(*args, error=error):
            raise error

        monkeypatch.setattr(evidence, "recheck", fail)
        assert evidence.main(argv) == status
        assert capsys.readouterr().out == out


def test_docs_tests_exist_and_print(capsys):
    """`docs-tests` prints real test files, the list both callers run."""
    assert all((ROOT / test).is_file() for test in evidence.DOCS_TESTS)
    assert evidence.main(["docs-tests"]) == 0
    assert capsys.readouterr().out.split() == list(evidence.DOCS_TESTS)


# A release pull request's files (#3241), and what else lies in the tree.
RELEASE_TREE = (
    ".release-please-manifest.json",
    "src/parishkit/stewardship/version.py",
    "src/parishkit/sync/version.py",
    "docs/changelog/stewardship.md",
    "docs/changelog/sync.md",
    "docs/guides/guide.md",
    "src/parishkit/stewardship/cli.py",
)


def release_trees(tmp_path, changed, removed=()):
    """A checkout whose head changes changed (and removes removed) from a
    tree holding RELEASE_TREE; return the checkout, the base and the head."""
    work = checkout_with_remote(tmp_path)
    base = commit_files(work, "base", *RELEASE_TREE)
    for path in changed:
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text("changed\n")
    for path in removed:
        (work / path).unlink()
    return work, base, commit_files(work, "release")


def docs_answer(capsys, work, base, head):
    """`docs-tests --evidence base --commit head`'s three lines and log."""
    argv = ["docs-tests", "--checkout", str(work), "--evidence", base]
    assert evidence.main([*argv, "--commit", head]) == 0
    captured = capsys.readouterr()
    return captured.out.split("\n")[:-1], captured.err


WHOLE = ["whole", "", " ".join(evidence.DOCS_TESTS)]
# The whole check for something that should not happen: release.yml warns.
DOUBT = ["doubt", *WHOLE[1:]]


@pytest.mark.parametrize(
    ("changed", "markdown"),
    [
        # Release Please's pull request for each product.
        (RELEASE_TREE[:2] + RELEASE_TREE[3:4], "docs/changelog/stewardship.md"),
        ((RELEASE_TREE[0], RELEASE_TREE[2], RELEASE_TREE[4]), "docs/changelog/sync.md"),
        # Both products released since the evidence.
        (RELEASE_TREE[:5], "docs/changelog/stewardship.md docs/changelog/sync.md"),
        # No changelog: nothing to lint, the version files still tested.
        (RELEASE_TREE[:2], ""),
    ],
)
def test_docs_check_for_release_files_alone_runs_their_readers(
    tmp_path, capsys, changed, markdown
):
    """Only release files differ from the evidence tree: only the changed
    changelogs are linted and only RELEASE_DOCS_TESTS run (#3334)."""
    work, base, head = release_trees(tmp_path, changed)
    lines, log = docs_answer(capsys, work, base, head)
    assert lines == ["release", markdown, " ".join(evidence.RELEASE_DOCS_TESTS)]
    assert "documentation check: release, because only release files differ" in log
    assert all(path in log for path in changed)


@pytest.mark.parametrize(
    ("changed", "removed", "markdown", "kinds"),
    [
        # A Statements change merged after the evidence run, alone or beside
        # a release pull request's files: only its Markdown is linted.
        (
            ["src/parishkit/statements/pdf.py", "docs/specs/statements/spec.md"],
            [],
            "docs/specs/statements/spec.md",
            "statements paths",
        ),
        (
            [*RELEASE_TREE[:2], RELEASE_TREE[3], "tests/statements/test_pdf.py"],
            [],
            "docs/changelog/stewardship.md",
            "release files and statements paths",
        ),
        # A removed Statements spec is nothing to lint.
        (
            ["src/parishkit/statements/pdf.py"],
            ["docs/specs/statements/old.md"],
            "",
            "statements paths",
        ),
    ],
)
def test_docs_check_leaves_out_the_paths_of_a_product_without_evidence(
    tmp_path, capsys, changed, removed, markdown, kinds
):
    """Statements' own paths can change nothing the documentation tests read
    (#3413), so they keep the trimmed check; their Markdown is still
    linted."""
    work = checkout_with_remote(tmp_path)
    base = commit_files(work, "base", *RELEASE_TREE, *removed)
    for path in changed:
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text("changed\n")
    for path in removed:
        (work / path).unlink()
    head = commit_files(work, "release")
    lines, log = docs_answer(capsys, work, base, head)
    assert lines == ["release", markdown, " ".join(evidence.RELEASE_DOCS_TESTS)]
    assert f"documentation check: release, because only {kinds} differ" in log


@pytest.mark.parametrize(
    "path",
    [
        # Statements' workflow and lock lie outside its roots.
        ".github/workflows/statements.yml",
        "requirements/statements.txt",
        "src/parishkit/statementsx.py",
    ],
)
def test_docs_check_is_whole_for_statements_paths_outside_its_roots(
    tmp_path, capsys, path
):
    """Only Statements' own roots are left out of the whole check."""
    work, base, head = release_trees(tmp_path, ["src/parishkit/statements/a.py", path])
    lines, log = docs_answer(capsys, work, base, head)
    assert lines == WHOLE
    assert path in log


def test_the_release_docs_tests_are_some_of_the_docs_tests():
    """The trimmed check runs a non-empty part of the whole one."""
    assert evidence.RELEASE_DOCS_TESTS
    assert set(evidence.RELEASE_DOCS_TESTS) <= set(evidence.DOCS_TESTS)


@pytest.mark.parametrize(
    "other",
    [
        # Docs-safe, so still evidence, but read by the documentation tests.
        "docs/guides/guide.md",
        "docs/guides/new.md",
        "src/parishkit/stewardship/cli.py",
        "src/parishkit/sync/cli.py",
        ".github/release-please/config.json",
        "CLAUDE.md",
    ],
)
def test_docs_check_for_any_other_path_is_the_whole_check(tmp_path, capsys, other):
    """Any path besides the release files runs the whole check, as before."""
    work, base, head = release_trees(tmp_path, [*RELEASE_TREE[:2], other])
    lines, log = docs_answer(capsys, work, base, head)
    assert lines == WHOLE
    assert f"paths besides the release files differ between {base} and {head}: " in log
    assert other in log


def test_docs_check_is_the_whole_check_when_nothing_differs(tmp_path, capsys):
    """No differing path contradicts the evidence step's count: a doubt."""
    work, base, _ = release_trees(tmp_path, [])
    lines, log = docs_answer(capsys, work, base, base)
    assert lines == DOUBT
    assert f"no path differs between {base} and {base}" in log


def test_docs_check_is_the_whole_check_when_git_cannot_compare(tmp_path, capsys):
    """An evidence commit the checkout lacks: no comparison, whole check."""
    work, _, head = release_trees(tmp_path, RELEASE_TREE[:2])
    lines, log = docs_answer(capsys, work, "0" * 40, head)
    assert lines == DOUBT
    assert f"cannot compare {'0' * 40} with {head}" in log


def test_docs_check_is_the_whole_check_for_another_checkout_tree(tmp_path, capsys):
    """The checks read the checkout, so it must hold the tagged tree."""
    work, base, head = release_trees(tmp_path, RELEASE_TREE[:2])
    git(work, "checkout", "-q", base)
    lines, log = docs_answer(capsys, work, base, head)
    assert lines == DOUBT
    assert f"does not hold {head}'s tree" in log


def test_docs_check_is_the_whole_check_for_a_removed_release_file(tmp_path, capsys):
    """A release file gone from the tagged tree is no release pull request's."""
    work, base, head = release_trees(
        tmp_path, RELEASE_TREE[:2], removed=["docs/changelog/stewardship.md"]
    )
    lines, log = docs_answer(capsys, work, base, head)
    assert lines == DOUBT
    assert f"release files missing from {head}: docs/changelog/stewardship.md" in log


def test_docs_check_answers_nothing_on_a_failure(monkeypatch, capsys):
    """Past a git limit (3), on any other failure (1) or with one commit
    alone or an empty one (2), nothing is printed: release.yml runs the
    whole check."""
    argv = ["docs-tests", "--evidence", "E", "--commit", "C"]

    def timed_out(*args):
        raise evidence.TimedOut("git diff-tree passed its limit")

    def broken(*args):
        raise ValueError("boom")

    monkeypatch.setattr(evidence, "docs_scope", timed_out)
    assert evidence.main(argv) == evidence.TIMEOUT_STATUS
    monkeypatch.setattr(evidence, "docs_scope", broken)
    assert evidence.main(argv) == 1
    assert "cannot decide the documentation check: ValueError('boom')" in (
        capsys.readouterr().err
    )
    assert evidence.main(argv[:3]) == 2
    assert evidence.main(["docs-tests", *argv[3:]]) == 2
    # Both given but empty (release.yml with unset variables) is no
    # decision, not the plain list release.yml would read as an answer.
    assert evidence.main(["docs-tests", "--evidence", "", "--commit", ""]) == 2
    assert evidence.main(["docs-tests", "--evidence", ""]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "needs both --evidence and --commit" in captured.err


def test_list_runs_retries_a_failed_gh_call(monkeypatch):
    """Two failed gh calls are retried; a third success returns its runs."""
    results = iter(
        [
            subprocess.CompletedProcess([], 1, "", "blip"),
            subprocess.CompletedProcess([], 1, "", "blip"),
            subprocess.CompletedProcess([], 0, '[{"databaseId": 1}]', ""),
        ]
    )
    calls = []

    def fake(what, limit, command):
        calls.append(command)
        return next(results)

    monkeypatch.setattr(evidence, "limited", fake)
    monkeypatch.setattr(evidence.time, "sleep", lambda _seconds: None)
    assert evidence.list_runs("o/r", 5) == [{"databaseId": 1}]
    assert len(calls) == 3 and calls[0][:3] == ["gh", "run", "list"]


def test_list_runs_gives_up_after_its_attempts(monkeypatch):
    """Every attempt failing is an error, never an empty list of runs."""
    monkeypatch.setattr(
        evidence,
        "limited",
        lambda *_args: subprocess.CompletedProcess([], 1, "", "down"),
    )
    monkeypatch.setattr(evidence.time, "sleep", lambda _seconds: None)
    with pytest.raises(RuntimeError):
        evidence.list_runs("o/r", 5)
    assert evidence.main(["select", "--repo", "o/r", "--commit", "abc"]) == 1


@pytest.fixture(autouse=True)
def no_probe_pause(monkeypatch):
    """The readability probe's retry does not pause in tests."""
    monkeypatch.setattr(evidence, "PROBE_RETRY_SECONDS", 0)


def test_the_readability_probe_is_retried_once(tmp_path, capsys):
    """A failed probe is tried again before a commit reads as unreadable."""
    work = checkout_with_remote(tmp_path)
    git(work, "commit", "-q", "--allow-empty", "-m", "one")
    git(work, "push", "-q", "origin", "main")
    missing = "2" * 40
    assert evidence.differing_paths(str(work), "origin", missing, "HEAD") is None
    err = capsys.readouterr().err
    assert "(attempt 1)" in err and "(attempt 2)" in err


GITHUB = "https://github.com/o/r.git"
COMMIT = "3" * 40


def probing(monkeypatch, *fetches, api=None):
    """Fake limited() for remote_serves; returns the commands it was given.

    Each scratch fetch takes the next of ``fetches`` (an exit status, or
    None for a hang) and gh answers ``api``: a status and its output, or an
    exception to raise. Any other command passes.
    """
    answers, calls = iter(fetches), []

    def fake(what, limit, command):
        calls.append((limit, command))
        if command[0] == "gh":
            if isinstance(api, Exception):
                raise api
            return subprocess.CompletedProcess(command, api[0], api[1], "gh says no")
        if "fetch" not in command:
            return subprocess.CompletedProcess(command, 0, "", "")
        status = next(answers)
        if status is None:
            raise evidence.TimedOut(f"{what} (limit {limit} s, elapsed {limit} s)")
        return subprocess.CompletedProcess(command, status, "", "not our ref")

    monkeypatch.setattr(evidence, "limited", fake)
    return calls


def asked_github(calls):
    """The gh commands among the recorded calls."""
    return [command for _limit, command in calls if command[0] == "gh"]


def test_a_hung_probe_is_tried_again(monkeypatch, capsys):
    """A hang counts as one attempt, under the probe's own short limit (#3445)."""
    calls = probing(monkeypatch, None, 0)
    assert evidence.remote_serves(GITHUB, "origin", COMMIT) is True
    limits = [limit for limit, command in calls if "fetch" in command]
    assert limits == [evidence.PROBE_SECONDS] * 2
    assert asked_github(calls) == []
    err = capsys.readouterr().err
    assert "(attempt 1): timed out: git fetch of" in err
    assert f"(limit {evidence.PROBE_SECONDS} s, elapsed" in err


@pytest.mark.parametrize("fetches", [(None, None), (None, 128), (128, None)])
def test_github_s_api_answers_when_a_probe_hung(monkeypatch, capsys, fetches):
    """A hang and no pass: the API's record of that very commit decides."""
    calls = probing(monkeypatch, *fetches, api=(0, f"{COMMIT}\n"))
    assert evidence.remote_serves(GITHUB, "origin", COMMIT) is True
    [command] = asked_github(calls)
    assert command[:3] == ["gh", "api", f"repos/o/r/git/commits/{COMMIT}"]
    assert f"GitHub's API serves {COMMIT}" in capsys.readouterr().err


@pytest.mark.parametrize(
    "api",
    [
        (1, ""),
        (0, "4" * 40),
        (0, ""),
        FileNotFoundError("gh"),
        evidence.TimedOut("gh api of commit (limit 60 s, elapsed 60 s)"),
    ],
)
@pytest.mark.parametrize("fetches", [(None, None), (None, 128), (128, None)])
def test_a_hang_nobody_settles_is_a_timeout_not_a_missing_commit(
    monkeypatch, api, fetches
):
    """Neither git nor the API answered: TimedOut, so the caller may retry.

    "Unreadable" would say the commit is gone, and refuse the release. A
    failure beside the hang does not say so either: it may be the network.
    """
    probing(monkeypatch, *fetches, api=api)
    with pytest.raises(evidence.TimedOut):
        evidence.remote_serves(GITHUB, "origin", COMMIT)


def test_a_refused_probe_never_asks_the_api(monkeypatch):
    """The remote answered no each time: the API can't overrule it."""
    calls = probing(monkeypatch, 128, 128, api=(0, COMMIT))
    assert evidence.remote_serves(GITHUB, "origin", COMMIT) is False
    assert asked_github(calls) == []


@pytest.mark.parametrize("fetches", [(None, None), (0, None, None)])
def test_select_ends_a_hang_as_a_timeout(monkeypatch, capsys, fetches):
    """select exits 3 and names no run, so release.yml's step fails and its
    re-run asks again, instead of refusing the run as unreadable. So for the
    probe, and for the checkout's own fetch of a commit it lacks."""
    calls = probing(monkeypatch, *fetches, api=(1, ""))
    answer = evidence.limited

    def lacking(what, limit, command, **_options):
        """probing()'s answers, from a checkout that lacks the commit."""
        result = answer(what, limit, command)
        if "cat-file" in command:
            result.returncode = 1
        return result

    monkeypatch.setattr(evidence, "limited", lacking)
    monkeypatch.setattr(evidence, "list_runs", lambda *_args: [run(1, COMMIT)])
    argv = ["select", "--repo", "o/r", "--commit", "HEAD"]
    assert evidence.main(argv) == evidence.TIMEOUT_STATUS
    assert capsys.readouterr().out == ""
    assert sum("fetch" in command for _limit, command in calls) == len(fetches)


def test_the_checkout_s_own_fetch_is_tried_again_after_a_hang(tmp_path, monkeypatch):
    """One hang of the second fetch, of a commit the remote has just served,
    costs a retry; the comparison is then made as usual."""
    work = checkout_with_remote(tmp_path)
    commit_files(work, "one", "a.py")
    git(work, "push", "-q", "origin", "main")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth=1", f"file://{tmp_path}/remote.git", "clone")
    commit_files(work, "two", "b.py")
    git(work, "push", "-q", "origin", "main")
    head = commit_files(clone, "other", "c.py")
    later = git(work, "rev-parse", "HEAD")
    real, hung = evidence.limited, []

    def once(what, limit, command, **options):
        """The real call, but the checkout's first fetch hangs."""
        if what == f"git fetch of {later}" and not hung:
            hung.append(what)
            raise evidence.TimedOut(what)
        return real(what, limit, command, **options)

    monkeypatch.setattr(evidence, "limited", once)
    paths = evidence.differing_paths(str(clone), "origin", later, head)
    assert hung and sorted(paths) == ["b.py", "c.py"]


# ---------------------------------------------------------------------------
# All candidates are fetched at once first (#3454). World stands in for gh,
# git and the remote, so a lookup's answer can be compared with and without
# that fetch.
A, B, C, OTHER = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


class World:
    """Fake limited() for a whole select of runs on A, B and C, newest first.

    remote is how the remote answers a fetch of each commit: "served",
    "missing", "late" (served to a scratch repository, but refused to the
    checkout) or "hangs". batch is how a fetch of several ends: "honest" (as
    the remote would), "late", "hangs", "refused", "breaks" (cannot start),
    "stopped" (a signal ends the tool), "fails" (it records every commit,
    but fails), "garbage" (it passes, but records nonsense) or "partial" (it
    passes, but records only the first commit the remote serves). trees are
    the paths that differ, held the commits the checkout has, api whether
    GitHub's API has a commit.
    """

    # What each refusal says, which the log must not repeat as it is.
    refusal = "fatal: https://u:hunter2@h/: upload-pack: not our ref"

    def __init__(self, monkeypatch, remote="", trees=None, held="ABC", api=False):
        names = dict(zip("ABC", (A, B, C), strict=True))
        answers = dict(zip("ABC", remote.split() or ["served"] * 3, strict=True))
        self.remote = {names[name]: answer for name, answer in answers.items()}
        self.trees = {A: "src/x.py", B: "src/x.py", C: "src/x.py"}
        self.trees |= {names[name]: path for name, path in (trees or {}).items()}
        self.held = self.first_held = {names[name] for name in held}
        self.api = api
        self.batch = "honest"
        self.calls = []
        monkeypatch.setattr(evidence, "limited", self.limited)

    def limited(self, what, limit, command):
        """Answer one command as the fake gh, git and remote would."""
        self.calls.append((what, limit, command))

        def done(status=0, out="", err=""):
            return subprocess.CompletedProcess(command, status, out, err)

        if command[:3] == ["gh", "run", "list"]:
            # Nothing may ask about the commit of a run that is not a full one.
            partial = run(4, OTHER, title="CI (jobs: affected)")
            runs = [partial, run(3, A), run(2, B), run(1, C)]
            return done(out=json.dumps(runs))
        if command[0] == "gh":
            return done(out=command[2].rpartition("/")[2] if self.api else "")
        where, args = command[2], command[3:]
        if args[0] == "init":
            (Path(where) / ".git").mkdir()
        if args[:2] == ["remote", "get-url"]:
            return done(out=f"{GITHUB}\n")
        if args[0] == "cat-file":
            return done(int(args[2].partition("^")[0] not in self.held))
        if args[0] == "rev-list":
            return done(out="".join(f"{c}\n" for c in args if c in self.held))
        if args[0] == "diff-tree" and args[-2] not in self.held:
            return done(128, err="fatal: bad object")
        if args[0] == "diff-tree":
            return done(out=self.trees[args[-2]] and f"{self.trees[args[-2]]}\0")
        if args[0] != "fetch":
            return done()
        commits = [arg for arg in args if len(arg) == 40]
        assert commits, "a fetch that names no commit fetches every branch"
        assert {"-v", "--progress"} < set(args), "a hung fetch would log nothing"
        mode = self.batch if len(commits) > 1 else "honest"
        ends = {mode}
        if mode in ("honest", "late"):
            ends |= {self.remote[commit] for commit in commits}
        scratch = "--filter=tree:0" in args
        if mode == "stopped":
            raise SystemExit(143)
        if mode == "breaks":
            raise OSError(7, "Argument list too long")
        if "hangs" in ends:
            raise evidence.TimedOut(f"{what} (limit {limit} s, elapsed {limit} s)")
        if ends & {"missing", "refused"} or ("late" in ends and not scratch):
            return done(128, err=self.refusal)
        if not scratch:
            self.held.update(commits)
            return done()
        named = commits
        if mode == "partial":
            named = [c for c in commits if self.remote[c] == "served"][:1]
        text = "".join(f"{commit}\t\tof somewhere\n" for commit in named).encode()
        if mode == "garbage":
            text = b"\xff\x00<html>\n\n\t"
        (Path(where) / ".git" / "FETCH_HEAD").write_bytes(text)
        return done(int(mode == "fails"))

    def select(self, capsys, batch):
        """select's exit status and answer, the batch ending as batch says;
        None asks about each commit alone, as before #3454."""
        self.batch, self.held, self.calls = batch, set(self.first_held), []
        argv = ["select", "--repo", "o/r", "--commit", "tag"]
        with pytest.MonkeyPatch.context() as patch:
            if batch is None:
                patch.setattr(evidence, "fetch_together", lambda *_args: [])
            status = evidence.main(argv)
        out, self.err = capsys.readouterr()
        assert "hunter2" not in self.err
        return status, out

    def fetches(self):
        """How many commits each fetch named, in order."""
        return [
            sum(len(arg) == 40 for arg in command)
            for _what, _limit, command in self.calls
            if "fetch" in command
        ]


# What select must answer: its exit status and the deciding run, if any.
LOOKUPS = {
    "the newest decides": ({"trees": {"A": ""}}, (0, "3\tcompleted")),
    "the oldest decides": ({"trees": {"C": "docs/x.md"}}, (0, "1\tcompleted")),
    "none decides": ({}, (0, "")),
    "the checkout lacks them": ({"trees": {"C": ""}, "held": ""}, (0, "1\tcompleted")),
    "the checkout lacks one": ({"trees": {"C": ""}, "held": "AB"}, (0, "1\tcompleted")),
    # The checkout holds it, which must not answer for the remote.
    "the newest is missing": (
        {"remote": "missing served served"},
        (0, "3\tunreadable"),
    ),
    "the checkout cannot fetch one": (
        {"remote": "served late served", "held": "AC"},
        (0, "2\tunreadable"),
    ),
    "a later one is missing": (
        {"remote": "served missing served", "trees": {"C": ""}},
        (0, "2\tunreadable"),
    ),
    # Never asked about before #3454, so it must not matter.
    "one behind the decider is missing": (
        {"remote": "served served missing", "trees": {"B": ""}},
        (0, "2\tcompleted"),
    ),
    "one behind the decider hangs": (
        {"remote": "served served hangs", "trees": {"B": ""}},
        (0, "2\tcompleted"),
    ),
    "a hang the API settles": (
        {"remote": "hangs served served", "trees": {"C": ""}, "api": True},
        (0, "1\tcompleted"),
    ),
    "a hang nothing settles": ({"remote": "served hangs served"}, (3, "")),
    "every fetch hangs": ({"remote": "hangs hangs hangs"}, (3, "")),
    "every commit is missing": (
        {"remote": "missing missing missing"},
        (0, "3\tunreadable"),
    ),
}


@pytest.mark.parametrize("case", LOOKUPS)
def test_fetching_together_never_changes_the_answer(monkeypatch, capsys, case):
    """However the fetch of all candidates ends, select answers and exits as
    when it asks about each commit alone (#3454)."""
    options, (status, answer) = LOOKUPS[case]
    world = World(monkeypatch, **options)
    alone = world.select(capsys, None)
    assert alone[0] == status and alone[1].startswith(answer)
    assert bool(alone[1]) == bool(answer)
    batches = "honest late hangs refused breaks fails garbage partial"
    for batch in batches.split():
        assert world.select(capsys, batch) == alone, batch


def test_one_fetch_replaces_every_single_one(monkeypatch, capsys):
    """A healthy lookup makes one fetch, however many candidates there are,
    and one more for however many of them the checkout lacks."""
    world = World(monkeypatch, held="A")
    world.select(capsys, "honest")
    assert world.fetches() == [3, 2]
    limits = [limit for _what, limit, command in world.calls if "fetch" in command]
    assert limits == [evidence.BATCH_SECONDS] * 2
    assert world.held == {A, B, C}
    world.select(capsys, None)
    assert world.fetches() == [1, 1, 1, 1, 1]


@pytest.mark.parametrize(
    ("batch", "why"),
    [
        ("hangs", "3 candidate commits into a scratch repository failed, so each"),
        ("hangs", "(limit 30 s, elapsed 30 s)"),
        ("refused", "fetched alone: fatal: https://***@h/: upload-pack: not our ref"),
        ("breaks", "Argument list too long"),
        ("late", "git fetch of the candidate commits the checkout lacks failed"),
    ],
)
def test_a_fetch_that_settles_nothing_costs_one_try(monkeypatch, capsys, batch, why):
    """The single fetches follow at once, and the log says which failed and why."""
    world = World(monkeypatch, held="A" if batch == "late" else "ABC")
    world.select(capsys, batch)
    # What the first proved stays so when only the checkout's own failed.
    assert world.fetches() == ([3, 2, 1, 1] if batch == "late" else [3, 1, 1, 1])
    assert why in world.err


def test_only_commits_are_named(monkeypatch):
    """Anything that is not a commit's SHA (an option, say) is never put on
    the command, and one commit is left to its own fetch."""
    world = World(monkeypatch)
    odd = ["--upload-pack=x", "", "main", None]
    assert evidence.fetch_together(".", "origin", [*odd, A, B, A]) == [A, B]
    assert evidence.fetch_together(".", "origin", [A, A]) == []
    [fetch] = [command for *_rest, command in world.calls if "fetch" in command]
    assert fetch[-4:] == ["--filter=tree:0", GITHUB, A, B]


def test_a_signal_ends_the_lookup(monkeypatch, capsys):
    """stop()'s SystemExit is no failed fetch for the single ones to mend."""
    with pytest.raises(SystemExit):
        World(monkeypatch).select(capsys, "stopped")


def test_git_fetches_all_or_refuses_all(tmp_path, monkeypatch, capsys):
    """The real git: commits on no branch of the clone, and one that only the
    checkout holds, which the remote refuses along with the rest."""
    work = checkout_with_remote(tmp_path)
    monkeypatch.setattr(
        evidence.os, "killpg", lambda *args: pytest.fail(f"refused: killpg{args}")
    )
    first = commit_files(work, "one", "a.py")
    git(work, "push", "-q", "origin", "main")
    git(tmp_path, "clone", "-q", f"file://{tmp_path}/remote.git", "clone")
    clone = str(tmp_path / "clone")
    second = commit_files(work, "two", "b.py")
    third = commit_files(work, "three", "c.py")
    git(work, "push", "-q", "origin", "main")
    commits = [third, first, second]
    assert evidence.fetch_together(clone, "origin", commits) == commits
    for commit in commits:
        git(tmp_path / "clone", "cat-file", "-e", f"{commit}^{{tree}}")
    # With nothing to bring, whatever its user fetched last stays so.
    last = tmp_path / "clone/.git/FETCH_HEAD"
    assert first not in last.read_text()
    last.write_text("mine")
    assert evidence.fetch_together(clone, "origin", commits) == commits
    assert last.read_text() == "mine"
    local = commit_files(tmp_path / "clone", "never pushed", "d.py")
    assert evidence.fetch_together(clone, "origin", [first, local]) == []
    assert f"not our ref {local}" in capsys.readouterr().err
    assert evidence.differing_paths(clone, "origin", local, first) is None


SECRETS = [
    "fatal: unable to access 'https://user:hunter2@example.org/r.git/': no",
    "fatal: unable to access 'https://hunter2@example.org/r.git/': no",
    "http.https://github.com/.extraheader=AUTHORIZATION: basic hunter2=",
    "=> Send header: X-Custom: hunter2 and hunter2",
    "=> Send header: authorization: Bearer hunter2",
    "[HTTP/2] [1] [authorization: Basic hunter2]",
    "set-cookie: a=hunter2",
    "authorization: basic\n hunter2",
    "password=hunter2",
    "passwd=hunter2",
    "credential=hunter2",
    "sent bearer hunter2",
    "remote: token_ghs_hunter2 is not valid",
    "remote: u%3Aghs_hunter2%40github.com is not valid",
    "remote: ghs_hunter2 is not valid",
    "remote: ghs_12_aaa.hunter2-b.ccc is not valid",
    "remote: github_pat_11A_hunter2 is not valid",
]


@pytest.mark.parametrize("line", SECRETS)
def test_no_credential_reaches_the_log(monkeypatch, line):
    """Neither from a finished command nor from one stopped at its limit,
    wherever its output was cut, at either end; the lines around it stay."""
    text = f"POST git-upload-pack (188 bytes)\n{line}\nfatal: the end\n"
    shown = evidence.cleaned(text)
    assert "hunter2" not in shown and "***" in shown
    assert shown.startswith("POST git-upload-pack (188 bytes) ")
    assert shown.endswith(" fatal: the end")
    for end in range(len(text)):
        shown = evidence.partial_output(text[:end].encode())
        assert "hunter" not in shown
        monkeypatch.setattr(evidence, "SEARCHED_CHARACTERS", end + 1)
        assert "ter2" not in evidence.cleaned(text)


def test_a_long_output_is_cut_after_it_is_cleaned():
    """The end is kept, on one line; a cut inside a URL hides no password."""
    secret = "x" * evidence.OUTPUT_CHARACTERS
    shown = evidence.cleaned(f"https://u:{secret}@example.org/r\r\x1b[1m50%\n")
    assert shown == "https://***@example.org/r [1m50%"
    assert len(evidence.cleaned("ab " * 1000)) == evidence.OUTPUT_CHARACTERS
    assert evidence.partial_output(None) == evidence.partial_output(b"part") == ""
    # Cut before the search too, which would take seconds here.
    assert evidence.cleaned("://a" * 20_000 + "\nfatal: the end") == "fatal: the end"


def test_no_failed_call_s_output_is_logged_raw(monkeypatch, capsys):
    """gh's and git's own words are cleaned, and start no workflow command."""
    leak = "remote: ###[error]no https://u:hunter2@h/"
    monkeypatch.setattr(
        evidence,
        "limited",
        lambda *_args: subprocess.CompletedProcess([], 1, "", leak),
    )
    monkeypatch.setattr(evidence.time, "sleep", lambda _seconds: None)
    with pytest.raises(RuntimeError):
        evidence.list_runs("o/r", 5)
    assert evidence.github_serves(GITHUB, COMMIT) is False
    assert evidence.differing_paths(".", "origin", COMMIT, "HEAD") is None
    err = capsys.readouterr().err
    logged = "remote: ### [error]no https://***@h/"
    assert err.count(logged) == len(err.splitlines()) == evidence.GH_ATTEMPTS + 2


def test_a_hung_fetch_logs_what_it_had_written(stubbed, monkeypatch):
    """The timeout's one log line ends with it, cleaned; the exception, which
    recheck prints, carries only what, the limit and the time."""
    clock, _sent = stubbed
    lines = []
    monkeypatch.setattr(evidence, "log", lines.append)

    def hangs(_process, timeout):
        clock.now += timeout
        written = b"POST git-upload-pack (188 bytes)\nhttps://u:p@h/ \xff\rpart"
        raise subprocess.TimeoutExpired("git", timeout, stderr=written)

    limited_with(monkeypatch, clock, hangs)
    with pytest.raises(evidence.TimedOut, match=r"elapsed 60 s\)$"):
        evidence.limited("git fetch", 60, ["git", "fetch"])
    assert lines == [
        "timed out: git fetch (limit 60 s, elapsed 60 s); it had written: "
        "POST git-upload-pack (188 bytes) https://***@h/"
    ]


@pytest.mark.parametrize("workflow", ["release.yml", "sync-release.yml"])
def test_every_step_that_probes_can_ask_the_api(workflow):
    """Each step that runs select, wait or recheck sets GH_TOKEN for gh."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())["jobs"]
    probing_steps = [
        step
        for job in jobs.values()
        for step in job.get("steps", [])
        if re.search(
            r"release_evidence\.py (?:select|wait|recheck)", step.get("run", "")
        )
    ]
    assert len(probing_steps) >= 2
    for step in probing_steps:
        assert step["env"]["GH_TOKEN"] == "${{ github.token }}", step["name"]


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        ("https://github.com/o/r", "o/r"),
        ("https://github.com/o/r.git", "o/r"),
        ("https://x-access-token:t@github.com/o/r.git", "o/r"),
        ("git@github.com:o/r.x.git", "o/r.x"),
        ("ssh://git@github.com/o/r.git", None),
        ("https://github.com.example.org/o/r.git", None),
        ("https://example.org/github.com/o/r.git", None),
        ("/srv/git/r.git", None),
    ],
)
def test_only_a_github_remote_is_asked_about_by_api(monkeypatch, url, repo):
    """The API is asked about the remote's own repository, or not at all."""
    calls = probing(monkeypatch, api=(0, COMMIT))
    assert evidence.github_serves(url, COMMIT) is (repo is not None)
    asked = [command[2] for command in asked_github(calls)]
    assert asked == ([f"repos/{repo}/git/commits/{COMMIT}"] if repo else [])


def test_readability_is_decided_by_the_remote(tmp_path, capsys):
    """A commit the checkout holds but the remote does not serve is unreadable.

    An abandoned train branch can survive in an operator's checkout after
    the remote dropped it; release.yml's fresh clone could not read it, so
    neither may release.sh.
    """
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(work))
    git(work, "commit", "-q", "--allow-empty", "-m", "one")
    git(work, "push", "-q", "origin", "main")
    git(work, "checkout", "-q", "-b", "train")
    (work / "x.py").write_text("x = 1\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "local only")
    local = git(work, "rev-parse", "HEAD")
    assert evidence.differing_paths(str(work), "origin", local, "main") is None
    assert f"cannot fetch {local} from origin" in capsys.readouterr().err
    git(work, "push", "-q", "origin", "train")
    assert evidence.differing_paths(str(work), "origin", local, "main") == ["x.py"]


# ---------------------------------------------------------------------------
# A named run is also read directly; the listing alone decides (#730). These
# fake gh: `gh api` answers the named run's REST record, and each `gh run
# list` answers the next listing (a partial or stale page, then a fuller one).


def rest(number, sha, path=".github/workflows/ci.yml", **state):
    """A run as `gh api repos/OWNER/NAME/actions/runs/ID` reports it."""
    listed = run(number, sha, **state)
    return {
        "id": number,
        "head_sha": sha,
        "status": listed["status"],
        "conclusion": listed["conclusion"] or None,
        "display_title": listed["displayTitle"],
        "event": listed["event"],
        "path": path,
        "run_attempt": listed["attempt"],
    }


def fake_gh(monkeypatch, record, *listings):
    """Answer gh calls from record and listings; return the calls made.

    The last listing repeats once the others are used up, and pauses are
    recorded instead of slept.
    """
    calls, pauses, pages = [], [], list(listings)

    def fake(what, limit, command):
        calls.append(command[:2])
        if command[1] == "api":
            body = record
        else:
            body = pages.pop(0) if len(pages) > 1 else pages[0]
        return subprocess.CompletedProcess(command, 0, json.dumps(body), "")

    monkeypatch.setattr(evidence, "limited", fake)
    monkeypatch.setattr(evidence.time, "sleep", pauses.append)
    return calls, pauses


def choose(named, limit=100):
    """The deciding run's (id, status, conclusion), against the TREES diffs."""
    chosen, _ = evidence.choose(
        "o/r", limit, "tag", lambda base, target: TREES[base], named
    )
    return chosen and (
        chosen[0]["databaseId"],
        chosen[0]["status"],
        chosen[0]["conclusion"],
    )


def test_a_named_run_missing_from_every_listing_is_not_chosen(monkeypatch, capsys):
    """release.yml sees only the listing, so a run it omits never decides."""
    page = [run(78, "code")]
    calls, pauses = fake_gh(monkeypatch, rest(80, "same"), page)
    assert choose(80) is None
    err = capsys.readouterr().err
    assert "gh run list returned 1 of 100 requested runs" in err
    assert "run 80 is missing from the listing (listing 1 of 4, elapsed" in err
    assert "gave up re-reading the run listing" in err
    assert "(limit 4 listings, elapsed " in err
    assert [c[1] for c in calls] == ["api", "run", "run", "run", "run"]
    assert pauses == [10, 20, 30]


def test_a_fuller_listing_ends_the_retries(monkeypatch, capsys):
    """Once a re-read listing holds the named run, it decides and is used."""
    calls, pauses = fake_gh(
        monkeypatch, rest(80, "same"), [run(78, "code")], [run(80, "same")]
    )
    assert choose(80) == (80, "completed", "success")
    assert [c[1] for c in calls] == ["api", "run", "run"] and pauses == [10]
    assert "gave up" not in capsys.readouterr().err


def test_a_lagging_listing_is_re_read_until_it_agrees(monkeypatch, capsys):
    """A listing that still shows the run pending gets time to catch up."""
    pending = run(80, "same", status="in_progress", conclusion="")
    calls, pauses = fake_gh(monkeypatch, rest(80, "same"), [pending], [run(80, "same")])
    assert choose(80) == (80, "completed", "success") and pauses == [10]
    assert "shows run 80 as in_progress/, not completed/success" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize(
    ("listed", "direct"),
    [
        # A re-run keeps its run id: the listing can hold the old success
        # while the direct read sees the re-run pending or failed.
        ({}, {"status": "in_progress", "conclusion": ""}),
        ({}, {"conclusion": "failure"}),
        ({"conclusion": "failure"}, {}),
    ],
)
def test_a_persistent_state_disagreement_is_refused(
    monkeypatch, capsys, listed, direct
):
    """Neither the listing nor the direct read alone decides: no run does."""
    calls, pauses = fake_gh(
        monkeypatch, rest(80, "same", **direct), [run(80, "same", **listed)]
    )
    assert choose(80) is None
    assert len(calls) == 5 and pauses == [10, 20, 30]
    assert "no run decides, so the caller refuses" in capsys.readouterr().err


def test_pending_conclusions_match_across_rest_and_the_listing(monkeypatch):
    """REST's null and the listing's "" (or null) both mean no conclusion yet."""
    direct = rest(80, "same", status="queued", conclusion="")
    assert direct["conclusion"] is None
    for conclusion in ("", None):
        queued = run(80, "same", status="queued", conclusion=conclusion)
        calls, pauses = fake_gh(monkeypatch, direct, [queued])
        assert choose(80) == (80, "queued", conclusion) and pauses == []


def test_a_newer_full_run_on_an_equivalent_tree_is_refused(monkeypatch, capsys):
    """Naming a run never skips the rule: a newer run on the tree means none."""
    page = [run(81, "docs", conclusion="failure"), run(80, "same")]
    calls, pauses = fake_gh(monkeypatch, rest(80, "same"), page)
    assert choose(80) is None
    assert "run 81 decides instead of run 80" in capsys.readouterr().err
    assert len(calls) == 5 and pauses == [10, 20, 30]
    # Without a named run (release.yml), that newer failure decides.
    fake_gh(monkeypatch, None, page)
    assert choose(None) == (81, "completed", "failure")
    # The newest run on the same commit withdraws the named one's success.
    page = [run(81, "same", conclusion="cancelled"), run(80, "same")]
    fake_gh(monkeypatch, rest(80, "same"), page)
    assert choose(80) is None
    fake_gh(monkeypatch, None, page)
    assert choose(None) == (81, "completed", "cancelled")


@pytest.mark.parametrize(
    "record",
    [
        rest(80, "same", title="CI (jobs: affected)"),
        rest(80, "same", event="push"),
        rest(80, "same", path=".github/workflows/release.yml"),
    ],
)
def test_a_named_run_that_is_not_a_full_ci_dispatch_is_never_merged(
    monkeypatch, capsys, record
):
    """Another title, event or workflow file cannot become evidence."""
    calls, pauses = fake_gh(monkeypatch, record, [])
    assert choose(80) is None
    assert "run 80 is not a 'CI (jobs: all)' or 'CI (stewardship: all)' " in (
        capsys.readouterr().err
    )
    assert len(calls) == 2 and pauses == []


def test_a_named_run_on_a_code_different_tree_is_not_waited_for(monkeypatch, capsys):
    """No listing could make it decide, so the listing is read once."""
    calls, pauses = fake_gh(monkeypatch, rest(80, "code"), [])
    assert choose(80) is None
    assert "differs from tag beyond docs-safe paths" in capsys.readouterr().err
    assert len(calls) == 2 and pauses == []


def test_without_a_named_run_one_listing_decides(monkeypatch, capsys):
    """release.yml names no run: one listing, its size logged, no gh api."""
    calls, pauses = fake_gh(monkeypatch, None, [run(78, "code")])
    assert choose(None, limit=5) is None
    assert [c[1] for c in calls] == ["run"] and pauses == []
    assert "gh run list returned 1 of 5 requested runs" in capsys.readouterr().err


def test_select_prints_the_listed_decision(monkeypatch, capsys):
    """The command line passes --run and --retry-seconds through."""
    listed = run(80, "same", status="in_progress", conclusion="")
    _, pauses = fake_gh(
        monkeypatch, rest(80, "same", status="in_progress", conclusion=""), [listed]
    )
    monkeypatch.setattr(evidence, "differing_paths", lambda *args: TREES[args[2]])
    argv = ["select", "--repo", "o/r", "--commit", "tag", "--run", "80"]
    assert evidence.main([*argv, "--retry-seconds", "0"]) == 0
    assert capsys.readouterr().out == "80\tin_progress\t-\tsame\t0\t1\n"
    assert pauses == []
    # Missing from every listing: nothing is printed, so release.sh refuses.
    _, pauses = fake_gh(monkeypatch, rest(80, "same"), [])
    assert evidence.main([*argv, "--retry-seconds", "0"]) == 0
    assert capsys.readouterr().out == "" and pauses == [0, 0, 0]


def test_select_names_the_attempt_of_a_re_run(monkeypatch, capsys):
    """A run that passed after its failed jobs were re-run says so (#158).

    It is still evidence; the attempt only makes the rerun visible to
    release.yml, release.sh, merge-train.sh and the main push check. A
    listing without the field, as the scripted gh stand-ins in
    test_ops_scripts.py write, reads as attempt 1.
    """
    fake_gh(monkeypatch, None, [run(81, "docs", attempt=3)])
    monkeypatch.setattr(evidence, "differing_paths", lambda *args: TREES[args[2]])
    assert evidence.main(["select", "--repo", "o/r", "--commit", "tag"]) == 0
    assert capsys.readouterr().out == "81\tcompleted\tsuccess\tdocs\t2\t3\n"
    legacy = run(82, "same")
    del legacy["attempt"]
    fake_gh(monkeypatch, None, [legacy])
    assert evidence.main(["select", "--repo", "o/r", "--commit", "tag"]) == 0
    assert capsys.readouterr().out == "82\tcompleted\tsuccess\tsame\t0\t1\n"


# `wait` (#2209): release.yml's polling loop as a subcommand, for Sync's
# release workflow. Purely additive: select's own tests above are unchanged.
WAIT = ["wait", "--repo", "o/r", "--commit", "tag", "--product", "sync"]


def waiting(monkeypatch, *listings, record=None, trees=TREES):
    """fake_gh for wait, with a clock that advances only by its pauses."""
    calls, pauses = fake_gh(monkeypatch, record, *listings)
    monkeypatch.setattr(evidence.time, "monotonic", lambda: float(sum(pauses)))
    monkeypatch.setattr(evidence, "differing_paths", lambda *args: trees[args[2]])
    return calls, pauses


def test_wait_polls_until_the_deciding_run_passes(monkeypatch, capsys):
    """A queued run is polled a minute apart; its pass prints select's line."""
    queued = run(80, "same", status="in_progress", conclusion="")
    _, pauses = waiting(monkeypatch, [queued], [queued], [run(80, "same")])
    monkeypatch.setattr(evidence, "product_conclusion", lambda *a: "success")
    assert evidence.main(WAIT) == 0
    out, err = capsys.readouterr()
    assert out == "80\tcompleted\tsuccess\tsame\t0\t1\n"
    assert pauses == [60, 60]
    assert err.count("full CI run 80 on same: in_progress; waiting") == 2
    assert evidence.DEADLINE is None


def test_wait_refuses_a_cancelled_run(monkeypatch, capsys):
    """A cancelled run is no evidence: product_conclusion keeps its
    conclusion without reading jobs, and the wait ends with 1."""
    calls, _ = waiting(monkeypatch, [run(80, "same", conclusion="cancelled")])
    assert evidence.main(WAIT) == 1
    assert "full CI run 80 on same did not pass (cancelled)" in capsys.readouterr().err
    assert [call[1] for call in calls] == ["run"]
    assert evidence.DEADLINE is None


def test_wait_refuses_a_sync_run_without_passing_sync_jobs(monkeypatch, capsys):
    """A run that passed but skipped a Sync job (sync-image here) is
    "incomplete" for Sync, read from the run's jobs, and refused."""
    record = jobs_record(("sync-image", "skipped"))
    waiting(monkeypatch, [run(80, "same")], record=record)
    assert evidence.main(WAIT) == 1
    err = capsys.readouterr().err
    assert "run 80 lacks passing sync jobs: ['sync-image']" in err
    assert "full CI run 80 on same did not pass (incomplete)" in err


def test_wait_refuses_a_failed_run(monkeypatch, capsys):
    """A completed run that failed for the product ends the wait with 1."""
    waiting(monkeypatch, [run(80, "same", conclusion="failure")])
    monkeypatch.setattr(evidence, "product_conclusion", lambda *a: "failure")
    assert evidence.main(WAIT) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "full CI run 80 on same did not pass (failure)" in err


def test_wait_gives_a_new_run_some_polls_to_appear(monkeypatch, capsys):
    """No qualifying run after --appear-polls polls is a refusal."""
    _, pauses = waiting(monkeypatch, [])
    assert evidence.main([*WAIT, "--appear-polls", "3"]) == 1
    assert pauses == [60, 60]
    assert "no full CI run for sync exists on tag" in capsys.readouterr().err


def test_wait_refuses_an_unreadable_newer_run(monkeypatch, capsys):
    """A newer run whose commit cannot be fetched is no evidence to wait on."""
    waiting(monkeypatch, [run(80, "gone")])
    assert evidence.main(WAIT) == 1
    assert "its commit gone cannot be fetched" in capsys.readouterr().err


def test_wait_times_out_with_what_the_limit_and_the_time_spent(monkeypatch, capsys):
    """Past --total-seconds it exits 3 and logs what, the limit and the time
    spent; the last pause is cut to the time left, not skipped."""
    queued = run(80, "same", status="queued", conclusion="")
    _, pauses = waiting(monkeypatch, [queued])
    argv = [*WAIT, "--total-seconds", "150", "--interval", "60"]
    assert evidence.main(argv) == evidence.TIMEOUT_STATUS
    assert pauses == [60, 60, 30]
    err = capsys.readouterr().err
    assert (
        "timed out waiting for full CI evidence for sync at tag: limit 150s, "
        "elapsed 150s, 3 polls"
    ) in err
    assert evidence.DEADLINE is None


def test_wait_uses_a_budget_shorter_than_its_interval(monkeypatch, capsys):
    """A budget below one interval still waits it out before giving up."""
    queued = run(80, "same", status="queued", conclusion="")
    _, pauses = waiting(monkeypatch, [queued])
    assert evidence.main([*WAIT, "--total-seconds", "30"]) == evidence.TIMEOUT_STATUS
    assert pauses == [30]
    assert "limit 30s, elapsed 30s, 1 polls" in capsys.readouterr().err


def test_wait_refuses_a_result_that_arrives_after_its_deadline(monkeypatch, capsys):
    """A poll that itself outlasts the budget ends the wait, even on a pass."""
    now = [0.0]

    def slow_selection(_args):
        now[0] += 180
        return (80, "completed", "failure", "same", 0, 1), []

    monkeypatch.setattr(evidence.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(evidence, "selection", slow_selection)
    assert evidence.main([*WAIT, "--total-seconds", "1"]) == evidence.TIMEOUT_STATUS
    out, err = capsys.readouterr()
    assert out == ""
    # The late result is not accepted, but a late failure is still named.
    assert (
        "discarded a result that arrived after the deadline: full CI run 80 "
        "on same: completed, failure"
    ) in err
    assert "limit 1s, elapsed 180s, 1 polls" in err


def test_the_deadline_caps_each_call_and_retry_pause(monkeypatch, capsys):
    """While wait's DEADLINE is set, limited() and nap() stop at it; unset,
    both behave as before."""
    monkeypatch.setattr(evidence, "DEADLINE", time.monotonic() + 1)
    started = time.monotonic()
    with pytest.raises(evidence.TimedOut, match=r"a sleeper \(limit 1 s"):
        evidence.limited("a sleeper", 30, ["sleep", "30"])
    assert time.monotonic() - started < 10
    naps = []
    monkeypatch.setattr(evidence.time, "sleep", naps.append)
    monkeypatch.setattr(evidence, "DEADLINE", time.monotonic() + 5)
    evidence.nap(60)
    assert 0 < naps[0] <= 5
    monkeypatch.setattr(evidence, "DEADLINE", time.monotonic() - 1)
    with pytest.raises(evidence.TimedOut):
        evidence.nap(60)
    assert "timed out: wait's deadline, before a retry" in capsys.readouterr().err
    # Past the deadline, limited() starts nothing.
    monkeypatch.setattr(evidence.subprocess, "Popen", None)
    with pytest.raises(evidence.TimedOut):
        evidence.limited("gh run list", 30, ["true"])
    assert "timed out: wait's deadline, before gh run list" in capsys.readouterr().err
    monkeypatch.undo()
    naps = []
    monkeypatch.setattr(evidence.time, "sleep", naps.append)
    monkeypatch.setattr(evidence, "DEADLINE", None)
    evidence.nap(60)
    assert naps[-1] == 60
    assert evidence.limited("a quick one", 30, ["true"]).returncode == 0


def real_gh(monkeypatch, tmp_path, listing, record, delay=0):
    """A stand-in gh process answering `gh run list` with listing (after
    delay seconds) and `gh api` with record, so wait runs through the real
    limited() with its DEADLINE set.

    The stand-in is a Python script run by this interpreter, not an
    executable on PATH: the image's Compose services mount /tmp noexec.
    """
    (tmp_path / "list.json").write_text(json.dumps(listing))
    (tmp_path / "api.json").write_text(json.dumps(record))
    script = tmp_path / "gh.py"
    script.write_text(
        "import pathlib, sys, time\n"
        "here = pathlib.Path(__file__).parent\n"
        "if sys.argv[1] == 'api':\n"
        "    print((here / 'api.json').read_text())\n"
        "    sys.exit(0)\n"
        f"time.sleep({delay})\n"
        "print((here / 'list.json').read_text())\n"
    )
    real_limited = evidence.limited

    def through_the_stand_in(what, limit, command):
        """The real limited(), with gh replaced by the stand-in."""
        if command[0] == "gh":
            command = [sys.executable, str(script), *command[1:]]
        return real_limited(what, limit, command)

    monkeypatch.setattr(evidence, "limited", through_the_stand_in)
    monkeypatch.setattr(evidence, "differing_paths", lambda *args: TREES[args[2]])


def test_wait_runs_its_calls_through_the_real_limited(monkeypatch, tmp_path, capsys):
    """With the real limited(), a passing Sync run is printed and the
    deadline is cleared afterwards."""
    real_gh(monkeypatch, tmp_path, [run(80, "same")], jobs_record())
    assert evidence.main([*WAIT, "--total-seconds", "60"]) == 0
    assert capsys.readouterr().out == "80\tcompleted\tsuccess\tsame\t0\t1\n"
    assert evidence.DEADLINE is None


def test_the_real_limited_stops_a_call_at_waits_deadline(monkeypatch, tmp_path, capsys):
    """A gh call that would outlast --total-seconds is stopped at the
    deadline, not at its own longer limit, and wait names the overall limit."""
    real_gh(monkeypatch, tmp_path, [run(80, "same")], jobs_record(), delay=30)
    started = time.monotonic()
    argv = [*WAIT, "--total-seconds", "2"]
    assert evidence.main(argv) == evidence.TIMEOUT_STATUS
    assert time.monotonic() - started < 15
    assert "timed out waiting for full CI evidence for sync at tag: limit 2s" in (
        capsys.readouterr().err
    )
    assert evidence.DEADLINE is None


def test_wait_exits_3_when_a_call_times_out(monkeypatch, capsys):
    """A git or gh call past its own limit ends the wait as select's would,
    without claiming the overall limit ran out."""

    def slow(*_args):
        raise evidence.TimedOut("gh run list")

    monkeypatch.setattr(evidence, "list_runs", slow)
    assert evidence.main(WAIT) == evidence.TIMEOUT_STATUS
    assert "timed out waiting for full CI evidence" not in capsys.readouterr().err


def test_wait_names_its_limit_when_the_deadline_cuts_a_call_short(monkeypatch, capsys):
    """A call the deadline cut short logs the overall limit and time spent."""
    now = [0.0]

    def cut_short(_args):
        now[0] += 90
        raise evidence.TimedOut("gh run list (limit 60 s, elapsed 60 s)")

    monkeypatch.setattr(evidence.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(evidence, "selection", cut_short)
    assert evidence.main([*WAIT, "--total-seconds", "60"]) == evidence.TIMEOUT_STATUS
    assert "limit 60s, elapsed 90s, 1 polls" in capsys.readouterr().err


def test_wait_refuses_when_gh_fails_every_attempt(monkeypatch, capsys):
    """gh failing every attempt is exit 1 with its reason, as select's."""

    def broken(_args):
        raise RuntimeError("gh run list failed")

    monkeypatch.setattr(evidence, "selection", broken)
    assert evidence.main(WAIT) == 1
    assert "gh run list failed" in capsys.readouterr().err
    assert evidence.DEADLINE is None


@pytest.mark.parametrize(
    "extra",
    [
        ["--interval", "0"],
        ["--total-seconds", "-5"],
        ["--appear-polls", "0"],
        ["--run", "80"],
        ["--retry-seconds", "0"],
    ],
)
def test_wait_refuses_unbounded_or_unsupported_options(extra, capsys):
    """Zero or negative bounds would spin or never wait; --run (and its retry
    pause) belongs to select, where a lagging listing is reported as such."""
    with pytest.raises(SystemExit) as stopped:
        evidence.main([*WAIT, *extra])
    assert stopped.value.code == 2
    capsys.readouterr()


RETIREMENT = "src/parishkit/stewardship/schema/migrations/0171_retire_digests.sql"
CONVERSION = "src/parishkit/stewardship/schema/migrations/0161_report_conversion.sql"


def test_the_release_order_table_names_real_frozen_files():
    """Both sides of every row exist, so a renumber cannot silently disarm it."""
    assert evidence.EARLIER_RELEASE_REQUIRED[RETIREMENT] == CONVERSION
    for later, earlier in evidence.EARLIER_RELEASE_REQUIRED.items():
        assert (ROOT / later).is_file() and (ROOT / earlier).is_file()


@pytest.mark.parametrize(
    "tree, previous_tag, previous, refused",
    [
        # Retirement and conversion in one release: refused.
        ({RETIREMENT, CONVERSION}, "v1.0.0", set(), True),
        # No earlier release at all: refused.
        ({RETIREMENT, CONVERSION}, None, set(), True),
        # The conversion already shipped: allowed.
        ({RETIREMENT, CONVERSION}, "v1.0.0", {CONVERSION}, False),
        # No retirement in the tree: nothing to check.
        ({CONVERSION}, "v1.0.0", set(), False),
    ],
)
def test_order_refusals(tree, previous_tag, previous, refused):
    """A later file needs an earlier release that already had its prerequisite."""
    refusals = evidence.order_refusals(
        tree.__contains__, previous_tag, previous.__contains__
    )
    assert bool(refusals) is refused
    if refused:
        assert RETIREMENT in refusals[0] and CONVERSION in refusals[0]
        assert f"previous release ({previous_tag or 'none'})" in refusals[0]


def commit_files(work, message, *paths):
    """Add each path (empty) to the checkout and commit; return the SHA."""
    for path in paths:
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text("-- frozen\n")
    git(work, "add", "-A")
    git(work, "commit", "-q", "--allow-empty", "-m", message)
    return git(work, "rev-parse", "HEAD")


@pytest.mark.parametrize("annotated", [True, False])
def test_release_order_reads_the_remotes_previous_release(tmp_path, capsys, annotated):
    """Only a release tag that is an ancestor counts, highest first, whether
    annotated (to v1.48.0) or Release Please's lightweight one (#3241)."""
    work = checkout_with_remote(tmp_path)
    commit_files(work, "base")
    git(work, "tag", "-a", "v1.9.0", "-m", "old release")
    converting = commit_files(work, "conversion", CONVERSION)
    head = commit_files(work, "retirement", RETIREMENT)
    git(work, "push", "-q", "--tags", "origin", "main")
    args = ["release-order", "--checkout", str(work), "--commit", head]
    assert evidence.release_order(str(work), "origin", head)
    assert evidence.main(args) == 1
    assert "previous release (v1.9.0)" in capsys.readouterr().err
    # The converting commit released (v1.10.0 sorts above v1.9.0
    # numerically): the retirement may follow.
    options = ["-a", "-m", "converting release"] if annotated else []
    git(work, "tag", *options, "v1.10.0", converting)
    git(work, "push", "-q", "origin", "v1.10.0")
    assert evidence.previous_release(str(work), "origin", head) == (
        "v1.10.0",
        converting,
    )
    assert evidence.main(args) == 0
    # A higher release tag that is not an ancestor (another line) is skipped.
    git(work, "checkout", "-q", "--detach", "HEAD~2")
    commit_files(work, "elsewhere")
    git(work, "tag", "-a", "v9.0.0", "-m", "elsewhere")
    git(work, "push", "-q", "origin", "v9.0.0")
    assert evidence.previous_release(str(work), "origin", head)[0] == "v1.10.0"


def test_release_order_never_judges_a_release_against_itself(tmp_path, capsys):
    """release.yml asks once the tag exists (#3241), and names it: a tree that
    needs an earlier release would otherwise find its own."""
    work = checkout_with_remote(tmp_path)
    commit_files(work, "base")
    git(work, "tag", "stewardship-v1.49.0")
    head = commit_files(work, "both", CONVERSION, RETIREMENT)
    git(work, "tag", "stewardship-v1.50.0")
    git(work, "push", "-q", "--tags", "origin", "main")
    args = ["release-order", "--checkout", str(work), "--commit", head]
    assert evidence.main(args) == 0
    assert evidence.main([*args, "--releasing", "stewardship-v1.50.0"]) == 1
    assert "previous release (stewardship-v1.49.0)" in capsys.readouterr().err


def test_previous_release_names_what_the_release_order_compares_with(
    tmp_path, capsys, monkeypatch
):
    """release.yml's record names it as the oldest release this one upgrades
    from (#3216): never the release itself, nor one nobody published."""
    work = checkout_with_remote(tmp_path)
    commit_files(work, "base")
    git(work, "tag", "v1.23.0")
    commit_files(work, "next")
    git(work, "tag", "stewardship-v1.49.0")
    head = commit_files(work, "this")
    git(work, "tag", "stewardship-v1.50.0")
    git(work, "push", "-q", "--tags", "origin", "main")
    args = ["previous-release", "--checkout", str(work), "--commit", head]
    assert evidence.main([*args, "--releasing", "stewardship-v1.50.0"]) == 0
    assert capsys.readouterr().out == "stewardship-v1.49.0\n"
    monkeypatch.setattr(
        evidence.release_tags, "UNPUBLISHED_TAGS", ("stewardship-v1.49.0",)
    )
    assert evidence.main([*args, "--releasing", "stewardship-v1.50.0"]) == 0
    assert capsys.readouterr().out == "v1.23.0\n"
    # None at all: refused, with nothing on standard output for the record.
    first = git(work, "rev-list", "--max-parents=0", "HEAD")
    assert evidence.main([*args[:-1], first, "--releasing", "v1.23.0"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no release before" in captured.err


def test_previous_release_must_be_a_lower_version(tmp_path, capsys):
    """The record's min_from_version can never be the release itself or a
    later one (#3216): refused before release.yml builds anything."""
    work = checkout_with_remote(tmp_path)
    commit_files(work, "base")
    git(work, "tag", "stewardship-v1.49.0")
    head = commit_files(work, "this")
    git(work, "push", "-q", "--tags", "origin", "main")
    args = ["previous-release", "--checkout", str(work), "--commit", head]
    for releasing in ("stewardship-v1.49.0-not-a-tag", "stewardship-v1.48.9"):
        assert evidence.main([*args, "--releasing", releasing]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert f"{releasing} is not a higher version than stewardship-v1.49.0" in (
            captured.err
        )
    assert evidence.main([*args, "--releasing", "stewardship-v1.49.1"]) == 0
    assert capsys.readouterr().out == "stewardship-v1.49.0\n"


def test_what_compares_with_the_previous_release_skips_an_unpublished_one(
    tmp_path, capsys, monkeypatch
):
    """A failed release keeps its tag (#3339), but no site ever ran it: what
    it would have shipped has not shipped, and no upgrade starts from it."""
    from .database import test_upgrade_parity_postgresql as parity

    work = checkout_with_remote(tmp_path)
    commit_files(work, "base")
    git(work, "tag", "stewardship-v1.50.0")
    commit_files(work, "conversion", CONVERSION)
    git(work, "tag", "stewardship-v1.51.0")
    head = commit_files(work, "retirement", RETIREMENT)
    git(work, "push", "-q", "--tags", "origin", "main")
    monkeypatch.setattr(parity, "ROOT", work)
    git(work, "commit", "-q", "--allow-empty", "-m", "mend")
    git(work, "tag", "stewardship-v1.51.1")  # Parity never starts at HEAD itself.
    args = ["release-order", "--checkout", str(work), "--commit", head]

    def unpublished(*names):
        # Never the real list, which may name these very versions one day.
        for tags in (evidence.release_tags, parity.release_tags):
            monkeypatch.setattr(tags, "UNPUBLISHED_TAGS", names)

    unpublished()
    assert evidence.main(args) == 0
    # A forgotten entry shows here, before release.sh merges.
    assert "comparing with stewardship-v1.51.0;" in capsys.readouterr().err
    assert parity.previous_release() == "stewardship-v1.51.0"
    unpublished("stewardship-v1.15.0")
    with pytest.raises(pytest.fail.Exception, match="stewardship-v1.15.0"):
        parity.previous_release()
    unpublished("stewardship-v1.51.0")
    assert evidence.main(args) == 1
    assert "previous release (stewardship-v1.50.0)" in capsys.readouterr().err
    assert parity.previous_release() == "stewardship-v1.50.0"


def test_the_parity_tests_floor_is_a_tag_no_newer_than_the_previous_release(
    tmp_path, monkeypatch
):
    """The upgrade-parity test also upgrades from the floor (HT-R-015,
    #3517): a floor newer than the previous release, or with no tag in the
    checkout, fails clearly instead of testing nothing."""
    from .database import test_upgrade_parity_postgresql as parity

    work = checkout_with_remote(tmp_path)
    commit_files(work, "base")
    git(work, "tag", "stewardship-v1.50.0")
    commit_files(work, "next")
    git(work, "tag", "stewardship-v1.51.0")
    monkeypatch.setattr(parity, "ROOT", work)

    def floor(version):
        monkeypatch.setattr(parity.release_tags, "UPGRADE_FLOOR", version)

    floor("1.50.0")
    assert parity.floor_release("stewardship-v1.51.0") == "stewardship-v1.50.0"
    assert parity.floor_release("stewardship-v1.50.0") == "stewardship-v1.50.0"
    floor("1.51.0")
    with pytest.raises(pytest.fail.Exception, match="is newer than stewardship-v1.50"):
        parity.floor_release("stewardship-v1.50.0")
    floor("1.49.0")
    with pytest.raises(pytest.fail.Exception, match="has no tag stewardship-v1.49.0"):
        parity.floor_release("stewardship-v1.51.0")
    floor("1.50")
    with pytest.raises(pytest.fail.Exception, match="is no version"):
        parity.floor_release("stewardship-v1.51.0")
    # A release whose run failed for good, which no host runs (#3339).
    floor("1.50.0")
    monkeypatch.setattr(
        parity.release_tags, "UNPUBLISHED_TAGS", ("stewardship-v1.50.0",)
    )
    with pytest.raises(pytest.fail.Exception, match="was never published"):
        parity.floor_release("stewardship-v1.51.0")


@pytest.mark.parametrize("floor", ["stewardship-v1.51.0", "stewardship-v1.50.0"])
def test_the_parity_test_from_the_floor_never_skips(tmp_path, monkeypatch, floor):
    """CI's database runs turn a skip into a failure (--require-no-skips),
    so when the floor is the previous release, which the other parity test
    upgrades from, the floor's test passes without running it again; below
    it, it runs the upgrade from the floor (#3517)."""
    from .database import test_upgrade_parity_postgresql as parity

    ran = []
    monkeypatch.setattr(parity, "previous_release", lambda: "stewardship-v1.51.0")
    monkeypatch.setattr(parity, "floor_release", lambda previous: floor)
    monkeypatch.setattr(
        parity,
        "assert_upgrade_matches_fresh_install",
        lambda tag, path: ran.append((tag, path)),
    )
    parity.test_the_floor_upgraded_matches_fresh_install(tmp_path)
    assert ran == ([] if floor == "stewardship-v1.51.0" else [(floor, tmp_path)])


def test_unpublished_tags_are_full_release_tag_names():
    """A bare version or a misspelled tag would be skipped by nothing."""
    tags = evidence.release_tags
    assert all(
        tag.startswith(tags.TAG_PREFIX) and tags.tag_version(tag)
        for tag in tags.UNPUBLISHED_TAGS
    )


def test_previous_release_ranks_both_tag_prefixes_by_version(tmp_path):
    """Old vX.Y.Z and new stewardship-vX.Y.Z tags rank together (#2203).

    After the switch the old tags stay the history: a v1.23.0 ancestor is
    still found when no scoped tag is, the highest version wins whatever its
    prefix, and a version tagged under both prefixes counts once (as
    stewardship-v).
    """
    work = checkout_with_remote(tmp_path)
    old = commit_files(work, "conversion", CONVERSION)
    git(work, "tag", "-a", "v1.23.0", "-m", "old prefix")
    head = commit_files(work, "retirement", RETIREMENT)
    # Non-release names are not releases.
    git(work, "tag", "-a", "stewardship-v1.24.0-rc1", "-m", "not a release")
    git(work, "tag", "-a", "sync-v9.0.0", "-m", "another product")
    git(work, "push", "-q", "--tags", "origin", "main")
    assert evidence.previous_release(str(work), "origin", head) == ("v1.23.0", old)
    assert evidence.release_order(str(work), "origin", head) == []
    # The scoped release outranks the old one ...
    git(work, "tag", "-a", "stewardship-v1.24.0", "-m", "new prefix", old)
    git(work, "push", "-q", "origin", "stewardship-v1.24.0")
    assert evidence.previous_release(str(work), "origin", head) == (
        "stewardship-v1.24.0",
        old,
    )
    # ... and v1.100.0 outranks it numerically, not lexically.
    git(work, "tag", "-a", "v1.100.0", "-m", "old prefix", old)
    git(work, "push", "-q", "origin", "v1.100.0")
    assert evidence.previous_release(str(work), "origin", head)[0] == "v1.100.0"
    # One version under both prefixes counts once, as the scoped tag.
    git(work, "tag", "-a", "stewardship-v1.100.0", "-m", "both", old)
    git(work, "push", "-q", "origin", "stewardship-v1.100.0")
    assert evidence.previous_release(str(work), "origin", head)[0] == (
        "stewardship-v1.100.0"
    )
    # A same-version tag that is not an ancestor never hides one that is.
    git(work, "checkout", "-q", "--detach", old)
    elsewhere = commit_files(work, "elsewhere")
    git(work, "tag", "-a", "stewardship-v1.200.0", "-m", "elsewhere", elsewhere)
    git(work, "tag", "-a", "v1.200.0", "-m", "ancestor", old)
    git(work, "push", "-q", "origin", "stewardship-v1.200.0", "v1.200.0")
    assert evidence.previous_release(str(work), "origin", head) == ("v1.200.0", old)


def test_release_order_refuses_when_the_tags_cannot_be_listed(tmp_path, capsys):
    """An unreachable remote is a refusal (exit 1), never a pass."""
    work = checkout_with_remote(tmp_path)
    head = commit_files(work, "retirement", RETIREMENT)
    git(work, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    args = ["release-order", "--checkout", str(work), "--commit", head]
    assert evidence.main(args) == 1
    assert "cannot list the release tags on origin" in capsys.readouterr().err


# Product-aware evidence (#2208). TREES diffs that add other products' paths.
PRODUCT_TREES = {
    "sync": ["src/parishkit/sync/models.py", "tests/sync/test_models.py", "docs/a.md"],
    "stewardship": [
        "src/parishkit/stewardship/views.py",
        "tests/stewardship/test_x.py",
    ],
}
SHARED_PATHS = [
    "src/parishkit/config.py",
    "src/parishkit/syncing.py",
    "src/parishkit/sync",
    "tests/test_config.py",
    "tests/syncs/test_x.py",
    "tools/ci/affected.py",
    "deploy/stewardship/Dockerfile",
    ".github/workflows/ci.yml",
    "requirements/stewardship.txt",
    "requirements/dev.txt",
    "pyproject.toml",
    "README.md",
    ".dockerignore",
]


def product_select(runs, product, trees):
    """The deciding run's id for product, against the given diffs."""
    chosen = evidence.select(runs, "tag", lambda base, target: trees[base], product)
    return chosen and chosen[0]["databaseId"]


@pytest.mark.parametrize(
    ("title", "products"),
    [
        ("CI (jobs: all)", {"stewardship", "sync"}),
        ("CI (stewardship: all)", {"stewardship"}),
        ("CI (sync: all)", {"sync"}),
        ("CI (jobs: affected)", set()),
        ("CI (stewardship: affected)", set()),
        ("CI (sync: affected)", set()),
        ("CI (Sync: all)", set()),
    ],
)
def test_full_run_names_per_product(title, products):
    """Each product counts only its own full run names; affected runs never.

    "CI (jobs: all)" runs every product's jobs, so it counts for each.
    """
    for product in evidence.PRODUCTS:
        counted = product_select([run(1, "same", title=title)], product, TREES)
        assert (counted == 1) == (product in products), product


def test_stewardship_is_the_default_product():
    """Callers that pass no product get exactly the Stewardship decision."""
    assert evidence.DEFAULT_PRODUCT == "stewardship"
    for base in ("same", "docs", "code", "gone"):
        runs = [run(1, base), run(2, "same", title="CI (sync: all)")]
        assert evidence.select(runs, "tag", lambda b, t: TREES[b]) == evidence.select(
            runs, "tag", lambda b, t: TREES[b], "stewardship"
        )


def test_sync_paths_stewardship_ignores_never_reach_its_image():
    """Every path a Stewardship release may ignore is outside its image (#2208).

    A Stewardship release reuses a run that never saw a change to Sync's own
    paths only because the image cannot contain them: both build-context
    ignore files (#2449) must exclude every such tracked path. (The version
    files, which the image does hold, are checked for what they say instead:
    tests/test_release_please.py.)
    """
    tracked = tracked_paths()
    from .test_compose import ignore_pattern

    ignored = [
        path
        for path in tracked
        if evidence.ignorable("stewardship", path)
        and not evidence.docs_safe(path)
        and not evidence.release_file(path)
    ]
    assert ignored, "no Sync path to check"
    for name in (".dockerignore", "deploy/stewardship/Dockerfile.dockerignore"):
        rules = [
            (line.startswith("!"), ignore_pattern(line.removeprefix("!")))
            for line in (ROOT / name).read_text().splitlines()
            if line and not line.startswith("#")
        ]
        for path in ignored:
            # Docker applies rules in order; the last match wins.
            kept = [keep for keep, rule in rules if rule.fullmatch(path)]
            assert kept and not kept[-1], (name, path)


RELEASE_FILES = (
    ".release-please-manifest.json",
    "src/parishkit/stewardship/version.py",
    "src/parishkit/sync/version.py",
    "src/parishkit/statements/version.py",
)


def test_a_release_pull_requests_files_keep_every_run_valid():
    """The files a release pull request changes (#3241), and no others, keep
    a run on main's head before it valid for the merge commit it makes."""
    assert evidence.classifier.RELEASE_FILES == RELEASE_FILES
    changelogs = ["docs/changelog/stewardship.md", "docs/changelog/sync.md"]
    released = {"tag": [*RELEASE_FILES, *changelogs]}
    for product in (*evidence.PRODUCTS, evidence.ALL):
        title = "CI (jobs: all)"
        runs = [run(1, "tag", title=title)]
        assert product_select(runs, product, released) == 1, product
        # Any other change beside them still needs a fresh run.
        for other in (
            ".github/release-please/stewardship.json",
            "pyproject.toml",
            "src/parishkit/__init__.py",
            "src/parishkit/ui/version.py",
            "tools/version.py",
        ):
            more = {"tag": [*released["tag"], other]}
            assert product_select(runs, product, more) is None, (product, other)


def test_a_stewardship_release_does_not_cost_sync_its_evidence():
    """Stewardship's version file is its own path, and Stewardship has no fast
    tests to re-check it with, so counting it as changed Stewardship code
    would refuse every Sync release whose run predates a Stewardship one."""
    assert evidence.changed_products("sync", RELEASE_FILES) == []
    assert evidence.changed_products("stewardship", RELEASE_FILES) == []
    both = [*RELEASE_FILES, "src/parishkit/stewardship/cli.py"]
    assert evidence.changed_products("sync", both) == ["stewardship"]


def test_stewardship_evidence_ignores_only_sync_paths_and_version_files():
    """The intended changes: Sync's own paths (#2208), Statements' (#3413)
    and Release Please's version files (#3241) stop breaking the match.

    For every path in the repository, Stewardship's rule is docs-safe paths
    plus exactly those files and the two products' package and test trees,
    so every recorded Stewardship decision without them is unchanged.
    """
    # Statements' own roots too (#3413): it has no evidence of its own.
    sync_roots = (
        "src/parishkit/sync/",
        "tests/sync/",
        "src/parishkit/statements/",
        "tests/statements/",
    )
    for path in tracked_paths():
        expected = (
            evidence.docs_safe(path)
            or path.startswith(sync_roots)
            or path in RELEASE_FILES
        )
        assert evidence.ignorable("stewardship", path) == expected, path
    # The synthetic product and shared paths below say the same.
    for path in [*PRODUCT_TREES["sync"], *PRODUCT_TREES["stewardship"], *SHARED_PATHS]:
        expected = evidence.docs_safe(path) or path.startswith(sync_roots)
        assert evidence.ignorable("stewardship", path) == expected, path


@pytest.mark.parametrize(
    "path",
    [
        "deploy/stewardship/Dockerfile",
        "tools/stewardship-ops/release.sh",
        "requirements/browser.txt",
        "scripts/pk-stewardship/pk-stewardship",
        ".github/workflows/release.yml",
        "deploy/sync/compose.yaml",
        "tools/ci/affected.py",
        ".dockerignore",
    ],
)
def test_the_floor_is_never_one_products_own(path):
    """Tools, deploy, workflows, requirements and wrappers break every match.

    The classifier calls some of these Stewardship's own (so Sync's tests
    skip them), but they lie outside PRODUCT_ROOTS: a change there needs a
    fresh full run of every product (Administrator, 2026-11-02).
    """
    for product in evidence.PRODUCTS:
        assert not evidence.other_product_only(product, path), (product, path)


def test_a_too_broad_classifier_cannot_widen_evidence(monkeypatch):
    """Outside PRODUCT_ROOTS, a classifier that names a product changes nothing.

    A future OWNED pattern that also matched a shared module, a top-level
    test or a floor path must not let a release reuse a run that never saw
    the change.
    """
    monkeypatch.setattr(evidence.classifier, "product_of", lambda path: "sync")
    monkeypatch.setattr(evidence, "affects", lambda product, path: False)
    for path in [*SHARED_PATHS, "tests/test_import_boundary.py", "deploy/x"]:
        assert not evidence.ignorable("stewardship", path), path
    assert evidence.ignorable("stewardship", "src/parishkit/sync/apps.py")


@pytest.mark.parametrize(
    ("path", "ignored"),
    [
        ("src/parishkit/statements/pdf.py", True),
        ("tests/statements/test_pdf.py", True),
        ("docs/specs/statements/spec.md", True),
        # Its workflow and lock are the floor: outside its roots.
        (".github/workflows/statements.yml", False),
        ("requirements/statements.txt", False),
    ],
)
def test_statements_own_paths_spare_both_products(path, ignored):
    """Statements has no evidence of its own (OUTSIDE_PRODUCTS, #3413), but
    its own roots are another product's for both that do."""
    assert "statements" not in evidence.PRODUCTS
    for product in evidence.PRODUCTS:
        assert evidence.ignorable(product, path) is ignored, (product, path)
    assert not evidence.ignorable(evidence.ALL, path) or evidence.docs_safe(path)


def test_a_stewardship_only_file_under_its_roots_spares_sync():
    """A non-Markdown file the classifier gives Stewardship alone (#2207)."""
    path = "docs/specs/stewardship/traceability.yaml"
    assert evidence.classifier.product_of(path) == "stewardship"
    assert evidence.ignorable("sync", path)
    assert not evidence.ignorable("stewardship", path)


def test_another_products_own_paths_keep_a_run_valid():
    """A Sync-only difference leaves a Stewardship run valid, and back."""
    trees = {**TREES, **PRODUCT_TREES}
    assert product_select([run(1, "sync")], "stewardship", trees) == 1
    sync_run = run(2, "stewardship", title="CI (sync: all)")
    assert product_select([sync_run], "sync", trees) == 2
    # A product's own paths still break its own match.
    assert product_select([run(3, "stewardship")], "stewardship", trees) is None
    sync_run = run(4, "sync", title="CI (sync: all)")
    assert product_select([sync_run], "sync", trees) is None


@pytest.mark.parametrize("path", SHARED_PATHS)
def test_shared_paths_always_need_a_fresh_run(monkeypatch, path):
    """Shared code breaks every product's match, whatever affects() says.

    Administrator, 2026-11-02: a change outside the products' own roots
    always needs a fresh full Stewardship run before a Stewardship release.
    (test_a_too_broad_classifier_cannot_widen_evidence covers the owner.)
    """
    monkeypatch.setattr(evidence, "affects", lambda product, path: False)
    for product in evidence.PRODUCTS:
        assert not evidence.ignorable(product, path)
        trees = {"shared": [path]}
        title = "CI (sync: all)" if product == "sync" else "CI (jobs: all)"
        assert product_select([run(1, "shared", title=title)], product, trees) is None


def test_a_named_run_on_another_products_change_is_used(monkeypatch, capsys):
    """release.sh's --run path applies the same product rule as the listing."""
    trees = {**TREES, **PRODUCT_TREES}
    record = rest(80, "sync")
    fake_gh(monkeypatch, record, [run(80, "sync")])
    chosen, _ = evidence.choose("o/r", 100, "tag", lambda base, target: trees[base], 80)
    assert chosen[0]["databaseId"] == 80 and len(chosen[1]) == 3


def test_select_takes_a_product_on_the_command_line(monkeypatch, capsys):
    """--product sync ignores Stewardship's own full runs; a bad product exits 2."""
    fake_gh(monkeypatch, None, [run(81, "same", title="CI (stewardship: all)")])
    monkeypatch.setattr(evidence, "differing_paths", lambda *args: TREES[args[2]])
    argv = ["select", "--repo", "o/r", "--commit", "tag"]
    assert evidence.main([*argv, "--product", "sync"]) == 0
    assert capsys.readouterr().out == ""
    assert evidence.main([*argv, "--product", "stewardship"]) == 0
    assert capsys.readouterr().out == "81\tcompleted\tsuccess\tsame\t0\t1\n"
    with pytest.raises(SystemExit) as raised:
        evidence.main([*argv, "--product", "parish"])
    assert raised.value.code == 2


def test_a_product_never_ignores_its_own_paths(monkeypatch):
    """Even a classifier that says "unaffected" cannot hide a product's own code.

    other_product_only ignores only another product's paths, so a wrong
    affects() answer cannot let a Stewardship release ship Stewardship code
    that no full run ever saw.
    """
    monkeypatch.setattr(evidence, "affects", lambda product, path: False)
    for product in evidence.PRODUCTS:
        for path in PRODUCT_TREES[product]:
            if not evidence.docs_safe(path):
                assert not evidence.ignorable(product, path), (product, path)


def test_a_mixed_diff_needs_a_fresh_full_stewardship_run():
    """A Sync path plus a shared path is not ignorable: the shared path wins."""
    trees = {
        **TREES,
        **PRODUCT_TREES,
        "mixed": [PRODUCT_TREES["sync"][0], SHARED_PATHS[0]],
    }
    assert product_select([run(1, "mixed")], "stewardship", trees) is None
    # The Sync path alone would have been ignored.
    assert product_select([run(2, "sync")], "stewardship", trees) == 2


def test_the_command_line_defaults_to_stewardship(monkeypatch, capsys):
    """select with no --product decides exactly as --product stewardship."""
    fake_gh(
        monkeypatch, None, [run(83, "same"), run(84, "same", title="CI (sync: all)")]
    )
    monkeypatch.setattr(evidence, "differing_paths", lambda *args: TREES[args[2]])
    argv = ["select", "--repo", "o/r", "--commit", "tag"]
    assert evidence.main(argv) == 0
    default = capsys.readouterr().out
    assert evidence.main([*argv, "--product", "stewardship"]) == 0
    assert capsys.readouterr().out == default
    assert default.startswith("83\t")


# ci.yml's run-name, and the title it gives a dispatch of each input pair.
RUN_NAME = (
    "${{ github.event_name == 'workflow_dispatch' && (inputs.product == 'all' && "
    "format('CI (jobs: {0})', inputs.jobs) || "
    "format('CI ({0}: {1})', inputs.product, inputs.jobs)) || '' }}"
)


def dispatch_title(product, jobs):
    """The title RUN_NAME gives a dispatch of these inputs.

    Evaluated from RUN_NAME's own text, the way Actions does: its condition
    picks the first format() when inputs.product has the compared value,
    else the second, and each {N} takes the Nth argument.
    """
    (picked,) = re.findall(r"inputs\.product == '(\w+)'", RUN_NAME)
    formats = re.findall(r"format\('([^']*)', ([^)]*)\)", RUN_NAME)
    assert len(formats) == 2, RUN_NAME
    template, args = formats[0] if product == picked else formats[1]
    values = {"inputs.product": product, "inputs.jobs": jobs}
    return template.format(*(values[arg.strip()] for arg in args.split(",")))


def test_full_run_titles_follow_ci_run_name():
    """FULL_RUN_TITLES and ci.yml's run-name cannot drift apart (#2208).

    A product is told apart only by the dispatch's title, which ci.yml builds
    from its dispatch inputs. For every input pair: only a jobs=all dispatch
    may carry a full-run title, a product=all one counts for every product
    (and for a train, ALL), and a one-product one only for its product.
    Adding a dispatch input or option without a matching run-name and title
    change fails here.
    """
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    # PyYAML reads the bare `on:` key as the boolean true.
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"jobs", "product"}, "a new input must reach run-name"
    assert workflow["run-name"] == RUN_NAME
    assert inputs["product"]["options"] == ["all", *evidence.PRODUCTS]
    assert inputs["product"]["default"] == inputs["jobs"]["default"] == "all"
    for product in inputs["product"]["options"]:
        for jobs in inputs["jobs"]["options"]:
            title = dispatch_title(product, jobs)
            accepted = {
                p for p, names in evidence.FULL_RUN_TITLES.items() if title in names
            }
            if jobs != "all":
                expected = set()
            elif product == "all":
                expected = {*evidence.PRODUCTS, evidence.ALL}
            else:
                expected = {product}
            assert accepted == expected, title


def test_the_test_map_comes_from_stewardships_full_runs():
    """quality_select reads maps from exactly the runs Stewardship counts as full."""
    from parishkit.stewardship import quality_select

    assert evidence.FULL_RUN_TITLES["stewardship"] == quality_select.FULL_RUNS


MAIN_EVIDENCE = ROOT / "tools" / "ci" / "main-evidence.sh"


def test_main_tree_evidence_asks_every_product():
    """main-evidence.sh's product list is release_evidence.py's (#2208).

    It is main-tree-evidence's check and the nightly run's (#2787).
    """
    assert f'products="{" ".join(evidence.PRODUCTS)}"' in MAIN_EVIDENCE.read_text()


def test_nightly_runs_are_their_products_evidence():
    """Each nightly dispatch counts for exactly the products it was for (#2787).

    The nightly run dispatches "CI (jobs: all)" when no product is covered
    (every product's jobs, Sync's included, so it is each product's and a
    train's evidence), and "CI (sync: all)" or "CI (stewardship: all)" when
    one is, so the covered product's deciding run is never replaced. Those
    are also the on-demand dispatches the guide names; sync-release.yml
    asks for --product sync, which accepts both "CI (jobs: all)" and
    "CI (sync: all)".
    """
    (command,) = [
        line.strip()
        for line in MAIN_EVIDENCE.read_text().splitlines()
        if line.strip().startswith("gh workflow run ")
    ]
    assert '--ref main -f jobs=all -f product="${product}"' in command
    title = dispatch_title("all", "all")
    assert title == evidence.FULL_RUN_TITLE
    for product in (*evidence.PRODUCTS, evidence.ALL):
        assert title in evidence.FULL_RUN_TITLES[product], product
    for product in evidence.PRODUCTS:
        own = dispatch_title(product, "all")
        assert own in evidence.FULL_RUN_TITLES[product], product
        others = [p for p in (*evidence.PRODUCTS, evidence.ALL) if p != product]
        assert not [p for p in others if own in evidence.FULL_RUN_TITLES[p]]


# A product's evidence needs its own and the shared jobs green, not the
# whole run (#2208): a red sync-tests must not cost Stewardship its evidence.


# Every product's required jobs, which pass in a record unless named failed.
REQUIRED = sorted({job for jobs in evidence.REQUIRED_JOBS.values() for job in jobs})


def jobs_record(*failed, passed=None, total=None):
    """A run's jobs as the REST jobs endpoint reports them."""
    if passed is None:
        passed = [job for job in REQUIRED if job not in {name for name, _ in failed}]
    jobs = [{"name": name, "conclusion": "success"} for name in passed]
    jobs += [{"name": name, "conclusion": conclusion} for name, conclusion in failed]
    jobs.append({"name": "main-tree-evidence", "conclusion": "skipped"})
    return {"total_count": len(jobs) if total is None else total, "jobs": jobs}


def conclusion_of(monkeypatch, record, product="stewardship", **state):
    """product_conclusion of a completed run whose jobs are record."""
    calls = []

    def fake(what, command):
        calls.append(command)
        return record

    monkeypatch.setattr(evidence, "gh_json", fake)
    listed = run(1, "same", **{"conclusion": "failure", **state})
    return evidence.product_conclusion("o/r", listed, product), calls


@pytest.mark.parametrize(
    ("failed", "product", "expected"),
    [
        # Only another product's own job failed: this product passed.
        ([("sync-tests", "failure")], "stewardship", "success"),
        ([("sync-tests", "timed_out")], "stewardship", "success"),
        ([("stewardship-postgresql-shard (3)", "failure")], "sync", "success"),
        # The product's own job, or a shared one, failed: so did the product.
        ([("sync-tests", "failure")], "sync", "failure"),
        ([("stewardship-postgresql-shard (3)", "failure")], "stewardship", "failure"),
        ([("validate", "failure")], "stewardship", "failure"),
        ([("validate", "failure")], "sync", "failure"),
        ([("decide", "failure")], "stewardship", "failure"),
        ([("decide", "failure")], "sync", "failure"),
        ([("main-tree-evidence", "failure")], "stewardship", "failure"),
        # A cancelled job of the product's own never hides behind Sync's.
        (
            [("sync-tests", "failure"), ("stewardship-browser", "cancelled")],
            "stewardship",
            "failure",
        ),
        # A failed run with no failed job keeps its conclusion.
        ([], "stewardship", "failure"),
    ],
)
def test_a_product_needs_only_its_own_and_shared_jobs_green(
    monkeypatch, failed, product, expected
):
    """Each failed job counts against its own product and shared ones against all."""
    conclusion, calls = conclusion_of(monkeypatch, jobs_record(*failed), product)
    assert conclusion == expected
    assert calls == [
        ["gh", "api", "repos/o/r/actions/runs/1/jobs?filter=latest&per_page=100"]
    ]


def test_passing_pending_and_cancelled_runs_read_no_jobs(monkeypatch):
    """For Stewardship, only a failed run's jobs are read; others decide as before.

    A cancelled or timed-out run is never forgiven, even when only another
    product's jobs show it: jobs that never started may read as skipped.
    """
    for state, expected in (
        ({"conclusion": "success"}, "success"),
        ({"status": "in_progress", "conclusion": ""}, ""),
        ({"conclusion": "cancelled"}, "cancelled"),
        ({"conclusion": "timed_out"}, "timed_out"),
    ):
        conclusion, calls = conclusion_of(monkeypatch, None, "stewardship", **state)
        assert (conclusion, calls) == (expected, [])


@pytest.mark.parametrize("actions", [True, False])
def test_forgiving_another_products_failure_is_never_silent(
    monkeypatch, capsys, actions
):
    """A forgiven run is a warning: an annotation in Actions, a line elsewhere."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true" if actions else "")
    conclusion, _ = conclusion_of(monkeypatch, jobs_record(("sync-tests", "failure")))
    assert conclusion == "success"
    err = capsys.readouterr().err
    assert err.startswith("::warning::WARNING: " if actions else "WARNING: ")
    assert "only other products' jobs failed: sync-tests" in err


def test_a_gate_over_skipped_jobs_reads_as_not_run(monkeypatch, capsys):
    """A product=stewardship dispatch off main (#2814): Sync's jobs skipped,
    so only its gate failed. Stewardship still passes, and the warning says
    Sync did not run, not that it failed; one Sync job that ran keeps the
    plain warning."""
    sync_jobs = [name for name in evidence.REQUIRED_JOBS["sync"] if name != "validate"]
    own = [job for job in REQUIRED if job not in sync_jobs]
    skipped = [(name, "skipped") for name in sync_jobs if name != "sync"]
    record = jobs_record(("sync", "failure"), *skipped, passed=own)
    conclusion, _ = conclusion_of(monkeypatch, record)
    assert conclusion == "success"
    err = capsys.readouterr().err
    assert "other products' jobs did not run, so only their gates failed: sync" in err
    assert "only other products' jobs failed" not in err
    ran = [(name, "success" if name == "sync-tests" else c) for name, c in skipped]
    record = jobs_record(("sync", "failure"), *ran, passed=own)
    conclusion, _ = conclusion_of(monkeypatch, record)
    assert conclusion == "success"
    assert "only other products' jobs failed: sync\n" in capsys.readouterr().err


def test_a_run_with_unread_jobs_keeps_its_conclusion(monkeypatch, capsys):
    """More jobs than one page: nothing is forgiven on a partial view."""
    record = jobs_record(("sync-tests", "failure"), total=150)
    conclusion, _ = conclusion_of(monkeypatch, record)
    assert conclusion == "failure"
    assert "more jobs than one page" in capsys.readouterr().err


def test_select_prints_the_products_own_conclusion(monkeypatch, capsys):
    """select's CONCLUSION, which every caller reads, is the product's own."""
    fake_gh(monkeypatch, None, [run(85, "same", conclusion="failure")])
    monkeypatch.setattr(evidence, "differing_paths", lambda *args: TREES[args[2]])
    records = {
        "sync-only": jobs_record(("sync-tests", "failure")),
        "own": jobs_record(("stewardship-operational", "failure")),
    }
    argv = ["select", "--repo", "o/r", "--commit", "tag"]
    for name, conclusion in (("sync-only", "success"), ("own", "failure")):
        monkeypatch.setattr(
            evidence,
            "gh_json",
            lambda what, command, r=records[name]: (
                r if "jobs" in command[2] else [run(85, "same", conclusion="failure")]
            ),
        )
        assert evidence.main(argv) == 0
        assert capsys.readouterr().out == f"85\tcompleted\t{conclusion}\tsame\t0\t1\n"


def test_ci_jobs_lists_every_ci_job_and_its_product():
    """CI_JOBS is exactly ci.yml's jobs, so job ownership cannot drift (#2208).

    No job overrides its name, so a run's job names are the id plus a
    matrix suffix; an unknown job counts as shared, so it fails every
    product. No job needs another product's job: a failure there would skip
    it, and a skipped job reads as passed.
    """
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert set(evidence.CI_JOBS) == set(workflow["jobs"])
    for name, job in workflow["jobs"].items():
        assert "name" not in job, name
        needs = job.get("needs", [])
        for need in [needs] if isinstance(needs, str) else needs:
            assert evidence.job_product(need) in (None, evidence.job_product(name)), (
                name,
                need,
            )
    # Sync evidence means Sync's UI was checked too (#2458), its image
    # built and smoke-tested (#2209), its host tools' process rules
    # proved against real processes (#2225), and its merge gate passed
    # (#2814).
    assert evidence.REQUIRED_JOBS["sync"] == (
        "validate",
        "sync-tests",
        "sync-browser",
        "sync-image",
        "sync-process",
        "sync",
    )
    # That gate needs exactly the other jobs Sync evidence requires, and
    # decide, which is not required by name, so that full runs from before
    # it (#3334) still count: validate and every gate need it themselves.
    assert set(workflow["jobs"]["sync"]["needs"]) == (
        set(evidence.REQUIRED_JOBS["sync"]) - {"sync"} | {"decide"}
    )
    assert workflow["jobs"]["validate"]["needs"] == "decide"
    for product, required in evidence.REQUIRED_JOBS.items():
        assert "decide" not in required
        assert required[0] == "validate"
        assert {evidence.job_product(job) for job in required[1:]} == {product}
    assert evidence.job_product("sync-tests") == "sync"
    # One partition to a job, and two side by side (#4235).
    for runs in ("webkit:1/8", "firefox:1/8 firefox:8/8"):
        job = f"stewardship-browser-engine ({runs})"
        assert evidence.job_product(job) == "stewardship"
    # A job CI_JOBS does not know, even one named like a product's, is shared.
    assert evidence.job_product("sync-lint") is None


def test_a_full_run_fits_one_page_of_jobs():
    """product_conclusion reads one page of 100 jobs (and refuses a run with
    more), so a full run, every matrix entry counted, stays below that."""
    import itertools

    import yaml

    from parishkit.stewardship.quality_sharding import BROWSER_JOBS, database_plan

    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    total = 0
    for name, job in workflow["jobs"].items():
        matrix = job.get("strategy", {}).get("matrix", {})
        # The browser engines' matrix is decide's plan (#2788), which in a
        # full run is BROWSER_JOBS (test_browser_ci.py pins both).
        if name == "stewardship-browser-engine":
            assert matrix == {
                "runs": "${{ fromJSON(needs.decide.outputs.browser_jobs) }}"
            }
            matrix = {"runs": list(BROWSER_JOBS)}
        # So is Sync's (#3334), which a dispatch plans whole
        # (tests/test_ci_affected.py).
        if name == "sync-browser-engine":
            assert matrix == {
                "run": "${{ fromJSON(needs.decide.outputs.sync_browser_jobs) }}"
            }
            plan = evidence.load_tool("sync_browser", ROOT / "tools/ci/sync_browser.py")
            matrix = {"run": plan.browser_jobs("workflow_dispatch")}
            assert len(matrix["run"]) == 15
        # The shard matrix leaves jobs out only for a ready pull request's
        # empty own-diff selection (#2844); decide's output is empty in
        # every full run, so a full run leaves none out.
        if name == "stewardship-postgresql-shard":
            matrix = dict(matrix)
            assert matrix.pop("exclude") == (
                "${{ fromJSON(needs.decide.outputs.database_skip_jobs || '[]') }}"
            )
            # The rest is decide's plan, sixteen jobs in a full run (#4209).
            assert matrix == {
                "job": "${{ fromJSON(needs.decide.outputs.database_jobs) }}"
            }
            matrix = {"job": database_plan("workflow_dispatch")[1]}
        # Only list-valued axes, as every other matrix here is; include/exclude
        # or another expression would need GitHub's expansion rules to count.
        assert isinstance(matrix, dict)
        assert not {"include", "exclude"} & set(matrix)
        assert all(isinstance(axis, list) for axis in matrix.values())
        total += len(list(itertools.product(*matrix.values())))
    assert total < 100


def test_fake_gh_lists_every_required_job():
    """The ops tests' fake runs pass exactly the jobs evidence requires.

    test_ops_scripts.py is container_only, so its REQUIRED_JOBS is read from
    its text, never imported (PS-R-018).
    """
    import ast

    tree = ast.parse((ROOT / "tests/stewardship/test_ops_scripts.py").read_text())
    (required_jobs,) = [
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and [ast.unparse(target) for target in node.targets] == ["REQUIRED_JOBS"]
    ]
    assert set(required_jobs.split()) == set(REQUIRED)


def test_foreign_jobs_names_the_other_products_jobs(capsys):
    """release.sh's watch ignores exactly what product_conclusion forgives."""
    assert evidence.main(["foreign-jobs"]) == 0
    assert capsys.readouterr().out == (
        "sync-tests\nsync-process\nsync-podman\nsync-browser-engine\n"
        "sync-browser\nsync-image\nsync\n"
    )
    assert evidence.main(["foreign-jobs", "--product", "sync"]) == 0
    assert capsys.readouterr().out.split() == [
        job for job, product in evidence.CI_JOBS.items() if product == "stewardship"
    ]


@pytest.mark.parametrize(
    ("product", "missing"),
    [
        ("stewardship", "stewardship-browser"),
        ("stewardship", "validate"),
        ("sync", "sync-tests"),
    ],
)
def test_forgiveness_needs_the_products_own_jobs_to_have_run(
    monkeypatch, capsys, product, missing
):
    """A failed run whose own aggregate jobs never ran is no evidence (#2208).

    It says why, since release.sh's watch may have just reported that only
    ignored jobs failed.
    """
    other = "stewardship-postgresql" if product == "sync" else "sync-tests"
    passed = [job for job in REQUIRED if job not in (missing, other)]
    record = jobs_record((other, "failure"), (missing, "skipped"), passed=passed)
    conclusion, _ = conclusion_of(monkeypatch, record, product)
    assert conclusion == "failure"
    assert f"required jobs did not all pass: {missing}" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (jobs_record(), "success"),
        (jobs_record(passed=["validate"]), "incomplete"),
        (jobs_record(("sync-tests", "skipped")), "incomplete"),
        (jobs_record(total=150), "incomplete"),
    ],
)
def test_a_sync_success_needs_sync_tests_to_have_passed(monkeypatch, record, expected):
    """A full run from before sync-tests existed is no Sync evidence (#2208).

    A Stewardship success is never read (test_passing_pending_and_cancelled
    _runs_read_no_jobs), so every recorded Stewardship decision stands.
    """
    conclusion, calls = conclusion_of(monkeypatch, record, "sync", conclusion="success")
    assert conclusion == expected
    assert len(calls) == 1


# Landing a release train (merge-train.sh) is not a release: with
# --product all nothing is forgiven for any product (#2208).
# main-evidence.sh asks each product in turn instead.


def test_all_ignores_only_docs_safe_paths_and_version_files():
    """For every tracked path, ALL keeps the rule from before products, plus
    the version files (#3241), so a release merged beside a train does not
    cost the train its run."""
    for path in [*tracked_paths(), *PRODUCT_TREES["sync"], *SHARED_PATHS]:
        expected = evidence.docs_safe(path) or path in RELEASE_FILES
        assert evidence.ignorable(evidence.ALL, path) == expected, path
    assert evidence.FULL_RUN_TITLES[evidence.ALL] == {"CI (jobs: all)"}


def test_all_keeps_a_failed_runs_own_conclusion(monkeypatch):
    """A red sync-tests fails a train's landing, and no jobs are read."""
    record = jobs_record(("sync-tests", "failure"))
    conclusion, calls = conclusion_of(monkeypatch, record, evidence.ALL)
    assert (conclusion, calls) == ("failure", [])


def test_only_the_train_asks_for_all():
    """merge-train.sh passes --product all; releases and main's checks do not."""
    for path, wanted in (
        ("tools/stewardship-ops/merge-train.sh", True),
        # main-tree-evidence and the nightly run ask each product instead.
        ("tools/ci/main-evidence.sh", False),
        ("tools/stewardship-ops/release.sh", False),
        (".github/workflows/release.yml", False),
    ):
        # Comments may name the flag; only the commands count.
        code = "\n".join(
            line
            for line in (ROOT / path).read_text().splitlines()
            if not line.lstrip().startswith("#")
        )
        assert "release_evidence.py" in code, path
        assert ("--product all" in code) == wanted, path
