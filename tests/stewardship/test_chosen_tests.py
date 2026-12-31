"""The run by hand of a few chosen test files (#4408): which names
tools/ci/chosen_tests.py lets through, and that its workflow,
.github/workflows/stewardship-chosen-tests.yml, is set up like ci.yml's jobs
but can never pass for one of them."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from parishkit.stewardship import quality_browser, quality_ci, quality_template

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"
FILE = WORKFLOWS / "stewardship-chosen-tests.yml"
WORKFLOW = yaml.safe_load(FILE.read_text())
CI = yaml.safe_load((WORKFLOWS / "ci.yml").read_text())
JOBS = {"database": "chosen-database", "browser": "chosen-browser"}
DATABASE = "tests/stewardship/database/test_a_postgresql.py"
SECOND = "tests/stewardship/database/test_b_postgresql.py"
BROWSER = "tests/stewardship/browser/test_a.py"


def load(path):
    """A tool of the checkout as a module, by its path.

    No bytecode is written beside it: test_ops_scripts.py reads every entry
    of tools/stewardship-ops as a file (#4435).
    """
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    before, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
    return module


tool = load(ROOT / "tools/ci/chosen_tests.py")


def steps(job):
    """A job's steps by name, or by action for those without one."""
    return {
        step.get("name") or step["uses"].partition("@")[0]: step
        for step in job["steps"]
    }


@pytest.fixture
def tree(tmp_path):
    """A checkout with three test files, and files that are none."""
    folder = "tests/stewardship/database/"
    others = (folder + "conftest.py", folder + "sub/test_c.py", "tests/test_top.py")
    for name in (DATABASE, SECOND, BROWSER, *others):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()
    (tmp_path / folder / "test_folder.py").mkdir()
    return tmp_path


def test_existing_files_of_the_folder_are_chosen_once_each(tree):
    """In the order typed, whatever white space is between them."""
    typed = f" {SECOND}\n{DATABASE}\t{SECOND} "
    assert tool.chosen("database", typed, tree) == [SECOND, DATABASE]
    assert tool.chosen("browser", BROWSER, tree) == [BROWSER]


@pytest.mark.parametrize(
    "name",
    [
        BROWSER,  # The other kind's folder.
        "test_a_postgresql.py",
        "tests/stewardship/database",
        "tests/stewardship/database/",
        "tests/stewardship/database/conftest.py",
        "tests/stewardship/database/sub/test_c.py",
        "tests/stewardship/database/test_folder.py",
        "tests/stewardship/database/test_gone_postgresql.py",
        "tests/stewardship/database/../../test_top.py",
        "tests/stewardship/database/*",
        "tests/test_top.py",
        f"./{DATABASE}",
        f"/{DATABASE}",
        f"{DATABASE}::test_one",
        f"{DATABASE};id",
        "--collect-only",
        "-k",
    ],
)
def test_anything_else_is_refused_even_beside_a_good_file(tree, name):
    """One wrong name fails the list, and the message says which, and that a
    file's whole path is wanted."""
    with pytest.raises(ValueError, match="whole path, tests/stew") as caught:
        tool.chosen("database", f"{DATABASE} {name}", tree)
    assert repr(name) in str(caught.value)
    assert repr(DATABASE) not in str(caught.value)


@pytest.mark.parametrize("text", ["", " \n\t "])
def test_an_empty_list_is_an_error(tree, text):
    """pytest without a file would run the whole tree."""
    with pytest.raises(ValueError, match="name at least one database test file"):
        tool.chosen("database", text, tree)


def test_the_command_prints_one_line_or_fails(capsys):
    """The workflow takes the line; a refusal prints none and exits nonzero."""
    real = "tests/stewardship/browser/test_field_tips.py"
    tool.main(["browser", real])
    assert capsys.readouterr().out == f"{real}\n"
    for argv in (["browser", ""], ["browser", "-k"], ["unit", real], ["browser"], []):
        with pytest.raises(SystemExit) as caught:
            tool.main(argv)
        assert caught.value.code not in (None, 0)
        assert capsys.readouterr().out == ""


def test_the_run_can_never_pass_for_evidence():
    """Merge readiness, main's evidence and the release look for runs of
    ci.yml by file and title, and the merge rules for a check by its job's
    name: this workflow shares none of them, whatever the branch is called."""
    evidence = load(ROOT / "tools/stewardship-ops/release_evidence.py")
    ready = load(ROOT / "tools/ci/pr_ready.py")
    path = FILE.relative_to(ROOT).as_posix()
    assert path != evidence.CI_WORKFLOW_PATH and FILE.name != ready.WORKFLOW
    names = [yaml.safe_load(p.read_text())["name"] for p in WORKFLOWS.glob("*.yml")]
    assert names.count(WORKFLOW["name"]) == 1
    assert WORKFLOW["run-name"].startswith("Chosen tests")
    run = {"event": "workflow_dispatch", "path": path}
    for product, titles in evidence.FULL_RUN_TITLES.items():
        assert not any(full.startswith("Chosen tests") for full in titles)
        # Not even with a full run's title.
        for full in titles:
            assert not evidence.is_full_run({**run, "displayTitle": full}, product)
    for jobs in (WORKFLOW["jobs"], CI["jobs"]):
        assert not any("name" in job for job in jobs.values())
    assert not set(WORKFLOW["jobs"]) & set(CI["jobs"])


def test_it_starts_only_by_hand_and_may_only_read():
    """No secret and no other right."""
    assert set(WORKFLOW[True]) == {"workflow_dispatch"}
    assert WORKFLOW["permissions"] == {"contents": "read"}
    text = FILE.read_text()
    assert "secrets." not in text and "github.token" not in text
    assert not any("permissions" in job for job in WORKFLOW["jobs"].values())


@pytest.mark.parametrize("kind", JOBS)
def test_typed_text_reaches_the_shell_only_as_checked_names(kind):
    """An input is only ever a variable of the step that checks it, which comes
    right after the checkout; the tests get what that step let through."""
    job = WORKFLOW["jobs"][JOBS[kind]]
    for step in job["steps"]:
        assert "${{" not in step.get("run", ""), step["name"]
    check, run = job["steps"][1], job["steps"][-1]
    assert check["env"] == {"NAMES": f"${{{{ inputs.{kind} }}}}"}
    assert f'chosen_tests.py {kind} "$NAMES"' in check["run"]
    assert run["env"]["FILES"] == "${{ steps.chosen.outputs.files }}"
    others = [step for step in job["steps"] if step is not check]
    assert f"inputs.{kind}" not in yaml.safe_dump(others)


@pytest.mark.parametrize(
    ("kind", "env"),
    [
        ("database", {}),
        ("browser", {"ENGINE": "chromium"}),
        ("browser", {"ENGINE": "all"}),
    ],
)
def test_the_test_step_runs_only_the_files_and_keeps_the_result(tmp_path, kind, env):
    """With a stand-in for ``timeout``, so that no test is started: each file
    is an argument of its own, a failure stays one, and without a file nothing
    is started at all."""
    stub, calls = tmp_path / "timeout", tmp_path / "calls"
    stub.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" >"{calls}"\nexit 3\n')
    stub.chmod(0o755)
    script = WORKFLOW["jobs"][JOBS[kind]]["steps"][-1]["run"]

    def run(files):
        """The step's exit status with these files."""
        return subprocess.run(
            ["bash", "-e", "-c", script],
            env={
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "TEST_MINUTES": "20",
                "FILES": files,
                **env,
            },
            capture_output=True,
            timeout=30,
        ).returncode

    assert run("") not in (0, 3)
    assert not calls.exists()
    assert run("a.py b.py") == 3
    arguments = calls.read_text().splitlines()
    assert arguments[-2:] == ["a.py", "b.py"]
    assert ("-k" in arguments) is (env.get("ENGINE") == "chromium")


def test_the_setup_is_that_of_the_jobs_in_ci_yml():
    """The steps they share are equal, and so are the images. A step that only
    ci.yml has is not noticed."""
    ours, theirs = WORKFLOW["jobs"], CI["jobs"]
    pairs = {
        "chosen-database": ("stewardship-postgresql-shard", {"Install dependencies"}),
        "chosen-browser": (
            "stewardship-browser-engine",
            {
                "Use the image's Python 3.12 in a virtualenv",
                "Require the runner's DejaVu fonts",
            },
        ),
    }
    for name, (model, same) in pairs.items():
        mine, model_steps = steps(ours[name]), steps(theirs[model])
        actions = {key for key, step in mine.items() if "uses" in step}
        for key in actions - {"actions/checkout"} | same:
            assert mine[key] == model_steps[key], key
        checkout = "actions/checkout"
        assert mine[checkout]["uses"] == model_steps[checkout]["uses"]
        depth = model_steps[checkout].get("with", {}).get("fetch-depth")
        assert mine[checkout]["with"].get("fetch-depth") == depth
    browser, engine = ours["chosen-browser"], theirs["stewardship-browser-engine"]
    assert browser["container"] == engine["container"]
    assert browser["defaults"] == engine["defaults"]
    assert browser["env"]["HOME"] == engine["env"]["HOME"]
    install = "Install component test dependencies"
    # All but the comments and the choice of engines.
    wanted = steps(engine)[install]["run"].splitlines()[:3]
    assert steps(browser)[install]["run"].splitlines()[:3] == wanted
    services = ours["chosen-database"]["services"]
    shard = theirs["stewardship-postgresql-shard"]
    assert services["valkey"] == shard["services"]["valkey-1"]
    assert services["postgresql"]["image"] == quality_template.IMAGE
    assert services["postgresql"]["env"] == quality_template.ENVIRONMENT
    assert f"--tmpfs {quality_template.TMPFS} " in services["postgresql"]["options"]
    for name, runner in (
        ("chosen-database", quality_ci),
        ("chosen-browser", quality_browser),
    ):
        dump = f"--ci-stack-dump={runner.STACK_DUMP_SECONDS} "
        assert dump in ours[name]["steps"][-1]["run"]
