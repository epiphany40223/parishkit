"""Where the whole-install test refuses to run (#3688; host-tooling spec,
HT-R-006): tools/ci/stewardship_install_e2e.py would change the computer it
runs on for good. Only its ``refusal`` is called here, with made-up facts, and
nothing else of it ever may be: loading the file starts and writes nothing.
Its lines are also held to the installer's own.
"""

import ast
import importlib.util
from pathlib import Path

import pytest

from parishkit.hosttools import install, install_steps, locks
from parishkit.stewardship.host import install_start

FILE = Path(__file__).resolve().parents[2] / "tools/ci/stewardship_install_e2e.py"
SPEC = importlib.util.spec_from_file_location("ci_install_e2e", FILE)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

RUN = {"RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_RUN_ID": "123"}


def test_it_runs_on_the_runner_that_the_workflow_prepared():
    """All four facts together, the file's line end aside."""
    assert tool.refusal("linux", 0, RUN, "123\n") is None


@pytest.mark.parametrize(
    ("platform", "uid", "environ", "sentinel"),
    [
        ("darwin", 0, RUN, "123"),
        ("linux", 501, RUN, "123"),
        ("linux", 0, {**RUN, "RUNNER_ENVIRONMENT": "self-hosted"}, "123"),
        ("linux", 0, {"GITHUB_RUN_ID": "123"}, "123"),
        # No file, another run's, an empty one, and no run at all.
        ("linux", 0, RUN, None),
        ("linux", 0, RUN, "124"),
        ("linux", 0, RUN, ""),
        ("linux", 0, {**RUN, "GITHUB_RUN_ID": ""}, ""),
        ("linux", 0, {"RUNNER_ENVIRONMENT": "github-hosted"}, "123"),
    ],
)
def test_it_refuses_anywhere_else(platform, uid, environ, sentinel):
    """Each fact alone is enough to refuse."""
    assert tool.refusal(platform, uid, environ, sentinel)


def texts(module):
    """Every text in a module's code, one written in parts as a whole."""
    tree = ast.parse(Path(module.__file__).read_text())
    return [
        each.value
        for each in ast.walk(tree)
        if isinstance(each, ast.Constant) and isinstance(each.value, str)
    ]


def test_the_installer_says_what_the_test_waits_for():
    """Else a changed word would show only after minutes on the runner."""
    first = f"Step {install_steps.FIRST} of {install_steps.LAST}"
    assert first == tool.FIRST_CHANGE
    held = [*texts(install), *texts(locks)]
    for words in tool.HELD:
        assert any(words in text for text in held), words
    assert f"Now {install_start.STEPS['prepare']}" == tool.PREPARE
