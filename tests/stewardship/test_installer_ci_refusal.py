"""Where the whole-install test refuses to run (#3688; host-tooling spec,
HT-R-006): tools/ci/stewardship_install_e2e.py would change the computer it
runs on for good. Only its ``refusal`` is called here, with made-up facts, and
nothing else of it ever may be: loading the file starts and writes nothing.
"""

import importlib.util
from pathlib import Path

import pytest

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
