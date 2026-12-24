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
        assert any(needle in text for needle in wanted) is named


@pytest.mark.parametrize("readable", [True, False])
def test_the_applied_decision_reads_ci_yml(tmp_path, monkeypatch, readable):
    """The own diff's template-aware decision, which a pull request applies,
    narrows another workflow only when it could read ci.yml."""
    files = {READER: ""} | ({qs.CI_WORKFLOW: "on: push\n"} if readable else {})
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    monkeypatch.setattr(qs, "find_map", lambda *a, **k: (TEST_MAP, "c" * 40, "7"))
    monkeypatch.setattr(qs, "own_base", lambda *a: "b" * 40)
    monkeypatch.setattr(qs, "diff_paths", lambda *a: [RELEASE])
    own = qs.decide_shadow(tmp_path, tmp_path, 14, lambda *a, **k: None, own=True)[3]
    selection, reason = own["template"]
    if readable:
        assert selection is not None, reason
        assert qs.empty_selection(selection)
    else:
        assert selection is None
        assert reason.endswith(f"{RELEASE} always runs every test")


def test_ci_yml_names_no_other_workflow():
    """A workflow ci.yml calls may call another, which ``other_workflow``
    does not follow: once this fails, make it read the called files too."""
    text = (ROOT / qs.CI_WORKFLOW).read_text()
    others = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / ".github/workflows").glob("*.y*ml")
    } - {qs.CI_WORKFLOW}
    assert RELEASE in others
    assert {path for path in others if not qs.other_workflow(path, text)} == set()


def test_the_group_rules_still_send_a_workflow_to_every_group():
    """Only the database selection narrows: the change still runs the
    browser and image jobs, and its database tests from ci.yml."""
    assert "postgresql" in quality_paths.needs(RELEASE, frozenset())
    text = (ROOT / qs.CI_WORKFLOW).read_text()
    assert "stewardship-postgresql-shard:" in text
