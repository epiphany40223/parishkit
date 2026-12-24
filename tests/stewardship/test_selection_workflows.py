"""Which database tests a changed workflow file selects (#3854).

Nothing here starts git, so unlike test_quality_select.py this module runs
anywhere.
"""

from pathlib import Path

import pytest

from parishkit.stewardship import quality_paths
from parishkit.stewardship import quality_select as qs

ROOT = Path(__file__).parents[2]
READER = "tests/stewardship/database/test_a_postgresql.py"
RELEASE = ".github/workflows/release.yml"
TEST_MAP = {"tests": [f"{READER}::t"], "files": {}, "sql_rules": []}


def judged(path, workflow="on: push\n", named=()):
    """``select``'s answer for ``path``, with the files whose code names it."""
    return qs.select(
        [path],
        TEST_MAP,
        reach=lambda item: set(),
        mentions=lambda item: set(named),
        workflow=workflow,
    )


def test_a_workflow_the_database_jobs_never_use_selects_nothing():
    """The release workflow cannot change what a database test does."""
    selection, reason = judged(RELEASE)
    assert selection is not None, reason
    assert qs.empty_selection(selection)
    assert judged(RELEASE, "# See release.yml.\non: push\n")[0] is not None


@pytest.mark.parametrize(
    ("path", "workflow"),
    [
        # The database jobs' own workflow, and one it calls or reads.
        (qs.CI_WORKFLOW, "on: push\n"),
        (RELEASE, "jobs:\n  x:\n    uses: ./.github/workflows/release.yml\n"),
        (RELEASE, "      - run: grep x .github/workflows/release.yml\n"),
        # Anything else under .github, and an unreadable ci.yml.
        (".github/actions/setup/action.yml", "on: push\n"),
        (".github/release-please/sync.json", "on: push\n"),
        (".github/workflows/data.json", "on: push\n"),
        (RELEASE, None),
    ],
)
def test_every_other_ci_file_still_runs_every_test(path, workflow):
    """Only a workflow file ci.yml does not name is narrowed."""
    assert judged(path, workflow) == (None, f"{path} always runs every test")


def test_a_test_that_reads_a_workflow_runs_for_it():
    """A database test naming the file is selected; shared code naming it
    runs the whole group."""
    assert judged(RELEASE, named=[READER])[0]["files"] == [READER]
    shared = "tests/stewardship/conftest.py"
    selection, reason = judged(RELEASE, named=[shared])
    assert selection is None
    assert reason == f"{RELEASE} is named by shared test code {shared}"
    wanted = qs.needles(RELEASE)
    for text, named in (
        ('PATH = ROOT / ".github" / "workflows"\n', True),
        ('PATH = "workflows/release.yml"\n', True),
        ("from parishkit.stewardship.workflows import review\n", False),
    ):
        assert qs.names_in_code("tests/x.py", text, wanted, {}) is named


def test_the_group_rules_still_send_a_workflow_to_every_group():
    """Only the database selection narrows: the change still runs the
    browser and image jobs, and its database tests from ci.yml."""
    assert "postgresql" in quality_paths.needs(RELEASE, frozenset())
    text = (ROOT / qs.CI_WORKFLOW).read_text()
    assert "stewardship-postgresql-shard:" in text
    assert qs.other_workflow(RELEASE, text)
