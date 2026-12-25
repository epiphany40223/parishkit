"""Coverage-map database test selection runs the whole group on any doubt.

One test here runs a real tool past its limit, which stops a real child, so
the whole module runs only isolated (tests/conftest.py, PS-R-018).
"""

# PS-R-018: this file may run only in a test container; outside one,
# tests/conftest.py leaves it out before import and this refuses the import.
# ruff: noqa: E402
import os
import sys

if sys.platform != "linux" or os.environ.get("PARISHKIT_CONTAINER_TESTS") != "1":
    raise RuntimeError(
        f"{__name__} runs only on Linux with PARISHKIT_CONTAINER_TESTS=1 "
        "(a test container or CI; PS-R-018, tests/conftest.py)"
    )

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import time
from functools import cached_property
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest
import yaml
from coverage import CoverageData

from parishkit.stewardship import quality_select as qs
from parishkit.stewardship.quality_pytest import Progress, failures_path
from parishkit.stewardship.quality_sharding import DATABASE_PARTITIONS as FULL
from parishkit.stewardship.quality_sharding import SELECTED_PARTITION_SECONDS

pytestmark = pytest.mark.container_only

ROOT = Path(__file__).resolve().parents[2]
DB = "tests/stewardship/database"
# The shard jobs of a full run's FULL partitions; the first are the carriers.
FULL_JOBS = qs.job_count(FULL)
CARRIERS = qs.carriers(FULL)
NOT_CARRIERS = list(range(CARRIERS + 1, FULL_JOBS + 1))
# The fewest a selection that runs tests is planned for: the carriers and one
# job of three partitions.
FEWEST, FEWEST_JOBS = CARRIERS + 3, CARRIERS + 1
TESTS = [f"{DB}/test_a.py::test_one", f"{DB}/test_a.py::test_two", f"{DB}/test_b.py::t"]
MAP = {
    "schema": 1,
    "count": 14,
    "tests": TESTS,
    "files": {
        "src/parishkit/stewardship/forms.py": [0],
        "src/parishkit/stewardship/runtime_grants.py": [2],
        "src/parishkit/stewardship/reports/views.py": [1, 2],
    },
}


@pytest.mark.parametrize(
    "path,reason",
    [
        ("src/parishkit/stewardship/schema/0011_x.sql", "always runs"),
        ("src/parishkit/stewardship/campaigns/migrations/0005_x.py", "always runs"),
        ("src/parishkit/stewardship/settings/base.py", "always runs"),
        ("src/parishkit/stewardship/quality_select.py", "always runs"),
        (".github/workflows/ci.yml", "always runs"),
        ("tests/stewardship/conftest.py", "always runs"),
        (f"{DB}/conftest.py", "shared database test code"),
        (f"{DB}/campaign_builders.py", "shared database test code"),
        (f"{DB}/credential_builders.py", "shared database test code"),
        (f"{DB}/role_grants.py", "no coverage record"),
        ("src/parishkit/stewardship/templates/family/page.html", "no coverage"),
        ("src/parishkit/stewardship/unmeasured.py", "no coverage record"),
        ("src/parishkit/common.py", "no coverage record"),
        ("tests/stewardship/campaign_factory.py", "no coverage record"),
        ("tools/stewardship-ops/report.sql", "no coverage record"),
        ("docs/guides/stewardship-mail-send-report.md", "no coverage record"),
        ("requirements.txt", "no coverage record"),
    ],
)
def test_untrusted_paths_run_the_whole_group(path, reason):
    """Each fallback path, even beside a mappable change, runs every test."""
    selection, why = qs.select(["src/parishkit/stewardship/forms.py", path], MAP)
    assert selection is None
    assert path in why and reason in why


def test_sync_paths_never_widen_the_selection():
    """Sync's own paths cannot reach a Stewardship database test, so they are
    skipped, as tools/ci/affected.py skips them for the group decision."""
    paths = [
        "src/parishkit/stewardship/forms.py",
        "src/parishkit/sync/host/state.py",
        "tests/sync/test_portal.py",
        "deploy/sync/Dockerfile",
        "requirements/sync.txt",
    ]
    selection, why = qs.select(paths, MAP)
    assert selection["tests"] == [TESTS[0]]


def test_sync_paths_match_the_product_classifier():
    """SYNC_OWN is exactly the Sync-owned set affected.py keeps from
    Stewardship's groups."""
    spec = importlib.util.spec_from_file_location(
        "ci_affected", ROOT / "tools" / "ci" / "affected.py"
    )
    affected = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(affected)
    assert set(qs.SYNC_OWN) == set(affected.OWNED["sync"])
    for pattern in qs.SYNC_OWN:
        path = pattern.replace("*", "x.py")
        assert not affected.stewardship_needs(path), path


def test_empty_diff_runs_the_whole_group():
    """An empty diff more likely means a checkout problem than no change."""
    assert qs.select([], MAP) == (None, "the diff lists no paths")


def test_mapped_python_changes_select_their_tests_only():
    """Paths no database test can observe are ignored; mapped files select."""
    selection, why = qs.select(
        [
            "docs/specs/stewardship/operations/spec.md",
            "src/parishkit/stewardship/static/admin.css",
            "tests/stewardship/browser/test_admin.py",
            "src/parishkit/stewardship/reports/views.py",
        ],
        MAP,
    )
    assert selection == {
        "schema": 1,
        "tests": sorted(TESTS[1:]),
        "known": TESTS,
        "files": [],
        "sql_rules": False,
    }
    assert "2 mapped tests" in why and "sql_rules tests skipped" in why


def test_changed_test_files_and_grants_inputs():
    """Changed test files run in full; grants changes include sql_rules tests."""
    selection, why = qs.select(
        [f"{DB}/test_c.py", "src/parishkit/stewardship/runtime_grants.py"], MAP
    )
    assert selection["files"] == [f"{DB}/test_c.py"]
    assert selection["tests"] == [TESTS[2]]
    assert selection["sql_rules"] is True
    assert "sql_rules tests included" in why


def test_chosen_rules():
    """Changed files and mapped tests always run, sql_rules or not; known
    unmapped tests skip; unknown tests run unless sql_rules (#859 M1)."""
    selection = {
        "tests": frozenset({TESTS[0], TESTS[2]}),
        "known": frozenset(TESTS),
        "files": frozenset({f"{DB}/test_b.py"}),
        "sql_rules": False,
    }
    assert qs.chosen(TESTS[0], False, selection)
    # The map selects it for a changed file, so the marker cannot skip it.
    assert qs.chosen(TESTS[0], True, selection)
    assert not qs.chosen(TESTS[1], False, selection)
    assert not qs.chosen(TESTS[1], True, {**selection, "sql_rules": True})
    # A changed file runs every test in it, sql_rules or not.
    assert qs.chosen(TESTS[2], True, selection)
    # A test the map never saw always runs, unless it is a sql_rules test.
    assert qs.chosen(f"{DB}/test_new.py::t", False, selection)
    assert not qs.chosen(f"{DB}/test_new.py::t", True, selection)
    assert qs.chosen(f"{DB}/test_new.py::t", True, {**selection, "sql_rules": True})


def test_selection_round_trips(tmp_path):
    """The selection file the validate job writes is what the plugin reads."""
    selection, _ = qs.select(["src/parishkit/stewardship/forms.py"], MAP)
    path = tmp_path / "selection.json"
    path.write_text(json.dumps(selection))
    loaded = qs.load_selection(path)
    assert loaded["tests"] == {TESTS[0]} and loaded["known"] == set(TESTS)
    path.write_text(json.dumps({**selection, "schema": 2}))
    with pytest.raises(ValueError):
        qs.load_selection(path)


@pytest.mark.parametrize(
    "change",
    [
        {"schema": 2},
        {"count": 0},
        {"count": "14"},
        {"count": True},
        {"tests": "nope"},
        {"files": {"src/a.py": [3]}},
        {"files": {"src/a.py": [-1]}},
        {"files": {"src/a.py": ["0"]}},
        {"files": []},
        None,
    ],
)
def test_unusable_maps_are_rejected(tmp_path, change, capsys):
    """A map of a different schema, or a malformed one, is unusable."""
    path = tmp_path / "map.json"
    if change is not None:
        path.write_text(json.dumps({**MAP, **change}))
    assert qs.load_map(path, 14) is None
    assert "unusable test map" in capsys.readouterr().err
    path.write_text(json.dumps(MAP))
    assert qs.load_map(path, 14) == MAP


@pytest.mark.parametrize("count", [29, FULL])
def test_a_map_serves_whatever_its_runs_partition_count(tmp_path, count, capsys):
    """Changing the partition count does not retire the maps of earlier
    full runs (#3365), and maps are read the same way after a change back:
    the log names the difference, and the selection is the same."""
    document = {**MAP, "count": count}
    tools = Tools([run(1)], maps={"1": document})
    assert qs.find_map(ROOT, tmp_path, count, tools) == (document, f"{1:040d}", "1")
    assert capsys.readouterr().err == ""
    other = {29: FULL, FULL: 29}[count]
    assert qs.find_map(ROOT, tmp_path / "other", other, tools)[0] == document
    said = f"comes from a run of {count} partitions, not {other}; it serves as well"
    assert said in capsys.readouterr().err


def test_file_contexts_are_coverages_own(tmp_path):
    """The direct query finds exactly the contexts that coverage's slower
    ``contexts_by_lineno`` gives for a file's lines: the empty one included,
    and neither a context with only entries and exits nor a file with no
    arc (#3334). A coverage version with other tables fails here."""
    data = CoverageData(basename=str(tmp_path / "data"))
    for context, name, arcs in (
        ("", "one.py", {(-1, 1)}),
        ("a|run", "one.py", {(1, 2), (2, -1)}),
        ("a|run", "two.py", {(3, 4), (4, 3)}),
        ("b|setup", "two.py", {(5, -5)}),
        ("b|run", "two.py", {(-5, -7)}),
        ("c|run", "three.py", {(-1, -1)}),
    ):
        data.set_context(context)
        data.add_arcs({name: arcs})
    data.touch_files(["empty.py"])
    expected = {
        name: {
            context
            for contexts in data.contexts_by_lineno(name).values()
            for context in contexts
        }
        for name in data.measured_files()
    }
    assert expected == {
        "one.py": {"", "a|run"},
        "two.py": {"a|run", "b|setup"},
        "three.py": set(),
        "empty.py": set(),
    }
    assert qs.file_contexts(data.data_filename()) == {
        name: contexts for name, contexts in expected.items() if contexts
    }


def test_build_map_keeps_only_database_test_contexts(tmp_path):
    """Phases fold into one test; baseline and import-time contexts drop out."""
    root = tmp_path.resolve()
    first, second = root / "src/one.py", root / "src/two.py"
    for path in (first, second):
        path.parent.mkdir(exist_ok=True)
        path.write_text("x = 1\n")
    data = CoverageData(basename=str(tmp_path / "data"))
    for context, path in (
        ("", first),
        (f"{TESTS[1]}|setup", first),
        (f"{TESTS[1]}|run", first),
        (f"{TESTS[0]}|teardown", first),
        ("tests/stewardship/test_unit.py::test_x|run", second),
    ):
        data.set_context(context)
        data.add_arcs({str(path): {(-1, 1), (1, -1)}})
    executed = qs.file_contexts(data.data_filename())
    assert qs.build_map(executed, root, TESTS, 14, []) == {
        "schema": 1,
        "count": 14,
        "tests": TESTS,
        "files": {"src/one.py": [0, 1]},
    }


def snapshot_map(tmp_path, executed, *partitions):
    """Build a map from synthetic coverage and each partition's snapshot use.

    ``executed`` maps ``src/<name>.py`` to the coverage contexts that ran
    it. Each partition is a list of ``(key, context, built)`` records or raw
    lines, written to its own directory's file; None writes no file.
    """
    root = tmp_path.resolve()
    data = CoverageData(basename=str(tmp_path / "data"))
    for name, contexts in executed.items():
        path = root / "src" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("x = 1\n")
        for context in contexts:
            data.set_context(context)
            data.add_arcs({str(path): {(-1, 1), (1, -1)}})
    directories = []
    for number, uses in enumerate(partitions, start=1):
        directories.append(tmp_path / f"partition-{number}")
        directories[-1].mkdir()
        if uses is not None:
            (directories[-1] / qs.SNAPSHOT_USE).write_text(
                "".join(
                    (
                        use
                        if isinstance(use, str)
                        else json.dumps(dict(zip(USE, use, strict=True)))
                    )
                    + "\n"
                    for use in uses
                )
            )
    executed = qs.file_contexts(data.data_filename())
    return qs.build_map(executed, root, SNAPSHOT_TESTS, 14, directories)


USE = ("key", "context", "built")
SNAPSHOT_TESTS = [f"{DB}/test_s.py::test_{n}" for n in range(5)]
T = SNAPSHOT_TESTS


def test_snapshot_users_share_the_builders_setup_files(tmp_path):
    """A setup file only the snapshot's builder ran selects every user (#2742).

    test_0 builds snapshot "ready" during setup; test_1 restores it, so its
    coverage lacks setup.py. test_2 restores "ready" and builds "links" on
    top of it, which test_3 restores. test_4 uses no snapshot. Only the
    builder's own phase passes on: its test-body file stays its own. A
    second partition that used no snapshot has an empty record.
    """
    test_map = snapshot_map(
        tmp_path,
        {
            "setup.py": [f"{T[0]}|setup", f"{T[4]}|setup"],
            "links.py": [f"{T[2]}|setup"],
            "body.py": [f"{T[0]}|run"],
        },
        [
            ("ready", f"{T[0]}|setup", True),
            ("ready", f"{T[1]}|setup", False),
            ("ready", f"{T[2]}|setup", False),
            ("links", f"{T[2]}|setup", True),
            ("links", f"{T[3]}|setup", False),
        ],
        [],
    )
    assert test_map["files"] == {
        "src/setup.py": [0, 1, 2, 3, 4],
        "src/links.py": [2, 3],
        "src/body.py": [0],
    }
    selection, _ = qs.select(["src/setup.py"], test_map)
    assert selection["tests"] == SNAPSHOT_TESTS
    assert qs.select(["src/body.py"], test_map)[0]["tests"] == [T[0]]


def test_snapshot_chains_cross_phases(tmp_path):
    """A restore in setup and a build in the test body still chain.

    test_2 restores "ready" in setup, runs extra.py on top of it still in
    setup, then builds "links" in its body (a fixture requested with
    getfixturevalue); test_3 restores "links". A change to "ready"'s build
    code reaches test_3 too, and so does extra.py, whose rows "links" holds.
    test_2's body is credited to "links" users, which only selects more.
    """
    test_map = snapshot_map(
        tmp_path,
        {
            "setup.py": [f"{T[0]}|setup"],
            "extra.py": [f"{T[2]}|setup"],
            "links.py": [f"{T[2]}|run"],
            "body.py": [f"{T[0]}|run"],
        },
        [
            ("ready", f"{T[0]}|setup", True),
            ("ready", f"{T[2]}|setup", False),
            ("links", f"{T[2]}|run", True),
            ("links", f"{T[3]}|setup", False),
        ],
    )
    assert test_map["files"] == {
        "src/setup.py": [0, 2, 3],
        "src/extra.py": [2, 3],
        "src/links.py": [2, 3],
        "src/body.py": [0],
    }


def test_snapshot_built_in_body_credits_the_builders_setup(tmp_path):
    """A snapshot frozen in the body also holds what that test's setup wrote.

    test_0 runs prep.py in setup and builds "done" in its body; test_1
    restores "done", so a change to prep.py reaches it. test_0's teardown
    runs after the freeze, so cleanup.py stays its own.
    """
    test_map = snapshot_map(
        tmp_path,
        {
            "prep.py": [f"{T[0]}|setup"],
            "body.py": [f"{T[0]}|run"],
            "cleanup.py": [f"{T[0]}|teardown"],
        },
        [("done", f"{T[0]}|run", True), ("done", f"{T[1]}|setup", False)],
    )
    assert test_map["files"] == {
        "src/prep.py": [0, 1],
        "src/body.py": [0, 1],
        "src/cleanup.py": [0],
    }


def test_snapshot_earlier_phase_without_coverage_is_not_doubtful(tmp_path):
    """Only the recorded build phase must have coverage, not the earlier ones."""
    test_map = snapshot_map(
        tmp_path,
        {"body.py": [f"{T[0]}|run"]},
        [("done", f"{T[0]}|run", True), ("done", f"{T[1]}|setup", False)],
    )
    assert test_map["files"] == {"src/body.py": [0, 1]}


def test_snapshot_builds_in_two_partitions_merge(tmp_path):
    """Each partition builds the key itself; every build credits every user.

    test_0 builds "ready" in partition one and test_2 in partition two, each
    restored by the next test. A file only partition two's build ran (a
    data-dependent branch) still reaches partition one's users.
    """
    test_map = snapshot_map(
        tmp_path,
        {
            "setup.py": [f"{T[0]}|setup", f"{T[2]}|setup"],
            "branch.py": [f"{T[2]}|setup"],
            "body.py": [f"{T[2]}|run"],
        },
        [("ready", f"{T[0]}|setup", True), ("ready", f"{T[1]}|setup", False)],
        [("ready", f"{T[2]}|setup", True), ("ready", f"{T[3]}|setup", False)],
    )
    assert test_map["files"] == {
        "src/setup.py": [0, 1, 2, 3],
        "src/branch.py": [0, 1, 2, 3],
        "src/body.py": [2],
    }


def test_snapshot_built_in_teardown_credits_every_phase(tmp_path):
    """A snapshot frozen in teardown holds the state of all three phases."""
    test_map = snapshot_map(
        tmp_path,
        {
            "prep.py": [f"{T[0]}|setup"],
            "body.py": [f"{T[0]}|run"],
            "cleanup.py": [f"{T[0]}|teardown"],
        },
        [("done", f"{T[0]}|teardown", True), ("done", f"{T[1]}|setup", False)],
    )
    assert test_map["files"] == {
        "src/prep.py": [0, 1],
        "src/body.py": [0, 1],
        "src/cleanup.py": [0, 1],
    }


@pytest.mark.parametrize(
    "uses,reason",
    [
        ([("ready", f"{T[1]}|setup", False)], "restored but never built"),
        # PYTEST_CURRENT_TEST was missing when the use was recorded.
        ([("ready", "|setup", True)], "unknown test context"),
        ([("ready", f"{DB}/test_gone.py::t|setup", True)], "unknown test context"),
        # The recorded phase never appears in the coverage (a renamed phase).
        ([("ready", f"{T[0]}|call", True)], "has no coverage"),
        (['{"key": "ready", "context": "no phase", "built": true}'], "malformed"),
        (['{"key": "ready"}'], "malformed"),
        # Every partition has a record, empty or not.
        (None, "is missing"),
    ],
)
def test_doubtful_snapshot_use_writes_no_map(tmp_path, uses, reason):
    """Any snapshot use the map cannot credit leaves the map out entirely.

    Without a map an affected run runs the whole group, so a doubt never
    lets a restoring test be skipped.
    """
    executed = {"setup.py": [f"{T[0]}|setup"]}
    with pytest.raises(ValueError, match=reason):
        snapshot_map(tmp_path, executed, uses)


# The template map (#2844): a small template tree with the sanity template.
TEMPLATES = "src/parishkit/stewardship/accounts/templates/stewardship"
ADMIN = f"{TEMPLATES}/admin-page.html"
PAGE = f"{TEMPLATES}/page.html"
PART = f"{TEMPLATES}/components/part.html"
UNUSED = f"{TEMPLATES}/unused.html"
TEMPLATE_TEXT = {
    ADMIN: "{% block body %}{% endblock %}",
    PAGE: (
        '{% extends "stewardship/admin-page.html" %}{% block body %}'
        "{% include 'stewardship/components/part.html' with x=1 %}"
        '{% include tab.template %}{% include "account/elsewhere.html" %}'
        "{% endblock %}"
    ),
    PART: "part",
    UNUSED: '{%include "stewardship/components/part.html"%}',
}


def template_use_lines(renders, *, started=True):
    """``TEMPLATE_USE`` text for ``(context, path)`` renders or raw lines."""
    lines = ['{"started": true}'] if started else []
    for render in renders:
        if isinstance(render, str):
            lines.append(render)
        else:
            lines.append(
                json.dumps(dict(zip(("context", "template"), render, strict=True)))
            )
    return "".join(f"{line}\n" for line in lines)


def template_tree(tmp_path, *partitions, snapshot_uses=()):
    """Write the template tree, each partition's records, and return
    ``(root, partition directories)``. A partition of None has no
    ``TEMPLATE_USE`` file; a string is that file's whole text."""
    root = tmp_path.resolve()
    for path, text in TEMPLATE_TEXT.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    directories = []
    for number, renders in enumerate(partitions, start=1):
        directory = root / f"partition-{number}"
        directory.mkdir()
        directories.append(directory)
        (directory / qs.SNAPSHOT_USE).write_text(
            "".join(
                json.dumps(dict(zip(USE, use, strict=True))) + "\n"
                for use in (snapshot_uses if number == 1 else ())
            )
        )
        if renders is not None:
            text = renders if isinstance(renders, str) else template_use_lines(renders)
            (directory / qs.TEMPLATE_USE).write_text(text)
    return root, directories


def listing(root, *command, timeout=None):
    """Stand in for ``git ls-files``: every template file in the tree."""
    assert command == ("git", "ls-files", "--", qs.TEMPLATE_FILES)
    return sorted(
        path.relative_to(root).as_posix()
        for path in (root / "src").rglob("*")
        if path.is_file()
    )


def test_template_map_records_renders_snapshots_and_links(tmp_path):
    """Each rendered template maps to its tests; snapshot users are credited.

    test_0 renders page.html (with its parent and include) while building
    snapshot "ready" in setup, which test_1 restores; test_2 renders the
    part in its body. A render outside every test (an empty context, or a
    phase coverage never uses) makes a template unattributed. Two
    partitions' records merge.
    """
    root, partitions = template_tree(
        tmp_path,
        [
            (f"{T[0]}|setup", PAGE),
            (f"{T[0]}|setup", ADMIN),
            (f"{T[0]}|setup", PART),
            ("|", ADMIN),
        ],
        [(f"{T[2]}|run", PART), (f"{T[3]}|call", PAGE)],
        snapshot_uses=[
            ("ready", f"{T[0]}|setup", True),
            ("ready", f"{T[1]}|setup", False),
        ],
    )
    index = {node: number for number, node in enumerate(SNAPSHOT_TESTS)}
    records = qs.read_snapshot_use(partitions)
    groups = qs.snapshot_groups(records, index)
    section = qs.template_map(root, index, groups, partitions, tool=listing)
    assert section == {
        "version": qs.TEMPLATE_VERSION,
        "known": sorted([ADMIN, PAGE, PART, UNUSED]),
        "files": {ADMIN: [0, 1], PAGE: [0, 1], PART: [0, 1, 2]},
        "unattributed": [ADMIN, PAGE],
        # Literal names only, resolved to known files: the variable include
        # and the third-party name are not links.
        "edges": {PAGE: [ADMIN, PART], UNUSED: [PART]},
    }
    assert set(section) == qs.TEMPLATE_KEYS
    assert qs.usable_templates(section, len(SNAPSHOT_TESTS))


def test_template_links_ignore_commented_out_tags(tmp_path):
    """A tag inside {# #}, a {% comment %} block or a {% verbatim %} block
    is not a link; one after either block, or in a {# #} spread over lines
    (not a comment), is. A named verbatim block ends only at its own
    {% endverbatim name %}."""
    root = tmp_path.resolve()
    known = [ADMIN, PAGE, PART]
    for path in known:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / ADMIN).write_text(
        '{# {% include "stewardship/components/part.html" %} #}'
        "{% comment 'old' %}\n"
        '{% extends "stewardship/page.html" %}\n'
        "{% endcomment %}"
    )
    (root / PAGE).write_text(
        '{% comment %}x{% endcomment %}{% extends "stewardship/admin-page.html" %}'
    )
    (root / PART).write_text('{#\n{% include "stewardship/page.html" %}\n#}')
    assert qs.template_links(root, known) == {PAGE: [ADMIN], PART: [PAGE]}
    (root / ADMIN).write_text(
        '{% verbatim %}\n{% extends "stewardship/page.html" %}\n{% endverbatim %}'
        '{% verbatim js %}{% endverbatim %}{% include "stewardship/page.html" %}'
        "{% endverbatim js %}"
        '{%verbatim%}{% endverbatim %}{% include "stewardship/components/part.html" %}'
    )
    assert qs.template_links(root, known)[ADMIN] == [PART]


def template_build(tmp_path, *partitions, templates=True):
    """Build a whole map over a real git listing of the template tree."""
    root, directories = template_tree(tmp_path, *partitions)
    git(root, "init", "-q")
    git(root, "add", "-A")
    data = CoverageData(basename=str(tmp_path / "data"))
    data.set_context(f"{T[0]}|run")
    source = root / "src/one.py"
    source.write_text("x = 1\n")
    data.add_arcs({str(source): {(-1, 1), (1, -1)}})
    executed = qs.file_contexts(data.data_filename())
    return qs.build_map(
        executed, root, SNAPSHOT_TESTS, 14, directories, templates=templates
    )


def test_build_map_adds_the_templates_section(tmp_path, capsys):
    """An attested record adds the section beside the unchanged coverage map,
    from git's own listing of the template files."""
    test_map = template_build(tmp_path, [(f"{T[4]}|run", ADMIN)])
    assert test_map["files"] == {"src/one.py": [0]}
    assert test_map["schema"] == qs.MAP_SCHEMA == 1
    assert test_map["templates"]["files"] == {ADMIN: [4]}
    assert test_map["templates"]["known"] == sorted(TEMPLATE_TEXT)
    assert capsys.readouterr().err == ""
    # Asked for none (a partition's record is not attested), it has none.
    again = template_build(
        tmp_path / "again", [(f"{T[4]}|run", ADMIN)], templates=False
    )
    assert "templates" not in again and again["files"] == test_map["files"]


@pytest.mark.parametrize(
    "partitions,reason",
    [
        ([None], "is missing"),
        (["not json\n"], "JSONDecodeError"),
        ([template_use_lines([f'{{"context": "{T[0]}|run"}}'])], "malformed"),
        (
            [template_use_lines(['{"context": "no phase", "template": "x"}'])],
            "malformed",
        ),
        ([template_use_lines(['{"broken": "no signal"}'])], "recording broke"),
        (['{"broken": "no signal"}\n'], "recording broke"),
        (
            [template_use_lines([(f"{T[0]}|run", ADMIN)], started=False)],
            "never started",
        ),
        # One partition fine, the other never connected.
        ([[(f"{T[0]}|run", ADMIN)], ""], "never started"),
        (
            [[(f"{T[0]}|run", ADMIN), (f"{T[0]}|run", "src/x/gone.html")]],
            "not a tracked",
        ),
        # The sanity template rendered by no test, or only outside them.
        ([[(f"{T[0]}|run", PAGE)]], "no database test rendered"),
        ([[("|", ADMIN)]], "no database test rendered"),
    ],
)
def test_template_doubts_drop_only_the_templates_section(
    tmp_path, capsys, partitions, reason
):
    """Any doubt leaves the section out, logged; the coverage map stands."""
    test_map = template_build(tmp_path, *partitions)
    assert "templates" not in test_map
    assert test_map["files"] == {"src/one.py": [0]}
    err = capsys.readouterr().err
    assert "template map left out" in err and reason in err


def test_a_failed_template_listing_drops_only_the_section(tmp_path, capsys):
    """Without git's listing nothing says which templates exist."""
    root, partitions = template_tree(tmp_path, [(f"{T[0]}|run", ADMIN)])
    with pytest.raises(ValueError, match="cannot list the template files"):
        qs.template_map(root, {T[0]: 0}, [], partitions, tool=lambda *a, **k: None)
    # build_map over a tree that is no git repository says so and goes on.
    test_map = qs.build_map({}, root, SNAPSHOT_TESTS, 14, partitions, templates=True)
    assert test_map == {"schema": 1, "count": 14, "tests": SNAPSHOT_TESTS, "files": {}}
    assert "cannot list the template files" in capsys.readouterr().err


GOOD_TEMPLATES = {
    "version": 1,
    "known": [ADMIN, PAGE],
    "files": {ADMIN: [0, 2]},
    "unattributed": [PAGE],
    "edges": {PAGE: [ADMIN]},
}


@pytest.mark.parametrize(
    "change",
    [
        "not an object",
        {"extra": []},
        # Another version's shape is rejected deliberately (JSON true is no
        # version, though it equals 1 in Python), and so is a section from
        # before the version (below).
        {"version": 2},
        {"version": True},
        {"version": "1"},
        {"known": "nope"},
        {"known": [ADMIN, 3]},
        {"files": {ADMIN: [3]}},
        {"files": {ADMIN: [-1]}},
        {"files": {ADMIN: ["0"]}},
        {"files": {"src/other.html": [0]}},
        {"files": []},
        {"unattributed": ["src/other.html"]},
        {"unattributed": [[ADMIN]]},
        {"edges": {PAGE: ["src/other.html"]}},
        {"edges": {PAGE: ADMIN}},
        {"edges": {"src/other.html": [ADMIN]}},
        {"edges": []},
    ],
)
def test_load_map_drops_only_a_malformed_templates_section(tmp_path, capsys, change):
    """A malformed section is left out; the coverage map stays usable."""
    path = tmp_path / "map.json"
    path.write_text(json.dumps({**MAP, "templates": GOOD_TEMPLATES}))
    assert qs.load_map(path, 14) == {**MAP, "templates": GOOD_TEMPLATES}
    section = change if isinstance(change, str) else {**GOOD_TEMPLATES, **change}
    path.write_text(json.dumps({**MAP, "templates": section}))
    assert qs.load_map(path, 14) == MAP
    assert "left out the unusable template map" in capsys.readouterr().err
    unversioned = {k: v for k, v in GOOD_TEMPLATES.items() if k != "version"}
    path.write_text(json.dumps({**MAP, "templates": unversioned}))
    assert qs.load_map(path, 14) == MAP
    assert "left out the unusable template map" in capsys.readouterr().err
    # A map from before the section (or that left it out) loads as before.
    path.write_text(json.dumps(MAP))
    assert qs.load_map(path, 14) == MAP
    assert capsys.readouterr().err == ""


def test_the_sanity_templates_exist():
    """Every TEMPLATE_SANITY template is a real file of this tree."""
    for path in qs.TEMPLATE_SANITY:
        assert (ROOT / path).is_file(), path
        assert path.startswith("src/") and "/templates/" in path


class Tools:
    """Stand in for gh and git, recording calls and failing on request."""

    def __init__(self, runs, fail=(), maps=None, diff=("src/x.py",), old=None):
        self.runs, self.fail, self.maps, self.diff = runs, fail, maps or {}, diff
        self.old = old or {}
        self.calls = []

    def __call__(self, root, *command, timeout=None):
        """Answer one command like the real tool, or fail it with None."""
        self.calls.append(command)
        key = command[:3]
        if any(command[: len(part)] == part for part in self.fail):
            return None
        if key == ("gh", "run", "list"):
            return json.dumps(self.runs).splitlines()
        if key == ("gh", "run", "download"):
            target = Path(command[command.index("-D") + 1])
            if command[3] not in self.maps:
                return None
            target.mkdir(parents=True)
            (target / "stewardship-test-map.json").write_text(
                json.dumps(self.maps[command[3]])
            )
            return []
        if command[:2] == ("git", "fetch"):
            return []
        if command[: len(qs.DIFF_PATHS)] == qs.DIFF_PATHS:
            # git's NUL-separated listing, split at line ends as run_tool
            # splits every answer.
            return "".join(f"{path}\0" for path in self.diff).splitlines()
        if command[:2] == ("git", "show"):
            text = self.old.get(command[2].split(":", 1)[1])
            return None if text is None else text.splitlines()
        if command[:2] == ("git", "log"):
            return [str(int(time.time()) - 7200)]
        raise AssertionError(command)


def run(identifier, branch="main", title=qs.FULL_RUN):
    """One ``gh run list`` row."""
    return {
        "databaseId": identifier,
        "headSha": f"{identifier:040d}",
        "headBranch": branch,
        "displayTitle": title,
    }


def test_find_map_skips_other_runs_and_limits_attempts(tmp_path):
    """Only full runs of main or a train count; at most MAP_ATTEMPTS are tried."""
    runs = [
        run(1, title="CI (jobs: affected)"),
        run(2, branch="pr/topic"),
        run(3),
        run(4, branch="train/2026-10-08"),
        run(5),
        run(6),
    ]
    tools = Tools(runs, maps={"6": MAP})
    assert qs.find_map(ROOT, tmp_path, 14, tools) is None
    downloads = [
        call[3] for call in tools.calls if call[:3] == ("gh", "run", "download")
    ]
    assert downloads == ["3", "4", "5"]
    tools = Tools(runs, maps={"4": MAP, "5": MAP})
    assert qs.find_map(ROOT, tmp_path / "again", 14, tools) == (MAP, f"{4:040d}", "4")


def test_find_map_reads_stewardships_full_runs_only(tmp_path):
    """A Stewardship-only full run carries a map; a Sync-only one does not (#2208)."""
    runs = [run(1, title="CI (sync: all)"), run(2, title="CI (stewardship: all)")]
    tools = Tools(runs, maps={"1": MAP, "2": MAP})
    assert qs.find_map(ROOT, tmp_path, 14, tools)[2] == "2"
    downloads = [
        call[3] for call in tools.calls if call[:3] == ("gh", "run", "download")
    ]
    assert downloads == ["2"]


def test_find_map_reads_a_releases_full_run(tmp_path):
    """It runs on the release tag, whose commit main holds (#3241)."""
    runs = [run(1, branch="stewardship-v1.50.0"), run(2)]
    tools = Tools(runs, maps={"1": MAP, "2": MAP})
    assert qs.find_map(ROOT, tmp_path, 14, tools)[2] == "1"


def test_find_map_skips_invalid_maps_and_unfetchable_commits(tmp_path):
    """A map of another schema or a commit that cannot be fetched is passed over."""
    tools = Tools([run(1), run(2)], maps={"1": {**MAP, "schema": 2}, "2": MAP})
    assert qs.find_map(ROOT, tmp_path, 14, tools)[2] == "2"
    tools = Tools([run(1)], fail=[("git", "fetch")], maps={"1": MAP})
    assert qs.find_map(ROOT, tmp_path / "again", 14, tools) is None
    for listing in ([("gh", "run", "list")], []):
        tools = Tools([], fail=listing)
        assert qs.find_map(ROOT, tmp_path / "none", 14, tools) is None


def test_decide_diffs_against_the_map_commit(tmp_path):
    """The diff starts at the map's own commit, so main's later changes count."""
    root = tmp_path / "checkout"
    forms = "src/parishkit/stewardship/forms.py"
    (root / forms).parent.mkdir(parents=True)
    (root / forms).write_text("def f():\n    return 2\n")
    old = {forms: "def f():\n    return 1\n"}
    tools = Tools([run(7)], maps={"7": MAP}, diff=(forms, ""), old=old)
    selection, why = qs.decide(root, tmp_path / "maps", 14, tools)
    assert selection["tests"] == [TESTS[0]]
    assert "run 7" in why
    assert (*qs.DIFF_PATHS, f"{7:040d}", "HEAD") in tools.calls
    assert ("git", "show", f"{7:040d}:{forms}") in tools.calls
    # A module-level change, or an unreadable old version, runs everything.
    (root / forms).write_text("LIMIT = 3\ndef f():\n    return 2\n")
    tools = Tools([run(7)], maps={"7": MAP}, diff=(forms,), old=old)
    selection, why = qs.decide(root, tmp_path / "global", 14, tools)
    assert selection is None and "outside function bodies" in why
    tools = Tools([run(7)], maps={"7": MAP}, diff=(forms,))
    assert qs.decide(root, tmp_path / "unread", 14, tools)[0] is None
    tools = Tools([run(7)], fail=[qs.DIFF_PATHS], maps={"7": MAP})
    assert qs.decide(root, tmp_path / "again", 14, tools)[0] is None
    assert qs.decide(root, tmp_path / "none", 14, Tools([]))[0] is None


def fake_decisions(monkeypatch, strict, refined, own=None, template=None):
    """Make ``main``'s ``decide_shadow`` return these decisions.

    The own-diff decision is ``own``, or one that runs the whole group, and
    the map-commit template-aware one ``template``, or one that runs the
    whole group; both only when ``main`` asks for them. Returns the list of
    ``own`` flags ``main`` passed.
    """
    asked = []
    mine = own or {
        "strict": (None, "own strict"),
        "refined": (None, "own why"),
        "template": (None, "own template why"),
        "base": "b" * 40,
        "seconds": 0.0,
    }
    templated = template or {"decision": (None, "template why"), "seconds": 0.0}

    def decide(root, directory, count, tool=None, own=False, base_ref=None):
        """Answer like decide_shadow, recording whether own was asked."""
        asked.append(own)
        if not own:
            return strict, refined, None, None, None
        return strict, refined, None, mine, templated

    monkeypatch.setattr(qs, "decide_shadow", decide)
    return asked


@pytest.mark.parametrize("found", [True, False])
def test_main_writes_outputs(tmp_path, monkeypatch, capsys, found):
    """The step output says subset only when a selection file was written."""
    selection = {"schema": 1, "tests": [], "known": [], "files": [], "sql_rules": False}
    verdict = (selection, "why") if found else (None, "no")
    fake_decisions(monkeypatch, verdict, verdict)
    output, summary = tmp_path / "output", tmp_path / "summary"
    path = tmp_path / "selection.json"
    arguments = ["--count", "14", "--map-directory", str(tmp_path / "maps")]
    arguments += ["--selection", str(path), "--output", str(output)]
    assert qs.main([*arguments, "--summary", str(summary)]) == 0
    expected = "subset" if found else "all"
    assert output.read_text() == f"database_selection={expected}\n"
    assert path.exists() is found
    assert ("whole group" in summary.read_text()) is not found


def test_tool_failures_are_logged_not_raised(tmp_path, capsys, monkeypatch):
    """A missing tool, a failure or a time-limit stop returns None and says why.

    The real children here end on their own; the stop is stubbed, so no
    test here signals a process (PS-R-017).
    """
    assert qs.run_tool(tmp_path, "definitely-not-a-command-858") is None
    assert qs.run_tool(tmp_path, "sh", "-c", "echo bad >&2; exit 3") is None
    assert qs.run_tool(tmp_path, "sh", "-c", "echo ok") == ["ok"]

    def hang(command, **kwargs):
        """Behave like quality_process.run when the time limit passes."""
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(qs.quality_process, "run", hang)
    assert qs.run_tool(tmp_path, "sleep", "5", timeout=0.1) is None
    err = capsys.readouterr().err
    assert "cannot run" in err and "exited 3: bad" in err
    assert "stopped 'sleep 5'" in err and "limit 0.1s" in err


def workflow():
    """The parsed CI workflow's jobs."""
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]


def test_workflow_selects_only_on_affected_dispatches():
    """Only an "affected" dispatch or a ready pull request (its own diff's
    template-aware selection, --apply, #2844) applies a selection or skips
    coverage; full runs map."""
    jobs = workflow()
    decide = {step.get("name"): step for step in jobs["decide"]["steps"]}
    step = decide["Select database tests"]
    assert step["if"] == (
        "${{ steps.paths.outputs.postgresql == 'true' && "
        "((github.event_name == 'workflow_dispatch' && inputs.jobs == 'affected') "
        "|| (github.event_name == 'pull_request' && "
        "github.event.pull_request.draft == false)) }}"
    )
    assert step["continue-on-error"] is True
    # A pull request reports every rule and applies its own diff's
    # template-aware selection (quality_select.apply_decision, #2844),
    # unless the "ci: all-database" label asks for the whole group; nothing
    # else ever passes --apply.
    assert step["env"]["SHADOW"] == "${{ github.event_name == 'pull_request' }}"
    assert step["env"]["ALL_DATABASE"] == (
        f"${{{{ contains(github.event.pull_request.labels.*.name, "
        f"'{qs.ALL_DATABASE_LABEL}') }}}}"
    )
    assert (
        'if test "$SHADOW" = true; then\n'
        '  set -- --shadow --apply --all-database "$ALL_DATABASE"\nfi'
    ) in step["run"]
    assert step["run"].count("--apply") == 1
    assert '--selection "$RUNNER_TEMP/database-selection.json"' in step["run"]
    assert '--report "$RUNNER_TEMP/database-shadow"' in step["run"]
    assert step["run"].rstrip().endswith('"$@"')
    # The applied selection's artifact, which the shards download. A "re-run
    # all jobs" attempt runs decide again; overwrite replaces the earlier
    # attempt's artifact rather than failing decide on its name (#2844
    # review 1).
    retain = decide["Retain the database test selection"]
    assert retain["if"] == "${{ steps.select.outputs.database_selection == 'subset' }}"
    assert retain["with"]["name"] == "stewardship-database-selection"
    assert retain["with"]["overwrite"] is True
    assert retain["with"]["if-no-files-found"] == "error"
    # A map records its partition count; selecting with another count would
    # never find a usable map (quality_select.load_map).
    combine = next(
        step["run"]
        for step in jobs["stewardship-postgresql"]["steps"]
        if "quality_ci combine " in step.get("run", "")
    )
    count = combine.split("--count ", 1)[1].split()[0]
    assert f"--count {count} " in step["run"]
    assert jobs["decide"]["permissions"] == {"contents": "read", "actions": "read"}
    shard = {
        step.get("name"): step for step in jobs["stewardship-postgresql-shard"]["steps"]
    }
    measure = shard["Measure isolated database partitions"]["run"]
    assert 'test "$JOBS" = affected; then set -- --no-coverage' in measure
    assert 'test "$SELECTION" = subset' in measure
    # Any applied selection, a pull request's once SHADOW is off, skips
    # the coverage evidence and the map like an affected dispatch.
    assert shard["Retain successful partition evidence"]["if"] == (
        "${{ inputs.jobs != 'affected' && "
        "needs.decide.outputs.database_selection != 'subset' }}"
    )
    gate = jobs["stewardship-postgresql"]["steps"]
    # After the gate itself, the suite's halves when no shard ran (#3573) and
    # its comparison of the carriers' splits, which ends its checks.
    names = [step.get("name") for step in gate]
    for later in gate[names.index("Require one baseline split") + 1 :]:
        assert "inputs.jobs != 'affected'" in later["if"], later
        assert "database_selection != 'subset'" in later["if"], later
    combine = next(step for step in gate if "quality_ci combine" in step.get("run", ""))
    assert '--map "$RUNNER_TEMP/stewardship-test-map.json"' in combine["run"]
    upload = next(
        step for step in gate if step.get("name") == "Retain the database test map"
    )
    assert upload["with"]["name"] == qs.MAP_ARTIFACT
    assert upload["with"]["path"].endswith(f"{qs.MAP_ARTIFACT}.json")


def test_changed_test_modules_run_their_importers():
    """A changed test module also runs every test file importing it (#859 H1)."""
    helper = f"{DB}/test_background_grants_postgresql.py"
    importers = {helper: {f"{DB}/test_x.py", f"{DB}/test_y.py"}}
    selection, why = qs.select([helper], MAP, importers.get)
    assert selection["files"] == sorted([helper, *importers[helper]])
    assert "3 changed or importing test files" in why
    selection, why = qs.select([helper], MAP, lambda path: None)
    assert selection is None and "cannot trace" in why


def test_import_graph_follows_relative_and_transitive_imports(tmp_path):
    """Imports through helper modules count; only test files are returned."""
    directory = tmp_path / DB
    directory.mkdir(parents=True)
    for package in ("tests", "tests/stewardship", DB):
        (tmp_path / package / "__init__.py").write_text("")
    (directory / "test_base.py").write_text("def task_login():\n    pass\n")
    (directory / "helpers.py").write_text("from .test_base import task_login\n")
    (directory / "test_direct.py").write_text(
        "from tests.stewardship.database.test_base import task_login\n"
    )
    (directory / "test_through.py").write_text("from . import helpers\n")
    # A chain through a helper outside the database tests is followed too.
    (tmp_path / "tests/stewardship/factory.py").write_text(
        "from .database.test_base import task_login\n"
    )
    (directory / "test_factory.py").write_text("from ..factory import task_login\n")
    browser = tmp_path / "tests/stewardship/browser/node_modules/pkg"
    browser.mkdir(parents=True)
    (browser / "broken.py").write_text("def (:\n")
    (directory / "test_other.py").write_text("import os\n")
    graph = qs.import_graph(tmp_path)
    assert qs.importing_tests(f"{DB}/test_base.py", graph) == {
        f"{DB}/test_direct.py",
        f"{DB}/test_factory.py",
        f"{DB}/test_through.py",
    }
    assert qs.importing_tests(f"{DB}/test_other.py", graph) == set()
    (directory / "test_broken.py").write_text("def (:\n")
    assert qs.import_graph(tmp_path) is None
    assert qs.importing_tests(f"{DB}/test_base.py", None) is None


# quality_select's whole-tree scanners as defined, kept before real_tree
# patches them so the session's scans always run the real code.
IMPORT_GRAPH, DATABASE_MODULES = qs.import_graph, qs.database_modules
NAMERS, ONCE_MAP = qs._namers, qs.CheckoutScan.once_map


class RealTree:
    """The real checkout's whole-tree scans, each made once per session.

    Each takes seconds (far more under CI's coverage), and the real-tree
    tests used to make them again in every test and every decide_shadow
    call (#3576). Each is made on first use by the unpatched scanner and
    frozen (read-only mappings of frozensets, tuples or strings), so no
    test can change what a later one sees, whatever their order.
    """

    @cached_property
    def graph(self):
        """``import_graph(ROOT)``, or None as it gives."""
        graph = IMPORT_GRAPH(ROOT)
        if graph is None:
            return None
        return MappingProxyType({path: frozenset(by) for path, by in graph.items()})

    @cached_property
    def loads(self):
        """``database_modules(ROOT)``: a frozenset already, or None."""
        return DATABASE_MODULES(ROOT)

    @cached_property
    def texts(self):
        """Every test-tree module's text, read as decide_shadow reads them."""
        return MappingProxyType(
            {
                item.relative_to(ROOT).as_posix(): item.read_text("utf-8")
                for item in qs._graph_files(ROOT)
            }
        )

    @cached_property
    def namers(self):
        """``_namers(ROOT, loads)``: each file to its two name strings."""
        return MappingProxyType(NAMERS(ROOT, self.loads))

    @cached_property
    def once(self):
        """``(scanned texts, once_map)`` of a ``CheckoutScan`` over ROOT
        with the test sources, as decide_shadow scans."""
        scan = qs.CheckoutScan(ROOT, lambda: self.texts)
        return MappingProxyType(scan.texts()), MappingProxyType(ONCE_MAP(scan))


@pytest.fixture(scope="session")
def real_tree_scans():
    """The session's one ``RealTree``."""
    return RealTree()


@pytest.fixture
def real_tree(real_tree_scans, monkeypatch):
    """The session's real-tree scans, also served to quality_select.

    For ROOT, its whole-tree scanners answer from them, so decide_shadow,
    ``TemplateRules`` and the like parse nothing another test parsed. Any
    other root, or other inputs, still runs the real scanner.
    """
    real = real_tree_scans

    def import_graph(root):
        """The shared graph for ROOT."""
        return real.graph if Path(root) == ROOT else IMPORT_GRAPH(root)

    def database_modules(root):
        """The shared closure for ROOT."""
        return real.loads if Path(root) == ROOT else DATABASE_MODULES(root)

    def namers(root, loads):
        """The shared sources for ROOT and its closure."""
        if Path(root) == ROOT and loads == real.loads:
            return real.namers
        return NAMERS(root, loads)

    def once_map(scan):
        """Seed a ROOT scan of the same texts with the shared map, which
        ``once_map``'s own cache then returns."""
        if scan.root == ROOT and "once_map" not in scan.cache:
            texts, reached = real.once
            if scan.texts() == texts:
                scan.cache["once_map"] = reached
        return ONCE_MAP(scan)

    monkeypatch.setattr(qs, "import_graph", import_graph)
    monkeypatch.setattr(qs, "database_modules", database_modules)
    monkeypatch.setattr(qs, "_namers", namers)
    monkeypatch.setattr(qs.CheckoutScan, "once_map", once_map)
    return real


def test_real_suite_import_graph_traces_shared_test_helpers(real_tree):
    """The checkout's own graph parses, and task_login's importers are found."""
    graph = real_tree.graph
    importers = qs.importing_tests(f"{DB}/task_logins.py", graph)
    assert f"{DB}/test_family_dispatch_grants_postgresql.py" in importers
    assert f"{DB}/test_boundary_grants_postgresql.py" in importers


def test_import_graph_follows_bare_test_imports(tmp_path):
    """pytest puts tests/ on the path, so test code imports top-level test
    modules and shared helpers by bare names; the graph follows them (#2981)."""
    files = {
        "tests/test_base.py": "def page():\n    return 1\n",
        "tests/test_source.py": "from test_base import page\n",
        "tests/shared_ui/__init__.py": "",
        "tests/shared_ui/toggletip.py": "import json\n",
        f"{DB}/__init__.py": "",
        f"{DB}/test_direct.py": "from test_source import page\n",
        f"{DB}/test_widget.py": "import shared_ui.toggletip\n",
        f"{DB}/test_other.py": "import json\nimport pytest\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    graph = qs.import_graph(tmp_path)
    for module in ("tests/test_source.py", "tests/test_base.py"):
        assert qs.importing_tests(module, graph) == {f"{DB}/test_direct.py"}
    assert qs.importing_tests("tests/shared_ui/toggletip.py", graph) == {
        f"{DB}/test_widget.py"
    }
    # Standard library and installed names add no edge.
    assert qs.importers_of("tests/test_base.py", graph) == {
        "tests/test_source.py",
        f"{DB}/test_direct.py",
    }


def test_top_level_test_modules_follow_the_database_closure():
    """A changed top-level test module is skipped only outside the database
    tests' closure; inside it, or with no closure, it is judged as any test
    module (#2981)."""
    shared, plain = "tests/test_source.py", "tests/test_plain.py"
    loads = frozenset({shared})
    selection, why = qs.select([FORMS, plain], MAP, database=loads)
    assert selection["tests"] == [TESTS[0]] and selection["files"] == []
    for database in (loads, None):
        selection, why = qs.select([FORMS, shared], MAP, database=database)
        assert selection is None and f"{shared} has no coverage record" in why
    importing = {f"{DB}/test_a.py", "tests/stewardship/samples.py"}
    selection, why = qs.select(
        [shared], MAP, reach=lambda path: importing, database=loads
    )
    assert selection["files"] == [f"{DB}/test_a.py"]
    selection, why = qs.select(
        [plain], MAP, reach=lambda path: importing, database=None
    )
    assert selection["files"] == [f"{DB}/test_a.py"]


def test_real_test_parishsoft_source_change_selects_its_database_tests(real_tree):
    """The concrete miss of #2981: database tests import
    tests/test_parishsoft_source.py by its bare name, so a change to it is
    never skipped, and the tests reaching it are selected. Since #3068 no
    shared builder reaches it: the sample rows they borrow live in
    tests/parishsoft_samples.py, which the shared source samples import."""
    graph = real_tree.graph
    shared = "tests/test_parishsoft_source.py"
    importers = qs.importing_tests(shared, graph)
    assert {
        f"{DB}/test_source_corpus_postgresql.py",
        f"{DB}/test_source_refreshing_postgresql.py",
    } <= importers
    reach = qs.importers_of(shared, graph)
    assert all(Path(path).name.startswith("test_") for path in reach), reach
    samples = qs.importers_of("tests/parishsoft_samples.py", graph)
    assert "tests/stewardship/source_samples.py" in samples
    loads = real_tree.loads
    assert loads is not None and shared in loads

    def importing(path):
        """The checkout's database test files importing ``path``."""
        return qs.importing_tests(path, graph)

    strict, why = qs.select([shared], MAP, importing, database=loads)
    assert strict is None and "no coverage record" in why
    refined, why = qs.select(
        [shared],
        MAP,
        importing,
        reach=lambda path: qs.importers_of(path, graph),
        database=loads,
    )
    assert refined is None or importers <= set(refined["files"]), why
    # A top-level test module no database test loads is still skipped.
    assert "tests/test_config.py" not in loads
    selection, why = qs.select(["tests/test_config.py"], MAP, database=loads)
    assert selection is not None and selection["files"] == [], why


def test_real_source_test_modules_stay_out_of_shared_test_code(real_tree):
    """Shared database code reaches source_samples.py, not test_source_*.py.

    Database tests borrow the source sample builders from
    ``tests/stewardship/source_samples.py`` (#2979), so the refined rules
    no longer run the whole group for an edit to the source test modules,
    while an edit to the helper itself still does.
    """
    graph = real_tree.graph

    def reach(path):
        """Every test-tree module importing ``path`` in the checkout."""
        return qs.importers_of(path, graph)

    for name in ("corpus", "giving", "loading"):
        selection, why = qs.select(
            [f"tests/stewardship/test_source_{name}.py"], MAP, reach=reach
        )
        assert selection is not None, why
    helper = "tests/stewardship/source_samples.py"
    selection, why = qs.select([helper], MAP, reach=reach)
    assert selection is None and "is imported by shared test code" in why


def test_real_database_test_modules_stay_out_of_shared_test_code(real_tree):
    """Only test modules import the database test modules shared builders
    once borrowed from (#3068), so an edit to one selects its own importers,
    not the whole group as "imported by shared test code"."""
    graph = real_tree.graph
    for name in ("content_views", "admin_navigation", "family_mail_dispatch"):
        path = f"{DB}/test_{name}_postgresql.py"
        reach = qs.importers_of(path, graph)
        assert all(Path(item).name.startswith("test_") for item in reach), path


BODY_ONLY = "def f(x):\n    return x + 1\n"


@pytest.mark.parametrize(
    "old,new,reason",
    [
        (BODY_ONLY, "def f(x):\n    return x + 2\n", None),
        ('"""Doc."""\n' + BODY_ONLY, '"""New doc."""\n' + BODY_ONLY, None),
        (
            "class A:\n    def m(self):\n        return 1\n",
            'class A:\n    """Doc."""\n    def m(self):\n        return 2\n',
            None,
        ),
        ("X = 1\n" + BODY_ONLY, "X = 2\n" + BODY_ONLY, "outside function bodies"),
        (
            "class A:\n    x = 1\n",
            "class A:\n    x = 2\n",
            "outside function bodies",
        ),
        (BODY_ONLY, "@wrap\n" + BODY_ONLY, "outside function bodies"),
        (BODY_ONLY, "def f(x, y=1):\n    return x + 1\n", "outside function bodies"),
        (BODY_ONLY, BODY_ONLY + "def g():\n    pass\n", "outside function bodies"),
        (
            "@functools.cache\ndef f():\n    return 1\n",
            "@functools.cache\ndef f():\n    return 2\n",
            "cached f",
        ),
        (
            "@lru_cache(maxsize=None)\ndef f():\n    return 1\n",
            "@lru_cache(maxsize=None)\ndef f():\n    return 2\n",
            "cached f",
        ),
        (
            "class A:\n    @cached_property\n    def p(self):\n        return 1\n",
            "class A:\n    @cached_property\n    def p(self):\n        return 2\n",
            "cached A.p",
        ),
        (
            "class C(AppConfig):\n    def ready(self):\n        pass\n",
            "class C(AppConfig):\n    def ready(self):\n        connect()\n",
            "C.ready()",
        ),
        (
            "def f():\n    @cache\n    def g():\n        return 1\n    return g\n",
            "def f():\n    @cache\n    def g():\n        return 2\n    return g\n",
            "cached f.g",
        ),
        # admin_cli.py's shape: module code calls a function at import.
        (
            "def _read_specs():\n    return [1]\nCOMMANDS = _read_specs()\n",
            "def _read_specs():\n    return [2]\nCOMMANDS = _read_specs()\n",
            "_read_specs, which runs when the module is imported",
        ),
        # ...and indirectly, through another function of the same file.
        (
            "def _a():\n    return 1\ndef _b():\n    return _a()\nX = [_b()]\n",
            "def _a():\n    return 2\ndef _b():\n    return _a()\nX = [_b()]\n",
            "_a, which runs when",
        ),
        # A decorator factory runs, with what it returns, at definition time.
        (
            "def register(name):\n    def wrap(f):\n        return f\n"
            "    return wrap\n@register('x')\ndef command():\n    pass\n",
            "def register(name):\n    def wrap(f):\n        TABLE[name] = f\n"
            "        return f\n    return wrap\n@register('x')\ndef command():\n"
            "    pass\n",
            "changes register, which runs when",
        ),
        # Defaults and class bodies count; a main guard does not.
        (
            "def _d():\n    return 1\ndef f(x=_d()):\n    return x\n",
            "def _d():\n    return 2\ndef f(x=_d()):\n    return x\n",
            "_d, which runs when",
        ),
        (
            "def _c():\n    return 1\nclass A:\n    choices = _c()\n",
            "def _c():\n    return 2\nclass A:\n    choices = _c()\n",
            "_c, which runs when",
        ),
        (
            "def main():\n    return 1\nif __name__ == '__main__':\n    main()\n",
            "def main():\n    return 2\nif __name__ == '__main__':\n    main()\n",
            None,
        ),
        (BODY_ONLY, "def (:\n", "cannot be parsed"),
        (None, BODY_ONLY, "added or deleted"),
        (BODY_ONLY, None, "added or deleted"),
    ],
)
def test_global_change(old, new, reason):
    """Only changes confined to ordinary function bodies stay attributable."""
    result = qs.global_change(old, new)
    assert result is None if reason is None else reason in result


def test_real_admin_cli_specs_run_at_import():
    """The checkout's admin_cli names _pairing_options in COMMANDS at import."""
    tree = ast.parse((ROOT / "src/parishkit/stewardship/admin_cli.py").read_text())
    assert "_pairing_options" in qs.import_time_functions(tree)


# Classes used at import (#3023): a method of a class module code builds
# or runs, and a function such a method calls, run while the module is
# imported, so coverage credits them to no test.
THROTTLE = (
    "def compute():\n    return 1\n\n\n"
    "class Throttle:\n    def __init__(self):\n        self.rate = compute()\n\n\n"
    "THROTTLE = Throttle()\n"
)
POST_INIT = (
    "from dataclasses import dataclass\n\n\n"
    "class Base:\n    def __post_init__(self):\n        self.ready = 1\n\n\n"
    "@dataclass\nclass Money(Base):\n    cents: int = 0\n\n\n"
    "ZERO = Money()\n"
)
FORMATTED = (
    "from dataclasses import dataclass\n\n\n"
    "@dataclass\nclass Money:\n    def __format__(self, spec):\n"
    "        return '1'\n\n\n"
    "LABEL = format(Money(), '')\n"
)
IDLE_CLASS = "class Throttle:\n    def __init__(self):\n        self.rate = 1\n"
AT_IMPORT = "which can run when the module is imported"


@pytest.mark.parametrize(
    "old,new,reason",
    [
        # The issue's scenario: THROTTLE = Throttle() runs __init__ ...
        (
            THROTTLE,
            THROTTLE.replace("compute()\n", "compute() + 1\n"),
            f"changes Throttle.__init__, {AT_IMPORT}",
        ),
        # ... and the function __init__ calls.
        (
            THROTTLE,
            THROTTLE.replace("return 1", "return 2"),
            f"changes compute, {AT_IMPORT}",
        ),
        # A @dataclass built at import runs its local base's __post_init__.
        (
            POST_INIT,
            POST_INIT.replace("ready = 1", "ready = 2"),
            f"changes Base.__post_init__, {AT_IMPORT}",
        ),
        # format(Money(), "") runs __format__ inside a simple assignment.
        (
            FORMATTED,
            FORMATTED.replace("'1'", "'2'"),
            f"changes Money.__format__, {AT_IMPORT}",
        ),
        # A class nothing uses at import, or only a function body builds,
        # keeps its method changes attributable.
        (IDLE_CLASS, IDLE_CLASS.replace("rate = 1", "rate = 2"), None),
        (
            IDLE_CLASS + "\n\ndef build():\n    return Throttle()\n",
            IDLE_CLASS.replace("rate = 1", "rate = 2")
            + "\n\ndef build():\n    return Throttle()\n",
            None,
        ),
        # A change outside function bodies still says so, so the module
        # rule (shadow only) judges it.
        (
            "X = 1\n" + THROTTLE,
            "X = 2\n" + THROTTLE.replace("compute()\n", "compute() + 1\n"),
            "outside function bodies",
        ),
        # So does one beside a per-function reason (f, which X = f() calls).
        (
            "A = 1\n\n\ndef f():\n    return 1\n\n\nX = f()\n",
            "A = 2\n\n\ndef f():\n    return 2\n\n\nX = f()\n",
            "outside function bodies",
        ),
    ],
)
def test_global_change_runs_classes_used_at_import(old, new, reason):
    """A changed method of a class module code builds or runs, or a function
    such a method calls, is a global change (#3023); a class nothing runs at
    import is not."""
    result = qs.global_change(old, new)
    if reason is None:
        assert result is None
    elif reason == "outside function bodies":
        assert result == qs.OUTSIDE_BODIES
    else:
        assert result == reason


def test_module_rule_runs_functions_classes_reach_at_import():
    """The module rule shares the check: a function only a class built at
    import calls, changed beside a constant, runs the whole group (#3023)."""
    old = "X = 1\n" + THROTTLE
    new = "X = 2\n" + THROTTLE.replace("return 1", "return 2")
    assert qs.global_change(old, new) == qs.OUTSIDE_BODIES
    assert qs.module_change(old, new) == (None, f"changes compute, {AT_IMPORT}")


def test_select_runs_the_whole_group_for_classes_used_at_import():
    """select() runs the whole group for a changed method of a class used at
    import and keeps the narrow selection for one nothing uses (#3023)."""
    path = "src/parishkit/stewardship/forms.py"
    versions = {
        "used": (THROTTLE, THROTTLE.replace("compute()\n", "compute() + 1\n")),
        "unused": (IDLE_CLASS, IDLE_CLASS.replace("rate = 1", "rate = 2")),
    }
    for kind, (old, new) in versions.items():
        selection, why = qs.select(
            [path], MAP, global_change=lambda p, o=old, n=new: qs.global_change(o, n)
        )
        if kind == "used":
            assert selection is None
            assert why == f"{path} changes Throttle.__init__, {AT_IMPORT}"
        else:
            assert selection["tests"] == [TESTS[0]], why


def test_import_time_check_budget_and_errors_run_the_whole_group(monkeypatch):
    """A spent cap, before or during the check, and any error in it give a
    reason (the whole group) naming the cap and time, or the error's type."""
    old, new = IDLE_CLASS, IDLE_CLASS.replace("rate = 1", "rate = 2")
    before, after = ast.parse(old), ast.parse(new)
    assert qs.import_time_method(before, after) is None
    # Spent before it starts: no analysis at all.
    calls = []
    monkeypatch.setattr(qs, "module_summary", lambda tree: calls.append(tree) or 1 / 0)
    clock = {"seconds": qs.IMPORT_BUDGET_SECONDS + 0.5}
    why = qs.import_time_method(before, after, clock)
    assert calls == [] and why == (
        f"was not checked for code run at import: its {qs.IMPORT_BUDGET_SECONDS} s "
        f"cap was spent after {qs.IMPORT_BUDGET_SECONDS + 0.5:.1f} s"
    )
    # Any error in it.
    why = qs.import_time_method(before, after, {"seconds": 0.0})
    assert why == "cannot be checked for code run at import (ZeroDivisionError)"
    assert qs.global_change(old, new) == why
    path = "src/parishkit/stewardship/forms.py"
    selection, reason = qs.select(
        [path], MAP, global_change=lambda p: qs.global_change(old, new)
    )
    assert selection is None and reason == f"{path} {why}"
    monkeypatch.undo()
    # Spent during it: the time is added to the clock and judged after.
    ticks = iter([100.0, 100.0 + qs.IMPORT_BUDGET_SECONDS + 1])
    monkeypatch.setattr(qs.time, "monotonic", lambda: next(ticks))
    clock = {"seconds": 0.0}
    why = qs.import_time_method(before, after, clock)
    assert clock["seconds"] == qs.IMPORT_BUDGET_SECONDS + 1
    assert why.startswith("was not checked for code run at import: its ")


def test_import_time_cap_spent_on_one_file_runs_the_next_file_whole(monkeypatch):
    """The cap is shared over one diff's files: time the check spends on one
    file, though that file's own verdict stays narrow, can spend the cap for
    the next, which then runs the whole group (#3023)."""
    texts = {
        FORMS: (IDLE_CLASS, IDLE_CLASS.replace("rate = 1", "rate = 2")),
        "src/parishkit/stewardship/reports/views.py": (
            IDLE_CLASS,
            IDLE_CLASS.replace("rate = 1", "rate = 3"),
        ),
    }
    # Each check spends the time between its two readings, so each file
    # costs three quarters of the cap: under it alone, over it with the
    # file before.
    step, now = qs.IMPORT_BUDGET_SECONDS * 0.75, {"t": 100.0}

    def tick():
        """A clock that advances by ``step`` at every reading."""
        now["t"] += step
        return now["t"]

    monkeypatch.setattr(qs.time, "monotonic", tick)
    # Alone, with a clock of its own, each file keeps its narrow verdict.
    for old, new in texts.values():
        assert qs.global_change(old, new, clock={"seconds": 0.0}) is None
    clock, judged = {"seconds": 0.0}, []

    def shared(path):
        """Judge one file of the diff on the diff's one clock."""
        judged.append(path)
        return qs.global_change(*texts[path], clock=clock)

    selection, why = qs.select(list(texts), MAP, global_change=shared)
    assert judged == list(texts)
    assert selection is None
    spent = 2 * step
    assert clock["seconds"] == spent
    assert why == (
        f"{list(texts)[1]} was not checked for code run at import: its "
        f"{qs.IMPORT_BUDGET_SECONDS} s cap was spent after {spent:.1f} s"
    )


def test_global_change_spends_no_cap_outside_function_bodies(monkeypatch):
    """A change outside function bodies is OUTSIDE_BODIES whatever the
    class check would say, so the check does not run and spends none of
    the shared cap; it still runs for a body-only change (#3023)."""
    calls = []
    check = qs.import_time_method

    def recorded(before, after, clock=None, elsewhere=None):
        """Note each run of the class check."""
        calls.append(clock)
        return check(before, after, clock, elsewhere)

    monkeypatch.setattr(qs, "import_time_method", recorded)
    clock = {"seconds": 0.0}
    old = "X = 1\n" + THROTTLE
    new = "X = 2\n" + THROTTLE.replace("compute()\n", "compute() + 1\n")
    assert qs.global_change(old, new, clock=clock) == qs.OUTSIDE_BODIES
    assert calls == [] and clock["seconds"] == 0.0
    new = THROTTLE.replace("compute()\n", "compute() + 1\n")
    assert qs.global_change(THROTTLE, new, clock=clock) == (
        f"changes Throttle.__init__, {AT_IMPORT}"
    )
    assert calls == [clock]


def test_real_read_limits_post_init_runs_at_import():
    """On the real tree: read_guards builds DEFAULT_LIMITS = ReadLimits() at
    import, so a change to ReadLimits.__post_init__ runs the whole group,
    while one to campaign_lock_key, which nothing runs at import, does not
    (#3023)."""
    text = (ROOT / "src/parishkit/stewardship/campaigns/read_guards.py").read_text()
    assert "\nDEFAULT_LIMITS = ReadLimits()\n" in text
    message = "Read limits require bounded positive integers."
    assert text.count(message) == 1
    changed = text.replace(message, message.replace("Read", "These read"))
    assert qs.global_change(text, changed) == (
        f"changes ReadLimits.__post_init__, {AT_IMPORT}"
    )
    message = "Campaign identifiers must be UUIDs."
    assert text.count(message) == 1
    changed = text.replace(message, message.replace("Campaign", "These campaign"))
    assert qs.global_change(text, changed) is None


def test_decisions_share_one_import_check_clock_per_diff(tmp_path, monkeypatch):
    """Each diff's verdicts share one import-time clock, and a Throttle
    change runs the whole group in the applied and own decisions (#3023)."""
    views = "src/parishkit/stewardship/reports/views.py"
    used = THROTTLE.replace("compute()\n", "compute() + 1\n")
    clocks = []
    check = qs.import_time_method

    def recorded(before, after, clock=None, elsewhere=None):
        """Note the clock each verdict was given."""
        clocks.append(clock)
        return check(before, after, clock, elsewhere)

    monkeypatch.setattr(qs, "import_time_method", recorded)
    # forms.py sorts first, so both files are judged before views.py's
    # change runs the whole group.
    root, mapped, base = pull_request(
        tmp_path,
        {},
        {FORMS: IDLE_CLASS.replace("rate = 1", "rate = 2"), views: used},
        {FORMS: IDLE_CLASS, views: THROTTLE},
    )
    row = {**run(7), "headSha": mapped}
    tools = RepoTools([row], maps={"7": MAP})
    strict, refined, _, own, _ = qs.decide_shadow(
        root, tmp_path / "maps", 14, tools, own=True
    )
    for decision in (strict, refined, own["strict"], own["refined"]):
        assert decision[0] is None
        assert decision[1].endswith(f"{views} changes Throttle.__init__, {AT_IMPORT}")
    assert None not in clocks
    # One clock per diff (the map's and the base parent's), each shared by
    # the verdicts on that diff's files.
    assert len({id(clock) for clock in clocks}) == 2 < len(clocks)


# Same-file import-time cases (#3031): a decorator that may run its class
# or function, a nested class, an Enum's creation methods and defs that
# share a qualified name.
PLUGIN = "class Plugin:\n    def __init__(self):\n        self.rate = 1\n"
RUN_NOW = "def run_now(fn):\n    fn()\n    return fn\n\n\n"
SETUP = "def setup():\n    return 1\n"
ENUM = "from enum import Enum, StrEnum, auto\n\n\n"
PROPERTY = (
    "class K:\n    @property\n    def x(self):\n        return 1\n\n"
    "    @x.setter\n    def x(self, value):\n        self.v = value\n"
)
RUNS_AT_IMPORT = "which runs when the module is imported"


def edited(text, old, new):
    """``(text, text with old replaced once by new)``, old being in it."""
    assert text.count(old) == 1
    return text, text.replace(old, new)


@pytest.mark.parametrize(
    "texts,reason",
    [
        # A class decorator may build its class: a local function, a call
        # or an imported name ...
        (
            edited(
                "def register(cls):\n    cls()\n    return cls\n\n\n@register\n"
                + PLUGIN,
                "rate = 1",
                "rate = 2",
            ),
            f"changes Plugin.__init__, {AT_IMPORT}",
        ),
        (
            edited(
                "from x import registry\n\n\n@registry.add()\n" + PLUGIN,
                "rate = 1",
                "rate = 2",
            ),
            f"changes Plugin.__init__, {AT_IMPORT}",
        ),
        (
            edited(
                "from x import register\n\n\n@register\n" + PLUGIN,
                "rate = 1",
                "rate = 2",
            ),
            f"changes Plugin.__init__, {AT_IMPORT}",
        ),
        # ... but the standard dataclass never does, bare, called or
        # dotted, unless the file defines its own "dataclass".
        (
            edited(
                "from dataclasses import dataclass\n\n\n@dataclass(frozen=True)\n"
                + PLUGIN,
                "rate = 1",
                "rate = 2",
            ),
            None,
        ),
        (
            edited(
                "import dataclasses\n\n\n@dataclasses.dataclass\n" + PLUGIN,
                "rate = 1",
                "rate = 2",
            ),
            None,
        ),
        (
            edited(
                "def dataclass(cls):\n    cls()\n    return cls\n\n\n@dataclass\n"
                + PLUGIN,
                "rate = 1",
                "rate = 2",
            ),
            f"changes Plugin.__init__, {AT_IMPORT}",
        ),
        # A nested class its outer class's body builds; one nothing builds
        # stays attributable.
        (
            edited(
                "class Outer:\n    class Inner:\n        def __init__(self):\n"
                "            self.rate = 1\n\n    item = Inner()\n",
                "rate = 1",
                "rate = 2",
            ),
            f"changes Outer.Inner.__init__, {AT_IMPORT}",
        ),
        (
            edited(
                "class Outer:\n    class Inner:\n        def __init__(self):\n"
                "            self.rate = 1\n",
                "rate = 1",
                "rate = 2",
            ),
            None,
        ),
        # An Enum's creation methods run while the class is created, as do
        # the functions they call; its other methods stay attributable.
        (
            edited(
                ENUM + "class Color(Enum):\n    RED = 1\n\n"
                "    def __init__(self, value):\n        self.rate = 1\n",
                "rate = 1",
                "rate = 2",
            ),
            f"changes Color.__init__, {AT_IMPORT}",
        ),
        (
            edited(
                ENUM + "class Color(StrEnum):\n    RED = 'r'\n\n"
                "    def __new__(cls, value):\n"
                "        return str.__new__(cls, value)\n",
                "str.__new__(cls, value)",
                "str.__new__(cls, value * 2)",
            ),
            f"changes Color.__new__, {AT_IMPORT}",
        ),
        (
            edited(
                ENUM + "class Base(StrEnum):\n    pass\n\n\n"
                "class Color(Base):\n    RED = auto()\n\n    @staticmethod\n"
                "    def _generate_next_value_(name, start, count, last):\n"
                "        return name.lower()\n",
                ".lower()",
                ".upper()",
            ),
            f"changes Color._generate_next_value_, {AT_IMPORT}",
        ),
        (
            edited(
                "def shade():\n    return 1\n\n\n"
                + ENUM
                + "class Color(Enum):\n    RED = 1\n\n"
                "    def __init__(self, value):\n        self.rate = shade()\n",
                "return 1",
                "return 2",
            ),
            f"changes shade, {AT_IMPORT}",
        ),
        (
            edited(
                ENUM + "class Color(Enum):\n    RED = 1\n\n"
                "    def label(self):\n        return 'r'\n",
                "'r'",
                "'s'",
            ),
            None,
        ),
        # A function decorated with the file's own code, which may call it:
        # a decorator, a decorator factory, a name bound from one, or a
        # class body's own def; not a property accessor or an imported
        # decorator.
        (
            edited(RUN_NOW + "@run_now\n" + SETUP, "return 1", "return 2"),
            f"changes setup, {RUNS_AT_IMPORT}",
        ),
        (
            edited(
                "def every(n):\n    def apply(fn):\n        fn()\n        return fn\n\n"
                "    return apply\n\n\n@every(2)\n" + SETUP,
                "return 1",
                "return 2",
            ),
            f"changes setup, {RUNS_AT_IMPORT}",
        ),
        (
            edited(
                RUN_NOW + "run = run_now\n\n\n@run\n" + SETUP, "return 1", "return 2"
            ),
            f"changes setup, {RUNS_AT_IMPORT}",
        ),
        (
            edited(
                "if True:\n\n    def run_now(fn):\n        fn()\n        return fn\n"
                "\n\n@run_now\n" + SETUP,
                "return 1",
                "return 2",
            ),
            f"changes setup, {RUNS_AT_IMPORT}",
        ),
        (
            edited(
                "class K:\n    def hook(fn):\n        fn(None)\n        return fn\n\n"
                "    @hook\n    def m(self):\n        return 1\n",
                "return 1",
                "return 2",
            ),
            f"changes K.m, {RUNS_AT_IMPORT}",
        ),
        # (A property setter under its own name, "@x.setter" on "def
        # set_x", is the built-in property's, so set_x is not run.)
        (
            edited(
                PROPERTY.replace("def x(self, value)", "def set_x(self, value)"),
                "self.v = value",
                "self.v = value * 2",
            ),
            None,
        ),
        (
            edited(
                "from x import receiver\n\n\n@receiver(1)\n" + SETUP,
                "return 1",
                "return 2",
            ),
            None,
        ),
        # Defs sharing a qualified name each count: a property getter beside
        # its setter (whose "@x.setter" names x at import), if/else defs in
        # a reached class's body, and an earlier module-level definition.
        (
            edited(PROPERTY, "return 1", "return 2"),
            f"changes K.x, {RUNS_AT_IMPORT}",
        ),
        (
            edited(
                "import os\n\n\nclass K:\n    if os.environ:\n\n"
                "        def f(self):\n            return 1\n\n    else:\n\n"
                "        def f(self):\n            return 2\n\n\nV = K()\n",
                "return 1",
                "return 3",
            ),
            f"changes K.f, {AT_IMPORT}",
        ),
        (
            edited(
                "def f():\n    return 1\n\n\nX = f()\n\n\ndef f():\n    return 2\n",
                "return 1",
                "return 3",
            ),
            f"changes f, {RUNS_AT_IMPORT}",
        ),
        # A cached def counts beside a plain one of the same name, before or
        # after it.
        (
            edited(
                "from functools import cache\n\n\n@cache\ndef f():\n    return 1\n"
                "\n\ndef f():\n    return 2\n",
                "return 2",
                "return 3",
            ),
            "changes cached f, which runs once per process",
        ),
        (
            edited(
                "from functools import cache\n\n\ndef f():\n    return 1\n\n\n"
                "@cache\ndef f():\n    return 2\n",
                "return 1",
                "return 3",
            ),
            "changes cached f, which runs once per process",
        ),
    ],
)
def test_global_change_runs_same_file_code_run_at_import(texts, reason):
    """Each same-file case of #3031 is a global change: a class a decorator
    may build, a nested class built in its outer class's body, an Enum's
    creation methods and what they call, a function decorated with the
    file's own code, and any of several defs sharing a qualified name."""
    assert qs.global_change(*texts) == reason


def test_creation_methods_find_enum_like_classes():
    """Enum-like bases are found by name (Enum, Flag, Choices and their
    metaclasses) or through a local Enum-like base, nested ones too; a
    plain class's __init__ is not a creation method (#3031)."""
    tree = ast.parse(
        "from django.db import models\nimport enum\n\n\n"
        "class Kind(models.TextChoices):\n    def __init__(self, *a):\n"
        "        self.v = helper()\n\n\n"
        "class Bits(enum.IntFlag):\n    def __new__(cls, v):\n        return 1\n\n\n"
        "class Meta(metaclass=enum.EnumMeta):\n    def __init__(self, v):\n"
        "        pass\n\n\n"
        "class Sub(Kind):\n    def __init__(self, *a):\n        pass\n\n\n"
        "class Outer:\n    class Mode(enum.Enum):\n        def __init__(self, v):\n"
        "            pass\n\n\n"
        "class Plain:\n    def __init__(self):\n        pass\n\n\n"
        "class Other(Plain):\n    def __init__(self):\n        pass\n"
    )
    names, uses = qs._creation_methods(tree)
    assert names == {
        "Kind.__init__",
        "Bits.__new__",
        "Meta.__init__",
        "Sub.__init__",
        "Outer.Mode.__init__",
    }
    assert "helper" in uses


def test_mapped_global_change_runs_the_whole_group():
    """select() trusts global_change's verdict for a mapped file."""
    path = "src/parishkit/stewardship/forms.py"
    selection, why = qs.select([path], MAP, global_change=lambda p: "changes X")
    assert selection is None and why == f"{path} changes X"


def test_budget_caps_each_call_and_logs_when_spent(monkeypatch, capsys):
    """Calls get at most the time left; a spent budget refuses and logs."""
    clock = iter([0, 10, 359.5, 400, 400])
    monkeypatch.setattr(qs.time, "monotonic", lambda: next(clock))
    limits = []
    tool = qs.bounded(lambda root, *command, timeout: limits.append(timeout) or [])
    assert tool(ROOT, "git", "status") == []
    assert tool(ROOT, "git", "status") == []
    assert limits == [qs.TOOL_TIMEOUT_SECONDS, 0.5]
    assert tool(ROOT, "gh", "run", "list") is None
    err = capsys.readouterr().err
    assert "skipped 'gh run list'" in err and "budget 360s spent after 400.0s" in err


def test_budget_fits_inside_the_workflow_step():
    """Every per-call kill and the budget log land before GitHub kills the step."""
    decide = workflow()["decide"]
    step = next(item for item in decide["steps"] if item.get("id") == "select")
    # An affected dispatch's own pure-Python cap (#3023) counts too.
    spent = qs.BUDGET_SECONDS + qs.TOOL_TIMEOUT_SECONDS + qs.IMPORT_BUDGET_SECONDS
    assert step["timeout-minutes"] * 60 > spent
    # Beside the checkout, the installation, the fetch of main and the rest.
    assert decide["timeout-minutes"] >= 10 + step["timeout-minutes"]


def test_shadow_budgets_fit_inside_the_workflow_step():
    """A shadow run's caps all fit inside the select step too: its tool
    budget, the import-time class check's cap once for each of its two
    diffs (the map's and the base parent's, #3023), and the template- and
    module-aware caps."""
    step = next(
        item for item in workflow()["decide"]["steps"] if item.get("id") == "select"
    )
    spent = (
        qs.SHADOW_BUDGET_SECONDS
        + 2 * qs.IMPORT_BUDGET_SECONDS
        + qs.TEMPLATE_BUDGET_SECONDS
        + qs.MODULE_BUDGET_SECONDS
    )
    assert step["timeout-minutes"] * 60 > spent


# Shadow mode and the refined rules (#2844).

FACTORY = "tests/stewardship/campaign_factory.py"
VIEWS_TEST = "tests/stewardship/test_admin_views.py"


def test_refined_rules_narrow_non_database_test_code():
    """A non-database test module selects only the database tests importing
    it under the refined rules; the strict rules run the whole group."""
    reach = {FACTORY: {f"{DB}/test_b.py", "tests/stewardship/helpers.py"}}.get
    paths = ["src/parishkit/stewardship/forms.py", FACTORY]
    assert qs.select(paths, MAP)[0] is None
    selection, why = qs.select(paths, MAP, reach=reach)
    assert selection["tests"] == [TESTS[0]]
    assert selection["files"] == [f"{DB}/test_b.py"]
    # A test module no database test imports needs nothing from the group.
    selection, why = qs.select([VIEWS_TEST], MAP, reach=lambda path: set())
    assert selection["tests"] == [] and selection["files"] == []
    assert qs.known_selected(selection) == []
    # A database-tree helper selects the database tests importing it.
    helper = f"{DB}/admin_cli_helpers/go_live.py"
    reach = {helper: {f"{DB}/test_a.py", f"{DB}/admin_cli_helpers/x.py"}}.get
    selection, why = qs.select([helper], MAP, reach=reach)
    assert selection["files"] == [f"{DB}/test_a.py"]
    assert qs.select([helper], MAP)[0] is None


@pytest.mark.parametrize(
    "path,found,reason",
    [
        # A conftest is loaded for every test beneath it.
        (f"{DB}/admin/conftest.py", set(), "shared database test code"),
        ("tests/stewardship/conftest.py", set(), "always runs"),
        # A module a conftest or a shared builder imports feeds every test.
        (FACTORY, {"tests/stewardship/conftest.py"}, "shared test code"),
        (FACTORY, {"tests/conftest.py"}, "shared test code"),
        (FACTORY, {f"{DB}/campaign_builders.py"}, "shared test code"),
        (FACTORY, None, "cannot trace"),
        # The database tree's helpers follow their importers too.
        (f"{DB}/role_grants.py", {f"{DB}/conftest.py"}, "shared test code"),
        # Non-Python test data has no import to trace.
        ("tests/stewardship/fixtures/families.json", set(), "no coverage record"),
    ],
)
def test_refined_rules_keep_every_doubt(path, found, reason):
    """The refined rules run the whole group for anything shared or untraced."""
    selection, why = qs.select([path], MAP, reach=lambda changed: found)
    assert selection is None
    assert reason in why


def test_refined_rules_judge_other_conftests_by_their_importers():
    """A conftest pytest never loads for database tests is an ordinary module."""
    path = "tests/stewardship/admin/conftest.py"
    selection, why = qs.select([path], MAP, reach=lambda changed: set())
    assert selection["files"] == []
    reach = {path: {f"{DB}/test_b.py"}, FACTORY: {path}}.get
    selection, why = qs.select([FACTORY], MAP, reach=reach)
    assert selection is not None
    assert qs._database_conftest("tests/conftest.py")
    assert qs._database_conftest(f"{DB}/deep/conftest.py")
    assert not qs._database_conftest("tests/stewardship/browser/conftest.py")


OPS_SQL = "tools/stewardship-ops/report.sql"


def named(table):
    """A ``mentions`` callback answering from ``{path: naming modules}``."""
    return lambda path: table.get(path, set())


def test_refined_rules_select_the_tests_that_name_a_data_file():
    """A file outside src/ selects the database tests naming it, and every
    database test importing those."""
    reach = {f"{DB}/test_ops.py": {f"{DB}/test_more.py"}}.get
    mentions = named({OPS_SQL: {f"{DB}/test_ops.py"}})
    assert qs.select([OPS_SQL], MAP)[0] is None
    selection, why = qs.select([OPS_SQL], MAP, reach=reach, mentions=mentions)
    assert selection["files"] == [f"{DB}/test_more.py", f"{DB}/test_ops.py"]
    # Named by nothing, or only by a non-database test nobody imports.
    for table in ({}, {OPS_SQL: {"tests/stewardship/test_ops_unit.py"}}):
        selection, why = qs.select(
            [OPS_SQL], MAP, reach=lambda p: set(), mentions=named(table)
        )
        assert selection["files"] == [] and selection["tests"] == []


@pytest.mark.parametrize(
    "path,table,reason",
    [
        (OPS_SQL, {OPS_SQL: {"tests/stewardship/conftest.py"}}, "named by shared"),
        (OPS_SQL, {OPS_SQL: {f"{DB}/campaign_builders.py"}}, "named by shared"),
        (OPS_SQL, None, "cannot scan"),
        # Run configuration and application inputs are never narrowed.
        ("pyproject.toml", {}, "no coverage record"),
        ("requirements/stewardship.txt", {}, "no coverage record"),
        ("requirements.txt", {}, "no coverage record"),
        ("coverage-stewardship.toml", {}, "no coverage record"),
        ("src/parishkit/stewardship/templates/family/page.html", {}, "no coverage"),
    ],
)
def test_refined_data_rule_keeps_every_doubt(path, table, reason):
    """Shared readers, an unreadable tree and configuration run everything."""
    mentions = (lambda p: None) if table is None else named(table)
    selection, why = qs.select([path], MAP, reach=lambda p: set(), mentions=mentions)
    assert selection is None
    assert reason in why


def test_needles_name_the_file_its_directory_and_its_module():
    """A test may build a path from parts or import a tool by module name."""
    assert qs.needles(OPS_SQL) == {"report.sql", "stewardship-ops"}
    assert qs.needles("tools/release_tags.py") == {
        "release_tags.py",
        "release_tags",
        "tools",
    }
    assert qs.needles(".dockerignore") == {".dockerignore"}


def test_import_graph_reads_the_top_level_conftest(tmp_path):
    """A chain through tests/conftest.py is traced, so it runs everything."""
    (tmp_path / "tests/stewardship").mkdir(parents=True)
    (tmp_path / "tests/stewardship/factory.py").write_text("X = 1\n")
    (tmp_path / "tests/conftest.py").write_text(
        "from tests.stewardship.factory import X\n"
    )
    graph = qs.import_graph(tmp_path)
    found = qs.importers_of("tests/stewardship/factory.py", graph)
    assert found == {"tests/conftest.py"}
    selection, why = qs.select([FACTORY], MAP, reach=lambda path: found)
    assert selection is None and "tests/conftest.py" in why


def checkout(tmp_path, files):
    """A stand-in checkout holding ``files`` (path: text)."""
    root = tmp_path / "checkout"
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    return root


def test_decide_both_shares_git_calls_and_traces_deletions(tmp_path):
    """Both rule sets come from one diff; a deleted test module runs all."""
    forms = "src/parishkit/stewardship/forms.py"
    root = checkout(
        tmp_path,
        {
            forms: "def f():\n    return 2\n",
            FACTORY: "X = 1\n",
            f"{DB}/test_b.py": "from tests.stewardship.campaign_factory import X\n",
        },
    )
    old = {forms: "def f():\n    return 1\n"}
    tools = Tools([run(7)], maps={"7": MAP}, diff=(forms, FACTORY), old=old)
    strict, refined, found = qs.decide_both(root, tmp_path / "maps", 14, tools)
    assert strict[0] is None and "no coverage record" in strict[1]
    assert refined[0]["tests"] == [TESTS[0]]
    assert refined[0]["files"] == [f"{DB}/test_b.py"]
    assert found["run"] == "7" and found["age_hours"] == pytest.approx(2, abs=0.1)
    shows = [call for call in tools.calls if call[:2] == ("git", "show")]
    assert len(shows) == 1
    tools = Tools([run(7)], maps={"7": MAP}, diff=(forms, VIEWS_TEST), old=old)
    strict, refined, found = qs.decide_both(root, tmp_path / "deleted", 14, tools)
    assert refined[0] is None
    assert f"cannot trace which test modules import {VIEWS_TEST}" in refined[1]
    # A data file selects the database tests whose source names it.
    (root / OPS_SQL).parent.mkdir(parents=True)
    (root / OPS_SQL).write_text("select 1;\n")
    (root / f"{DB}/test_ops.py").write_text('SQL = "tools/stewardship-ops/x.sql"\n')
    tools = Tools([run(7)], maps={"7": MAP}, diff=(OPS_SQL,))
    strict, refined, found = qs.decide_both(root, tmp_path / "data", 14, tools)
    assert strict[0] is None and refined[0]["files"] == [f"{DB}/test_ops.py"]
    # No map: both rule sets run the whole group, and nothing is described.
    doubt = qs.decide_both(root, tmp_path / "none", 14, Tools([]))
    assert doubt[0] == doubt[1] and doubt[0][0] is None and doubt[2] is None


# A test merge checkout (#2844 step 2): real git, so the own diff's base,
# renames and deletions behave as in CI. Only git runs; gh is faked.
GIT_ENV = {
    "PATH": os.environ["PATH"],
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}
FORMS = "src/parishkit/stewardship/forms.py"
WORKFLOW = ".github/workflows/ci.yml"
# Two functions, so main's module-level line at the top and a pull
# request's change to f's body merge without a conflict.
FORMS_TEXT = "def g():\n    return 0\n\n\ndef f():\n    return 1\n"


def git(cwd, *args):
    """Run git quietly in ``cwd``; return its stripped stdout."""
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=GIT_ENV
    ).stdout.strip()


def commit_files(root, files, message):
    """Write ``files`` (path: text, or None to delete) and commit them."""
    for path, text in files.items():
        if text is None:
            (root / path).unlink()
        else:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", message)
    return git(root, "rev-parse", "HEAD")


def pull_request(tmp_path, main_files, pr_files, mapped_files=None):
    """Return ``(root, map commit, base)`` for a pull request test merge.

    The map commit holds the mapped files (and ``mapped_files``); main then
    commits
    ``main_files`` (its changes since the map) and the pull request,
    branched from the map commit, ``pr_files`` (none: its head is the map
    commit, already in main). HEAD is a detached two-parent merge with
    main's tip, ``base``, first, like GitHub's ``refs/pull/N/merge``.
    """
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    mapped = commit_files(
        root,
        {
            FORMS: FORMS_TEXT,
            WORKFLOW: "on: push\n",
            FACTORY: "X = 1\n",
            f"{DB}/test_b.py": "from tests.stewardship.campaign_factory import X\n",
            **(mapped_files or {}),
        },
        "map",
    )
    git(root, "checkout", "-q", "-b", "pr")
    head = commit_files(root, pr_files, "pr") if pr_files else mapped
    git(root, "checkout", "-q", "main")
    base = commit_files(root, main_files, "main")
    if head == mapped:
        # git merge has nothing to do for an ancestor; GitHub still makes
        # a merge commit, with the base's tree.
        merge = git(
            root, "commit-tree", "HEAD^{tree}", "-p", base, "-p", head, "-m", "m"
        )
    else:
        git(root, "merge", "-q", "--no-ff", "--no-edit", "pr")
        merge = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "--detach", merge)
    return root, mapped, base


class RepoTools(Tools):
    """Tools whose git answers come from a real repository (never a fetch)."""

    def __call__(self, root, *command, timeout=None):
        """Run git for real; fake gh, the map commit's fetch and failures."""
        failing = any(command[: len(part)] == part for part in self.fail)
        if command[0] != "git" or command[1] == "fetch" or failing:
            return super().__call__(root, *command, timeout=timeout)
        self.calls.append(command)
        result = subprocess.run(
            command, cwd=root, capture_output=True, text=True, env=GIT_ENV
        )
        return None if result.returncode else result.stdout.splitlines()


def own_decisions(tmp_path, main_files, pr_files, base_ref=None, mapped_files=None):
    """Run ``decide_shadow`` with the own-diff decision on a test merge."""
    root, mapped, base = pull_request(tmp_path, main_files, pr_files, mapped_files)
    row = {**run(7), "headSha": mapped}
    tools = RepoTools([row], maps={"7": MAP})
    strict, refined, found, own, template = qs.decide_shadow(
        root, tmp_path / "maps", 14, tools, own=True, base_ref=base_ref
    )
    return refined, own, base, tools


def test_shadow_selection_follows_bare_imports_of_top_level_tests(tmp_path):
    """The shadow decisions trace a changed top-level test module to the
    database tests importing it by its bare name, and run the whole group
    when a database test imports a name nothing holds (#2981)."""
    files = {
        "tests/test_source.py": "def page():\n    return 1\n",
        "tests/test_plain.py": "",
        f"{DB}/test_b.py": "from test_source import page\n",
    }
    root = checkout(tmp_path, files)
    tools = Tools([run(7)], maps={"7": MAP}, diff=("tests/test_source.py",))
    strict, refined, _ = qs.decide_both(root, tmp_path / "maps", 14, tools)
    assert strict[0] is None and "no coverage record" in strict[1]
    assert refined[0]["files"] == [f"{DB}/test_b.py"]
    tools = Tools([run(7)], maps={"7": MAP}, diff=("tests/test_plain.py",))
    strict, refined, _ = qs.decide_both(root, tmp_path / "plain", 14, tools)
    assert strict[0] == refined[0] and strict[0]["files"] == []
    (root / f"{DB}/test_c.py").write_text("import test_deleted_2981\n")
    tools = Tools([run(7)], maps={"7": MAP}, diff=("tests/test_plain.py",))
    strict, refined, _ = qs.decide_both(root, tmp_path / "lost", 14, tools)
    assert strict[0] is None and "no coverage record" in strict[1]
    assert refined[0] is None and "cannot trace" in refined[1]


@pytest.mark.parametrize(
    "importer",
    [
        "def load():\n    from tests.test_gone import page\n",
        "def load():\n    import tests.test_gone\n",
        "def load():\n    import test_gone\n",
    ],
)
def test_shadow_selection_runs_the_group_for_a_deleted_top_level_test(
    tmp_path, importer
):
    """A deleted top-level test module counts as loaded by the database
    tests, as in the group decision, even when the import that still names
    it (inside a function, by its tests.… name) leaves no unresolved name
    behind; nothing can trace it, so the whole group runs (#2981)."""
    files = {
        "tests/test_plain.py": "",
        f"{DB}/test_b.py": importer,
    }
    root = checkout(tmp_path, files)
    tools = Tools([run(7)], maps={"7": MAP}, diff=("tests/test_gone.py",))
    strict, refined, _ = qs.decide_both(root, tmp_path / "maps", 14, tools)
    assert strict[0] is None and "no coverage record" in strict[1]
    assert refined[0] is None and "cannot trace" in refined[1]


def test_own_base_is_the_test_merges_base_parent():
    """Only a two-parent HEAD has an own diff; its first parent is the base."""
    calls = []
    for answer, expected in (
        (["m" * 40 + " " + "b" * 40 + " " + "h" * 40], "b" * 40),
        (["h" * 40 + " " + "p" * 40], None),
        (["m b h", "extra"], None),
        (None, None),
    ):

        def tool(root, *command, answer=answer):
            """Answer git rev-list with this case's lines."""
            calls.append(command)
            return answer

        assert qs.own_base(ROOT, tool) == expected
    assert set(calls) == {("git", "rev-list", "--parents", "-n", "1", "HEAD")}


def test_own_diff_leaves_out_mains_changes_since_the_map(tmp_path):
    """An always-run file main changed since the map forces the map-commit
    decision, never the own-diff one; and the own diff is made last."""
    refined, own, base, tools = own_decisions(
        tmp_path,
        {WORKFLOW: "on: [push]\n"},
        {FORMS: FORMS_TEXT.replace("return 1", "return 2")},
    )
    assert refined[0] is None and f"{WORKFLOW} always runs every test" in refined[1]
    assert own["base"] == base
    assert own["strict"][0]["tests"] == own["refined"][0]["tests"] == [TESTS[0]]
    assert f"own diff from {base[:12]}: 1 mapped tests" in own["refined"][1]
    assert own["seconds"] >= 0
    assert ("git", "show", f"{base}:{FORMS}") in tools.calls
    names = [call[:2] for call in tools.calls]
    assert names.index(("git", "log")) < names.index(("git", "rev-list"))


def test_own_diff_judges_only_the_pull_requests_change_to_a_file(tmp_path):
    """main's module-level change to a file is not the pull request's: the
    own diff compares the base's version, which already has it."""
    refined, own, base, tools = own_decisions(
        tmp_path,
        {FORMS: "LIMIT = 3\n\n\n" + FORMS_TEXT},
        {FORMS: FORMS_TEXT.replace("return 1", "return 2")},
    )
    assert refined[0] is None and "changes code outside function bodies" in refined[1]
    assert own["refined"][0]["tests"] == [TESTS[0]]
    # The pull request's own module-level change still runs the whole group.
    refined, own, base, tools = own_decisions(
        tmp_path / "own", {}, {FORMS: "LIMIT = 3\n\n\n" + FORMS_TEXT}
    )
    assert own["refined"][0] is None
    assert "outside function bodies" in own["refined"][1]


@pytest.mark.parametrize(
    "pr_files,strict,refined",
    [
        # A rename lists both paths; the mapped old one is gone.
        (
            {FORMS: None, FORMS.replace("forms", "forms2"): FORMS_TEXT},
            f"{FORMS} was added or deleted since the pull request's base",
            f"{FORMS} was added or deleted since the pull request's base",
        ),
        # A deleted test helper cannot be traced (its importers are gone).
        (
            {FACTORY: None},
            f"{FACTORY} has no coverage record",
            f"cannot trace which test modules import {FACTORY}",
        ),
        # A pull request whose head is already in main has an empty own diff,
        # which, as any empty diff, runs the whole group.
        ({}, "the diff lists no paths", "the diff lists no paths"),
    ],
)
def test_own_diff_keeps_every_doubt(tmp_path, pr_files, strict, refined):
    """Renames, deletions and an empty own diff run the whole group."""
    _, own, base, _ = own_decisions(tmp_path, {WORKFLOW: "on: [push]\n"}, pr_files)
    assert own["strict"][0] is None and strict in own["strict"][1]
    assert own["refined"][0] is None and refined in own["refined"][1]
    assert own["base"] == base


def test_own_diff_needs_a_test_merge_and_a_map(tmp_path):
    """No test merge, a failed diff or no map: the own diff runs everything."""
    change = {FORMS: FORMS_TEXT.replace("return 1", "return 2")}
    root, mapped, base = pull_request(tmp_path, {}, change)
    row = {**run(7), "headSha": mapped}
    merge = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "--detach", base)
    tools = RepoTools([row], maps={"7": MAP})
    own = qs.decide_shadow(root, tmp_path / "maps", 14, tools, own=True)[3]
    assert own["base"] is None and own["refined"] == own["strict"]
    assert "HEAD is not a pull request test merge commit" in own["refined"][1]
    git(root, "checkout", "-q", "--detach", merge)
    failing = (*qs.DIFF_PATHS, base)
    tools = RepoTools([row], fail=[failing], maps={"7": MAP})
    strict, refined, found, own, template = qs.decide_shadow(
        root, tmp_path / "again", 14, tools, own=True
    )
    assert refined[0] is not None, "the map-commit diff still works"
    assert own["refined"][0] is None and own["refined"] == own["strict"]
    assert (
        f"cannot diff the pull request's own changes from {base}" in (own["refined"][1])
    )
    no_map = qs.decide_shadow(root, tmp_path / "none", 14, RepoTools([]), own=True)
    assert no_map[3]["refined"] == no_map[1] and no_map[3]["base"] is None
    # Without own, nothing extra is asked of git.
    tools = RepoTools([row], maps={"7": MAP})
    assert qs.decide_shadow(root, tmp_path / "off", 14, tools)[3] is None
    assert not [call for call in tools.calls if call[:2] == ("git", "rev-list")]


@pytest.mark.parametrize("base_ref", ["pr/parent", "release"])
def test_own_diff_is_all_when_the_base_is_not_main(tmp_path, base_ref):
    """A pull request stacked on another branch has a base parent no main
    or nightly run tested, so its own decision is all (and no git asked)."""
    change = {FORMS: FORMS_TEXT.replace("return 1", "return 2")}
    refined, own, _, tools = own_decisions(tmp_path, {}, change, base_ref)
    assert refined[0] is not None, "the map-commit decision is unchanged"
    assert own["strict"] == own["refined"] == own["template"]
    assert own["template"] == (None, "base is not main")
    assert own["base"] is None
    assert not [call for call in tools.calls if call[:2] == ("git", "rev-list")]
    # main, or no base ref at all, makes the own decision as before.
    for ref in ("main", ""):
        _, own, base, _ = own_decisions(tmp_path / f"r{ref}", {}, change, ref)
        assert own["base"] == base and own["refined"][0] is not None


def test_own_diff_error_keeps_the_map_commit_decision(tmp_path, monkeypatch):
    """An exception in the own pass becomes an own 'all' decision naming
    only its type, so the map-commit decision is still returned."""

    def broken(root, tool):
        """Fail the way an unexpected bug would, with a path in the text."""
        raise RuntimeError("/home/runner/work/secret/path")

    monkeypatch.setattr(qs, "own_base", broken)
    change = {FORMS: FORMS_TEXT.replace("return 1", "return 2")}
    refined, own, _, _ = own_decisions(tmp_path, {}, change)
    assert refined[0] is not None and refined[0]["tests"] == [TESTS[0]]
    assert own["strict"] == own["refined"] == own["template"]
    assert own["template"] == (None, "own diff error: RuntimeError")
    assert own["base"] is None and own["seconds"] >= 0
    line = qs.own_message(qs.shadow_report((None, "s"), refined, 14, 1.0, None, own))
    assert line.startswith("CI_DATABASE_SHADOW_OWN all: own diff error: RuntimeError")
    assert "secret" not in line


def test_main_passes_the_pull_requests_base_ref(tmp_path, monkeypatch):
    """main hands GITHUB_BASE_REF to decide_shadow for the own decision."""
    seen = []

    def decide(root, directory, count, tool=None, own=False, base_ref=None):
        """Record the base ref and answer all."""
        seen.append(base_ref)
        return (None, "s"), (None, "r"), None, None, None

    monkeypatch.setattr(qs, "decide_shadow", decide)
    monkeypatch.setenv("GITHUB_BASE_REF", "pr/parent")
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    monkeypatch.delenv("GITHUB_BASE_REF")
    (tmp_path / "again").mkdir()
    assert qs.main(shadow_arguments(tmp_path / "again", "--shadow")) == 0
    assert seen == ["pr/parent", None]


def test_shadow_report_sizes_the_selection_against_the_whole_group():
    """Counts, files, estimated seconds and a job estimate, never below the
    carriers that run the non-database baseline."""
    known = [f"{DB}/test_{n % 40}.py::test_{n}" for n in range(400)]
    selection = {
        "schema": 1,
        "tests": known[:5],
        "known": known,
        "files": [f"{DB}/test_39.py"],
        "sql_rules": False,
    }
    found = {"run": "7", "commit": "a" * 40, "age_hours": 5.0}
    report = qs.shadow_report(
        (None, "strict why"), (selection, "why"), FULL, 12.3, found
    )
    assert report["decision"] == "subset"
    assert report["strict"] == {"decision": "all", "reason": "strict why"}
    assert report["whole"]["tests"] == 400 and report["whole"]["files"] == 40
    assert report["selected"]["tests"] == 15 and report["selected"]["files"] == 6
    assert report["jobs"] == FULL_JOBS and report["would_jobs"] == CARRIERS
    assert f"{DB}/test_39.py" in report["selected_files"]
    line = qs.shadow_message(report)
    assert line.startswith("CI_DATABASE_SHADOW subset: 15 of 400 known tests")
    assert f"about {CARRIERS} of {FULL_JOBS} jobs; strict rules: all" in line
    assert "selector 12 s, map commit 5 h old" in line
    # Every known test selected scales to every job.
    selection["files"] = sorted({node.split("::")[0] for node in known})
    report = qs.shadow_report((None, "x"), (selection, "why"), FULL, 1, found)
    assert report["would_jobs"] == FULL_JOBS
    report = qs.shadow_report((None, "x"), (None, "no map"), FULL, 1, None)
    assert report["decision"] == "all" and "whole" not in report
    assert qs.shadow_message(report) == "CI_DATABASE_SHADOW all: no map; selector 1 s"
    assert report["own"] is None and qs.own_message(report) is None


def test_shadow_report_describes_the_own_diff_decision_beside_it():
    """The own-diff decision (#2844 step 2) is sized like the map-commit
    one, under "own", and logged as its own CI_DATABASE_SHADOW_OWN line;
    the map-commit report and line are what they were."""
    known = [f"{DB}/test_{n % 40}.py::test_{n}" for n in range(400)]
    selection = {
        "schema": 1,
        "tests": known[:5],
        "known": known,
        "files": [],
        "sql_rules": False,
    }
    found = {"run": "7", "commit": "a" * 40, "age_hours": 5.0}
    own = {
        "strict": (None, "own strict why"),
        "refined": (selection, "own why"),
        "base": "b" * 40,
        "seconds": 1.6,
    }
    before = qs.shadow_report((None, "s"), (None, "drift"), FULL, 3, found)
    report = qs.shadow_report((None, "s"), (None, "drift"), FULL, 3, found, own)
    assert {key: value for key, value in report.items() if key != "own"} == {
        key: value for key, value in before.items() if key != "own"
    }
    assert report["own"]["decision"] == "subset"
    assert report["own"]["strict"] == {"decision": "all", "reason": "own strict why"}
    assert report["own"]["base"] == "b" * 40
    assert report["own"]["elapsed_seconds"] == 1.6
    each = qs.estimated_seconds(known[0])
    assert report["own"]["selected"] == {"tests": 5, "files": 5, "seconds": 5 * each}
    assert report["own"]["would_jobs"] == CARRIERS
    assert qs.shadow_message(report) == (
        "CI_DATABASE_SHADOW all: drift; selector 3 s, map commit 5 h old"
    )
    assert qs.own_message(report) == (
        "CI_DATABASE_SHADOW_OWN subset: 5 of 400 known tests in 5 of 40 files, "
        f"about {5 * each} of {400 * each:,} estimated seconds, "
        f"about {CARRIERS} of {FULL_JOBS} jobs; strict rules: all; own diff added 2 s"
    )
    own["refined"] = (None, "map from run 7, own diff from b: x always runs")
    report = qs.shadow_report((None, "s"), (None, "drift"), FULL, 3, found, own)
    assert qs.own_message(report) == (
        "CI_DATABASE_SHADOW_OWN all: map from run 7, own diff from b: x always "
        "runs; own diff added 2 s"
    )
    assert json.loads(json.dumps(report)) == report


def shadow_arguments(tmp_path, *extra):
    """The workflow's selector arguments, pointed into ``tmp_path``."""
    return [
        "--count",
        str(FULL),
        "--map-directory",
        str(tmp_path / "maps"),
        "--selection",
        str(tmp_path / "selection.json"),
        "--report",
        str(tmp_path / "shadow"),
        "--output",
        str(tmp_path / "output"),
        "--summary",
        str(tmp_path / "summary"),
        *extra,
    ]


SELECTION = {
    "schema": 1,
    "tests": [TESTS[0]],
    "known": TESTS,
    "files": [],
    "sql_rules": False,
}


def test_shadow_main_reports_without_applying(tmp_path, monkeypatch):
    """--shadow writes the report and database_shadow, never a selection,
    and asks for the own-diff decision (#2844 step 2) too."""
    asked = fake_decisions(monkeypatch, (None, "strict"), (SELECTION, "why"))
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    assert asked == [True]
    assert (tmp_path / "output").read_text() == (
        "database_shadow=subset\ndatabase_shadow_own=all\n"
        "database_shadow_template=all\ndatabase_shadow_own_template=all\n"
    )
    assert not (tmp_path / "selection.json").exists()
    report = json.loads((tmp_path / "shadow" / qs.SHADOW_REPORT).read_text())
    assert report["decision"] == "subset" and report["strict"]["decision"] == "all"
    assert json.loads((tmp_path / "shadow" / qs.SHADOW_SELECTION).read_text()) == (
        SELECTION
    )
    summary = (tmp_path / "summary").read_text()
    assert "CI_DATABASE_SHADOW subset: 1 of 3 known tests" in summary
    assert "CI_DATABASE_SHADOW_OWN all: own why; own diff added 0 s" in summary
    assert "every database test still runs" in summary
    assert report["own"]["decision"] == "all"
    assert not (tmp_path / "shadow" / qs.SHADOW_OWN_SELECTION).exists()


def test_shadow_main_keeps_the_own_diff_selection(tmp_path, monkeypatch, capsys):
    """An own-diff subset writes its selection beside the map-commit one's
    (none here) and logs its line after the CI_DATABASE_SHADOW line."""
    own = {
        "strict": (None, "own strict"),
        "refined": (SELECTION, "own why"),
        "template": (None, "own template why"),
        "base": "b" * 40,
        "seconds": 0.4,
    }
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own)
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    assert (tmp_path / "output").read_text() == (
        "database_shadow=all\ndatabase_shadow_own=subset\n"
        "database_shadow_template=all\ndatabase_shadow_own_template=all\n"
    )
    shadow = tmp_path / "shadow"
    assert not (shadow / qs.SHADOW_SELECTION).exists()
    assert json.loads((shadow / qs.SHADOW_OWN_SELECTION).read_text()) == SELECTION
    report = json.loads((shadow / qs.SHADOW_REPORT).read_text())
    assert report["own"]["base"] == "b" * 40
    lines = capsys.readouterr().out.splitlines()
    first = next(n for n, line in enumerate(lines) if line.startswith("CI_DATABASE_"))
    assert lines[first].startswith("CI_DATABASE_SHADOW all: drift")
    assert lines[first + 1].startswith("CI_DATABASE_SHADOW_OWN subset: 1 of 3 known")


@pytest.mark.parametrize("refine,expected", [(False, "all"), (True, "subset")])
def test_enabled_main_applies_strict_or_refined_rules(
    tmp_path, monkeypatch, refine, expected
):
    """Without --shadow the strict rules apply, or the refined with --refine;
    no own-diff decision is made, so an affected dispatch is unchanged."""
    asked = fake_decisions(monkeypatch, (None, "strict"), (SELECTION, "why"))
    extra = ["--refine"] if refine else []
    assert qs.main(shadow_arguments(tmp_path, *extra)) == 0
    assert asked == [False]
    report = json.loads((tmp_path / "shadow" / qs.SHADOW_REPORT).read_text())
    assert report["own"] is None
    assert qs.SHADOW_OWN_LINE not in (tmp_path / "summary").read_text()
    assert (tmp_path / "output").read_text() == (
        f"database_selection={expected}\ndatabase_shadow=subset\n"
    )
    assert (tmp_path / "selection.json").exists() is refine


@pytest.mark.parametrize("shadow", [True, False])
def test_shadow_runs_get_a_short_budget(tmp_path, monkeypatch, shadow):
    """A shadow run gives up after SHADOW_BUDGET_SECONDS and says so; an
    applied selection keeps the full budget."""
    budgets = []
    monkeypatch.setattr(qs, "bounded", lambda tool, budget: budgets.append(budget))
    monkeypatch.setattr(qs, "SHADOW_BUDGET_SECONDS", 0)
    fake_decisions(monkeypatch, (None, "no map"), (None, "no map"))
    extra = ["--shadow"] if shadow else []
    assert qs.main(shadow_arguments(tmp_path, *extra)) == 0
    assert budgets == [0 if shadow else qs.BUDGET_SECONDS]
    summary = (tmp_path / "summary").read_text()
    skipped = "CI_DATABASE_SHADOW all: shadow skipped: its 0 s budget was spent"
    assert (skipped in summary) is shadow
    own = "CI_DATABASE_SHADOW_OWN all: shadow skipped: its 0 s budget was spent"
    assert (own in summary) is shadow


def test_main_refuses_incomplete_arguments(capsys):
    """Selecting needs its inputs; checking misses needs the selection."""
    for arguments in (["--count", str(FULL)], ["--misses", "x"]):
        with pytest.raises(SystemExit):
            qs.main(arguments)
    assert "needs" in capsys.readouterr().err


# The empty own-diff selection a pull request applies (#2844, the third
# shadow report's first step): nothing selected, nothing to widen.
EMPTY = {"schema": 1, "tests": [], "known": TESTS, "files": [], "sql_rules": False}
# An own diff that changes no Python under src/ and no template: styles,
# scripts, documentation, browser tests and a non-database test module.
NO_SOURCE = [
    "src/parishkit/stewardship/static/stewardship/site.css",
    "src/parishkit/ui/static/parishkit/toggletip.js",
    "docs/guides/stewardship-test-efficiency.md",
    "tests/stewardship/browser/test_toggletip.py",
    "tests/stewardship/test_converted_sheet_rules.py",
]


def own_with(selection, paths=NO_SOURCE, reason="own why", refused=()):
    """An own-diff decision shaped as decide_shadow returns it."""
    return {
        "strict": (None, "own strict"),
        "refined": (selection, reason),
        "template": (None, "own template why"),
        "module": (None, "own module why"),
        "base": "b" * 40,
        "paths": paths,
        "refused_paths": None if refused is None else list(refused),
        "seconds": 0.0,
        "module_seconds": 0.0,
    }


def test_an_empty_own_selection_without_source_runs_only_the_carriers():
    """A pull request whose own-diff refined selection selects nothing,
    from a diff without Python under src/ or templates, leaves out every
    shard job but the carriers, which run the non-database baseline."""
    skipped, reason = qs.carriers_only(own_with(EMPTY), "pull_request", FULL)
    assert skipped == NOT_CARRIERS
    assert [job for job in range(1, FULL_JOBS + 1) if job not in skipped] == list(
        range(1, qs.carriers(FULL) + 1)
    )
    assert "selects no database test" in reason
    line = qs.apply_message(skipped, reason, FULL)
    assert line.startswith("CI_DATABASE_APPLY carriers only: ")
    assert f"only shard jobs 1-{CARRIERS} (the non-database baseline) run" in line
    assert (
        f"jobs {CARRIERS + 1}-{FULL_JOBS} never start" in line
        and "never release evidence" in line
    )
    # The fewest partitions with an ordinary job leave out just that one.
    skipped, reason = qs.carriers_only(own_with(EMPTY), "pull_request", 2)
    assert skipped == [2] and "jobs 2 never start" in qs.apply_message(
        skipped, reason, 2
    )
    # One partition is its own carrier: there is nothing to leave out.
    skipped, reason = qs.carriers_only(own_with(EMPTY), "pull_request", 1)
    assert skipped == [] and "every shard job carries" in reason


@pytest.mark.parametrize(
    ("event", "own", "why"),
    [
        # Only a pull request applies it: never a push or a dispatch (full
        # runs, nightly and release evidence, "affected" dispatches).
        ("push", own_with(EMPTY), "not a pull_request run (push)"),
        ("workflow_dispatch", own_with(EMPTY), "(workflow_dispatch)"),
        (None, own_with(EMPTY), "(no event)"),
        ("", own_with(EMPTY), "(no event)"),
        # No own decision, or an own decision of all for any reason: a
        # stacked base, an own-pass error, a spent budget, no map.
        ("pull_request", None, "no own-diff decision"),
        ("pull_request", own_with(None), "the own-diff decision is all"),
        (
            "pull_request",
            own_with(None, reason="own diff error: RuntimeError"),
            "the own-diff decision is all",
        ),
        # A selection that runs anything: a mapped test, a changed or
        # importing test file (a new one the map does not know), or the
        # unmapped sql_rules tests.
        (
            "pull_request",
            own_with({**EMPTY, "tests": [TESTS[0]]}),
            "not empty (1 mapped tests, 0 test files",
        ),
        (
            "pull_request",
            own_with({**EMPTY, "files": [f"{DB}/test_new_postgresql.py"]}),
            "not empty (0 mapped tests, 1 test files",
        ),
        (
            "pull_request",
            own_with({**EMPTY, "sql_rules": True}),
            "sql_rules tests included",
        ),
        # Python under src/ or a template in the own diff, even when the
        # selection is empty: coverage cannot vouch for either.
        (
            "pull_request",
            own_with(EMPTY, [*NO_SOURCE, "src/parishkit/stewardship/forms.py"]),
            "changes src/parishkit/stewardship/forms.py, Python under src/",
        ),
        (
            "pull_request",
            own_with(EMPTY, ["src/parishkit/sync/views.py"]),
            "Python under src/",
        ),
        (
            "pull_request",
            own_with(EMPTY, ["src/parishkit/__init__.py"]),
            "Python under src/",
        ),
        (
            "pull_request",
            own_with(
                EMPTY,
                [
                    *NO_SOURCE,
                    "src/parishkit/stewardship/accounts/templates/stewardship/x.html",
                ],
            ),
            "stewardship/x.html, a template",
        ),
        (
            "pull_request",
            own_with(EMPTY, ["src/parishkit/ui/templates/parishkit/caution.html"]),
            "a template",
        ),
        # No own diff to judge.
        ("pull_request", own_with(EMPTY, None), "the own diff lists no paths"),
        ("pull_request", own_with(EMPTY, []), "the own diff lists no paths"),
        # A non-ASCII module under src/ is still Python under src/ (#2844
        # review 1).
        (
            "pull_request",
            own_with(EMPTY, [*NO_SOURCE, "src/parishkit/stewardship/café.py"]),
            "café.py, Python under src/",
        ),
        # A path git still quoted, or one with a control character, matches
        # no pattern reliably, whatever it names.
        (
            "pull_request",
            own_with(
                EMPTY, [*NO_SOURCE, '"src/parishkit/stewardship/caf\\303\\251.py"']
            ),
            "a quoted or unprintable path",
        ),
        (
            "pull_request",
            own_with(EMPTY, ['"docs/a\\"b.md"']),
            "a quoted or unprintable path",
        ),
        (
            "pull_request",
            own_with(EMPTY, ["docs/a\nb.md"]),
            "a quoted or unprintable path",
        ),
        (
            "pull_request",
            own_with(EMPTY, ["docs/a\rb.md"]),
            "a quoted or unprintable path",
        ),
        # Changed test-tree Python the database tests may load or run by
        # path (path_refusals), or not knowing which that is (#2844
        # reviews 1 and 2).
        (
            "pull_request",
            own_with(
                EMPTY,
                [*NO_SOURCE, "tests/x_helper.py"],
                refused=["tests/x_helper.py, a test-tree helper (why)"],
            ),
            "changes tests/x_helper.py, a test-tree helper (why)",
        ),
        (
            "pull_request",
            own_with(EMPTY, [*NO_SOURCE, "tests/test_dyn.py"], refused=None),
            "cannot tell which changed files the database tests load or name",
        ),
    ],
)
def test_every_other_case_runs_every_shard_job(event, own, why):
    """Each condition the empty selection needs, and each fallback, keeps
    every shard job and says why in the CI_DATABASE_APPLY line."""
    skipped, reason = qs.carriers_only(own, event, FULL)
    assert skipped == []
    assert why in reason
    assert qs.apply_message(skipped, reason, FULL) == (
        f"CI_DATABASE_APPLY whole group: {reason}; every shard job runs"
    )


def test_the_carriers_and_the_skipped_jobs_make_the_workflow_matrix():
    """The jobs carriers_only leaves out, at the workflow's partition count,
    and the carriers it keeps are exactly the shard matrix's jobs, so the
    carriers, which run the non-database baseline, are never left out."""
    jobs = workflow()
    select = {step.get("name"): step for step in jobs["decide"]["steps"]}
    run = select["Select database tests"]["run"]
    count = int(run.split("--count ", 1)[1].split()[0])
    matrix = jobs["stewardship-postgresql-shard"]["strategy"]["matrix"]["job"]
    skipped, _ = qs.carriers_only(own_with(EMPTY), "pull_request", count)
    kept = list(range(1, qs.carriers(count) + 1))
    assert sorted(kept + skipped) == matrix
    assert not set(kept) & set(skipped)


def apply_arguments(tmp_path, *extra):
    """The workflow's pull-request selector arguments, with --apply-empty."""
    return shadow_arguments(tmp_path, "--shadow", "--apply-empty", *extra)


def test_main_applies_the_empty_own_selection_on_a_pull_request(
    tmp_path, monkeypatch, capsys
):
    """--apply-empty on a pull request writes the empty selection, the
    database_selection and database_skip_jobs outputs and a carriers-only
    line, and keeps every shadow output, line and artifact file."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own_with(EMPTY))
    assert qs.main(apply_arguments(tmp_path)) == 0
    skip = ",".join(f'{{"job":{job}}}' for job in NOT_CARRIERS)
    assert (tmp_path / "output").read_text() == (
        "database_shadow=all\ndatabase_shadow_own=subset\n"
        "database_shadow_template=all\ndatabase_shadow_own_template=all\n"
        "database_shadow_own_module=all\n"
        f"database_selection=subset\ndatabase_count={FULL}\n"
        f"database_skip_jobs=[{skip}]\n"
    )
    assert json.loads((tmp_path / "selection.json").read_text()) == EMPTY
    shadow = tmp_path / "shadow"
    assert json.loads((shadow / qs.SHADOW_OWN_SELECTION).read_text()) == EMPTY
    assert json.loads((shadow / qs.SHADOW_REPORT).read_text())["own"]["decision"] == (
        "subset"
    )
    summary = (tmp_path / "summary").read_text()
    assert "CI_DATABASE_SHADOW all: drift" in summary
    assert "CI_DATABASE_SHADOW_OWN subset: 0 of 3 known tests" in summary
    assert "CI_DATABASE_APPLY carriers only: " in summary
    assert f"jobs {CARRIERS + 1}-{FULL_JOBS} never start" in summary
    assert "the empty own-diff selection applies" in summary
    assert "every database test still runs" not in summary
    out = capsys.readouterr().out
    assert "CI_DATABASE_APPLY carriers only: " in out


@pytest.mark.parametrize(
    ("event", "own", "why"),
    [
        ("push", own_with(EMPTY), "not a pull_request run (push)"),
        ("workflow_dispatch", own_with(EMPTY), "(workflow_dispatch)"),
        ("pull_request", own_with(SELECTION), "not empty"),
        (
            "pull_request",
            own_with(EMPTY, ["src/parishkit/stewardship/forms.py"]),
            "Python under src/",
        ),
        (
            "pull_request",
            own_with(None, reason="own diff error: RuntimeError"),
            "the own-diff decision is all",
        ),
    ],
)
def test_main_keeps_every_shard_job_otherwise(tmp_path, monkeypatch, event, own, why):
    """Anything else writes no selection, database_selection or
    database_skip_jobs, and its CI_DATABASE_APPLY line says why."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own)
    assert qs.main(apply_arguments(tmp_path)) == 0
    output = (tmp_path / "output").read_text()
    assert "database_selection" not in output and "database_skip_jobs" not in output
    assert "database_shadow_own=" in output
    assert not (tmp_path / "selection.json").exists()
    summary = (tmp_path / "summary").read_text()
    assert "CI_DATABASE_APPLY whole group: " in summary and why in summary
    assert "every database test still runs" in summary


@pytest.mark.parametrize(
    "selection",
    [SELECTION, {**EMPTY, "files": [f"{DB}/test_a.py"]}, {**EMPTY, "sql_rules": True}],
)
def test_main_never_leaves_jobs_out_beside_a_selection_that_runs_tests(
    tmp_path, monkeypatch, selection
):
    """Should carriers_only ever leave shard jobs out for a selection that
    runs tests, main still writes no skipped job and no selection: the
    tests outside the carriers would never run (#2844 review 2)."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own_with(selection))
    monkeypatch.setattr(qs, "carriers_only", lambda *a: ([3, 4], "a future fault"))
    assert qs.main(apply_arguments(tmp_path)) == 0
    output = (tmp_path / "output").read_text()
    assert "database_selection" not in output and "database_skip_jobs" not in output
    assert not (tmp_path / "selection.json").exists()
    summary = (tmp_path / "summary").read_text()
    assert "CI_DATABASE_APPLY whole group: selector fault: " in summary


def test_main_without_apply_empty_never_applies(tmp_path, monkeypatch):
    """Without --apply-empty (an affected dispatch, or --shadow alone) no
    CI_DATABASE_APPLY decision is made, even for an empty own selection."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own_with(EMPTY))
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    assert "database_skip_jobs" not in (tmp_path / "output").read_text()
    assert qs.APPLY_LINE not in (tmp_path / "summary").read_text()
    assert not (tmp_path / "selection.json").exists()


def test_apply_empty_needs_shadow_and_a_selection_file(tmp_path, capsys):
    """--apply-empty applies the own-diff decision only a shadow run makes,
    and needs somewhere to write the selection."""
    with pytest.raises(SystemExit):
        qs.main(shadow_arguments(tmp_path, "--apply-empty"))
    assert "--apply and --apply-empty need --shadow" in capsys.readouterr().err
    arguments = apply_arguments(tmp_path)
    at = arguments.index("--selection")
    del arguments[at : at + 2]
    with pytest.raises(SystemExit):
        qs.main(arguments)
    assert "needs" in capsys.readouterr().err


def test_a_selection_that_cannot_be_written_names_no_skipped_job(tmp_path, monkeypatch):
    """The selection file is written before any output: if that fails the
    step fails (continue-on-error), its outputs stay empty, and every shard
    job runs."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own_with(EMPTY))
    arguments = apply_arguments(tmp_path)
    arguments[arguments.index("--selection") + 1] = str(tmp_path / "gone" / "s.json")
    with pytest.raises(OSError):
        qs.main(arguments)
    assert not (tmp_path / "output").exists()


def own_templated(selection, paths=NO_SOURCE, reason="own template why", refused=()):
    """An own-diff decision whose template-aware decision is ``selection``,
    its refined one the same less any template rule's tests, and whose
    ``path_refusals`` are ``refused``."""
    own = own_with(selection, paths, refused=refused)
    own["template"] = (selection, reason)
    return own


HELPER = "tests/stewardship/fake_gmail_helper.py"
GRANTS = "src/parishkit/stewardship/runtime_grants.py"


@pytest.mark.parametrize("selection", [EMPTY, SELECTION])
@pytest.mark.parametrize(
    ("paths", "refused", "why"),
    [
        # A test-tree helper tests run by path, beside a src change or not.
        (
            [*NO_SOURCE, HELPER],
            [f"{HELPER}, a test-tree helper (tests may run it by path)"],
            f"the own diff changes {HELPER}, a test-tree helper",
        ),
        (
            [GRANTS, HELPER],
            [
                f"{GRANTS}, which tests/stewardship/database/x.py names",
                f"{HELPER}, a test-tree helper (tests may run it by path)",
            ],
            f"the own diff changes {HELPER}, a test-tree helper",
        ),
        # Other refusals outside src/: a deleted test-tree file, a symlink.
        (
            ["tests/stewardship/gone.py"],
            ["tests/stewardship/gone.py, a deleted test-tree file"],
            "a deleted test-tree file",
        ),
        (["data/link"], ["data/link, a symlink or a symlink's target"], "symlink"),
        # Unknown refusals.
        (NO_SOURCE, None, "cannot tell which changed files"),
        # A quoted or unprintable path.
        (['"src/caf\\303\\251.css"'], [], "a quoted or unprintable path"),
        (["docs/a\x1b.md"], [], "a quoted or unprintable path"),
    ],
)
def test_paths_no_selection_can_speak_for_run_the_whole_group(
    selection, paths, refused, why
):
    """A path the refined rules cannot follow (path_refusals) outside src/,
    unknown refusals, or a quoted or unprintable path runs the whole group,
    whether the selection is empty or not (#2844 reviews, H1)."""
    own = own_templated(selection, paths, refused=refused)
    decision = qs.apply_decision(own, "pull_request", FULL, "pr/topic")
    assert decision["selection"] is None and decision["skipped"] == []
    assert why in decision["reason"]


@pytest.mark.parametrize("selection", [EMPTY, SELECTION])
def test_refused_src_paths_still_narrow(selection):
    """A refused path under src/ does not run the whole group: path_refusals
    refuses most src files only because a test source names their stem,
    and coverage and the template map judge them (#2844 review A)."""
    own = own_templated(
        selection,
        [GRANTS, *NO_SOURCE],
        refused=[f"{GRANTS}, which tests/stewardship/database/x.py names"],
    )
    decision = qs.apply_decision(own, "pull_request", FULL, "pr/topic")
    assert decision["selection"] is not None
    assert decision["jobs"] == FEWEST_JOBS


@pytest.mark.parametrize(
    ("partitions", "extra", "count", "jobs"),
    [
        # A small selection: the carriers (three quarters of a partition
        # each) and one job of three partitions, five and a quarter
        # partitions' estimated seconds in all (a quarter is 187.5 s).
        (0, 3, 6, 4),
        (5, 187, 6, 4),
        # Each further three partitions' seconds needs one more job ...
        (5, 188, 9, 5),
        (8, 187, 9, 5),
        (8, 188, 12, 6),
        (14, 300, 18, 8),
        # ... up to a full run's partitions in all its jobs, which leaves
        # out none.
        (29, 187, 30, 12),
        (29, 188, FULL, FULL_JOBS),
        (1000, 0, FULL, FULL_JOBS),
    ],
)
def test_an_applied_selection_runs_in_the_jobs_it_needs(
    monkeypatch, partitions, extra, count, jobs
):
    """A ready pull request's own-diff template-aware selection runs in as
    few shard jobs as its known tests' estimated seconds need, never
    leaving out the carriers (#2844). The seconds are PARTITIONS planned
    partitions' worth (SELECTED_PARTITION_SECONDS each, which #3334 rescaled
    with the hints) plus EXTRA."""
    seconds = partitions * SELECTED_PARTITION_SECONDS + extra
    monkeypatch.setattr(qs, "estimated_seconds", lambda node: seconds)
    decision = qs.apply_decision(own_templated(SELECTION), "pull_request", FULL)
    assert decision["selection"] == {**SELECTION, "count": count}
    assert decision["count"] == count and decision["jobs"] == jobs
    assert decision["jobs"] == qs.job_count(count) >= qs.carriers(FULL)
    assert decision["skipped"] == list(range(jobs + 1, FULL_JOBS + 1))
    assert decision["reason"] == "own template why"


def test_test_files_the_map_does_not_know_count_toward_the_jobs(tmp_path, monkeypatch):
    """A new (or renamed) database test file's tests are not in the map, so
    each of its test functions counts once at its estimate when the jobs
    are sized; a file the map knows, or one that cannot be read or parsed,
    adds nothing (#2844 reviews, L2)."""
    from parishkit.stewardship import quality_sharding

    # The arithmetic below plans partitions of 900 estimated seconds.
    monkeypatch.setattr(quality_sharding, "SELECTED_PARTITION_SECONDS", 900)
    monkeypatch.setattr(qs, "estimated_seconds", lambda node: 100)
    new = f"{DB}/test_new_postgresql.py"
    body = "".join(f"def test_{n}():\n    pass\n\n\n" for n in range(60))
    body += "class TestMore:\n    async def test_a(self):\n        pass\n\n"
    body += "    def helper(self):\n        pass\n"
    (tmp_path / DB).mkdir(parents=True)
    (tmp_path / new).write_text(body)
    (tmp_path / f"{DB}/test_broken_postgresql.py").write_text("def (\n")
    files = [new, f"{DB}/test_a.py", f"{DB}/test_broken_postgresql.py", f"{DB}/x.py"]
    selection = {**SELECTION, "files": files}
    assert qs.unknown_seconds(tmp_path, selection) == 61 * 100
    own = own_templated(selection)
    # Known tests alone: test_a.py's two at 100 s, the carriers and one job.
    assert qs.apply_decision(own, "pull_request", FULL)["jobs"] == FEWEST_JOBS
    # With the new file's 61 tests (6,300 s in all): two jobs of three.
    decision = qs.apply_decision(own, "pull_request", FULL, root=tmp_path)
    assert (decision["count"], decision["jobs"]) == (9, 5)


def test_every_planned_count_runs_each_partition_and_baseline_part_once():
    """For every count selected_count can plan, its jobs run each partition
    exactly once, the carriers alone hold every baseline part, and the
    jobs never exceed the workflow's matrix (#2844)."""
    from parishkit.stewardship import quality_ci, quality_sharding

    counts = {
        quality_sharding.selected_count(seconds, FULL)
        for seconds in range(0, 40_000, 250)
    }
    assert counts == set(range(FEWEST, FULL + 1, 3))
    for count in counts:
        jobs = qs.job_count(count)
        assert jobs <= FULL_JOBS
        indexes = [
            index
            for job in range(1, jobs + 1)
            for index in quality_ci.job_partitions(job, count)
        ]
        assert indexes == list(range(1, count + 1))
        assert qs.carriers(count) == qs.carriers(FULL)
        assert sorted(
            part
            for index in range(1, count + 1)
            for part in quality_ci.baseline_parts(index, count)
        ) == list(range(1, quality_ci.BASELINE_PARTS + 1))


def test_an_empty_applied_selection_runs_in_the_carriers_alone():
    """An empty selection carriers_only accepts runs only the carrier jobs
    at the full run's partition count, as before; one it refuses (Python
    under src/ changed) gets an ordinary job too, so tests the map does
    not know still run."""
    decision = qs.apply_decision(own_templated(EMPTY), "pull_request", FULL)
    assert decision["selection"] == {**EMPTY, "count": FULL}
    assert (decision["count"], decision["jobs"]) == (FULL, CARRIERS)
    assert decision["skipped"] == NOT_CARRIERS
    python = own_templated(EMPTY, [*NO_SOURCE, "src/parishkit/stewardship/forms.py"])
    decision = qs.apply_decision(python, "pull_request", FULL)
    assert (decision["count"], decision["jobs"]) == (FEWEST, FEWEST_JOBS)
    assert decision["skipped"] == list(range(FEWEST_JOBS + 1, FULL_JOBS + 1))


@pytest.mark.parametrize(
    ("event", "own", "head", "label", "why"),
    [
        # Only a ready pull request applies it: never a push or a dispatch,
        # so main, the nightly run and release evidence stay whole.
        ("push", own_templated(SELECTION), None, False, "not a pull_request run"),
        ("workflow_dispatch", own_templated(SELECTION), None, False, "dispatch"),
        (None, own_templated(SELECTION), None, False, "(no event)"),
        # Release-train and landing branches, and the label.
        (
            "pull_request",
            own_templated(SELECTION),
            "train/2026-12-12",
            False,
            "train/2026-12-12 is a release-train or landing branch",
        ),
        (
            "pull_request",
            own_templated(SELECTION),
            "pr/land-ui-batch7",
            False,
            "landing branch",
        ),
        (
            "pull_request",
            own_templated(SELECTION),
            "pr/topic",
            True,
            "carries the 'ci: all-database' label",
        ),
        # Wherever the rule itself runs the whole group, with its reason.
        ("pull_request", None, None, False, "no own-diff template-aware decision"),
        (
            "pull_request",
            own_with(SELECTION) | {"template": None},
            None,
            False,
            "no own-diff template-aware decision",
        ),
        (
            "pull_request",
            own_templated(None, reason="x.py changes a cached function"),
            None,
            False,
            "x.py changes a cached function",
        ),
    ],
)
def test_every_doubt_runs_the_whole_group(event, own, head, label, why):
    """Each refusal runs every shard job and says why (#2844)."""
    decision = qs.apply_decision(own, event, FULL, head, label)
    assert decision["selection"] is None
    assert (decision["count"], decision["jobs"], decision["skipped"]) == (
        FULL,
        FULL_JOBS,
        [],
    )
    assert why in decision["reason"]
    assert qs.applied_message(decision) == (
        f"CI_DATABASE_APPLY all: {decision['reason']}; every shard job runs"
    )


@pytest.mark.parametrize(
    "head",
    [
        "train/t49",
        "pr/train-t167",
        "pr/land-ui-batch7",
        "pr/ui-b3-land",
        "pr/ui-af-land",
        "pr/stewardship-integration-2026-12-12",
    ],
)
def test_train_landing_and_integration_branches_run_the_whole_group(head):
    """The release-train, landing and integration branch names in use run
    the whole group: their runs are merge evidence for several changes
    (#2844 review A, L2)."""
    decision = qs.apply_decision(own_templated(SELECTION), "pull_request", FULL, head)
    assert decision["selection"] is None
    assert decision["reason"] == f"{head} is a release-train or landing branch"


@pytest.mark.parametrize(
    "head",
    [
        "pr/topic",
        "pr/landing",
        "pr/train/x",
        "pr/landed-fix",
        "pr/stewardship-1690-review-landing",
        None,
        "",
    ],
)
def test_other_branches_apply_the_selection(head):
    """Only WHOLE_GROUP_BRANCHES heads run the whole group."""
    decision = qs.apply_decision(own_templated(SELECTION), "pull_request", FULL, head)
    assert decision["selection"] is not None


def test_the_apply_line_names_tests_and_jobs(monkeypatch):
    """The CI_DATABASE_APPLY line says how many known tests and jobs run,
    which tools/ci/pr_ready.py reads (#2844)."""
    decision = qs.apply_decision(own_templated(SELECTION), "pull_request", FULL)
    assert qs.applied_message(decision) == (
        f"CI_DATABASE_APPLY subset: 1 of 3 tests, {FEWEST_JOBS} jobs "
        f"(jobs {FEWEST_JOBS + 1}-{FULL_JOBS} never start); "
        "own template why; complete pull-request evidence, never release evidence"
    )
    decision["skipped"] = [11]
    assert "(job 11 never starts)" in qs.applied_message(decision)
    decision["skipped"] = []
    assert "(no job is left out)" in qs.applied_message(decision)


def applying(tmp_path, *extra):
    """The workflow's pull-request selector arguments (--apply)."""
    return shadow_arguments(
        tmp_path, "--shadow", "--apply", "--all-database", "false", *extra
    )


def test_main_applies_the_own_template_selection(tmp_path, monkeypatch, capsys):
    """--apply on a pull request writes the template-aware selection with
    its partition count, the outputs the shards and the gate read, and the
    CI_DATABASE_APPLY line; the applied rule's shadow output and line are
    left out, every other shadow kept (#2844)."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_HEAD_REF", "pr/topic")
    fake_decisions(
        monkeypatch, (None, "strict"), (None, "drift"), own_templated(SELECTION)
    )
    assert qs.main(applying(tmp_path)) == 0
    skip = ",".join(f'{{"job":{job}}}' for job in range(FEWEST_JOBS + 1, FULL_JOBS + 1))
    assert (tmp_path / "output").read_text() == (
        "database_shadow=all\ndatabase_shadow_own=subset\n"
        "database_shadow_template=all\ndatabase_shadow_own_module=all\n"
        f"database_selection=subset\ndatabase_count={FEWEST}\n"
        f"database_skip_jobs=[{skip}]\n"
    )
    assert json.loads((tmp_path / "selection.json").read_text()) == {
        **SELECTION,
        "count": FEWEST,
    }
    summary = (tmp_path / "summary").read_text()
    assert (
        f"CI_DATABASE_APPLY subset: 1 of 3 tests, {FEWEST_JOBS} jobs "
        f"(jobs {FEWEST_JOBS + 1}-{FULL_JOBS}" in summary
    )
    assert "CI_DATABASE_SHADOW_OWN_TEMPLATE" not in summary
    assert "CI_DATABASE_SHADOW_OWN_MODULE" in summary
    assert "template-aware selection applies" in summary
    assert "CI_DATABASE_APPLY subset: " in capsys.readouterr().out


@pytest.mark.parametrize(
    ("event", "head", "label", "own", "why"),
    [
        ("pull_request", "pr/topic", "true", own_templated(SELECTION), "label"),
        ("pull_request", "train/x", "false", own_templated(SELECTION), "train/x"),
        ("workflow_dispatch", "", "false", own_templated(SELECTION), "dispatch"),
        ("pull_request", "pr/topic", "false", own_templated(None, reason="r"), "r"),
    ],
)
def test_main_applies_the_whole_group(
    tmp_path, monkeypatch, event, head, label, own, why
):
    """The whole group writes no selection, database_selection,
    database_count or database_skip_jobs, and says why."""
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_HEAD_REF", head)
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own)
    arguments = applying(tmp_path)
    arguments[arguments.index("--all-database") + 1] = label
    assert qs.main(arguments) == 0
    output = (tmp_path / "output").read_text()
    for name in ("database_selection", "database_count", "database_skip_jobs"):
        assert name not in output
    assert not (tmp_path / "selection.json").exists()
    summary = (tmp_path / "summary").read_text()
    assert "CI_DATABASE_APPLY all: " in summary and why in summary
    assert "every database test runs" in summary


def test_the_switch_turns_the_applied_selection_off(tmp_path, monkeypatch):
    """With APPLY_PULL_REQUESTS off, --apply is --apply-empty: a selection
    that runs tests is only reported, and an empty one still runs only the
    carriers (#2844)."""
    monkeypatch.setattr(qs, "APPLY_PULL_REQUESTS", False)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    fake_decisions(
        monkeypatch, (None, "strict"), (None, "drift"), own_templated(SELECTION)
    )
    assert qs.main(applying(tmp_path)) == 0
    output = (tmp_path / "output").read_text()
    assert "database_shadow_own_template=subset" in output
    assert "database_selection" not in output
    summary = (tmp_path / "summary").read_text()
    assert "CI_DATABASE_APPLY whole group: " in summary
    assert "CI_DATABASE_SHADOW_OWN_TEMPLATE subset" in summary
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own_templated(EMPTY))
    assert qs.main(applying(tmp_path / "empty")) == 0
    output = (tmp_path / "empty" / "output").read_text()
    assert "database_skip_jobs=" in output
    # The count too, which the gate needs (#2844 reviews, M1).
    assert f"database_count={FULL}\n" in output


def outputs_of(path):
    """The step outputs main appended to ``path``, as a dict."""
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


def database_gate(outputs):
    """Run the workflow's stewardship-postgresql gate step for a ready pull
    request whose shard jobs passed, with decide's ``outputs``."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    step = workflow["jobs"]["stewardship-postgresql"]["steps"][0]
    env = {
        "PATH": os.environ["PATH"],
        "SHARD_RESULT": "success",
        "DECIDE_RESULT": "success",
        "VALIDATE_RESULT": "success",
        "PATH_RUN": "true",
        "EVENT": "pull_request",
        "DRAFT": "false",
        "JOBS": "",
        "PRODUCT": "",
        "REF": "refs/pull/1/merge",
        "SKIP_JOBS": outputs.get("database_skip_jobs", ""),
        "SELECTION": outputs.get("database_selection", ""),
        "COUNT": outputs.get("database_count", ""),
    }
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(
    ("switch", "own", "running"),
    [
        (False, own_templated(EMPTY), CARRIERS),
        (True, own_templated(EMPTY), CARRIERS),
        (True, own_templated(SELECTION), FEWEST_JOBS),
    ],
)
def test_the_gate_passes_what_main_writes_either_way(
    tmp_path, monkeypatch, switch, own, running
):
    """End to end from main's outputs to the stewardship-postgresql gate:
    with APPLY_PULL_REQUESTS on or off, the jobs main leaves out pass the
    gate (switched off, an empty selection once failed it for want of a
    count, #2844 reviews M1)."""
    monkeypatch.setattr(qs, "APPLY_PULL_REQUESTS", switch)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_HEAD_REF", "pr/topic")
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own)
    assert qs.main(applying(tmp_path)) == 0
    outputs = outputs_of(tmp_path / "output")
    assert outputs["database_selection"] == "subset"
    completed = database_gate(outputs)
    assert completed.returncode == 0, completed.stdout
    assert f"Only shard jobs 1 to {running} ran" in completed.stdout
    # The gate still refuses the same jobs without their count.
    completed = database_gate({**outputs, "database_count": ""})
    assert completed.returncode == 1 and "a selector fault" in completed.stdout


def test_apply_needs_shadow(tmp_path, capsys):
    """--apply applies the own-diff decision only a shadow run makes."""
    with pytest.raises(SystemExit):
        qs.main(shadow_arguments(tmp_path, "--apply"))
    assert "--apply and --apply-empty need --shadow" in capsys.readouterr().err


def test_the_own_decision_carries_its_diffs_paths(tmp_path):
    """decide_shadow's own decision lists the own diff's paths, so a
    pull request changing only a non-database test module applies the
    empty selection, and one changing src Python does not."""
    plain = {"tests/stewardship/test_plain.py": "def test_x():\n    pass\n"}
    _, own, _, _ = own_decisions(tmp_path / "plain", {}, plain)
    assert own["paths"] == ["tests/stewardship/test_plain.py"]
    assert qs.empty_selection(own["refined"][0])
    skipped, _ = qs.carriers_only(own, "pull_request", FULL)
    assert skipped == NOT_CARRIERS
    change = {FORMS: FORMS_TEXT.replace("return 1", "return 2"), **plain}
    _, own, _, _ = own_decisions(tmp_path / "forms", {}, change)
    assert sorted(own["paths"]) == sorted([FORMS, *plain])
    assert qs.carriers_only(own, "pull_request", FULL)[0] == []
    # No usable map: no own diff, so no paths and every job.
    tools = Tools([], maps={})
    own = qs.decide_shadow(tmp_path, tmp_path / "none", 14, tools, own=True)[3]
    assert own["paths"] is None
    assert qs.carriers_only(own, "pull_request", FULL)[0] == []


def test_diff_paths_reads_git_unquoted_and_nul_separated():
    """The selector asks git for raw paths separated by NUL, and splits
    them back exactly, whatever run_tool's line splitting did (#2844
    review 1)."""
    calls = []

    def tool(root, *command, answer=None):
        """Answer with git's -z listing, split at line ends like run_tool."""
        calls.append(command)
        return answer

    names = ["src/parishkit/stewardship/café.py", "docs/a b.md", "docs/a\nb.md"]
    listing = "".join(f"{name}\0" for name in names)
    assert (
        qs.diff_paths(ROOT, lambda *a: tool(*a, answer=listing.splitlines()), "b" * 40)
        == names
    )
    assert calls[-1] == (*qs.DIFF_PATHS, "b" * 40, "HEAD")
    assert calls[-1][:4] == ("git", "-c", "core.quotePath=false", "diff")
    assert "-z" in calls[-1]
    # Another line end in a path reads back as a newline: unprintable, so
    # carriers_only still refuses it.
    odd = qs.diff_paths(ROOT, lambda *a: ["docs/a", "b.md\0"], "b" * 40)
    assert odd == ["docs/a\nb.md"]
    assert not odd[0].isprintable()
    assert qs.diff_paths(ROOT, lambda *a: [], "b" * 40) == []
    assert qs.diff_paths(ROOT, lambda *a: None, "b" * 40) is None


def test_a_non_ascii_src_module_is_read_unquoted_and_runs_every_job(tmp_path):
    """git C-quotes a non-ASCII path by default; the selector reads it raw,
    so a pull request editing src/.../café.py is judged as Python under
    src/ (no coverage record here) rather than as a data file the
    named-file scan narrows, and never applies the empty selection (#2844
    review 1)."""
    module = "src/parishkit/stewardship/admin_urls/café.py"
    css = "src/parishkit/stewardship/static/stewardship/site.css"
    _, own, base, _ = own_decisions(
        tmp_path,
        {},
        {module: "def view():\n    return 2\n", css: "a { color: red; }\n"},
        mapped_files={module: "def view():\n    return 1\n", css: "a {}\n"},
    )
    # The default listing quotes it: what the selector read before.
    root = tmp_path / "repo"
    quoted = git(root, "diff", "--name-only", "--no-renames", base, "HEAD")
    assert '"src/parishkit/stewardship/admin_urls/caf\\303\\251.py"' in quoted
    assert sorted(own["paths"]) == sorted([module, css])
    assert own["refined"][0] is None
    assert f"{module} has no coverage record" in own["refined"][1]
    skipped, reason = qs.carriers_only(own, "pull_request", FULL)
    assert skipped == [] and "the own-diff decision is all" in reason
    # Even an empty selection keeps every job for that path.
    own["refined"] = (EMPTY, "empty")
    skipped, reason = qs.carriers_only(own, "pull_request", FULL)
    assert skipped == [] and f"changes {module}, Python under src/" in reason


@pytest.mark.parametrize(
    "loader",
    [
        'import importlib\n\n\ndef test_x():\n    importlib.import_module("test_dyn")',
        "def test_x():\n    __import__('test_dyn')\n",
        (
            "import importlib.util\n\n\ndef test_x():\n"
            '    importlib.util.spec_from_file_location("m", "tests/test_dyn.py")\n'
        ),
    ],
)
def test_a_top_level_module_a_database_test_loads_by_name_keeps_every_job(
    tmp_path, loader
):
    """A top-level test module a database test loads only by a quoted name
    or path has no importer in the import graph, so its refined own-diff
    selection is empty; but the database tests' closure has it, so the
    empty selection never applies (#2844 review 1, M1). A top-level module
    no database test can load still applies it."""
    mapped = {
        f"{DB}/test_dyn_postgresql.py": loader,
        "tests/test_dyn.py": "VALUE = 1\n",
        "tests/test_plain.py": "VALUE = 1\n",
    }
    _, own, _, _ = own_decisions(
        tmp_path, {}, {"tests/test_dyn.py": "VALUE = 2\n"}, mapped_files=mapped
    )
    assert qs.empty_selection(own["refined"][0]), "the graph cannot see the load"
    why = f"tests/test_dyn.py, which {DB}/test_dyn_postgresql.py names"
    assert own["refused_paths"] == [why]
    skipped, reason = qs.carriers_only(own, "pull_request", FULL)
    assert skipped == [] and f"changes {why}" in reason
    _, own, _, _ = own_decisions(
        tmp_path / "plain",
        {},
        {"tests/test_plain.py": "VALUE = 2\n"},
        mapped_files=mapped,
    )
    assert own["refused_paths"] == []
    assert qs.carriers_only(own, "pull_request", FULL)[0] == NOT_CARRIERS


# A database test's fake that runs a test-tree script by path, as
# tests/stewardship/family_mail_session_fakes.py runs fake_gmail_helper.py
# (#2844 review 2, H1).
RUNS_BY_PATH = """import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).with_name("{name}")


def start():
    return subprocess.Popen([sys.executable, str(SCRIPT)])
"""


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        # The script itself: a helper, which tests may run by path.
        (
            "tests/stewardship/x_helper.py",
            "tests/stewardship/x_helper.py, a test-tree helper "
            "(tests may run it by path)",
        ),
        # A test module the database tests' fake names, though nothing
        # imports it.
        (
            "tests/stewardship/test_scripted.py",
            "tests/stewardship/test_scripted.py, which "
            "tests/stewardship/mail_fakes.py names",
        ),
        # A test module only a helper outside the closure names: that
        # helper may be one a database test runs by path, and load it in
        # turn.
        (
            "tests/stewardship/test_two_hop.py",
            "tests/stewardship/test_two_hop.py, which "
            "tests/stewardship/x_helper.py names",
        ),
    ],
)
def test_test_tree_python_a_database_test_runs_by_path_keeps_every_job(
    tmp_path, changed, why
):
    """The refined rules judge test-tree Python by import edges alone, and
    the named-file scan reads no test-tree Python, so a script a database
    test's fake runs by path, or a test module such code names, gets an
    empty own-diff selection; carriers_only refuses it all the same (#2844
    review 2, H1)."""
    mapped = {
        f"{DB}/test_mail_postgresql.py": (
            "from tests.stewardship.mail_fakes import start\n\n\n"
            "def test_mail():\n    start()\n"
        ),
        "tests/stewardship/mail_fakes.py": RUNS_BY_PATH.format(name="x_helper.py")
        + '\nSCRIPTED = "test_scripted.py"\n',
        "tests/stewardship/x_helper.py": 'TWO_HOP = "test_two_hop.py"\n',
        "tests/stewardship/test_scripted.py": "VALUE = 1\n",
        "tests/stewardship/test_two_hop.py": "VALUE = 1\n",
    }
    _, own, _, _ = own_decisions(
        tmp_path, {}, {changed: "VALUE = 2\n"}, mapped_files=mapped
    )
    assert qs.empty_selection(own["refined"][0]), "no import edge reaches it"
    assert own["refused_paths"] == [why]
    skipped, reason = qs.carriers_only(own, "pull_request", FULL)
    assert skipped == [] and reason == f"the own diff changes {why}"


def no_reach(path):
    """``path_refusals``'s ``reach`` for a test that must not consult it."""
    raise AssertionError(f"traced the importers of {path}")


def test_path_refusals_lets_only_unnamed_paths_through(tmp_path):
    """Outside the database tests' closure, a browser-tree file, a test
    module and any other path that no closure module or test-tree helper
    names pass: another test module, a conftest or a browser-tree helper
    that nothing else names (#3159) naming one does not count, nor does a
    name in a docstring or a comment, nor a stem inside a path the sources
    do not name. A helper outside the trees no database test loads
    (``APART_TREES``; test_selection_path_check.py has their cases), a
    closure file, a named or deleted test module, a named browser-tree file
    and a named data file refuse, and so do an unknown closure and an
    unreadable or unparsable source (#2844 review 2 and the fix's
    verification). Sync's own paths are never judged."""
    files = {
        f"{DB}/test_a_postgresql.py": (
            '"""Reads docs/specs/x/spec.md, in prose only."""\n'
            "# Also prose: stewardship-parts.css\n"
            "from tests.stewardship.fakes import X\n\n"
            'Y = "test_db_named"\nZ = f"{X}/data/cases.json"\n'
        ),
        "tests/stewardship/fakes.py": 'X = "test_named"\nW = "fake_server.py"\n',
        "tests/stewardship/test_named.py": "",
        "tests/stewardship/test_db_named.py": "",
        "tests/stewardship/test_plain.py": "",
        "tests/stewardship/test_mentions.py": 'PLAIN = "test_plain.py"\n',
        "tests/stewardship/browser/conftest.py": (
            'PAGES = ("waits.py", "site.css", "test_page")\n'
        ),
        "tests/stewardship/browser/waits.py": "",
        "tests/stewardship/browser/fake_server.py": "",
        "tests/stewardship/browser/test_page.py": "",
        "tests/stewardship/browser/list_components.py": "",
        "tests/stewardship/browser/step_components.py": (
            'from . import list_components\n\nPAGE = "test_page.py"\n'
            'TOOL = "page-tool.py"\n'
        ),
        "tests/stewardship/helper.py": 'CANNED = "reply.json"\n',
        "tests/stewardship/canned/reply.json": "{}",
        "tests/sync/runner.py": "VALUE = 1\n",
        "src/parishkit/x.py": 'NAMED = "test_plain"\n',
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    closure = frozenset({f"{DB}/test_a_postgresql.py", "tests/stewardship/fakes.py"})
    calls = []

    def known():
        """The closure, counting the calls."""
        calls.append(1)
        return closure

    passing = [
        "tests/stewardship/test_plain.py",
        "tests/stewardship/browser/waits.py",
        "tests/stewardship/browser/test_page.py",
        "tests/stewardship/browser/list_components.py",
        "tests/stewardship/browser/step_components.py",
        "tools/page-tool.py",
        "docs/specs/x/spec.md",
        "src/parishkit/stewardship/static/stewardship/site.css",
        "src/parishkit/stewardship/static/stewardship/stewardship-parts.css",
    ]
    assert qs.path_refusals(tmp_path, passing, known, no_reach) == []
    sync = ["tests/sync/runner.py", "src/parishkit/sync/spec.md"]
    assert qs.path_refusals(tmp_path, sync, lambda: None, no_reach) == []
    assert calls == [1], "the closure is read only for a path it judges"
    refused = [
        "tests/stewardship/helper.py",
        "tests/stewardship/fakes.py",
        "tests/stewardship/test_named.py",
        "tests/stewardship/test_db_named.py",
        "tests/stewardship/test_gone.py",
        "tests/stewardship/browser/gone.py",
        "tests/stewardship/browser/fake_server.py",
        "tests/stewardship/canned/reply.json",
        "tests/stewardship/browser/data/cases.json",
    ]
    assert qs.path_refusals(tmp_path, refused, known, no_reach) == [
        "tests/stewardship/helper.py, a test-tree helper (tests may run it by path)",
        "tests/stewardship/fakes.py, which the database tests load",
        "tests/stewardship/test_named.py, which tests/stewardship/fakes.py names",
        f"tests/stewardship/test_db_named.py, which {DB}/test_a_postgresql.py names",
        "tests/stewardship/test_gone.py, a deleted test-tree file",
        "tests/stewardship/browser/gone.py, a deleted test-tree file",
        "tests/stewardship/browser/fake_server.py, which "
        "tests/stewardship/fakes.py names",
        "tests/stewardship/canned/reply.json, which tests/stewardship/helper.py names",
        "tests/stewardship/browser/data/cases.json, which "
        f"{DB}/test_a_postgresql.py names",
    ]
    # The closure holds a browser file: the database tests load it.
    browser = frozenset({*closure, "tests/stewardship/browser/waits.py"})
    assert qs.path_refusals(
        tmp_path, ["tests/stewardship/browser/waits.py"], lambda: browser, no_reach
    ) == ["tests/stewardship/browser/waits.py, which the database tests load"]
    # Unknown: no closure, or a source that cannot be read or parsed.
    assert qs.path_refusals(tmp_path, ["docs/a.md"], lambda: None, no_reach) is None
    (tmp_path / "tests/stewardship/helper.py").write_text("def (:\n")
    assert qs.path_refusals(tmp_path, passing, known, no_reach) is None
    (tmp_path / "tests/stewardship/helper.py").write_bytes(b"\xff")
    assert qs.path_refusals(tmp_path, passing, known, no_reach) is None


@pytest.mark.parametrize(
    ("source", "named"),
    [
        # Code that loads, runs or reads the file.
        ("import page_parts\n", True),
        ("from tests.stewardship.browser import page_parts\n", True),
        ("from tests.stewardship.browser.page_parts import X\n", True),
        ("from .page_parts import X as Y\n", True),
        ('NAME = "tests.stewardship.browser.page_parts"\n', True),
        ('PATH = ROOT / "browser" / "page_parts.py"\n', True),
        ('PATH = f"{ROOT}/browser/page_parts.py"\n', True),
        ('COMMAND = [b"python", b"page_parts.py"]\n', True),
        ('start("import page_parts")\n', True),
        # Prose, or a name that is not the file's.
        ("# See page_parts.py.\n", False),
        ('"""Serves what page_parts.py posts."""\n', False),
        ('def f():\n    "Like page_parts."\n    b"page_parts.py"\n', False),
        ("def page_parts():\n    page_parts = 1\n", False),
        ("from .page_parts_postgresql import X\n", False),
        ('NAME = "test_page_parts"\n', False),
    ],
)
def test_only_code_that_may_load_or_read_a_file_names_it(tmp_path, source, named):
    """A database test names a browser-tree helper by an import or a string
    in its code, as a whole word; a comment, a docstring, a function or
    variable of that name or a longer name does not count (#3159)."""
    user, helper = (
        f"{DB}/test_a_postgresql.py",
        "tests/stewardship/browser/page_parts.py",
    )
    for name, text in {user: source, helper: "X = 1\n"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    refused = qs.path_refusals(tmp_path, [helper], lambda: frozenset({user}), no_reach)
    assert refused == ([f"{helper}, which {user} names"] if named else [])


# Test modules database tests import, for the two tests below (#3159).
SELF_NAMED = 'NAME = "test_base_postgresql.py"\n'
IMPORTED = {
    f"{DB}/test_base_postgresql.py": SELF_NAMED,
    f"{DB}/test_mid_postgresql.py": "from .test_base_postgresql import NAME\n",
    f"{DB}/test_top_postgresql.py": "from .test_mid_postgresql import NAME\n",
    f"{DB}/test_other_postgresql.py": "from tests.stewardship.test_rows import X\n",
    "tests/stewardship/test_rows.py": "X = 1\n",
}


@pytest.mark.parametrize(
    ("changed", "files"),
    [
        (
            f"{DB}/test_base_postgresql.py",
            [f"{DB}/test_{name}_postgresql.py" for name in ("base", "mid", "top")],
        ),
        (f"{DB}/test_top_postgresql.py", [f"{DB}/test_top_postgresql.py"]),
        ("tests/stewardship/test_rows.py", [f"{DB}/test_other_postgresql.py"]),
    ],
)
def test_a_test_module_database_tests_import_still_narrows(tmp_path, changed, files):
    """The selection runs a changed test module and every database test
    importing it, even through another, so the path check does not refuse
    it only because the database tests load it, or because its own code
    names its file (#3159)."""
    changes = {changed: f"{IMPORTED[changed]}Y = 2\n"}
    _, own, _, _ = own_decisions(tmp_path, {}, changes, None, IMPORTED)
    assert own["template"][0]["files"] == sorted(files)
    assert own["refused_paths"] == []
    assert qs.apply_decision(own, "pull_request", FULL)["jobs"] == FEWEST_JOBS


BASE = f"{DB}/test_base_postgresql.py"


@pytest.mark.parametrize(
    ("extra", "changed", "why"),
    [
        # A string names the module, or one importing it: code may load it
        # by a name the import graph does not record.
        (
            {f"{DB}/test_n_postgresql.py": 'N = "test_base_postgresql"\n'},
            BASE,
            f"which {DB}/test_n_postgresql.py names",
        ),
        (
            {f"{DB}/test_n_postgresql.py": f'N = "{DB}/test_top_postgresql.py"\n'},
            BASE,
            f"which {DB}/test_top_postgresql.py imports, "
            f"which {DB}/test_n_postgresql.py names",
        ),
        # A helper no database test loads imports it: tests may run the
        # helper by path.
        (
            {"tests/stewardship/runner.py": "from .test_rows import X\n"},
            "tests/stewardship/test_rows.py",
            "which tests/stewardship/runner.py names",
        ),
        # A browser test module a database test imports: the group rules
        # leave it out of the PostgreSQL group, so nothing is selected.
        (
            {
                "tests/stewardship/browser/test_page.py": "X = 1\n",
                f"{DB}/test_n_postgresql.py": (
                    "from tests.stewardship.browser.test_page import X\n"
                ),
            },
            "tests/stewardship/browser/test_page.py",
            "which the database tests load",
        ),
    ],
)
def test_a_test_module_the_selection_cannot_follow_keeps_every_job(
    tmp_path, extra, changed, why
):
    """A test module the database tests load still runs the whole group when
    something may load it by a name or path the import graph does not
    record, or when the selection skips it (#3159)."""
    mapped = {**IMPORTED, **extra}
    _, own, _, _ = own_decisions(tmp_path, {}, {changed: "Y = 2\n"}, None, mapped)
    assert own["template"][0] is not None, "only the path check refuses it"
    assert own["refused_paths"] == [f"{changed}, {why}"]
    decision = qs.apply_decision(own, "pull_request", FULL)
    assert decision["selection"] is None
    assert decision["reason"] == f"the own diff changes {changed}, {why}"


@pytest.mark.parametrize(
    "shared", ["tests/conftest.py", f"{DB}/conftest.py", f"{DB}/leader_builders.py"]
)
def test_a_test_module_shared_test_code_imports_keeps_every_job(tmp_path, shared):
    """A conftest or a shared builder importing a changed database test
    module feeds tests coverage cannot name, so both the selection and the
    path check run the whole group, as ``_refined`` does for other test
    modules, with no string naming either file (#3159 reviews A-L1, B-L1)."""
    mapped = {
        **IMPORTED,
        shared: f"from {DB.replace('/', '.')}.test_top_postgresql import NAME\n",
    }
    changed = f"{DB}/test_top_postgresql.py"
    _, own, _, _ = own_decisions(tmp_path, {}, {changed: "Y = 2\n"}, None, mapped)
    selection, reason = own["template"]
    assert selection is None
    assert reason.endswith(f": {changed} is imported by shared test code {shared}")
    why = f"which shared test code {shared} imports"
    assert own["refused_paths"] == [f"{changed}, {why}"]


def test_a_test_module_whose_importers_are_unknown_is_refused(tmp_path):
    """Importers that cannot be traced refuse a test module the database
    tests load (#3159)."""
    (tmp_path / DB).mkdir(parents=True)
    (tmp_path / BASE).write_text("")
    assert qs.path_refusals(
        tmp_path, [BASE], lambda: frozenset({BASE}), lambda path: None
    ) == [f"{BASE}, whose importers cannot be traced"]


def test_path_refusals_refuse_symlinks_and_their_targets(tmp_path):
    """pytest collects a linked file under the link's name, which no rule
    follows: a database-tree link to a non-database test module runs that
    module in the shards. So a changed symlink, a changed link target and
    a path under a linked directory all refuse; a link pointing outside the
    checkout is ignored (#2844 fix verification, F6)."""
    files = {
        f"{DB}/test_a_postgresql.py": "",
        "tests/stewardship/test_target.py": "",
        "tests/stewardship/test_plain.py": "",
        "docs/guides/data/cases.md": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    closure = frozenset({f"{DB}/test_a_postgresql.py"})
    plain = ["tests/stewardship/test_plain.py", "docs/guides/data/cases.md"]
    assert qs.path_refusals(tmp_path, plain, lambda: closure, no_reach) == []
    os.symlink("../test_target.py", tmp_path / f"{DB}/test_alias_postgresql.py")
    os.symlink("../../docs/guides", tmp_path / "tests/stewardship/guides")
    os.symlink("/", tmp_path / "tests/stewardship/outside")
    changed = [
        "tests/stewardship/test_target.py",
        "docs/guides/data/cases.md",
        f"{DB}/test_alias_postgresql.py",
        "tests/stewardship/test_plain.py",
    ]
    why = "a symlink or a symlink's target"
    assert qs.path_refusals(tmp_path, changed, lambda: closure, no_reach) == [
        f"tests/stewardship/test_target.py, {why}",
        f"docs/guides/data/cases.md, {why}",
        f"{DB}/test_alias_postgresql.py, {why}",
    ]


@pytest.mark.parametrize(
    "changed",
    [
        # Paths the group rules leave out of the PostgreSQL group, so the
        # refined rules' named-file scan never reads them (F2).
        "tests/stewardship/browser/data/shared_cases.json",
        "tools/stewardship-x-numbers.py",
        "docs/guides/stewardship-x-report.md",
        "src/parishkit/stewardship/static/stewardship/stewardship-x.css",
    ],
)
def test_a_left_out_path_a_database_test_names_keeps_every_job(tmp_path, changed):
    """A database test that names a file the group rules leave out of the
    PostgreSQL group (a browser-tree data file, a tool, a guide, a static
    file) gets an empty own-diff selection, because the named-file scan
    reads only paths in the group; carriers_only refuses it (#2844 fix
    verification, F2)."""
    name = changed.rpartition("/")[2]
    mapped = {
        f"{DB}/test_x_postgresql.py": f'NAMED = "{name}"\n',
        changed: "1\n",
    }
    _, own, _, _ = own_decisions(tmp_path, {}, {changed: "2\n"}, mapped_files=mapped)
    assert qs.empty_selection(own["refined"][0]), "the scan never reads it"
    why = f"{changed}, which {DB}/test_x_postgresql.py names"
    assert own["refused_paths"] == [why]
    skipped, reason = qs.carriers_only(own, "pull_request", FULL)
    assert skipped == [] and reason == f"the own diff changes {why}"


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        # A browser-tree script a database test's fake runs by path (F3).
        (
            "tests/stewardship/browser/fake_server.py",
            "tests/stewardship/browser/fake_server.py, which "
            "tests/stewardship/mail_fakes.py names",
        ),
        # A data file only the helper the fake runs by path names (F4).
        (
            "tests/stewardship/canned/reply.json",
            "tests/stewardship/canned/reply.json, which "
            "tests/stewardship/x_helper.py names",
        ),
        # Browser-tree helpers only that browser-tree script names, one
        # through the other (#3159).
        (
            "tests/stewardship/browser/server_pages.py",
            "tests/stewardship/browser/server_pages.py, which "
            "tests/stewardship/browser/fake_server.py names",
        ),
        (
            "tests/stewardship/browser/server_parts.py",
            "tests/stewardship/browser/server_parts.py, which "
            "tests/stewardship/browser/server_pages.py names",
        ),
    ],
)
def test_a_file_a_run_by_path_script_reaches_keeps_every_job(tmp_path, changed, why):
    """A browser-tree script a database test's fake runs by path, a data
    file only a helper run by path names, and a browser-tree helper only
    that script names, directly or through another, get an empty own-diff
    selection: nothing a database test loads imports them. carriers_only
    refuses them all (#2844 fix verification, F3 and F4)."""
    mapped = {
        f"{DB}/test_mail_postgresql.py": (
            "from tests.stewardship.mail_fakes import start\n\n\n"
            "def test_mail():\n    start()\n"
        ),
        "tests/stewardship/mail_fakes.py": RUNS_BY_PATH.format(name="x_helper.py")
        + '\nSERVER = Path(__file__).parent / "browser" / "fake_server.py"\n',
        "tests/stewardship/x_helper.py": (
            "from pathlib import Path\n\n"
            'REPLY = Path(__file__).with_name("canned") / "reply.json"\n'
        ),
        "tests/stewardship/browser/fake_server.py": "from . import server_pages\n",
        "tests/stewardship/browser/server_pages.py": 'PART = "server_parts.py"\n',
        "tests/stewardship/browser/server_parts.py": "VALUE = 1\n",
        "tests/stewardship/canned/reply.json": "{}\n",
    }
    _, own, _, _ = own_decisions(
        tmp_path, {}, {changed: "VALUE = 2\n"}, mapped_files=mapped
    )
    assert qs.empty_selection(own["refined"][0]), "no import edge reaches it"
    assert own["refused_paths"] == [why]
    skipped, reason = qs.carriers_only(own, "pull_request", FULL)
    assert skipped == [] and reason == f"the own diff changes {why}"


class RealTreeTools(Tools):
    """gh and git for the real checkout, as a pull request test merge whose
    own diff (and diff from the map's commit) is ``diff``."""

    def __call__(self, root, *command, timeout=None):
        """A two-parent HEAD; everything else as ``Tools``."""
        if command[:3] == ("git", "rev-list", "--parents"):
            self.calls.append(command)
            return [f"{'c' * 40} {'a' * 40} {'b' * 40}"]
        return super().__call__(root, *command, timeout=timeout)


def real_tree_own(tmp_path, diff):
    """decide_shadow's own decision for ``diff`` on the real checkout; its
    callers use ``real_tree``, so the checkout is parsed once a session."""
    tools = RealTreeTools([run(7)], maps={"7": MAP}, diff=diff)
    own = qs.decide_shadow(ROOT, tmp_path, 14, tools, own=True)[3]
    assert own["paths"] == list(diff)
    return own


@pytest.mark.usefixtures("real_tree")
def test_real_tree_fake_gmail_helper_keeps_every_shard_job(tmp_path):
    """On the real tree: three database tests run fake_gmail_helper.py as a
    subprocess through family_mail_session_fakes.py, which only names it,
    so the refined own-diff selection of a change to it alone is empty.
    The empty selection must not apply: every shard job runs (#2844 review
    2, H1)."""
    helper = "tests/stewardship/fake_gmail_helper.py"
    fakes = (ROOT / "tests/stewardship/family_mail_session_fakes.py").read_text()
    assert 'with_name("fake_gmail_helper.py")' in fakes
    own = real_tree_own(tmp_path, [helper])
    assert qs.empty_selection(own["refined"][0]), "the import graph cannot see it"
    assert own["refused_paths"] == [
        f"{helper}, a test-tree helper (tests may run it by path)"
    ]
    skipped, reason = qs.carriers_only(own, "pull_request", FULL)
    assert skipped == [] and helper in reason
    # The applied selection runs the whole group too (#2844 reviews, H1).
    decision = qs.apply_decision(own, "pull_request", FULL, "pr/topic", root=ROOT)
    assert decision["selection"] is None and decision["jobs"] == FULL_JOBS
    assert f"the own diff changes {helper}" in decision["reason"]


@pytest.mark.usefixtures("real_tree")
def test_real_tree_src_change_narrows_unless_beside_the_helper(tmp_path):
    """On the real tree, a body change to a mapped src file still narrows,
    though path_refusals refuses the file (a test-tree helper names its
    stem); beside fake_gmail_helper.py the same change runs the whole
    group, empty selection or not (#2844 reviews, H1)."""
    text = (ROOT / GRANTS).read_text()
    line = "table for table, migration in CLOSURE_TABLES.items() if migration"
    assert text.count(f"{line} not in applied") == 1
    old = {GRANTS: text.replace(f"{line} not in applied", f"{line} in applied")}

    def own_for(diff, where):
        """decide_shadow's own decision for ``diff`` with ``old`` as base."""
        tools = RealTreeTools([run(7)], maps={"7": MAP}, diff=diff, old=old)
        return qs.decide_shadow(ROOT, where, 14, tools, own=True)[3]

    own = own_for([GRANTS], tmp_path / "src")
    selection, why = own["template"]
    assert selection is not None and selection["tests"] == [TESTS[2]], why
    assert [item.partition(",")[0] for item in own["refused_paths"]] == [GRANTS]
    decision = qs.apply_decision(own, "pull_request", FULL, "pr/topic", root=ROOT)
    assert decision["selection"] is not None and decision["jobs"] == FEWEST_JOBS
    own = own_for([GRANTS, HELPER], tmp_path / "both")
    assert own["template"][0] is not None
    decision = qs.apply_decision(own, "pull_request", FULL, "pr/topic", root=ROOT)
    assert decision["selection"] is None
    assert f"the own diff changes {HELPER}" in decision["reason"]


@pytest.mark.usefixtures("real_tree")
def test_real_tree_measured_qualifying_diff_runs_only_the_carriers(tmp_path):
    """On the real tree, the third shadow report's qualifying diffs (#3047,
    #3049: styles, a spec, browser tests and the non-database test module
    test_converted_sheet_rules.py, which only test_quality_select.py names)
    still run only the carriers (#2844 review 2). So does #3049's
    test_report_email_editor.py: four database test modules import
    test_report_email_editor_postgresql, a longer name (#3159)."""
    diff = [
        "docs/specs/stewardship/ui-conventions/spec.md",
        "src/parishkit/stewardship/accounts/static/stewardship/stewardship-parts.css",
        "tests/stewardship/browser/test_refused_admin_fields.py",
        "tests/stewardship/browser/test_report_email_editor.py",
        "tests/stewardship/test_converted_sheet_rules.py",
    ]
    for path in diff:
        assert (ROOT / path).is_file(), path
    own = real_tree_own(tmp_path, diff)
    assert qs.empty_selection(own["refined"][0])
    assert own["refused_paths"] == []
    assert qs.carriers_only(own, "pull_request", FULL)[0] == NOT_CARRIERS


@pytest.mark.usefixtures("real_tree")
def test_real_tree_help_topic_keeps_every_shard_job(tmp_path):
    """On the real tree, test_admin_help_postgresql.py checks every help
    topic through the portal (topics.load_topics reads them all), so a
    help topic runs the PostgreSQL group, the refined rules cannot narrow
    it (no coverage record, and the database test never names a topic
    file), and carriers_only refuses it, alone or beside a path that would
    pass (#2844 fix verification, F1)."""
    topic = "src/parishkit/stewardship/help/en/before-the-campaign.md"
    reader = ROOT / "tests/stewardship/database/test_admin_help_postgresql.py"
    assert "topics.load_topics()" in reader.read_text()
    assert "postgresql" in qs.needs(topic, frozenset())
    for diff in ([topic], [topic, "README.md"]):
        own = real_tree_own(tmp_path / str(len(diff)), diff)
        selection, why = own["refined"]
        assert selection is None and f"{topic} has no coverage record" in why
        skipped, reason = qs.carriers_only(own, "pull_request", FULL)
        assert skipped == []
    own = own_with(EMPTY, [*NO_SOURCE, topic])
    assert qs.carriers_only(own, "pull_request", FULL) == (
        [],
        f"the own diff changes {topic}, a help topic",
    )


def write_failures(directory, index, nodes):
    """Record failed nodes the way a database partition does."""
    partition = directory / f"partition-{index}"
    partition.mkdir(parents=True)
    failures_path(partition / "tests.json").write_text(
        "".join(f"{node}\n" for node in nodes)
    )


def test_misses_name_failures_outside_the_shadow_selection(tmp_path):
    """A failed test the selection skips is a miss; a new test never is."""
    partitions = tmp_path / "partitions"
    new = f"{DB}/test_new.py::t"
    write_failures(partitions, 1, [TESTS[0], TESTS[0]])
    write_failures(partitions, 4, [TESTS[2], new])
    assert qs.failed_tests(partitions) == sorted([TESTS[0], TESTS[2], new])
    path = tmp_path / "selection.json"
    path.write_text(json.dumps(SELECTION))
    lines = qs.report_misses(partitions, path)
    assert lines == [
        f"CI_DATABASE_SHADOW_MISS {TESTS[2]}",
        "CI_DATABASE_SHADOW misses: 1 of 3 failed database tests fall outside "
        "the shadow selection (would-be misses: explain each before enabling)",
    ]
    summary = tmp_path / "summary"
    arguments = ["--misses", str(partitions), "--shadow-selection", str(path)]
    assert qs.main([*arguments, "--summary", str(summary)]) == 0
    assert summary.read_text() == f"{lines[-1]}\n"
    # No failure records, or no readable selection, is said and never fails.
    assert "no failed database test" in qs.report_misses(tmp_path / "none", path)[0]
    assert "no shadow selection" in qs.report_misses(partitions, tmp_path / "x")[0]


def test_misses_compare_the_own_diff_selection_too(tmp_path, capsys):
    """--own-selection adds the own-diff selection's misses (#2844 step 2),
    with their own tokens, and a count line in the summary for each."""
    partitions = tmp_path / "partitions"
    write_failures(partitions, 1, [TESTS[1], TESTS[2]])
    own = tmp_path / "own.json"
    own.write_text(json.dumps({**SELECTION, "tests": [TESTS[1]]}))
    summary = tmp_path / "summary"
    # The map-commit decision ran all, so the artifact has its report but
    # no selection: that is said plainly, not as a fault.
    (tmp_path / qs.SHADOW_REPORT).write_text("{}")
    missing = tmp_path / qs.SHADOW_SELECTION
    arguments = ["--misses", str(partitions), "--shadow-selection", str(missing)]
    arguments += ["--own-selection", str(own), "--summary", str(summary)]
    assert qs.main(arguments) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "CI_DATABASE_SHADOW misses: decision was all"
    assert out[1:] == [
        f"CI_DATABASE_SHADOW_OWN_MISS {TESTS[2]}",
        "CI_DATABASE_SHADOW_OWN misses: 1 of 2 failed database tests fall outside "
        "the own-diff selection (would-be misses: explain each before enabling)",
    ]
    assert summary.read_text().splitlines() == [out[0], out[-1]]
    # The other way round: the own-diff decision ran all.
    own.unlink()
    missing.write_text(json.dumps(SELECTION))
    assert qs.report_misses(partitions, own, qs.SHADOW_OWN_LINE, "own-diff") == [
        "CI_DATABASE_SHADOW_OWN misses: decision was all"
    ]
    # Without the report beside it (a failed download), the error is kept.
    (tmp_path / qs.SHADOW_REPORT).unlink()
    assert (
        "no own-diff selection to compare"
        in qs.report_misses(partitions, own, qs.SHADOW_OWN_LINE, "own-diff")[0]
    )


def test_database_shards_record_failed_tests_beside_the_receipt(tmp_path):
    """The database run's failure sidecar is what failed_tests reads."""
    progress = object.__new__(Progress)
    evidence = tmp_path / "partition-1" / "tests.json"
    evidence.parent.mkdir()
    progress.baseline, progress.evidence = False, evidence
    progress.completed, progress.durations = [], {}
    for outcome in (True, False):
        progress.pytest_runtest_logreport(
            SimpleNamespace(
                when="call", failed=outcome, nodeid=TESTS[int(outcome)], duration=0.1
            )
        )
    assert qs.failed_tests(tmp_path) == [TESTS[1]]
    # A baseline part records nothing: its tests are not database tests.
    progress.baseline, progress.evidence = True, tmp_path / "baseline.json"
    progress.pytest_runtest_logreport(
        SimpleNamespace(when="call", failed=True, nodeid=TESTS[2])
    )
    assert not failures_path(progress.evidence).exists()


def test_workflow_keeps_the_shadow_report_and_checks_misses():
    """decide keeps the report; a failing shard compares its failures."""
    jobs = workflow()
    decide = {step.get("name"): step for step in jobs["decide"]["steps"]}
    keep = decide["Retain the shadow database selection"]
    assert keep["if"] == "${{ steps.select.outputs.database_shadow != '' }}"
    assert keep["with"]["name"] == "stewardship-database-shadow"
    assert keep["with"]["path"] == "${{ runner.temp }}/database-shadow/"
    assert keep["continue-on-error"] is True
    for name in (
        "database_shadow",
        "database_shadow_own",
        "database_shadow_template",
        "database_shadow_own_template",
        "database_shadow_own_module",
    ):
        assert jobs["decide"]["outputs"][name] == (
            f"${{{{ steps.select.outputs.{name} }}}}"
        )
    shard = {
        step.get("name"): step for step in jobs["stewardship-postgresql-shard"]["steps"]
    }
    names = list(shard)
    measure = names.index("Measure isolated database partitions")
    # Any shadow decision's subset is worth comparing (#2844 step 2).
    condition = (
        "${{ failure() && (needs.decide.outputs.database_shadow == 'subset' || "
        "needs.decide.outputs.database_shadow_own == 'subset' || "
        "needs.decide.outputs.database_shadow_template == 'subset' || "
        "needs.decide.outputs.database_shadow_own_template == 'subset' || "
        "needs.decide.outputs.database_shadow_own_module == 'subset') }}"
    )
    download = shard["Download the shadow database selection"]
    compare = shard["Compare failures with the shadow selection"]
    for step in (download, compare):
        assert step["if"] == condition and step["continue-on-error"] is True
    assert download["with"]["name"] == keep["with"]["name"]
    assert (
        measure
        < names.index("Download the shadow database selection")
        < names.index("Compare failures with the shadow selection")
    )
    assert '--misses "$RUNNER_TEMP/stewardship-partitions"' in compare["run"]
    assert f"$RUNNER_TEMP/database-shadow/{qs.SHADOW_SELECTION}" in compare["run"]
    own = f'--own-selection "$RUNNER_TEMP/database-shadow/{qs.SHADOW_OWN_SELECTION}"'
    assert own in compare["run"]
    for option, name in (
        ("--template-selection", qs.SHADOW_TEMPLATE_SELECTION),
        ("--own-template-selection", qs.SHADOW_OWN_TEMPLATE_SELECTION),
        ("--own-module-selection", qs.SHADOW_OWN_MODULE_SELECTION),
    ):
        assert f'{option} "$RUNNER_TEMP/database-shadow/{name}"' in compare["run"]


# The template rule (#2844 step 2, shadow only): a checkout with a page that
# extends admin-page and includes a component, a view rendering the page,
# and a database test naming the component.
VIEW = "src/parishkit/stewardship/accounts/page_views.py"
NEW = f"{TEMPLATES}/new.html"
OTHER = f"{TEMPLATES}/other.html"
NAMES_TEST = f"{DB}/test_names.py"
TEMPLATE_FILES = {
    ADMIN: "{% block body %}{% endblock %}",
    PAGE: (
        '{% extends "stewardship/admin-page.html" %}'
        '{% block body %}{% include "stewardship/components/part.html" %}'
        "{% endblock %}"
    ),
    PART: "part",
    VIEW: 'def page(request):\n    return render(request, "stewardship/page.html")\n',
    f"{DB}/test_a.py": "def test_one():\n    pass\n",
    NAMES_TEST: 'NAME = "stewardship/components/part.html"\n',
}
TEMPLATE_MAP = {
    **MAP,
    "files": {**MAP["files"], VIEW: [1]},
    "templates": {
        "version": 1,
        "known": [ADMIN, PAGE, PART],
        "files": {ADMIN: [0, 1], PAGE: [1], PART: [2]},
        "unattributed": [],
        "edges": {PAGE: [ADMIN, PART]},
    },
}


def template_checkout(tmp_path, changes=None):
    """A checkout of ``TEMPLATE_FILES`` with ``changes`` (None deletes)."""
    files = {**TEMPLATE_FILES, **(changes or {})}
    return checkout(tmp_path, {path: text for path, text in files.items() if text})


def template_rules(root, test_map=TEMPLATE_MAP, drift=None):
    """A ``TemplateRules`` over ``root`` with decide_shadow's own scanners."""
    graph = qs.import_graph(root)
    texts = {
        path.relative_to(root).as_posix(): path.read_text()
        for path in qs._graph_files(root)
    }

    def reach(path):
        """Every test-tree module importing ``path``, None once deleted."""
        return qs.importers_of(path, graph) if (root / path).is_file() else None

    def mentions(path):
        """The test-tree modules naming ``path``."""
        wanted = qs.needles(path)
        return {name for name, text in texts.items() if any(n in text for n in wanted)}

    return qs.TemplateRules(root, test_map, reach, mentions, lambda: texts, drift)


def template_select(root, paths, test_map=TEMPLATE_MAP, drift=None):
    """The template-aware selection (refined rules plus templates)."""
    rules = template_rules(root, test_map, drift)
    return qs.select(
        paths,
        test_map,
        reach=rules.reach,
        mentions=rules.mentions,
        templates=rules,
    )


def test_template_rule_selects_the_tests_that_rendered_a_known_template(tmp_path):
    """A changed known template selects the tests that rendered it, plus the
    database test files naming it; without the rule it has no coverage."""
    root = template_checkout(tmp_path)
    selection, why = template_select(root, [PAGE])
    assert selection["tests"] == [TESTS[1]] and selection["files"] == []
    assert selection["templates"] == {
        "paths": {
            PAGE: {
                "rule": "known",
                "tests": 1,
                "files": [],
                "referrers": [],
                "drift": [],
            }
        },
        "only": [TESTS[1]],
    }
    assert why.endswith("1 templates selecting 1 more tests")
    selection, _ = template_select(root, [PART])
    assert selection["tests"] == [TESTS[2]] and selection["files"] == [NAMES_TEST]
    assert selection["templates"]["paths"][PART]["files"] == [NAMES_TEST]
    # A test coverage selects too is not "only" the template rule's.
    selection, why = template_select(
        root, [PAGE, "src/parishkit/stewardship/reports/views.py"]
    )
    assert selection["tests"] == TESTS[1:] and selection["templates"]["only"] == []
    # The strict and refined rules never use the template rule.
    for chosen_tests, why in (
        qs.select([PAGE], TEMPLATE_MAP),
        qs.select(
            [PAGE], TEMPLATE_MAP, reach=lambda p: set(), mentions=lambda p: set()
        ),
    ):
        assert chosen_tests is None and f"{PAGE} has no coverage record" in why
    refined, _ = qs.select(
        ["src/parishkit/stewardship/forms.py"],
        TEMPLATE_MAP,
        reach=lambda p: set(),
        mentions=lambda p: set(),
    )
    assert "templates" not in refined


@pytest.mark.parametrize(
    "path,changes,test_map,reason",
    [
        (PAGE, {}, MAP, f"{PAGE} has no coverage record (no template data)"),
        (
            f"{TEMPLATES}/notes.txt",
            {f"{TEMPLATES}/notes.txt": "x"},
            None,
            "is not a Stewardship .html template",
        ),
        (
            "src/parishkit/stewardship/accounts/templates/account/login.html",
            {"src/parishkit/stewardship/accounts/templates/account/login.html": "x"},
            None,
            "is not a Stewardship .html template",
        ),
        (
            PART,
            {},
            {
                **TEMPLATE_MAP,
                "templates": {**TEMPLATE_MAP["templates"], "unattributed": [PART]},
            },
            f"{PART} was rendered outside every test phase",
        ),
        (
            PAGE,
            {f"{DB}/conftest.py": 'PAGE = "stewardship/page.html"\n'},
            None,
            f"named by shared test code {DB}/conftest.py",
        ),
        (
            PART,
            {f"{DB}/campaign_builders.py": 'PART = "part.html"\n'},
            None,
            f"named by shared test code {DB}/campaign_builders.py",
        ),
        (
            PAGE,
            {OTHER: "{% load cache %}{% cache 60 menu %}x{% endcache %}"},
            None,
            f"{OTHER} uses {{% cache %}}",
        ),
        (
            PAGE,
            {
                f"{DB}/test_reads.py": (
                    "from pathlib import Path\n"
                    'ROOT = Path("src") / "templates"\n\n\n'
                    "def test_x():\n"
                    '    assert "x" in (ROOT / "x.html").read_text()\n'
                )
            },
            None,
            f"database test code {DB}/test_reads.py reads template files as text",
        ),
        (
            PAGE,
            {
                "tests/stewardship/template_text.py": (
                    "from pathlib import Path\n\n\n"
                    "def source(name):\n"
                    '    return Path("src/x/templates", name).read_text()\n'
                ),
                f"{DB}/test_c.py": (
                    "from tests.stewardship.template_text import source\n"
                ),
            },
            None,
            "test code tests/stewardship/template_text.py reads template files",
        ),
    ],
)
def test_template_rule_keeps_every_doubt(tmp_path, path, changes, test_map, reason):
    """No template data, another file type or namespace, an unattributed
    render, shared test code naming it, a {% cache %} tag, or database test
    code reading template files as text: the whole group runs."""
    root = template_checkout(tmp_path, changes)
    selection, why = template_select(root, [PAGE, path], test_map or TEMPLATE_MAP)
    assert selection is None and reason in why


def test_template_guards_ignore_comments_and_other_tests(tmp_path):
    """A commented-out {% cache %}, a non-database test reading templates,
    and a database test importing such a module's helpers keep the rule."""
    root = template_checkout(
        tmp_path,
        {
            OTHER: "{# {% cache 60 menu %} #}x",
            "tests/stewardship/test_shapes.py": (
                "from pathlib import Path\n"
                'ROOT = Path("src") / "templates"\n'
                "LIMIT = 3\n\n\n"
                "def test_x():\n"
                '    assert (ROOT / "x.html").read_text()\n'
            ),
            f"{DB}/test_c.py": "from tests.stewardship.test_shapes import LIMIT\n",
        },
    )
    selection, _ = template_select(root, [PAGE])
    assert selection["tests"] == [TESTS[1]]


def test_template_rule_follows_a_deleted_templates_namers(tmp_path):
    """A deleted known template selects its own render tests and every file
    still naming it (here the page including it)."""
    root = template_checkout(tmp_path, {PART: None})
    selection, _ = template_select(root, [PART])
    assert selection["tests"] == TESTS[1:] and selection["files"] == [NAMES_TEST]
    entry = selection["templates"]["paths"][PART]
    assert entry["rule"] == "deleted" and entry["referrers"] == [PAGE]


@pytest.mark.parametrize(
    "changes,selected",
    [
        # A mapped view names it.
        (
            {VIEW: TEMPLATE_FILES[VIEW] + '\n\nNEW = "stewardship/new.html"\n'},
            [TESTS[1]],
        ),
        # A known page includes it: the page's own render tests.
        (
            {PAGE: TEMPLATE_FILES[PAGE] + '{% include "stewardship/new.html" %}'},
            [TESTS[1]],
        ),
        # Another new template includes it, and the mapped view names that.
        (
            {
                OTHER: '{% include "stewardship/new.html" %}',
                VIEW: TEMPLATE_FILES[VIEW].replace("page.html", "other.html"),
            },
            [TESTS[1]],
        ),
        # Two new templates name each other, and the mapped view names one:
        # the cycle is anchored.
        (
            {
                NEW: '{% extends "stewardship/other.html" %}',
                OTHER: '{% if x == "stewardship/new.html" %}a{% endif %}',
                VIEW: TEMPLATE_FILES[VIEW].replace("page.html", "other.html"),
            },
            [TESTS[1]],
        ),
    ],
)
def test_new_template_selects_the_tests_of_its_namers(tmp_path, changes, selected):
    """A template the map does not know selects every src file naming it:
    a mapped Python file's tests, a known template's render tests, and a
    new template's own namers, recursively."""
    root = template_checkout(tmp_path, {NEW: "new", **changes})
    selection, _ = template_select(root, [NEW])
    assert selection["tests"] == selected
    assert selection["templates"]["paths"][NEW]["rule"] == "new"


def test_new_template_matches_f_string_names(tmp_path):
    """An f-string's literal parts name every template they can build."""
    copy = f"{TEMPLATES}/report-copy/totals.html"
    root = template_checkout(
        tmp_path,
        {
            copy: "x",
            VIEW: (
                'def copy(key):\n    return f"stewardship/report-copy/{key}.html"\n'
            ),
        },
    )
    selection, _ = template_select(root, [copy])
    assert selection["tests"] == [TESTS[1]]
    assert selection["templates"]["paths"][copy]["referrers"] == [VIEW]


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({}, f"{NEW} is new and no file under src/ names it"),
        # A database test naming it does not show how the app reaches it.
        (
            {f"{DB}/test_c.py": 'NAME = "stewardship/new.html"\n'},
            "is new and no file under src/ names it",
        ),
        # Text Django never parses, and docstrings, name nothing.
        (
            {OTHER: '{# {% include "stewardship/new.html" %} #}'},
            "is new and no file under src/ names it",
        ),
        (
            {VIEW: '"""Renders stewardship/new.html."""\n'},
            "is new and no file under src/ names it",
        ),
        (
            {"src/parishkit/stewardship/fresh.py": 'NEW = "stewardship/new.html"\n'},
            f"{NEW} is named by unmapped src/parishkit/stewardship/fresh.py",
        ),
    ],
)
def test_new_template_named_by_nothing_known_runs_everything(tmp_path, changes, reason):
    """A new template nothing under src names, or one an unmapped Python
    file names, runs the whole group: it may be reached unseen."""
    root = template_checkout(tmp_path, {NEW: "new", **changes})
    selection, why = template_select(root, [NEW])
    assert selection is None and reason in why


@pytest.mark.parametrize("paths", [[NEW], [OTHER], [NEW, OTHER]])
def test_new_templates_naming_only_each_other_run_everything(tmp_path, paths):
    """Two new templates naming only each other (one extends the other,
    which names it in a condition) reach no Python file or known template,
    so the whole group runs: a view may render one by a computed name."""
    root = template_checkout(
        tmp_path,
        {
            NEW: '{% extends "stewardship/other.html" %}',
            OTHER: '<p>{% if x == "stewardship/new.html" %}a{% endif %}</p>',
            "src/parishkit/stewardship/accounts/computed.py": (
                'NAME = "stewardship/" + "new" + ".html"\n'
            ),
        },
    )
    rules = template_rules(root)
    for path in (NEW, OTHER):
        assert rules(path) == (
            None,
            None,
            f"{path} is new and its namers reach no Python file or known template",
        )
    selection, why = template_select(root, paths)
    assert selection is None and "reach no Python file or known template" in why


def test_drift_check_adds_what_main_linked_after_the_map(tmp_path):
    """With a drift source (the own-diff decision), a namer whose static
    link to the template's chain is missing from the map's edges, and a
    Python file that names the chain now but not at the map's commit,
    contribute their tests; links the map knew contribute nothing."""
    test_map = json.loads(json.dumps(TEMPLATE_MAP))
    test_map["templates"]["known"].append(OTHER)
    test_map["templates"]["files"][OTHER] = [0]
    test_map["files"][FORMS] = [0]
    root = template_checkout(
        tmp_path,
        {
            OTHER: '{% include "stewardship/components/part.html" %}',
            FORMS: 'def f():\n    return "stewardship/page.html"\n',
        },
    )
    old = {VIEW: TEMPLATE_FILES[VIEW], FORMS: "def f():\n    return 1\n"}
    selection, _ = template_select(root, [PART], test_map, drift=old.get)
    entry = selection["templates"]["paths"][PART]
    assert entry["drift"] == [OTHER, FORMS]
    assert selection["tests"] == [TESTS[0], TESTS[2]]
    # Without a drift source (the map-commit decision) nothing is added.
    selection, _ = template_select(root, [PART], test_map)
    assert selection["tests"] == [TESTS[2]]
    assert selection["templates"]["paths"][PART]["drift"] == []
    # Links and names the map's commit already had add nothing.
    test_map["templates"]["edges"][OTHER] = [PART]
    old[FORMS] = 'def f():\n    return "stewardship/page.html"\n'
    selection, _ = template_select(root, [PART], test_map, drift=old.get)
    assert selection["templates"]["paths"][PART]["drift"] == []
    # An unmapped Python file naming the chain since the map runs all.
    del test_map["files"][FORMS]
    old[FORMS] = None
    selection, why = template_select(root, [PART], test_map, drift=old.get)
    assert selection is None and f"named by unmapped {FORMS}" in why


def test_python_references_read_constants_and_f_strings():
    """Names inside longer strings count, with their leading directories
    dropped too; docstrings and f-strings naming no template do not."""
    names, patterns = qs.python_references(
        '"""Uses stewardship/doc.html."""\n'
        'A = "templates/stewardship/a.html"\n'
        "def f(key, x):\n"
        '    """stewardship/doc2.html"""\n'
        '    return f"stewardship/[x]/{key}.html", f"{key}{x}", f"{x}.txt"\n'
    )
    assert {"stewardship/a.html", "a.html"} <= names
    assert not {name for name in names if "doc" in name}
    assert patterns == {"stewardship/[[]x]/*.html"}
    assert qs.names_template((names, patterns), "stewardship/[x]/k.html")
    assert not qs.names_template((names, patterns), "stewardship/y/k.html")


@pytest.mark.parametrize(
    "source,helpers_only,expected",
    [
        ('P = "src/templates"\nopen(P)\n', False, True),
        ('P = Path("x") / "templates"\nP.rglob("*.html")\n', False, True),
        # The segment must be a whole path segment.
        ('P = "my_templates/x"\nopen(P)\n', False, False),
        ('"""Reads templates."""\nopen("x")\n', False, False),
        ('P = "templates"\nprint(P)\n', False, False),
        ('P = "templates"\n\n\ndef test_x():\n    open(P)\n', False, True),
        ('P = "templates"\n\n\ndef test_x():\n    open(P)\n', True, False),
        ('P = "templates"\n\n\ndef helper():\n    open(P)\n', True, True),
        ('P = "templates"\nopen(\n', False, True),
    ],
)
def test_reads_template_files(source, helpers_only, expected):
    """The guard's static check: a templates path segment and a file read."""
    assert qs.reads_template_files(source, helpers_only) is expected


def test_needles_name_a_template_by_name_and_file():
    """A template's needles are its Django name and file name only."""
    assert qs.needles(PART) == {"stewardship/components/part.html", "part.html"}


def test_decide_shadow_makes_the_template_aware_decisions(tmp_path):
    """On a test merge, the template-aware decisions follow the refined ones:
    the map-commit one without the drift check, the own-diff one with it.
    Here main, after the map, made a new page include the changed component
    and the mapped view render that page; the pull request changes the
    component."""
    mapped = {
        path: text for path, text in TEMPLATE_FILES.items() if path.startswith("src/")
    }
    mapped[NAMES_TEST] = TEMPLATE_FILES[NAMES_TEST]
    main_files = {
        OTHER: '{% include "stewardship/components/part.html" %}',
        VIEW: TEMPLATE_FILES[VIEW]
        + "\n\ndef other(request):\n"
        + '    return render(request, "stewardship/other.html")\n',
    }
    root, map_commit, base = pull_request(
        tmp_path, main_files, {PART: "changed part"}, mapped
    )
    row = {**run(7), "headSha": map_commit}
    tools = RepoTools([row], maps={"7": TEMPLATE_MAP})
    strict, refined, found, own, template = qs.decide_shadow(
        root, tmp_path / "maps", 14, tools, own=True
    )
    assert refined[0] is None and own["refined"][0] is None
    assert f"{PART} has no coverage record" in own["refined"][1]
    # The map-commit diff holds main's new page and view change: the view's
    # module-level change runs everything.
    assert template["decision"][0] is None and template["seconds"] >= 0
    assert "outside function bodies" in template["decision"][1]
    chosen_tests, why = own["template"]
    assert why.startswith(f"map from run 7 ({map_commit[:12]}), own diff from")
    entry = chosen_tests["templates"]["paths"][PART]
    assert entry["drift"] == [VIEW, OTHER]
    assert chosen_tests["tests"] == TESTS[1:]
    assert chosen_tests["files"] == [NAMES_TEST]
    assert ("git", "show", f"{map_commit}:{VIEW}") in tools.calls
    # Without own (an affected dispatch), no template-aware decision.
    plain = qs.decide_shadow(
        root, tmp_path / "plain", 14, RepoTools([row], maps={"7": TEMPLATE_MAP})
    )
    assert plain[3] is None and plain[4] is None


def test_template_rule_error_keeps_the_other_decisions(tmp_path, monkeypatch):
    """An exception in the template rule becomes a 'template rule error'
    decision naming only its type; the other decisions stand."""

    def broken(self, path):
        """Fail the way an unexpected bug would, with a path in the text."""
        raise RuntimeError("/home/runner/work/secret/path")

    monkeypatch.setattr(qs.TemplateRules, "__call__", broken)
    change = {FORMS: FORMS_TEXT.replace("return 1", "return 2"), PART: "x"}
    root, map_commit, _ = pull_request(tmp_path, {}, change, {PART: "part"})
    row = {**run(7), "headSha": map_commit}
    tools = RepoTools([row], maps={"7": TEMPLATE_MAP})
    strict, refined, found, own, template = qs.decide_shadow(
        root, tmp_path / "maps", 14, tools, own=True
    )
    doubt = (None, "template rule error: RuntimeError")
    assert template["decision"] == own["template"] == doubt
    assert refined[0] is None and f"{PART} has no coverage record" in refined[1]
    assert own["refined"][0] is None and own["base"] is not None


def test_template_rule_over_budget_keeps_the_other_decisions(tmp_path, monkeypatch):
    """Template judgements past their cap say so, with the cap and the time
    spent; the other decisions stand."""
    monkeypatch.setattr(qs, "TEMPLATE_BUDGET_SECONDS", -1)
    change = {FORMS: FORMS_TEXT.replace("return 1", "return 2"), PART: "x"}
    root, map_commit, _ = pull_request(tmp_path, {}, change, {PART: "part"})
    row = {**run(7), "headSha": map_commit}
    tools = RepoTools([row], maps={"7": TEMPLATE_MAP})
    _, refined, _, own, template = qs.decide_shadow(
        root, tmp_path / "maps", 14, tools, own=True
    )
    for decision in (template["decision"], own["template"]):
        assert decision[0] is None
        assert decision[1].startswith("template rule over budget: its -1 s cap ")
        assert " was spent after " in decision[1]
    assert refined[0] is None and f"{PART} has no coverage record" in refined[1]
    assert own["refined"][0] is None and own["base"] is not None


def test_shadow_report_degrades_an_undescribable_template_decision():
    """A template-aware selection that cannot be described becomes a
    'template rule error' in the report; the other decisions stand."""
    own = {
        "strict": (None, "own strict"),
        "refined": (SELECTION, "own why"),
        "template": ({"bogus": True}, "own template why"),
        "base": "b" * 40,
        "seconds": 0.0,
    }
    template = {"decision": (SELECTION, "template why"), "seconds": 2.0}
    report = qs.shadow_report(
        (None, "strict"), (SELECTION, "why"), 14, 1.0, None, own, template
    )
    assert report["decision"] == report["own"]["decision"] == "subset"
    for described in (report["template"], report["own"]["template"]):
        assert described["decision"] == "all"
        assert described["reason"] == "template rule error: KeyError"
    assert report["template"]["elapsed_seconds"] == 2.0


def test_shadow_main_degrades_a_template_reporting_error(tmp_path, monkeypatch):
    """A failure while logging the template-aware decisions degrades both
    to 'template rule error' and writes neither selection; the other
    decisions keep their outputs, lines and artifact."""
    own = {
        "strict": (None, "own strict"),
        "refined": (SELECTION, "own why"),
        "template": (SELECTION, "own template why"),
        "base": "b" * 40,
        "seconds": 0.0,
    }
    template = {"decision": (SELECTION, "template why"), "seconds": 0.0}
    fake_decisions(monkeypatch, (None, "strict"), (SELECTION, "why"), own, template)
    messages = qs.template_messages

    def broken(report):
        """Fail on a narrowed template-aware decision, as a bug might."""
        if report["template"]["decision"] == "subset":
            raise RuntimeError("/home/runner/work/secret/path")
        return messages(report)

    monkeypatch.setattr(qs, "template_messages", broken)
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    assert (tmp_path / "output").read_text() == (
        "database_shadow=subset\ndatabase_shadow_own=subset\n"
        "database_shadow_template=all\ndatabase_shadow_own_template=all\n"
    )
    shadow = tmp_path / "shadow"
    for name in (qs.SHADOW_SELECTION, qs.SHADOW_OWN_SELECTION):
        assert json.loads((shadow / name).read_text()) == SELECTION
    for name in (qs.SHADOW_TEMPLATE_SELECTION, qs.SHADOW_OWN_TEMPLATE_SELECTION):
        assert not (shadow / name).exists()
    report = json.loads((shadow / qs.SHADOW_REPORT).read_text())
    assert report["template"]["reason"] == "template rule error: RuntimeError"
    summary = (tmp_path / "summary").read_text()
    for token in (qs.SHADOW_TEMPLATE_LINE, qs.SHADOW_OWN_TEMPLATE_LINE):
        assert f"{token} all: template rule error: RuntimeError" in summary
    assert "secret" not in summary


def test_shadow_report_describes_the_template_aware_decisions():
    """Each template-aware decision is sized like the refined ones, with
    its templates entry, and logged on its own line after the others."""
    known = [f"{DB}/test_{n % 40}.py::test_{n}" for n in range(400)]
    selection = {
        "schema": 1,
        "tests": known[:5],
        "known": known,
        "files": [],
        "sql_rules": False,
        "templates": {
            "paths": {PAGE: {"rule": "known", "tests": 5}},
            "only": known[1:5],
        },
    }
    own = {
        "strict": (None, "s"),
        "refined": (None, "own why"),
        "template": (selection, "own template why"),
        "base": "b" * 40,
        "seconds": 1.0,
    }
    template = {"decision": (None, "map template why"), "seconds": 2.4}
    report = qs.shadow_report((None, "s"), (None, "r"), FULL, 3, None, own, template)
    assert report["template"] == {
        "decision": "all",
        "reason": "map template why",
        "elapsed_seconds": 2.4,
    }
    described = report["own"]["template"]
    assert described["decision"] == "subset" and "strict" not in described
    each = qs.estimated_seconds(known[0])
    assert described["templates"] == {
        "paths": {PAGE: {"rule": "known", "tests": 5}},
        "only": {"tests": 4, "files": 4, "seconds": 4 * each},
        "only_files": sorted({node.split("::")[0] for node in known[1:5]}),
    }
    assert qs.template_messages(report) == [
        "CI_DATABASE_SHADOW_TEMPLATE all: map template why; template rules added 2 s",
        "CI_DATABASE_SHADOW_OWN_TEMPLATE subset: 5 of 400 known tests in 5 of "
        f"40 files, about {5 * each} of {400 * each:,} estimated seconds, "
        f"about {CARRIERS} of {FULL_JOBS} jobs; refined rules: all; "
        "template rules added 2 s",
    ]
    assert json.loads(json.dumps(report)) == report
    # Without template-aware decisions there is nothing to describe or log.
    report = qs.shadow_report((None, "s"), (None, "r"), FULL, 3, None)
    assert report["template"] is None and qs.template_messages(report) == []


def test_shadow_main_keeps_the_template_aware_selections(tmp_path, monkeypatch, capsys):
    """Narrowed template-aware selections are written beside the others,
    with their outputs and lines; the time they took is not the selector's."""
    own = {
        "strict": (None, "own strict"),
        "refined": (None, "own why"),
        "template": (SELECTION, "own template why"),
        "base": "b" * 40,
        "seconds": 0.0,
    }
    template = {"decision": (SELECTION, "template why"), "seconds": 0.0}
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own, template)
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    assert (tmp_path / "output").read_text() == (
        "database_shadow=all\ndatabase_shadow_own=all\n"
        "database_shadow_template=subset\ndatabase_shadow_own_template=subset\n"
    )
    shadow = tmp_path / "shadow"
    for name in (qs.SHADOW_TEMPLATE_SELECTION, qs.SHADOW_OWN_TEMPLATE_SELECTION):
        assert json.loads((shadow / name).read_text()) == SELECTION
    assert not (shadow / qs.SHADOW_SELECTION).exists()
    lines = capsys.readouterr().out.splitlines()
    tokens = [line.split(" ", 1)[0] for line in lines if line.startswith("CI_")]
    assert tokens == [
        qs.SHADOW_LINE,
        qs.SHADOW_OWN_LINE,
        qs.SHADOW_TEMPLATE_LINE,
        qs.SHADOW_OWN_TEMPLATE_LINE,
    ]
    summary = (tmp_path / "summary").read_text()
    assert "CI_DATABASE_SHADOW_TEMPLATE subset: 1 of 3 known tests" in summary


def test_template_aware_decisions_say_when_the_budget_was_spent(tmp_path, monkeypatch):
    """A spent shadow budget is named on the template-aware lines too."""
    monkeypatch.setattr(qs, "SHADOW_BUDGET_SECONDS", 0)
    fake_decisions(monkeypatch, (None, "no map"), (None, "no map"))
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    summary = (tmp_path / "summary").read_text()
    for token in (qs.SHADOW_TEMPLATE_LINE, qs.SHADOW_OWN_TEMPLATE_LINE):
        assert f"{token} all: shadow skipped: its 0 s budget was spent" in summary


def test_template_aware_misses_are_attributed(tmp_path, capsys):
    """A miss of a selection whose template rule judged templates ends in
    "template"; one whose diff had no template does not. --template-selection
    and --own-template-selection add their own blocks."""
    partitions = tmp_path / "partitions"
    write_failures(partitions, 1, [TESTS[1], TESTS[2]])
    judged = {**SELECTION, "templates": {"paths": {PAGE: {}}, "only": []}}
    plain = {**SELECTION, "templates": {"paths": {}, "only": []}}
    paths = {}
    for name, document in (("t", judged), ("o", plain), ("s", SELECTION)):
        paths[name] = tmp_path / f"{name}.json"
        paths[name].write_text(json.dumps(document))
    arguments = ["--misses", str(partitions), "--shadow-selection", str(paths["s"])]
    arguments += ["--template-selection", str(paths["t"])]
    arguments += ["--own-template-selection", str(paths["o"])]
    summary = tmp_path / "summary"
    assert qs.main([*arguments, "--summary", str(summary)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert f"CI_DATABASE_SHADOW_MISS {TESTS[1]}" in out
    assert f"CI_DATABASE_SHADOW_TEMPLATE_MISS {TESTS[1]} template" in out
    assert f"CI_DATABASE_SHADOW_OWN_TEMPLATE_MISS {TESTS[1]}" in out
    assert (
        "CI_DATABASE_SHADOW_OWN_TEMPLATE misses: 2 of 2 failed database tests "
        "fall outside the own-diff template-aware selection"
    ) in out[-1]
    assert len(summary.read_text().splitlines()) == 3


@pytest.mark.usefixtures("real_tree")
def test_real_tree_template_rule_with_a_synthetic_map():
    """On the real tree: no template uses {% cache %} and no database test
    code reads template files as text (else every template change ran the
    whole group); a known base template selects its render tests; a new
    report-copy block is found through the registry's f-string; and with
    the map's edges equal to the checkout's, the drift check adds nothing.

    The synthetic map knows every checkout template, rendered by test 0,
    with the checkout's own static links as its edges.
    """
    probe = qs.TemplateRules(ROOT, {"files": {}}, None, None, None)
    known = sorted(probe.templates())
    section = {
        "version": 1,
        "known": known,
        "files": {path: [0] for path in known},
        "unattributed": [],
        "edges": qs.template_links(ROOT, known),
    }
    assert qs.usable_templates(section, 1)
    test_map = {"tests": ["t"], "files": {}, "templates": section}
    rules = template_rules(ROOT, test_map)
    assert rules.guard() is None

    def variant(files=None, drift=None):
        """The same scanners and scans, another coverage map or drift."""
        return qs.TemplateRules(
            ROOT,
            {**test_map, "files": files or {}},
            rules.reach,
            rules.mentions,
            rules.sources,
            drift,
            rules.cache,
        )

    numbers, files, entry = rules(ADMIN)
    assert numbers == {0} and entry["rule"] == "known"
    registry = "src/parishkit/stewardship/reports/report_blocks/registry.py"
    block = f"{TEMPLATES}/components/report-copy/brand-new-block.html"
    numbers, files, why = rules(block)
    assert numbers is None and why == f"{block} is named by unmapped {registry}"
    numbers, files, entry = variant(files={registry: [0]})(block)
    assert numbers == {0} and entry["referrers"] == [registry]
    numbers, files, entry = variant(drift=lambda path: (ROOT / path).read_text())(ADMIN)
    assert entry["drift"] == []


def test_no_cached_function_renders_a_template():
    """The render record credits a render to the test that made it, so a
    rendering function served from a cache (#2844's known limit) would
    starve later tests; none exists."""
    renders = {"render", "render_to_string", "get_template", "select_template"}
    found = []
    for path in sorted((ROOT / "src/parishkit/stewardship").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            decorators = {qs._decorator_name(item) for item in node.decorator_list}
            if not decorators & qs.CACHE_DECORATORS:
                continue
            found += [
                f"{path.relative_to(ROOT)}:{node.name}"
                for call in ast.walk(node)
                if isinstance(call, ast.Call)
                and qs._decorator_name(call.func) in renders
            ]
    assert found == []


# The module rule (#2844 proposal 4, shadow only).
DEF_F = "def f(x):\n    return x + 1\n"
# A plain data class (no __init__, __new__ or __post_init__ of its own), and
# one whose instances run its own code.
ROW = "@dataclass(frozen=True)\nclass Row:\n    name: str\n\n\n"
ROW_POST = (
    "@dataclass\nclass Row:\n    name: str\n\n"
    "    def __post_init__(self):\n        TABLE.append(self)\n\n\n"
)


@pytest.mark.parametrize(
    "old,new,names",
    [
        ("X = 1\n" + DEF_F, "X = 2\n" + DEF_F, {"X"}),
        # A simple assignment reading a changed name changes with it.
        ("X = 1\nY = X + 1\nZ = 3\n", "X = 2\nY = X + 1\nZ = 3\n", {"X", "Y"}),
        # Added and removed functions; a re-signed one is an ordinary
        # function change, credited through the file's own map.
        (DEF_F, DEF_F + "def g():\n    pass\n", {"g"}),
        (DEF_F + "def g():\n    pass\n", DEF_F, {"g"}),
        (DEF_F, "def f(x, y=1):\n    return x + 1\n", set()),
        ("async def f():\n    pass\n", "async def f(y):\n    pass\n", set()),
        # A standard-library import loads nothing that registers code, and
        # another name from a module already imported is a binding.
        ("import os\n" + DEF_F, "import os\nimport json\n" + DEF_F, {"json"}),
        ("from os import path\n", "from os import path, sep\n", {"sep"}),
        ("from a import b\n", "from a import b as c\n", {"b", "c"}),
        # "import os.path" binds os; a second plain import of os is the same
        # object, not a second binding.
        ("import os.path\n", "import os.path\nimport os\n", {"os"}),
        ('"""Doc."""\nX = 1\n', '"""New doc."""\nX = 2\n', {"X"}),
        # Value builders and the module's own plain data classes.
        ("X = frozenset({1})\n", "X = frozenset({1, 2})\n", {"X"}),
        ('P = re.compile("a")\n', 'P = re.compile("b")\n', {"P"}),
        ('L = _("a")\n', 'L = _("b")\n', {"L"}),
        ("T = {1: timedelta(days=1)}\n", "T = {1: timedelta(days=2)}\n", {"T"}),
        (ROW + 'R = (Row("a"),)\n', ROW + 'R = (Row("b"),)\n', {"R"}),
        ("X: int = 1\n", "X: int = 2\n", {"X"}),
        ("A = B = 1\n", "A = B = 2\n", {"A", "B"}),
        ("X = {k: 1 for k in 'ab'}\n", "X = {k: 2 for k in 'ab'}\n", {"X"}),
        # A default reads a changed name only for its own function, whose
        # tests the map has.
        (
            "X = 1\ndef f(y=X):\n    return y\n",
            "X = 2\ndef f(y=X):\n    return y\n",
            {"X"},
        ),
        # A table naming a function does not call it at import; h and T
        # become readers (test_module_rule_names_readers).
        (
            "def h():\n    return X\nX = 1\nT = {'h': h}\n",
            "def h():\n    return X\nX = 2\nT = {'h': h}\n",
            {"X"},
        ),
        # Unchanged other code beside the change is fine.
        (
            "X = 1\nclass A:\n    y = 2\nregister(A)\n",
            "X = 2\nclass A:\n    y = 2\nregister(A)\n",
            {"X"},
        ),
    ],
)
def test_module_rule_attributes_simple_module_level_changes(old, new, names):
    """Undecorated functions, imports and simple constants and tables are
    attributable; the changed names are what other files may read."""
    assert qs.global_change(old, new) == qs.OUTSIDE_BODIES
    found, why = qs.module_change(old, new)
    assert why is None
    assert {name for name, kind in found.items() if kind == "changed"} == names


@pytest.mark.parametrize(
    "old,new,names",
    [
        # A function reading a changed constant, and a table holding it,
        # differ only when called (#2844 review M2).
        (
            "X = 1\ndef f():\n    return X\nT = {'f': f}\n",
            "X = 2\ndef f():\n    return X\nT = {'f': f}\n",
            {"X": "changed", "f": "reader", "T": "reader"},
        ),
        # Through another function, and a class whose method reads it.
        (
            "X = 1\ndef f():\n    return X\ndef g():\n    return f()\n"
            "class K:\n    def m(self):\n        return g()\n",
            "X = 2\ndef f():\n    return X\ndef g():\n    return f()\n"
            "class K:\n    def m(self):\n        return g()\n",
            {"X": "changed", "f": "reader", "g": "reader", "K": "reader"},
        ),
        # A re-signed function is a reader, and so is a table holding it.
        (DEF_F, "def f(x, y=1):\n    return x + 1\n", {"f": "reader"}),
    ],
)
def test_module_rule_names_readers(old, new, names):
    """Every function or class reading a changed name, and every re-signed
    function, is named as a reader: only an import-time call of it elsewhere
    escapes the file's own map."""
    assert qs.module_change(old, new) == (names, None)


def test_module_rule_judges_imported_names_with_the_checkout():
    """A name taken from a module is a module when the checkout has its
    file: importing it can register code. Without the checkout, every such
    name may be one; relative imports resolve from the file's package."""
    nav = "src/parishkit/stewardship/accounts/nav.py"
    old, new = "from .views import page\n", "from .views import page, other\n"
    found = {"parishkit.stewardship.accounts.views.other"}

    def exists(dotted):
        """Only the found modules exist."""
        return dotted in found

    assert qs.module_change(old, new)[0] is None
    assert qs.module_change(old, new, nav, exists)[1] == (
        "adds or removes an import of parishkit.stewardship.accounts.views.other, "
        "which can register code"
    )
    found.clear()
    assert qs.module_change(old, new, nav, exists) == ({"other": "changed"}, None)
    # The same module spelled absolutely is no new import.
    absolute = "from parishkit.stewardship.accounts.views import page\n"
    assert qs.module_change(old, absolute, nav, exists) == ({"page": "changed"}, None)
    # A relative import without a path is a module.
    assert "import of .views" in qs.module_change("X = 1\n", old)[1]


@pytest.mark.parametrize(
    "old,new,reason",
    [
        ("class A:\n    x = 1\n", "class A:\n    x = 2\n", "other than undecorated"),
        (DEF_F, "@wrap\n" + DEF_F, "other than undecorated"),
        # A template tag's @register decorator, and a decorated signature.
        (
            "@register.filter\ndef f(x):\n    return x\n",
            "@register.filter(name='g')\ndef f(x):\n    return x\n",
            "other than undecorated",
        ),
        (
            "@register.simple_tag\ndef f(x):\n    return x\n",
            "@register.simple_tag\ndef f(x, y):\n    return x\n",
            "other than undecorated",
        ),
        ("X = compute()\n", "X = compute(1)\n", "other than undecorated"),
        ("X = lambda: 1\n", "X = lambda: 2\n", "other than undecorated"),
        ("A, B = 1, 2\n", "A, B = 1, 3\n", "other than undecorated"),
        ("from a import *\n", "from b import *\n", "other than undecorated"),
        ("X = 1\n", "X = 1\nX += 1\n", "other than undecorated"),
        (ROW_POST + 'R = Row("a")\n', ROW_POST + 'R = Row("b")\n', "other than"),
        (
            "if __name__ == '__main__':\n    print(1)\n",
            "if __name__ == '__main__':\n    print(2)\n",
            "other than undecorated",
        ),
        # A changed name read at import outside a simple assignment.
        ("X = 1\nregister(X)\n", "X = 2\nregister(X)\n", "changes X, which code"),
        ("X = 1\nclass A:\n    y = X\n", "X = 2\nclass A:\n    y = X\n", "changes X"),
        (
            "X = 1\n@deco(X)\ndef f():\n    pass\n",
            "X = 2\n@deco(X)\ndef f():\n    pass\n",
            "changes X, which code",
        ),
        ("X = 1\nY = make(X)\n", "X = 2\nY = make(X)\n", "changes X, which code"),
        # A URL pattern only stores its view, but a changed constant there
        # counts.
        (
            "X = 1\nurls = [path('a', v, name=X)]\n",
            "X = 2\nurls = [path('a', v, name=X)]\n",
            "changes X, which code",
        ),
        (
            "X = 1\nY = X\nZ = make(Y)\n",
            "X = 2\nY = X\nZ = make(Y)\n",
            "changes Y, which code",
        ),
        (
            "X = 1\ndef s():\n    return X\nY = [s()]\n",
            "X = 2\ndef s():\n    return X\nY = [s()]\n",
            "changes X, which code",
        ),
        (
            "X = 1\ndef s():\n    return X\ndef f(y=s()):\n    return y\n",
            "X = 2\ndef s():\n    return X\ndef f(y=s()):\n    return y\n",
            "changes X, which code",
        ),
        (
            "X = 1\ntry:\n    import y\nexcept ImportError:\n    X = None\n",
            "X = 2\ntry:\n    import y\nexcept ImportError:\n    X = None\n",
            "changes X, which code",
        ),
        # A removed function module code still calls, or a default value
        # (which calls it at import, so reads it: second review of #3031).
        ("def _a():\n    return 1\nX = [_a()]\n", "X = [_a()]\n", "changes _a"),
        (
            "def s():\n    return 1\ndef f(y=s()):\n    return y\n",
            "def f(y=s()):\n    return y\n",
            "changes s, which code run at import reads",
        ),
        # Code that runs without a direct call (#2844 review M1): a sorted
        # key, an instance's __init__, __format__ or __str__, an inherited
        # __post_init__, and a table module code passes on.
        (
            "W = 2\ndef _rank(x):\n    return x * W\nO = sorted((3, 1), key=_rank)\n",
            "W = 3\ndef _rank(x):\n    return x * W\nO = sorted((3, 1), key=_rank)\n",
            "changes W, which code",
        ),
        (
            "L = 5\nclass T:\n    def __init__(self):\n        self.n = L\nI = T()\n",
            "L = 9\nclass T:\n    def __init__(self):\n        self.n = L\nI = T()\n",
            "changes L, which code",
        ),
        (
            "S = 'x'\nclass M:\n    def __format__(self, s):\n        return S\n"
            "F = format(M(), '')\n",
            "S = 'y'\nclass M:\n    def __format__(self, s):\n        return S\n"
            "F = format(M(), '')\n",
            "changes M, which code",
        ),
        (
            "P = 'a'\nclass K:\n    def __str__(self):\n        return P\n"
            "N = str(K())\n",
            "P = 'b'\nclass K:\n    def __str__(self):\n        return P\n"
            "N = str(K())\n",
            "changes K, which code",
        ),
        (
            "S = '-'\nclass B:\n    def __post_init__(self):\n        self.s = S\n"
            "@dataclass\nclass R(B):\n    t: str\nRS = (R('a'),)\n",
            "S = '_'\nclass B:\n    def __post_init__(self):\n        self.s = S\n"
            "@dataclass\nclass R(B):\n    t: str\nRS = (R('a'),)\n",
            "changes B, which code",
        ),
        (
            "W = 1\ndef h():\n    return W\nT = {'h': h}\nR = run(T)\n",
            "W = 2\ndef h():\n    return W\nT = {'h': h}\nR = run(T)\n",
            "changes T, which code",
        ),
        # A dict key is hashed, so what it names counts as run.
        (
            "X = 1\ndef k():\n    return X\nD = {k: 1}\n",
            "X = 2\ndef k():\n    return X\nD = {k: 1}\n",
            "changes X, which code",
        ),
        # A data class with any base is no plain data class.
        (
            "from a import Base\n@dataclass\nclass R(Base):\n    t: str\n"
            "RS = (R('x'),)\n",
            "from a import Base\n@dataclass\nclass R(Base):\n    t: str\n"
            "RS = (R('y'),)\n",
            "other than undecorated",
        ),
        # A function only a method of a class built at import calls (the
        # class reads the re-signed function).
        (
            "def f():\n    return 1\nclass T:\n    def __init__(self):\n"
            "        self.a = f()\nI = T()\n",
            "def f(x=1):\n    return 1\nclass T:\n    def __init__(self):\n"
            "        self.a = f()\nI = T()\n",
            "changes T, which code run at import reads",
        ),
        # A changed method of a class held in a table that module code
        # passes on: the table reaches what it holds.
        (
            "X = 1\nclass K:\n    def m(self):\n        return 1\n"
            "T = {'k': K}\nR = run(T)\n",
            "X = 2\nclass K:\n    def m(self):\n        return 2\n"
            "T = {'k': K}\nR = run(T)\n",
            "changes K.m, which can run when the module is imported",
        ),
        # A changed method of a class built at import.
        (
            "X = 1\nclass T:\n    def __init__(self):\n        self.a = 1\nI = T()\n",
            "X = 2\nclass T:\n    def __init__(self):\n        self.a = 2\nI = T()\n",
            "changes T.__init__, which can run when the module is imported",
        ),
        # An import that starts or stops loading a module other than the
        # standard library's (#2844 review L1), and "import a.b" binding a
        # (L4).
        (
            "from . import signals\n" + DEF_F,
            DEF_F,
            "adds or removes an import of .signals",
        ),
        (DEF_F, "from . import checks\n" + DEF_F, "import of .checks"),
        (DEF_F, "import django.contrib.admin\n" + DEF_F, "import of django"),
        (
            "from parishkit.a import b\n",
            "from parishkit.a import b, c\n",
            "import of parishkit.a.c",
        ),
        ("from .a import b\n", "from ..a import b\n", "adds or removes an import"),
        (
            "import email.utils\nclass C:\n    x = email.utils.formatdate\n",
            "import email.mime\nclass C:\n    x = email.utils.formatdate\n",
            "changes email, which code",
        ),
        ("X = 1\nX = 2\n", "X = 1\nX = 3\n", "binds X more than once"),
        ("from a import X\nX = 1\n", "from a import X\nX = 2\n", "more than once"),
        (DEF_F + "f = 1\n", DEF_F + "f = 2\n", "binds f more than once"),
        # global_change's per-function reasons still hold.
        (
            "X = 1\n@cache\ndef f():\n    return 1\n",
            "X = 2\n@cache\ndef f():\n    return 2\n",
            "cached f",
        ),
        (
            "def _r():\n    return 1\nX = 1\nY = [_r()]\n",
            "def _r():\n    return 2\nX = 2\nY = [_r()]\n",
            "_r, which runs when the module is imported",
        ),
        (None, DEF_F, "added or deleted"),
        (DEF_F, None, "added or deleted"),
        (DEF_F, "def (:\n", "cannot be parsed"),
    ],
)
def test_module_rule_keeps_everything_else_whole_group(old, new, reason):
    """Class bodies, decorators, module-level calls, other statements, names
    bound twice and changed names read at import stay whole-group."""
    names, why = qs.module_change(old, new)
    assert names is None and reason in why


def test_module_names():
    """A module's dotted name drops src/ and names a package by itself."""
    assert qs.module_name("src/parishkit/stewardship/forms.py") == (
        "parishkit.stewardship.forms"
    )
    assert qs.module_name("src/parishkit/stewardship/source/__init__.py") == (
        "parishkit.stewardship.source"
    )
    assert qs.module_name(f"{DB}/test_a.py") == "tests.stewardship.database.test_a"


NAV_MODULE = "parishkit.stewardship.accounts.nav"
ELSEWHERE = "src/parishkit/stewardship/reports/views.py"
TEST_FILE = f"{DB}/test_menu.py"


@pytest.mark.parametrize(
    "path,source,expected",
    [
        (ELSEWHERE, f"from {NAV_MODULE} import MENU\n", {"MENU"}),
        (ELSEWHERE, f"from {NAV_MODULE} import MENU as M\n", {"M"}),
        (ELSEWHERE, f"def f():\n    from {NAV_MODULE} import MENU\n", {"MENU"}),
        (
            "src/parishkit/stewardship/accounts/views.py",
            "from .nav import MENU\n",
            {"MENU"},
        ),
        (
            "src/parishkit/stewardship/accounts/sub/views.py",
            "from ..nav import MENU\n",
            {"MENU"},
        ),
        (
            "src/parishkit/stewardship/accounts/__init__.py",
            "from .nav import MENU\n",
            {"MENU"},
        ),
        (
            "src/parishkit/stewardship/accounts/views.py",
            "from . import nav\nX = nav.MENU\n",
            {"MENU"},
        ),
        (
            ELSEWHERE,
            "from parishkit.stewardship.accounts import nav as n\n"
            "def f():\n    return n.MENU\n",
            {"MENU"},
        ),
        (ELSEWHERE, f"import {NAV_MODULE}\nY = {NAV_MODULE}.MENU\n", {"MENU"}),
        (ELSEWHERE, f"import {NAV_MODULE} as n\nn.MENU\n", {"MENU"}),
        (
            TEST_FILE,
            "from parishkit.stewardship.accounts import nav\n"
            "def test(monkeypatch):\n    monkeypatch.setattr(nav, 'MENU', [])\n",
            {"MENU"},
        ),
        (TEST_FILE, f"def test():\n    patch('{NAV_MODULE}.MENU')\n", {"MENU"}),
        (
            TEST_FILE,
            f"m = import_module('{NAV_MODULE}')\ngetattr(m, 'MENU')\n",
            {"MENU"},
        ),
        # A literal import_module under an alias, assigned to several or an
        # annotated name, or read from straight away, through a parent
        # package too (second review of #3031).
        (
            ELSEWHERE,
            "from importlib import import_module as im\n"
            f"m = im('{NAV_MODULE}')\nm.MENU\n",
            {"MENU"},
        ),
        (
            ELSEWHERE,
            f"import importlib\na = m = importlib.import_module('{NAV_MODULE}')\n"
            "m.MENU\n",
            {"MENU"},
        ),
        (
            ELSEWHERE,
            f"import importlib\nm: object = importlib.import_module('{NAV_MODULE}')\n"
            "m.MENU\n",
            {"MENU"},
        ),
        (
            ELSEWHERE,
            f"import importlib\nimportlib.import_module('{NAV_MODULE}').MENU\n",
            {"MENU"},
        ),
        (
            ELSEWHERE,
            "import importlib\n"
            "importlib.import_module('parishkit.stewardship.accounts').nav.MENU\n",
            {"MENU"},
        ),
        (
            ELSEWHERE,
            "import importlib\n"
            "importlib.import_module('parishkit.stewardship.reports').MENU\n",
            set(),
        ),
        (ELSEWHERE, f"im('{NAV_MODULE}').MENU\n", set()),
        (ELSEWHERE, f"from {NAV_MODULE} import *\nX = MENU\n", {"MENU"}),
        # A star import rebinds every name, used or not, so it is followed
        # as a re-export (#2844 review M3).
        (
            "src/parishkit/stewardship/accounts/__init__.py",
            "from .nav import *\n",
            {"MENU"},
        ),
        (ELSEWHERE, f"from {NAV_MODULE} import *\n", {"MENU"}),
        # Attribute chains through a parent package (M3); "import a.b"
        # binds a (L4).
        (
            ELSEWHERE,
            "import parishkit\nparishkit.stewardship.accounts.nav.MENU\n",
            {"MENU"},
        ),
        (
            ELSEWHERE,
            "from parishkit import stewardship as s\ns.accounts.nav.MENU\n",
            {"MENU"},
        ),
        (
            ELSEWHERE,
            "import parishkit.stewardship\nparishkit.stewardship.accounts.nav.MENU\n",
            {"MENU"},
        ),
        (ELSEWHERE, f"import {NAV_MODULE} as n\nnav.MENU\n", set()),
        # Not references: the file's own name, another object's attribute,
        # another name or module.
        (
            ELSEWHERE,
            "from parishkit.stewardship.accounts import nav\nMENU = 1\n",
            set(),
        ),
        (
            ELSEWHERE,
            "from parishkit.stewardship.accounts import nav\nx = o.MENU\n",
            set(),
        ),
        (ELSEWHERE, f"from {NAV_MODULE} import PAGES\nMENU = 1\n", set()),
        (ELSEWHERE, f"from {NAV_MODULE}2 import MENU\n", set()),
        (ELSEWHERE, "from .nav import MENU\n", set()),
        (ELSEWHERE, "import parishkit.stewardship.accounts\nparishkit.MENU\n", set()),
        (ELSEWHERE, "import parishkit\nparishkit.stewardship.forms.MENU\n", set()),
    ],
)
def test_local_names_find_every_static_reference(path, source, expected):
    """A file refers to a module's name by import, alias, relative import,
    module attribute, string (getattr, monkeypatch, mock.patch) or star."""
    references = qs.module_references(path, source)
    assert qs.local_names(references, NAV_MODULE, "MENU") == expected


def test_local_names_find_a_test_tree_module_by_bare_name():
    """pytest's import path gives a test-tree module bare names too
    (#2981), each a dotted suffix of its name, so every one refers to it;
    a ``src`` module is found by its full name only (second review of
    #3031)."""
    helper = "tests/stewardship/rule_helpers.py"
    module = qs.module_name(helper)
    for source in (
        "from tests.stewardship.rule_helpers import make\n",
        "from stewardship.rule_helpers import make\n",
        "from rule_helpers import make\n",
        "import rule_helpers\nrule_helpers.make()\n",
    ):
        references = qs.module_references(TEST_FILE, source)
        assert qs.local_names(references, module, "make", helper) == {"make"}
        assert qs.local_names(references, module, "make") == (
            {"make"} if source.startswith("from tests.") else set()
        )
    references = qs.module_references(TEST_FILE, "from other_helpers import make\n")
    assert qs.local_names(references, module, "make", helper) == set()
    # A bare name counts in imports only: strings holding it beside the
    # name (#2871's ["export", "download"]) do not refer to the module,
    # while its full dotted name in a string still does.
    for source, expected in (
        ('ARGS = ["rule_helpers", "make"]\n', set()),
        ('patch("rule_helpers.make")\n', set()),
        ('ARGS = ["tests.stewardship.rule_helpers", "make"]\n', {"make"}),
        ('patch("tests.stewardship.rule_helpers.make")\n', {"make"}),
    ):
        references = qs.module_references(TEST_FILE, source)
        assert qs.local_names(references, module, "make", helper) == expected
    references = qs.module_references(ELSEWHERE, "from accounts.nav import MENU\n")
    nav = "src/parishkit/stewardship/accounts/nav.py"
    assert qs.local_names(references, NAV_MODULE, "MENU", nav) == set()


def test_star_imports_follow_the_modules_all():
    """A star import takes what ``__all__`` lists, so a changed ``__all__``
    refers to every star importer; a plain importer does not use it."""
    star = qs.module_references(ELSEWHERE, f"from {NAV_MODULE} import *\n")
    assert qs.local_names(star, NAV_MODULE, "__all__") == {"__all__"}
    plain = qs.module_references(ELSEWHERE, f"from {NAV_MODULE} import MENU\n")
    assert qs.local_names(plain, NAV_MODULE, "__all__") == set()


NAV = "src/parishkit/stewardship/accounts/nav.py"
NAV_TEXT = 'LIMIT = 3\nTITLE = "x"\n\n\ndef menu():\n    return LIMIT\n'
NAV_USER = "src/parishkit/stewardship/accounts/views.py"
REEXPORT = "src/parishkit/stewardship/accounts/__init__.py"
DOUBLER = "src/parishkit/stewardship/reports/views.py"
CHARTS = "src/parishkit/stewardship/reports/charts.py"
UNMAPPED = "src/parishkit/stewardship/tools.py"
LIMIT_TEST = f"{DB}/test_limit.py"
LIMIT_HELPER = "tests/stewardship/limit_helper.py"
HELPER_USER = f"{DB}/test_helper_user.py"
MODULE_FILES = {
    NAV: NAV_TEXT.replace("LIMIT = 3", "LIMIT = 4"),
    # Imports the name directly ...
    NAV_USER: "from .nav import LIMIT\n\n\ndef page():\n    return LIMIT\n",
    # ... re-exports it under another name, which DOUBLER reads into its
    # own constant, which CHARTS imports.
    REEXPORT: "from .nav import LIMIT as MAX\n",
    DOUBLER: "from parishkit.stewardship.accounts import MAX\n"
    "DOUBLE = MAX * 2\n\n\ndef f():\n    return DOUBLE\n",
    CHARTS: "from .views import DOUBLE\n\n\ndef g():\n    return DOUBLE\n",
    UNMAPPED: "from parishkit.stewardship.accounts.nav import LIMIT\n",
    # A database test imports it; a helper reads it from the module object,
    # and a database test imports the helper.
    LIMIT_TEST: f"from {NAV_MODULE} import LIMIT\n\n\ndef test_limit():\n"
    "    assert LIMIT\n",
    LIMIT_HELPER: "from parishkit.stewardship.accounts import nav\n\n\n"
    "def limit():\n    return nav.LIMIT\n",
    HELPER_USER: "from tests.stewardship.limit_helper import limit\n",
    # Neither refers to nav's LIMIT.
    f"{DB}/test_other.py": "LIMIT = 1\n",
    "src/parishkit/stewardship/accounts/forms.py": "from .views import page\n",
}
MODULE_TESTS = [f"{DB}/test_m.py::test_{n}" for n in range(6)]
MODULE_MAP = {
    "schema": 1,
    "count": 14,
    "tests": MODULE_TESTS,
    "files": {NAV: [0], NAV_USER: [1], DOUBLER: [2], CHARTS: [3], REEXPORT: [4]},
}


def unchanged(root):
    """A ``map_text`` saying every checkout file is as at the map's commit."""
    return lambda path: (root / path).read_text()


def module_rules(
    root, old, test_map=MODULE_MAP, deadline=None, sources=None, map_text=unchanged
):
    """A ``ModuleRules`` over a checkout, as ``decide_shadow`` builds it:
    ``old`` holds the base versions; the checkout's files are the new.
    ``map_text`` builds the map-commit reader from the root (None for
    none)."""
    graph = qs.import_graph(root)

    def reach(path):
        """Every test-tree module importing ``path``."""
        return qs.importers_of(path, graph) if (root / path).is_file() else None

    texts = {
        item.relative_to(root).as_posix(): item.read_text()
        for item in qs._graph_files(root)
    }

    def versions(path):
        """The base version and the checkout's."""
        new = (root / path).read_text() if (root / path).is_file() else None
        return old.get(path), new

    return qs.ModuleRules(
        root,
        test_map,
        versions,
        reach,
        sources or (lambda: texts),
        deadline,
        map_text=map_text and map_text(root),
    )


def test_module_rule_selects_the_tests_of_every_file_using_a_changed_name(tmp_path):
    """A changed constant selects the file's tests, every mapped file using
    it (through re-exports and derived constants), the database test files
    importing it and those importing a helper that reads it; an unmapped
    user unchanged since the map adds nothing but is listed. menu(), which
    reads it, is a reader nothing calls at import."""
    root = checkout(tmp_path, MODULE_FILES)
    numbers, files, entry = module_rules(root, {NAV: NAV_TEXT})(NAV)
    assert numbers == {0, 1, 2, 3, 4}
    assert files == {LIMIT_TEST, HELPER_USER}
    assert entry == {
        "rule": "module",
        "names": ["LIMIT"],
        "readers": ["menu"],
        "tests": 5,
        "files": [HELPER_USER, LIMIT_TEST],
        "importers": [REEXPORT, NAV_USER, CHARTS, DOUBLER],
        "unmapped": [UNMAPPED],
        "sql_rules": False,
    }
    # A name nothing else uses selects only the file's own tests.
    changed = NAV_TEXT.replace('TITLE = "x"', 'TITLE = "y"')
    (root / NAV).write_text(changed)
    numbers, files, entry = module_rules(root, {NAV: NAV_TEXT})(NAV)
    assert (numbers, files, entry["names"]) == ({0}, set(), ["TITLE"])
    # So does an added function, and a re-signed one names nothing.
    (root / NAV).write_text(NAV_TEXT + "\n\ndef extra():\n    return 1\n")
    numbers, files, entry = module_rules(root, {NAV: NAV_TEXT})(NAV)
    assert (numbers, files, entry["names"]) == ({0}, set(), ["extra"])
    (root / NAV).write_text(NAV_TEXT.replace("def menu():", "def menu(x=1):"))
    numbers, files, entry = module_rules(root, {NAV: NAV_TEXT})(NAV)
    assert (numbers, files, entry["names"]) == ({0}, set(), [])
    assert entry["readers"] == ["menu"]
    # A package's own submodules reach its names by "from . import".
    package = "src/parishkit/stewardship/source/__init__.py"
    loader = "src/parishkit/stewardship/source/loading.py"
    root = checkout(
        tmp_path / "package",
        {package: "BATCH = 2\n", loader: "from . import BATCH\n"},
    )
    test_map = {**MODULE_MAP, "files": {package: [0], loader: [5]}}
    numbers, _, entry = module_rules(root, {package: "BATCH = 1\n"}, test_map)(package)
    assert numbers == {0, 5} and entry["importers"] == [loader]


@pytest.mark.parametrize(
    "changes,reason",
    [
        # A user copies it at import into a class attribute ...
        (
            {NAV_USER: "from .nav import LIMIT\n\n\nclass Form:\n    size = LIMIT\n"},
            f"{NAV}: {NAV_USER} reads LIMIT (as LIMIT) at import",
        ),
        # ... or reads it from the module object in a module-level call ...
        (
            {NAV_USER: "from . import nav\nregister(nav.LIMIT)\n"},
            f"{NAV}: {NAV_USER} reads LIMIT (as LIMIT) at import",
        ),
        # ... or reads a constant derived from it there.
        (
            {CHARTS: "from .views import DOUBLE\nregister(DOUBLE)\n"},
            f"{NAV}: {CHARTS} reads DOUBLE (as DOUBLE) at import",
        ),
        # A function reading it runs at import as a default value or a
        # sorted key there (first review of #3031).
        (
            {
                NAV_USER: "from .nav import menu\n\n\ndef page(size=menu()):\n"
                "    return size\n"
            },
            f"{NAV}: {NAV_USER} reads menu (as menu) at import",
        ),
        (
            {NAV_USER: "from .nav import menu\n\nORDER = sorted([1], key=menu)\n"},
            f"{NAV}: {NAV_USER} reads menu (as menu) at import",
        ),
        # Shared test code uses it, or imports a helper that does.
        (
            {f"{DB}/conftest.py": f"from {NAV_MODULE} import LIMIT\n"},
            f"{NAV}: LIMIT is used by shared test code {DB}/conftest.py",
        ),
        (
            {f"{DB}/conftest.py": "from tests.stewardship.limit_helper import limit\n"},
            f"{NAV}: {LIMIT_HELPER} is imported by shared test code {DB}/conftest.py",
        ),
        # A candidate that cannot be parsed.
        (
            {UNMAPPED: "# nav\nLIMIT = (\n"},
            f"{NAV}: cannot scan which files use LIMIT of {NAV}: "
            f"{UNMAPPED} cannot be parsed",
        ),
        # The change itself is not attributable.
        (
            {NAV: NAV_TEXT.replace("LIMIT = 3", "LIMIT = compute()")},
            f"{NAV} {qs.OUTSIDE_BODIES} other than undecorated functions",
        ),
    ],
)
def test_module_rule_keeps_every_doubt(tmp_path, changes, reason):
    """Every doubt about who reads a changed name runs the whole group."""
    root = checkout(tmp_path, {**MODULE_FILES, **changes})
    numbers, files, why = module_rules(root, {NAV: NAV_TEXT})(NAV)
    assert numbers is None and files is None
    assert why.startswith(reason)


REGISTER = "from .nav import LIMIT\nfrom .tools import register\n\n"


@pytest.mark.parametrize(
    "user,whole",
    [
        # Copied at import, also through a value builder: the user's own
        # tests see the copy.
        ("from .nav import LIMIT\n\n\ndef page(size=LIMIT):\n    return size\n", False),
        ("from .nav import LIMIT\n\nY = LIMIT + 1\n", False),
        ("from .nav import LIMIT\n\nT = timedelta(seconds=LIMIT)\n", False),
        (
            "from .nav import LIMIT\n\n\n"
            "def page(size=timedelta(seconds=LIMIT)):\n    return size\n",
            False,
        ),
        # Handed to code that may keep it, such as a registry (second
        # review of #3031): a default's call, keyword-only too, or a
        # sorted key.
        (REGISTER + "\ndef page(size=register(LIMIT)):\n    return size\n", True),
        (REGISTER + "\ndef page(*, size=register(LIMIT)):\n    return size\n", True),
        (REGISTER + "ORDER = sorted([LIMIT], key=register)\n", True),
    ],
)
def test_module_rule_judges_a_constant_passed_at_import(tmp_path, user, whole):
    """A default or simple value copying a changed constant keeps the
    module rule narrow; one handing it to code at import runs the whole
    group, as a module-level ``register(LIMIT)`` does."""
    root = checkout(tmp_path, {**MODULE_FILES, NAV_USER: user})
    numbers, _, why = module_rules(root, {NAV: NAV_TEXT})(NAV)
    if whole:
        assert numbers is None
        assert why == f"{NAV}: {NAV_USER} reads LIMIT (as LIMIT) at import"
    else:
        assert numbers == {0, 1, 2, 3, 4}


def test_module_rule_doubts_an_unreadable_tree_and_stops_at_its_deadline(tmp_path):
    """No test sources means no scan; a passed deadline raises ModuleBudget."""
    root = checkout(tmp_path, MODULE_FILES)
    rules = module_rules(root, {NAV: NAV_TEXT}, sources=lambda: None)
    assert rules(NAV) == (
        None,
        None,
        f"{NAV}: cannot scan which files use menu of {NAV}",
    )
    rules = module_rules(root, {NAV: NAV_TEXT}, deadline=time.monotonic() - 1)
    with pytest.raises(qs.ModuleBudget):
        rules(NAV)


UNIT = "tests/stewardship/test_ops_unit.py"
PAGE_NAMES = "tests/stewardship/page_names.py"
SHELL = "src/parishkit/ui/templates/parishkit/shell.html"
MID = f"{TEMPLATES}/mid.html"


def named_decision(reach):
    """The refined decision for OPS_SQL, which only ``UNIT`` names."""
    return qs.select([OPS_SQL], MAP, reach=reach, mentions=named({OPS_SQL: {UNIT}}))


def template_decision(tmp_path, changes, path):
    """The template-aware decision for ``path`` over ``TEMPLATE_FILES``."""
    return template_select(template_checkout(tmp_path, changes), [path])


def module_decision(tmp_path, changes):
    """The module rule's decision for NAV's LIMIT change, as select returns
    it (``(None, reason)`` for the whole group)."""
    root = checkout(tmp_path, {**MODULE_FILES, **changes})
    numbers, _, entry = module_rules(root, {NAV: NAV_TEXT})(NAV)
    return (None, entry) if numbers is None else (numbers, None)


@pytest.mark.parametrize(
    "decide,changed,before,prefix",
    [
        # The refined rules' named-file scan: a test module naming the file
        # cannot be traced, or shared test code imports it.
        (
            lambda tmp_path: named_decision(lambda path: None),
            OPS_SQL,
            f"cannot trace which test modules import {UNIT}",
            f"{OPS_SQL}: ",
        ),
        (
            lambda tmp_path: named_decision(
                {UNIT: {"tests/stewardship/conftest.py"}}.get
            ),
            OPS_SQL,
            f"{UNIT} is imported by shared test code tests/stewardship/conftest.py",
            f"{OPS_SQL}: ",
        ),
        # The template rule's named-file scan, through the same check.
        (
            lambda tmp_path: template_decision(
                tmp_path,
                {
                    PAGE_NAMES: 'PAGE = "stewardship/page.html"\n',
                    f"{DB}/conftest.py": (
                        "from tests.stewardship.page_names import PAGE\n"
                    ),
                },
                PAGE,
            ),
            PAGE,
            f"{PAGE_NAMES} is imported by shared test code {DB}/conftest.py",
            f"{PAGE}: ",
        ),
        # A new template's namer, a shared-UI template a view renders, is
        # judged in turn and refused.
        (
            lambda tmp_path: template_decision(
                tmp_path,
                {
                    NEW: "new",
                    SHELL: '{% include "stewardship/new.html" %}',
                    "src/parishkit/stewardship/accounts/shell_views.py": (
                        'NAME = "parishkit/shell.html"\n'
                    ),
                },
                NEW,
            ),
            NEW,
            f"{SHELL} is not a Stewardship .html template",
            f"{NEW}: ",
        ),
        # Two levels: a new template named only by another new template,
        # which the refused shared-UI template names. Each level adds its
        # own prefix, so the intermediate namer stays in the reason.
        (
            lambda tmp_path: template_decision(
                tmp_path,
                {
                    NEW: "new",
                    MID: '{% include "stewardship/new.html" %}',
                    SHELL: '{% include "stewardship/mid.html" %}',
                    "src/parishkit/stewardship/accounts/shell_views.py": (
                        'NAME = "parishkit/shell.html"\n'
                    ),
                },
                NEW,
            ),
            NEW,
            f"{SHELL} is not a Stewardship .html template",
            f"{NEW}: {MID}: ",
        ),
        # The module rule: shared test code imports a helper using the
        # name, or a file the name is followed into cannot be scanned.
        (
            lambda tmp_path: module_decision(
                tmp_path,
                {
                    f"{DB}/conftest.py": (
                        "from tests.stewardship.limit_helper import limit\n"
                    )
                },
            ),
            NAV,
            f"{LIMIT_HELPER} is imported by shared test code {DB}/conftest.py",
            f"{NAV}: ",
        ),
        (
            lambda tmp_path: module_decision(
                tmp_path, {UNMAPPED: "# accounts MAX\nMAX = (\n"}
            ),
            NAV,
            f"cannot scan which files use MAX of {REEXPORT}: "
            f"{UNMAPPED} cannot be parsed",
            f"{NAV}: ",
        ),
        # The same doubt about the changed file itself is prefixed too, so
        # every form of it starts with the changed path.
        (
            lambda tmp_path: module_decision(
                tmp_path, {UNMAPPED: "# nav\nLIMIT = (\n"}
            ),
            NAV,
            f"cannot scan which files use LIMIT of {NAV}: {UNMAPPED} cannot be parsed",
            f"{NAV}: ",
        ),
        # Reasons that already named the changed path first are unchanged.
        (
            lambda tmp_path: qs.select(
                [OPS_SQL],
                MAP,
                reach=lambda path: set(),
                mentions=named({OPS_SQL: {f"{DB}/campaign_builders.py"}}),
            ),
            OPS_SQL,
            f"{OPS_SQL} is named by shared test code {DB}/campaign_builders.py",
            "",
        ),
        (
            lambda tmp_path: module_decision(
                tmp_path,
                {f"{DB}/conftest.py": f"from {NAV_MODULE} import LIMIT\n"},
            ),
            NAV,
            f"{NAV}: LIMIT is used by shared test code {DB}/conftest.py",
            "",
        ),
    ],
)
def test_whole_group_reasons_name_the_changed_path_first(
    tmp_path, decide, changed, before, prefix
):
    """Every whole-group reason names the changed path before any other file
    (#2844 replay, recommendation 4). Where a rule followed the change into
    another file (a test module naming or importing it, a template naming
    it, a file its name was followed into) and the reason named only that
    file, the changed path now leads it, and a template's namers add one
    prefix per level. Only the text changes: ``before`` is the reason main
    gave before this, ``prefix`` what now precedes it (empty when it
    already named the changed path first), and the decision is still the
    whole group, as it was."""
    selection, why = decide(tmp_path)
    assert selection is None
    assert why == prefix + before
    # The first file the reason names, whatever its extension, is the
    # changed one.
    assert re.search(r"[\w/-]+(?:\.[\w-]+)*\.\w+\b", why)[0] == changed


def test_module_rule_runs_the_whole_group_for_an_unmapped_user(tmp_path):
    """A user the map lacks runs the whole group unless its text is the same
    at the map's commit (#2844 review M4): new since the map, changed since
    the map, or no map text to compare."""
    root = checkout(tmp_path, MODULE_FILES)
    lacks = f"{NAV}: LIMIT is used by {UNMAPPED}, which the map lacks"

    def changed(root):
        """UNMAPPED differed at the map's commit."""
        return lambda path: "X = 1\n" if path == UNMAPPED else (root / path).read_text()

    for map_text in (None, lambda root: lambda path: None, changed):
        rules = module_rules(root, {NAV: NAV_TEXT}, map_text=map_text)
        assert rules(NAV) == (None, None, lacks)


def test_module_rule_follows_star_reexports_and_package_chains(tmp_path):
    """A package re-exporting a module by "import *" is followed, so its
    importers are found, as is a file reaching the name through the parent
    package's attributes (#2844 review M3); an unmapped re-exporter runs
    the whole group."""
    package = "src/parishkit/stewardship/models/__init__.py"
    rows = "src/parishkit/stewardship/models/rows.py"
    consumer = "src/parishkit/stewardship/c.py"
    chain = "src/parishkit/stewardship/d.py"
    root = checkout(
        tmp_path,
        {
            package: "from .rows import *  # noqa: F403\n",
            rows: 'KINDS = ("a", "b", "c")\n',
            consumer: "from parishkit.stewardship.models import KINDS\n\n\n"
            "def kinds():\n    return KINDS\n",
            chain: "import parishkit\n\n\n"
            "def kinds():\n    return parishkit.stewardship.models.rows.KINDS\n",
        },
    )
    old = {rows: 'KINDS = ("a", "b")\n'}
    files = {rows: [0], package: [1], consumer: [2], chain: [3]}
    test_map = {**MODULE_MAP, "files": files}
    numbers, _, entry = module_rules(root, old, test_map)(rows)
    assert numbers == {0, 1, 2, 3}
    assert entry["importers"] == [consumer, chain, package]
    del files[package]
    numbers, _, why = module_rules(root, old, test_map, map_text=None)(rows)
    assert numbers is None and why.endswith(f"used by {package}, which the map lacks")


MENU_IMPORT = f"from {NAV_MODULE} import menu\n"


@pytest.mark.parametrize(
    "changes,reason",
    [
        # A user calls the reader menu() at import, or a reader of its own
        # that calls it, in another module.
        (
            {CHARTS: MENU_IMPORT + "ITEMS = [menu()]\n"},
            f"{CHARTS} reads menu (as menu)",
        ),
        (
            {
                CHARTS: MENU_IMPORT + "\n\ndef wrap():\n    return menu()\n",
                "src/parishkit/stewardship/reports/table.py": (
                    "from .charts import wrap\nW = build(wrap)\n"
                ),
            },
            "src/parishkit/stewardship/reports/table.py reads wrap (as wrap)",
        ),
    ],
)
def test_module_rule_runs_the_whole_group_for_a_reader_called_at_import(
    tmp_path, changes, reason
):
    """A function reading a changed name that another module calls while it
    is imported runs the whole group (#2844 review M2)."""
    root = checkout(tmp_path, {**MODULE_FILES, **changes})
    numbers, _, why = module_rules(root, {NAV: NAV_TEXT})(NAV)
    assert numbers is None and why == f"{NAV}: {reason} at import"


def test_module_rule_reader_users_add_only_import_time_tests(tmp_path):
    """A reader's other users add no tests (coverage credits their calls to
    the changed file): a function body or a URL pattern storing it is not
    an import-time call. A test module calling it at import is selected."""
    cases = f"{DB}/test_menu_cases.py"
    root = checkout(
        tmp_path,
        {
            **MODULE_FILES,
            CHARTS: MENU_IMPORT + "\n\ndef g():\n    return menu()\n",
            "src/parishkit/stewardship/urls.py": "from .accounts.nav import menu\n"
            "urlpatterns = [path('m/', menu, name='m')]\n",
            cases: MENU_IMPORT + "CASES = menu()\n\n\ndef test_cases():\n"
            "    assert CASES\n",
            f"{DB}/test_menu_body.py": MENU_IMPORT + "\n\ndef test_m():\n"
            "    assert menu()\n",
        },
    )
    numbers, files, entry = module_rules(root, {NAV: NAV_TEXT})(NAV)
    assert numbers == {0, 1, 2, 4}
    assert files == {LIMIT_TEST, HELPER_USER, cases}
    assert CHARTS not in entry["importers"]


def test_module_rule_follows_a_reader_again_once_it_changes(tmp_path):
    """A name first followed as a reader is followed again when another
    path makes it changed, so its users add their tests."""
    holder = "src/parishkit/stewardship/accounts/holder.py"
    reader = "src/parishkit/stewardship/accounts/reader.py"
    root = checkout(
        tmp_path,
        {
            NAV: MODULE_FILES[NAV],
            holder: f"from {NAV_MODULE} import LIMIT, menu\nPAIR = (LIMIT, menu)\n",
            reader: "from .holder import PAIR\n\n\ndef f():\n    return PAIR\n",
        },
    )
    test_map = {**MODULE_MAP, "files": {NAV: [0], holder: [1], reader: [2]}}
    numbers, _, entry = module_rules(root, {NAV: NAV_TEXT}, test_map)(NAV)
    assert numbers == {0, 1, 2} and entry["importers"] == [holder, reader]


def test_module_rule_runs_sql_rules_for_a_grants_user(tmp_path):
    """A grants or provisioning file using a changed name runs the sql_rules
    tests, as when it changes itself (#2844 review L2)."""
    grants = "src/parishkit/stewardship/runtime_grants.py"
    root = checkout(
        tmp_path,
        {
            **MODULE_FILES,
            grants: "from .accounts.nav import LIMIT\n\n\n"
            "def grant():\n    return LIMIT\n",
        },
    )
    test_map = {**MODULE_MAP, "files": {**MODULE_MAP["files"], grants: [5]}}
    numbers, _, entry = module_rules(root, {NAV: NAV_TEXT}, test_map)(NAV)
    assert 5 in numbers and entry["sql_rules"] is True
    selection, _ = qs.select(
        [NAV],
        test_map,
        global_change=lambda path: qs.OUTSIDE_BODIES,
        modules=module_rules(root, {NAV: NAV_TEXT}, test_map),
    )
    assert selection["sql_rules"] is True


def fixed_modules(numbers, files):
    """A stand-in ``ModuleRules`` answering every path the same way."""
    calls = []

    def judge(path):
        """Record the path; answer the fixed judgement."""
        calls.append(path)
        return set(numbers), set(files), {"rule": "module", "tests": len(numbers)}

    judge.calls = calls
    return judge


def test_select_asks_the_module_rule_only_about_changes_outside_bodies():
    """Only OUTSIDE_BODIES goes to the module rule; any other reason, or no
    module rule, runs the whole group as before; its entry and the tests
    only it added are reported."""
    forms, views = (
        "src/parishkit/stewardship/forms.py",
        ("src/parishkit/stewardship/reports/views.py"),
    )
    grants = "src/parishkit/stewardship/runtime_grants.py"

    def outside(path):
        """forms.py changed outside function bodies; views only inside."""
        return qs.OUTSIDE_BODIES if path in (forms, grants) else None

    assert qs.select([forms], MAP, global_change=outside) == (
        None,
        f"{forms} {qs.OUTSIDE_BODIES}",
    )
    modules = fixed_modules({0, 1}, {f"{DB}/test_z.py"})
    selection, why = qs.select(
        [forms, views], MAP, global_change=outside, modules=modules
    )
    assert modules.calls == [forms]
    assert selection["tests"] == TESTS
    assert selection["files"] == [f"{DB}/test_z.py"]
    # views.py selects tests 1 and 2 itself, so only test 0 and test_z.py
    # are the module rule's alone.
    assert selection["modules"] == {
        "paths": {forms: {"rule": "module", "tests": 2}},
        "only": [TESTS[0]],
    }
    assert "templates" not in selection
    assert why.endswith(", 1 modules selecting 1 more tests")
    assert selection["sql_rules"] is False
    selection, _ = qs.select([grants], MAP, global_change=outside, modules=modules)
    assert selection["sql_rules"] is True
    for reason in ("changes cached f, which runs once per process", "was added"):
        modules = fixed_modules({0}, set())
        selection, why = qs.select(
            [forms], MAP, global_change=lambda p, r=reason: r, modules=modules
        )
        assert selection is None and why == f"{forms} {reason}"
        assert modules.calls == []
    # A whole-group judgement is the decision's reason.
    selection, why = qs.select(
        [forms],
        MAP,
        global_change=outside,
        modules=lambda path: (None, None, f"{path} binds X more than once"),
    )
    assert selection is None and why == f"{forms} binds X more than once"


def test_template_and_module_rules_report_what_each_added_alone():
    """With both rules, each one's "only" leaves out what the other (and
    the ordinary rules) selected too."""
    forms = "src/parishkit/stewardship/forms.py"

    def templates(path):
        """The template selects tests 1 and 2."""
        return {1, 2}, set(), {"rule": "known"}

    selection, why = qs.select(
        [forms, PAGE],
        MAP,
        global_change=lambda path: qs.OUTSIDE_BODIES,
        templates=templates,
        modules=fixed_modules({0, 1}, set()),
    )
    assert selection["tests"] == TESTS
    assert selection["templates"]["only"] == [TESTS[2]]
    assert selection["modules"]["only"] == [TESTS[0]]
    assert "1 templates selecting 1 more tests, 1 modules selecting 1" in why


def module_merge(tmp_path, main_files, pr_files):
    """``decide_shadow`` with the own decisions on a real test merge whose
    map commit holds MODULE_FILES' users, with FORMS as the changed file."""
    forms_text = "LIMIT = 3\n\n\n" + FORMS_TEXT
    mapped = {
        FORMS: forms_text,
        NAV_USER: "from parishkit.stewardship.forms import LIMIT\n\n\n"
        "def page():\n    return LIMIT\n",
        LIMIT_TEST: "from parishkit.stewardship.forms import LIMIT\n",
    }
    root, map_commit, base = pull_request(tmp_path, main_files, pr_files, mapped)
    test_map = {**MODULE_MAP, "files": {FORMS: [0], NAV_USER: [1]}}
    tools = RepoTools([{**run(7), "headSha": map_commit}], maps={"7": test_map})
    decisions = qs.decide_shadow(root, tmp_path / "maps", 14, tools, own=True)
    return decisions, base, forms_text


def test_decide_shadow_makes_the_module_aware_decision(tmp_path):
    """On a test merge, the own diff's module-aware decision narrows a
    pull request's constant change that every other decision runs in full:
    the file's tests, its user's and the database test importing it. It
    judges only the pull request's change: main's own new constant in the
    same file (since the map) is not among the changed names."""
    main_files = {
        WORKFLOW: "on: [push]\n",
        FORMS: "LIMIT = 3\n\n\n" + FORMS_TEXT + "\n\nOTHER = 1\n",
    }
    pr_files = {FORMS: "LIMIT = 4\n\n\n" + FORMS_TEXT}
    decisions, base, _ = module_merge(tmp_path, main_files, pr_files)
    strict, refined, found, own, template = decisions
    assert refined[0] is None and f"{WORKFLOW} always runs" in refined[1]
    for decision in (own["refined"], own["template"]):
        assert decision[0] is None and qs.OUTSIDE_BODIES in decision[1]
    chosen_tests, why = own["module"]
    assert why.startswith(f"map from run 7 ({found['commit'][:12]}), own diff from")
    assert why.endswith("1 modules selecting 2 more tests")
    assert chosen_tests["tests"] == MODULE_TESTS[:2]
    assert chosen_tests["files"] == [LIMIT_TEST]
    entry = chosen_tests["modules"]["paths"][FORMS]
    assert entry["names"] == ["LIMIT"] and entry["importers"] == [NAV_USER]
    assert own["module_seconds"] >= 0
    # The own diff's base parent is where the old text came from.
    assert own["base"] == base
    # Without own (an affected dispatch), no module-aware decision.
    assert (
        qs.decide_shadow(tmp_path / "repo", tmp_path / "plain", 14, RepoTools([]))[3]
        is None
    )


def test_module_rule_error_and_budget_keep_the_other_decisions(tmp_path, monkeypatch):
    """An exception in the module rule becomes 'module rule error' naming
    only its type, and its spent cap 'module rule over budget' with the cap
    and the time spent; every other decision stands either way."""

    def broken(self, path):
        """Fail the way an unexpected bug would, with a path in the text."""
        raise RuntimeError("/home/runner/work/secret/path")

    pr_files = {FORMS: "LIMIT = 4\n\n\n" + FORMS_TEXT}
    with monkeypatch.context() as patched:
        patched.setattr(qs.ModuleRules, "__call__", broken)
        decisions, base, _ = module_merge(tmp_path / "error", {}, pr_files)
    _, refined, _, own, template = decisions
    assert own["module"] == (None, "module rule error: RuntimeError")
    assert qs.OUTSIDE_BODIES in own["template"][1] and own["base"] == base
    assert qs.OUTSIDE_BODIES in template["decision"][1]
    monkeypatch.setattr(qs, "MODULE_BUDGET_SECONDS", -1)
    decisions, _, _ = module_merge(tmp_path / "budget", {}, pr_files)
    own = decisions[3]
    assert own["module"][0] is None
    assert own["module"][1].startswith("module rule over budget: its -1 s cap ")
    assert " was spent after " in own["module"][1]
    assert qs.OUTSIDE_BODIES in own["template"][1]


def test_module_aware_decision_follows_the_own_diffs_doubts(tmp_path):
    """No own diff (a stacked pull request, no map): the module-aware
    decision is the own refined decision's doubt."""
    change = {FORMS: FORMS_TEXT.replace("return 1", "return 2")}
    _, own, _, _ = own_decisions(tmp_path, {}, change, "pr/parent")
    assert own["module"] == own["template"] == (None, "base is not main")
    root, _, _ = pull_request(tmp_path / "none", {}, change)
    no_map = qs.decide_shadow(root, tmp_path / "maps", 14, RepoTools([]), own=True)
    assert no_map[3]["module"] == no_map[1] and no_map[3]["module_seconds"] == 0.0


MODULE_SELECTION = {
    **SELECTION,
    "modules": {"paths": {FORMS: {"rule": "module"}}, "only": [TESTS[0]]},
}


def module_own(module, template=(None, "own template why")):
    """An own-diff decision dict holding a module-aware decision."""
    return {
        "strict": (None, "own strict"),
        "refined": (None, "own why"),
        "template": template,
        "module": module,
        "base": "b" * 40,
        "seconds": 0.0,
        "module_seconds": 2.0,
    }


def test_shadow_report_describes_the_module_aware_decision():
    """The module-aware decision is sized like the others, with its modules
    entry, and logged against the own template-aware decision."""
    own = module_own((MODULE_SELECTION, "own module why"))
    report = qs.shadow_report((None, "s"), (None, "r"), FULL, 3, None, own)
    described = report["own"]["module"]
    each = qs.estimated_seconds(TESTS[0])
    assert described["decision"] == "subset" and described["elapsed_seconds"] == 2.0
    assert described["modules"] == {
        "paths": {FORMS: {"rule": "module"}},
        "only": {"tests": 1, "files": 1, "seconds": each},
        "only_files": [f"{DB}/test_a.py"],
    }
    assert qs.module_message(report) == (
        f"CI_DATABASE_SHADOW_OWN_MODULE subset: 1 of 3 known tests in 1 of 2 "
        f"files, about {each} of {qs._size(TESTS)['seconds']:,} estimated "
        # One of three equal tests: a third of the jobs, rounded up.
        f"seconds, about {-(-FULL_JOBS // 3)} of {FULL_JOBS} jobs; template "
        "rules: all; module rules added 2 s"
    )
    assert json.loads(json.dumps(report)) == report
    own = module_own((None, "own module why"))
    report = qs.shadow_report((None, "s"), (None, "r"), FULL, 3, None, own)
    assert qs.module_message(report) == (
        "CI_DATABASE_SHADOW_OWN_MODULE all: own module why; module rules added 2 s"
    )
    # Without a module-aware decision there is nothing to describe or log.
    report = qs.shadow_report((None, "s"), (None, "r"), FULL, 3, None)
    assert report["own"] is None and qs.module_message(report) is None


def test_shadow_report_degrades_an_undescribable_module_decision():
    """A module-aware selection that cannot be described becomes 'module
    rule error' in the report; the template-aware decisions stand."""
    own = module_own(({"bogus": True}, "own module why"), (SELECTION, "t"))
    template = {"decision": (SELECTION, "template why"), "seconds": 0.0}
    report = qs.shadow_report(
        (None, "s"), (SELECTION, "r"), 14, 1.0, None, own, template
    )
    assert report["own"]["module"]["reason"] == "module rule error: KeyError"
    assert report["own"]["module"]["decision"] == "all"
    assert report["own"]["template"]["decision"] == "subset"
    assert report["template"]["decision"] == "subset"


def test_shadow_main_keeps_the_module_aware_selection(tmp_path, monkeypatch, capsys):
    """A narrowed module-aware selection is written beside the others, with
    its output and its line last; its time is not the selector's."""
    own = module_own((MODULE_SELECTION, "own module why"))
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own)
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    assert (tmp_path / "output").read_text() == (
        "database_shadow=all\ndatabase_shadow_own=all\n"
        "database_shadow_template=all\ndatabase_shadow_own_template=all\n"
        "database_shadow_own_module=subset\n"
    )
    shadow = tmp_path / "shadow"
    assert json.loads((shadow / qs.SHADOW_OWN_MODULE_SELECTION).read_text()) == (
        MODULE_SELECTION
    )
    lines = capsys.readouterr().out.splitlines()
    tokens = [line.split(" ", 1)[0] for line in lines if line.startswith("CI_")]
    assert tokens[-1] == qs.SHADOW_OWN_MODULE_LINE and len(tokens) == 5
    report = json.loads((shadow / qs.SHADOW_REPORT).read_text())
    assert report["own"]["module"]["elapsed_seconds"] == 2.0
    assert report["elapsed_seconds"] < 2.0


def test_shadow_main_degrades_a_module_reporting_error(tmp_path, monkeypatch):
    """A failure while logging the module-aware decision degrades it alone
    to 'module rule error' and writes no module selection; the other
    decisions, the template-aware ones included, keep theirs."""
    own = module_own((MODULE_SELECTION, "own module why"), (SELECTION, "t"))
    template = {"decision": (SELECTION, "template why"), "seconds": 0.0}
    fake_decisions(monkeypatch, (None, "strict"), (SELECTION, "why"), own, template)
    message = qs.module_message

    def broken(report):
        """Fail on a narrowed module-aware decision, as a bug might."""
        if report["own"]["module"]["decision"] == "subset":
            raise RuntimeError("/home/runner/work/secret/path")
        return message(report)

    monkeypatch.setattr(qs, "module_message", broken)
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    assert (tmp_path / "output").read_text() == (
        "database_shadow=subset\ndatabase_shadow_own=all\n"
        "database_shadow_template=subset\ndatabase_shadow_own_template=subset\n"
        "database_shadow_own_module=all\n"
    )
    shadow = tmp_path / "shadow"
    assert not (shadow / qs.SHADOW_OWN_MODULE_SELECTION).exists()
    for name in (qs.SHADOW_TEMPLATE_SELECTION, qs.SHADOW_OWN_TEMPLATE_SELECTION):
        assert json.loads((shadow / name).read_text()) == SELECTION
    summary = (tmp_path / "summary").read_text()
    assert f"{qs.SHADOW_OWN_MODULE_LINE} all: module rule error: RuntimeError" in (
        summary
    )
    assert "secret" not in summary


def test_module_aware_decision_says_when_the_budget_was_spent(tmp_path, monkeypatch):
    """A spent shadow budget is named on the module-aware line too."""
    monkeypatch.setattr(qs, "SHADOW_BUDGET_SECONDS", 0)
    own = module_own((None, "no map"))
    fake_decisions(monkeypatch, (None, "no map"), (None, "no map"), own)
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    summary = (tmp_path / "summary").read_text()
    assert (
        f"{qs.SHADOW_OWN_MODULE_LINE} all: shadow skipped: its 0 s budget was spent"
        in summary
    )


def test_shadow_main_judges_each_decision_by_when_it_finished(tmp_path, monkeypatch):
    """Module rule time that pushes the total past the budget marks only the
    module-aware decision skipped: every decision that finished in time
    keeps its own reason (#2844 review L3)."""
    monkeypatch.setattr(qs, "SHADOW_BUDGET_SECONDS", 100)
    now = [0.0]
    monkeypatch.setattr(qs, "time", SimpleNamespace(monotonic=lambda: now[0]))
    own = {**module_own((None, "module why")), "module_seconds": 100.0}
    fake_decisions(monkeypatch, (None, "strict"), (None, "drift"), own)
    decide = qs.decide_shadow

    def late(*args, **kwargs):
        """Answer as the fake does, 150 s after main started."""
        now[0] = 150.0
        return decide(*args, **kwargs)

    monkeypatch.setattr(qs, "decide_shadow", late)
    assert qs.main(shadow_arguments(tmp_path, "--shadow")) == 0
    summary = (tmp_path / "summary").read_text()
    assert summary.count("shadow skipped") == 1
    assert (
        f"{qs.SHADOW_OWN_MODULE_LINE} all: shadow skipped: its 100 s budget was "
        "spent; module why"
    ) in summary


def test_select_compares_rules_only_with_a_rule_to_report(monkeypatch):
    """Without a template or module rule, select never sizes what one rule
    alone added (an applied selection's path stays as it was)."""

    def refuse(selection):
        """Fail if called."""
        raise AssertionError("known_selected called")

    monkeypatch.setattr(qs, "known_selected", refuse)
    selection, _ = qs.select([f"{DB}/test_a.py"], MAP)
    assert selection["files"] == [f"{DB}/test_a.py"]
    with pytest.raises(AssertionError):
        qs.select(
            [f"{DB}/test_a.py"],
            MAP,
            modules=fixed_modules(set(), set()),
        )


def test_module_aware_misses_are_attributed(tmp_path, capsys):
    """A miss of a selection whose module rule judged files ends in
    "module" (after "template" when that rule judged templates too);
    --own-module-selection adds its own block."""
    partitions = tmp_path / "partitions"
    write_failures(partitions, 1, [TESTS[1]])
    both = {
        **MODULE_SELECTION,
        "templates": {"paths": {PAGE: {}}, "only": []},
    }
    paths = {}
    for name, document in (("m", MODULE_SELECTION), ("b", both), ("s", SELECTION)):
        paths[name] = tmp_path / f"{name}.json"
        paths[name].write_text(json.dumps(document))
    arguments = ["--misses", str(partitions), "--shadow-selection", str(paths["b"])]
    arguments += ["--own-module-selection", str(paths["m"])]
    assert qs.main(arguments) == 0
    out = capsys.readouterr().out.splitlines()
    assert f"CI_DATABASE_SHADOW_MISS {TESTS[1]} template module" in out
    assert f"CI_DATABASE_SHADOW_OWN_MODULE_MISS {TESTS[1]} module" in out
    assert out[-1].startswith("CI_DATABASE_SHADOW_OWN_MODULE misses: 1 of 1 failed")
    assert out[-1].endswith(
        "fall outside the own-diff module-aware selection "
        "(would-be misses: explain each before enabling)"
    )
    assert qs.load_selection(paths["s"])["modules"] == frozenset()


def test_real_tree_module_rule_with_a_synthetic_map(real_tree):
    """On the real tree, with every src file mapped to test 0: a changed
    Admin context constant selects the database test files using it, its
    readers named; an added function selects only its own file; a new
    @register template tag runs the whole group; and field_rules'
    LINE_BREAKS, which setup_forms reads at import through
    email_lines_pattern, runs the whole group (#2844 review M2)."""
    test_map = {
        "tests": ["t"],
        "files": {
            path.relative_to(ROOT).as_posix(): [0]
            for path in (ROOT / "src").rglob("*.py")
        },
    }
    graph, texts = real_tree.graph, real_tree.texts
    edits = {}
    rules = qs.ModuleRules(
        ROOT,
        test_map,
        lambda path: ((ROOT / path).read_text(), edits[path]),
        lambda path: qs.importers_of(path, graph),
        lambda: texts,
    )
    context = "src/parishkit/stewardship/accounts/admin_context.py"
    text = (ROOT / context).read_text()
    assert 'ENTRY_COUNT = "ministry_entry"\n' in text
    edits[context] = text.replace('= "ministry_entry"\n', '= "ministry_entry2"\n')
    numbers, files, entry = rules(context)
    assert numbers == {0} and entry["names"] == ["ENTRY_COUNT"]
    assert entry["readers"] and files
    assert all(item.startswith(f"{DB}/") for item in files)
    edits[context] = text + "\n\ndef brand_new_helper():\n    return 1\n"
    numbers, files, entry = rules(context)
    assert entry["names"] == ["brand_new_helper"] and entry["importers"] == []
    rules_path = "src/parishkit/stewardship/web/field_rules.py"
    text = (ROOT / rules_path).read_text()
    line = next(item for item in text.splitlines() if item.startswith("LINE_BREAKS ="))
    edits[rules_path] = text.replace(line, line.replace("\\x0b", ""), 1)
    assert edits[rules_path] != text
    names, _ = qs.module_change(text, edits[rules_path], rules_path)
    assert names["LINE_BREAKS"] == "changed"
    assert names["email_lines_pattern"] == "reader"
    forms = "src/parishkit/stewardship/accounts/setup_forms.py"
    assert "email_lines_pattern" in rules.summary(forms)["calls"]
    numbers, files, why = rules(rules_path)
    assert numbers is None and why.endswith(" at import")
    tags = "src/parishkit/stewardship/accounts/templatetags/stewardship.py"
    edits[tags] = (ROOT / tags).read_text() + (
        "\n\n@register.filter\ndef brand_new_filter(value):\n    return value\n"
    )
    numbers, files, why = rules(tags)
    assert numbers is None and "other than undecorated functions" in why


# Classes and functions another file's import-time code runs (#3031).
RULES = "src/parishkit/stewardship/web/rules.py"
RULES_MODULE = "parishkit.stewardship.web.rules"
RULES_TEXT = (
    "def compute():\n    return 1\n\n\n"
    "class Rule:\n    def __init__(self):\n        self.rate = compute()\n\n\n"
    "def make_rule():\n    return Rule()\n"
)
RULE_INIT = RULES_TEXT.replace("compute()\n", "compute() + 1\n")
RULE_USER = "src/parishkit/stewardship/accounts/rule_forms.py"
RULE_TEST = f"{DB}/test_rules_postgresql.py"
RULE_HELPER = "tests/stewardship/rule_helpers.py"
IMPORT_RULE = f"from {RULES_MODULE} import Rule\n"


def cross_module(root, path, old, new, clock=None):
    """``global_change`` of ``path`` with the cross-module check over the
    checkout at ``root``, wired as ``decide_shadow`` wires it."""
    texts = {
        item.relative_to(root).as_posix(): item.read_text()
        for item in qs._graph_files(root)
    }
    scan = qs.CheckoutScan(root, lambda: texts)

    def elsewhere(names, deadline):
        """The scan of ``path``'s names, within the deadline."""
        scan.deadline = deadline
        return scan.run_at_import(path, names)

    def once(names, deadline):
        """The once-per-process scan of ``path``'s changed functions."""
        scan.deadline = deadline
        return scan.run_once(path, names)

    return qs.global_change(old, new, clock=clock, elsewhere=elsewhere, once=once)


def used_at_import(user, name):
    """The reason for a Rule.__init__ change ``user`` runs as ``name``."""
    return f"changes Rule.__init__, which {user} can run at import (as {name})"


@pytest.mark.parametrize(
    "files,new,reason",
    [
        # Built in another module's class body (content_forms' RuleField) ...
        (
            {RULE_USER: IMPORT_RULE + "\n\nclass Form:\n    field = Rule()\n"},
            RULE_INIT,
            used_at_import(RULE_USER, "Rule"),
        ),
        # ... at its module level, through a relative import's alias or the
        # module object ...
        (
            {RULE_USER: "from ..web.rules import Rule as R\n\nDEFAULT = R()\n"},
            RULE_INIT,
            used_at_import(RULE_USER, "R"),
        ),
        (
            {
                RULE_USER: "from parishkit.stewardship.web import rules\n\n"
                "DEFAULT = rules.Rule()\n"
            },
            RULE_INIT,
            used_at_import(RULE_USER, "Rule"),
        ),
        # ... subclassed, or built through a re-export ...
        (
            {RULE_USER: IMPORT_RULE + "\n\nclass Strict(Rule):\n    pass\n"},
            RULE_INIT,
            used_at_import(RULE_USER, "Rule"),
        ),
        (
            {
                "src/parishkit/stewardship/web/__init__.py": (
                    "from .rules import Rule\n"
                ),
                RULE_USER: "from parishkit.stewardship.web import Rule\n\n"
                "DEFAULT = Rule()\n",
            },
            RULE_INIT,
            used_at_import(RULE_USER, "Rule"),
        ),
        (
            {
                "src/parishkit/stewardship/web/__init__.py": (
                    "from .rules import *  # noqa: F403\n"
                ),
                RULE_USER: "from parishkit.stewardship.web import Rule\n\n"
                "DEFAULT = Rule()\n",
            },
            RULE_INIT,
            used_at_import(RULE_USER, "Rule"),
        ),
        # ... under a name a simple assignment binds ...
        (
            {RULE_USER: IMPORT_RULE + "\nKind = Rule\nDEFAULT = Kind()\n"},
            RULE_INIT,
            used_at_import(RULE_USER, "Kind"),
        ),
        # ... through the file's own factory another module calls at import,
        # or a factory of its own that a third module calls there.
        (
            {
                RULE_USER: f"from {RULES_MODULE} import make_rule\n\n"
                "DEFAULT = make_rule()\n"
            },
            RULE_INIT,
            used_at_import(RULE_USER, "make_rule"),
        ),
        (
            {
                RULE_USER: IMPORT_RULE + "\n\ndef build():\n    return Rule()\n",
                "src/parishkit/stewardship/reports/rows.py": (
                    "from ..accounts.rule_forms import build\n\nROW = build()\n"
                ),
            },
            RULE_INIT,
            used_at_import("src/parishkit/stewardship/reports/rows.py", "build"),
        ),
        # A test module building it while pytest collects it.
        (
            {RULE_TEST: IMPORT_RULE + "\nCASES = [Rule()]\n"},
            RULE_INIT,
            used_at_import(RULE_TEST, "Rule"),
        ),
        # A top-level function's default value and a simple value's call
        # (a sorted key) run at import too (first review of #3031): directly,
        # sync or async, under an alias, through a re-export, through a
        # third file's factory, and in a database test module. The key is
        # the bare callable, so the value stays simple (a call there would
        # make it module-level code, which was already read).
        *(
            (files, RULE_INIT, used_at_import(user, name))
            for form in (
                "def f(a={}()):\n    return a\n",
                "async def f(*, a={}()):\n    return a\n",
                "ORDER = sorted([1, 2], key={})\n",
            )
            for files, user, name in (
                (
                    {RULE_USER: IMPORT_RULE + "\n\n" + form.format("Rule")},
                    RULE_USER,
                    "Rule",
                ),
                (
                    {
                        RULE_USER: IMPORT_RULE
                        + "\nKind = Rule\n\n\n"
                        + form.format("Kind")
                    },
                    RULE_USER,
                    "Kind",
                ),
                (
                    {
                        "src/parishkit/stewardship/web/__init__.py": (
                            "from .rules import Rule\n"
                        ),
                        RULE_USER: "from parishkit.stewardship.web import Rule\n\n\n"
                        + form.format("Rule"),
                    },
                    RULE_USER,
                    "Rule",
                ),
                (
                    {
                        RULE_USER: IMPORT_RULE
                        + "\n\ndef build():\n    return Rule()\n",
                        "src/parishkit/stewardship/reports/rows.py": (
                            "from ..accounts.rule_forms import build\n\n\n"
                            + form.format("build")
                        ),
                    },
                    "src/parishkit/stewardship/reports/rows.py",
                    "build",
                ),
                (
                    {RULE_TEST: IMPORT_RULE + "\n\n" + form.format("Rule")},
                    RULE_TEST,
                    "Rule",
                ),
            )
        ),
        # A literal getattr of the module, and a module a literal
        # import_module binds, are read like an attribute.
        (
            {
                RULE_USER: "from parishkit.stewardship.web import rules\n\n"
                'DEFAULT = getattr(rules, "Rule")()\n'
            },
            RULE_INIT,
            used_at_import(RULE_USER, "Rule"),
        ),
        (
            {
                RULE_USER: "import importlib\n\n"
                f'rules = importlib.import_module("{RULES_MODULE}")\n'
                "DEFAULT = rules.Rule()\n"
            },
            RULE_INIT,
            used_at_import(RULE_USER, "Rule"),
        ),
        # Second review of #3031: import_module under an alias, read from
        # straight away, or assigned to an annotated or several names; a
        # builtins.getattr, vars() or __dict__ key.
        *(
            ({RULE_USER: user}, RULE_INIT, used_at_import(RULE_USER, "Rule"))
            for user in (
                "from importlib import import_module as im\n\n"
                f'rules = im("{RULES_MODULE}")\nDEFAULT = rules.Rule()\n',
                "import importlib\n\n"
                f'DEFAULT = importlib.import_module("{RULES_MODULE}").Rule()\n',
                "import importlib\n\n"
                f'rules: object = importlib.import_module("{RULES_MODULE}")\n'
                "DEFAULT = rules.Rule()\n",
                "import importlib\n\n"
                f'first = rules = importlib.import_module("{RULES_MODULE}")\n'
                "DEFAULT = rules.Rule()\n",
                "import builtins\n\nfrom parishkit.stewardship.web import rules\n\n"
                'DEFAULT = builtins.getattr(rules, "Rule")()\n',
                "from parishkit.stewardship.web import rules\n\n"
                'DEFAULT = vars(rules)["Rule"]()\n',
                "from parishkit.stewardship.web import rules\n\n"
                'DEFAULT = rules.__dict__["Rule"]()\n',
            )
        ),
        # A test-tree helper building it, which a database test calls at
        # collection, imported by its tests.… name or by a bare one pytest
        # resolves (second review of #3031, as #2981 does for the graph).
        *(
            (
                {
                    RULE_HELPER: IMPORT_RULE + "\n\ndef make():\n    return Rule()\n",
                    RULE_TEST: f"from {spec} import make\n\nCASES = [make()]\n",
                },
                RULE_INIT,
                used_at_import(RULE_TEST, "make"),
            )
            for spec in (
                "tests.stewardship.rule_helpers",
                "stewardship.rule_helpers",
                "rule_helpers",
            )
        ),
        # What an annotation runs (Rule[int]: Rule.__class_getitem__) when
        # a def runs, or a module-level annotated value is bound, reaches
        # the class (second review of #3031) ...
        *(
            (
                {RULE_USER: IMPORT_RULE + "\n\n" + form},
                RULE_INIT,
                used_at_import(RULE_USER, "Rule"),
            )
            for form in (
                "def f(a: Rule[int]):\n    return a\n",
                "def f(*args: Rule[int]) -> None:\n    return None\n",
                "def f() -> Rule[int]:\n    return 1\n",
                "class K:\n    def m(self, *, a: Rule[int]):\n        return a\n",
                "X: Rule[int] = 1\n",
            )
        ),
        # ... while a bare annotation only reads the name.
        *(
            ({RULE_USER: IMPORT_RULE + "\n\n" + form}, RULE_INIT, None)
            for form in (
                "def f(a: Rule) -> Rule:\n    return a\n",
                "class K:\n    def m(self, a: Rule):\n        return a\n",
                "def f(a: list[Rule]):\n    return a\n",
            )
        ),
        # A function a class built elsewhere calls runs the whole group; so
        # does a top-level function another module calls at import, which
        # no class reads (once_change, #2844's break 07).
        (
            {RULE_USER: IMPORT_RULE + "\nDEFAULT = Rule()\n"},
            RULES_TEXT.replace("return 1", "return 2"),
            f"changes compute, which {RULE_USER} can run at import (as Rule)",
        ),
        (
            {RULE_USER: f"from {RULES_MODULE} import compute\n\nLIMIT = compute()\n"},
            RULES_TEXT.replace("return 1", "return 2"),
            f"changes compute, which import-time code in {RULE_USER} reaches "
            "once per process",
        ),
        # Nothing runs it at import: a function body, a table storing it, a
        # URL pattern's view, or no other file at all.
        (
            {RULE_USER: IMPORT_RULE + "\n\ndef build():\n    return Rule()\n"},
            RULE_INIT,
            None,
        ),
        ({RULE_USER: IMPORT_RULE + "\nKINDS = {'a': Rule}\n"}, RULE_INIT, None),
        (
            {
                RULE_USER: "from django.urls import path\n\n"
                f"from {RULES_MODULE} import make_rule\n\n"
                "urlpatterns = [path('x', make_rule)]\n"
            },
            RULE_INIT,
            None,
        ),
        ({}, RULE_INIT, None),
    ],
)
def test_global_change_runs_what_other_files_run_at_import(
    tmp_path, files, new, reason
):
    """A changed function whose class or top-level function another file's
    import-time code can run, directly, through any rebinding or through a
    function it calls there, is a global change; one only function bodies
    or stored references reach is not (#3031)."""
    root = checkout(tmp_path, {RULES: new, **files})
    assert qs.global_change(RULES_TEXT, new) is None
    assert cross_module(root, RULES, RULES_TEXT, new) == reason


def test_global_change_follows_an_instance_built_in_another_module(tmp_path):
    """The second #3023 review's case 1: K's __init__ calls c.m() on an
    instance another module's function builds, and module code passes it
    to K. Not by C.m's bare name: C is reached because the factory reading
    C is called at import (#3031)."""
    text = (
        "from .factory import make\n\n\n"
        "class C:\n    def m(self):\n        return 1\n\n\n"
        "class K:\n    def __init__(self, c):\n        self.v = c.m()\n\n\n"
        "V = K(make())\n"
    )
    factory = "def make():\n    from .rules import C\n\n    return C()\n"
    new = text.replace("return 1", "return 2")
    root = checkout(
        tmp_path, {RULES: new, "src/parishkit/stewardship/web/factory.py": factory}
    )
    assert qs.global_change(text, new) is None
    assert cross_module(root, RULES, text, new) == (
        f"changes C.m, which {RULES} can run at import (as make)"
    )


def test_cross_module_check_doubts_and_budget_run_the_whole_group(
    tmp_path, monkeypatch
):
    """An unscannable checkout, a spent cap and an unexpected error each run
    the whole group, with a reason; the scan gets the cap left on the
    diff's clock as its deadline (#3031)."""
    root = checkout(tmp_path, {RULES: RULE_INIT})
    before, after = ast.parse(RULES_TEXT), ast.parse(RULE_INIT)
    scan = qs.CheckoutScan(root, lambda: None)

    def unreadable(names, deadline):
        """A scan whose test sources cannot be read."""
        return scan.run_at_import(RULES, names)

    assert qs.import_time_method(before, after, elsewhere=unreadable) == (
        "cannot be checked for code run at import: cannot scan which files "
        f"use Rule of {RULES}"
    )
    # A candidate that cannot be parsed.
    root = checkout(
        tmp_path / "broken", {RULES: RULE_INIT, RULE_USER: "# rules\nRule = (\n"}
    )
    assert cross_module(root, RULES, RULES_TEXT, RULE_INIT) == (
        "cannot be checked for code run at import: cannot scan which files "
        f"use Rule of {RULES}: {RULE_USER} cannot be parsed"
    )
    # The scan's deadline is what the diff's clock leaves of the cap.
    deadlines = []

    def spent(names, deadline):
        """Note the deadline, then find it passed."""
        deadlines.append(deadline)
        raise qs.ModuleBudget

    ticks = iter([100.0, 101.0])
    monkeypatch.setattr(qs.time, "monotonic", lambda: next(ticks))
    clock = {"seconds": 10.0}
    why = qs.import_time_method(before, after, clock, spent)
    assert deadlines == [100.0 + qs.IMPORT_BUDGET_SECONDS - 10.0]
    assert why == (
        "was not checked for code run at import: its "
        f"{qs.IMPORT_BUDGET_SECONDS} s cap was spent after 11.0 s"
    )
    monkeypatch.undo()

    def broken(names, deadline):
        """An unexpected error."""
        raise RuntimeError("source text")

    assert qs.global_change(RULES_TEXT, RULE_INIT, elsewhere=broken) == (
        "cannot be checked for code run at import (RuntimeError)"
    )
    # The scan itself stops at its deadline.
    scan = qs.CheckoutScan(root, lambda: {}, deadline=time.monotonic() - 1)
    with pytest.raises(qs.ModuleBudget):
        scan.run_at_import(RULES, ["Rule"])


def test_cross_module_check_runs_only_for_changed_functions(tmp_path):
    """No changed function, or none a class owns or reads, means no scan;
    a same-file reason needs none (#3031)."""
    calls = []

    def recorded(names, deadline):
        """Note each scan."""
        calls.append(sorted(names))

    text = RULES_TEXT + "\nX = make_rule()\n"
    assert qs.global_change(RULES_TEXT, RULES_TEXT + "\n", elsewhere=recorded) is None
    assert (
        qs.global_change(
            text, text.replace("compute()\n", "compute() + 1\n"), elsewhere=recorded
        )
        == f"changes Rule.__init__, {AT_IMPORT}"
    )
    changed = RULES_TEXT.replace("return Rule()", "return Rule() or None")
    assert qs.global_change(RULES_TEXT, changed, elsewhere=recorded) is None
    assert calls == []
    # The starts: each class owning or reading a changed function, and the
    # file's top-level names reading one.
    assert qs.global_change(RULES_TEXT, RULE_INIT, elsewhere=recorded) is None
    changed = RULES_TEXT.replace("return 1", "return 2")
    assert qs.global_change(RULES_TEXT, changed, elsewhere=recorded) is None
    assert calls == [["Rule", "make_rule"]] * 2


# Code run once per process (#2844's deliberate breaks, break 07): coverage
# credits what a cached function, AppConfig.ready() or import-time code runs
# to the first test that ran it, so a changed function it reaches, in its
# own file or another, runs the whole group.
CACHED = "from functools import cache\n\n\n"
HELPERS = "def a():\n    return 1\n\n\ndef b():\n    return a()\n\n\n"
ONCE_PER_PROCESS = "once per process"


@pytest.mark.parametrize(
    "tail,reason",
    [
        # A cached function calls the changed function, directly ...
        (
            "@cache\ndef c():\n    return a()\n",
            f"changes a, which cached c calls {ONCE_PER_PROCESS}",
        ),
        # ... or through the file's other functions; lru_cache and
        # cached_property count as well.
        (
            "@cache\ndef c():\n    return b()\n",
            f"changes a, which cached c calls {ONCE_PER_PROCESS}",
        ),
        (
            "class K:\n    @cached_property\n    def p(self):\n        return b()\n",
            f"changes a, which cached p calls {ONCE_PER_PROCESS}",
        ),
        # An AppConfig's ready() calling it ...
        (
            "class C(AppConfig):\n    def ready(self):\n        b()\n",
            f"changes a, which ready() calls {ONCE_PER_PROCESS}",
        ),
        # ... but not another function named ready, nor a function no
        # cached code reaches.
        ("def ready():\n    return b()\n", None),
        ("def c():\n    return b()\n", None),
    ],
)
def test_global_change_runs_what_cached_code_reaches_in_its_file(tail, reason):
    """A changed function its own file's cached function or ready() calls,
    directly or through other functions, is a global change (#2844)."""
    old = CACHED + HELPERS + tail
    assert qs.global_change(old, old.replace("return 1", "return 2")) == reason


ONCE_TEXT = HELPERS + "class Rule:\n    def check(self):\n        return 1\n"
ONCE_OTHER = "src/parishkit/stewardship/web/rule_cache.py"
ONCE_CHANGES = {
    "a": ONCE_TEXT.replace("return 1\n\n\ndef b", "return 2\n\n\ndef b"),
    "check": ONCE_TEXT.replace("        return 1", "        return 2"),
}


def reached_once(user, name="a"):
    """The reason ``cross_module`` gives for a change to ``name`` with
    ``user`` as the other file's text."""
    return (
        f"changes {name if name == 'a' else 'Rule.check'}, which {user} "
        f"{ONCE_PER_PROCESS}"
    )


@pytest.mark.parametrize(
    "user,changed,reason",
    [
        # Another file's cached function calls it, by any import ...
        *(
            (
                CACHED + head + f"\n\n@cache\ndef c():\n    return {call}\n",
                "a",
                f"cached c in {ONCE_OTHER} reaches",
            )
            for head, call in (
                (f"from {RULES_MODULE} import a", "a()"),
                (f"from {RULES_MODULE} import a as helper", "helper()"),
                ("from . import rules", "rules.a()"),
                (f"import {RULES_MODULE} as r", "r.a()"),
                (f"import {RULES_MODULE}", f"{RULES_MODULE}.a()"),
                # ... through the changed file's own functions ...
                (f"from {RULES_MODULE} import b", "b()"),
                # ... or the other file's own.
                (
                    f"from {RULES_MODULE} import b\n\n\ndef mine():\n    return b()\n",
                    "mine()",
                ),
            )
        ),
        # A class built there reaches its methods.
        (
            CACHED + f"from {RULES_MODULE} import Rule\n\n\n"
            "@cache\ndef c():\n    return Rule()\n",
            "check",
            f"cached c in {ONCE_OTHER} reaches",
        ),
        # An AppConfig's ready() and import-time code count too.
        (
            f"from django.apps import AppConfig\n\nfrom {RULES_MODULE} import a\n\n\n"
            "class C(AppConfig):\n    def ready(self):\n        a()\n",
            "a",
            f"ready() in {ONCE_OTHER} reaches",
        ),
        (
            f"from {RULES_MODULE} import a\n\nLIMIT = a()\n",
            "a",
            f"import-time code in {ONCE_OTHER} reaches",
        ),
        (
            f"from {RULES_MODULE} import a\n\n\n@a\ndef f():\n    return 1\n",
            "a",
            f"import-time code in {ONCE_OTHER} reaches",
        ),
        # A default value runs where its function is defined (#2844 review
        # A, mutant MC) ...
        (
            f"from {RULES_MODULE} import a\n\n\ndef f(x=a()):\n    return x\n",
            "a",
            f"import-time code in {ONCE_OTHER} reaches",
        ),
        # ... a class built there reaches its bases' methods (mutant MB;
        # defined inside the cached function, so no import-time code uses
        # Rule) ...
        (
            CACHED + f"from {RULES_MODULE} import Rule\n\n\n"
            "@cache\ndef c():\n    class Sub(Rule):\n        pass\n\n"
            "    return Sub()\n",
            "check",
            f"cached c in {ONCE_OTHER} reaches",
        ),
        # ... and an attribute call on an object the scan cannot type
        # (self.helper()) reaches the file's own function of that name
        # (mutant MA).
        (
            "from functools import cached_property\n\n"
            f"from {RULES_MODULE} import a\n\n\n"
            "class Holder:\n    @cached_property\n    def value(self):\n"
            "        return self.helper()\n\n    def helper(self):\n"
            "        return a()\n",
            "a",
            f"cached value in {ONCE_OTHER} reaches",
        ),
        # Code that only stores, passes or defers it, or an uncached
        # function calling it, does not.
        *(
            (f"from {RULES_MODULE} import a, b\n\n{form}", "a", None)
            for form in (
                "TABLE = {'a': a}\n",
                "KEY = sorted([1], key=b)\n",
                "ACTIONS = [lambda: b()]\n",
                "def f():\n    return b()\n",
                "def f():\n    def g():\n        return b()\n\n    return g\n",
                "if __name__ == '__main__':\n    b()\n",
            )
        ),
    ],
)
def test_global_change_runs_what_other_files_run_once(tmp_path, user, changed, reason):
    """A changed function another file's cached function, ready() or
    import-time code reaches by calls through any import is a global
    change; one only stored, passed or called from ordinary function bodies
    is not (#2844, break 07)."""
    new = ONCE_CHANGES[changed]
    root = checkout(tmp_path, {RULES: new, ONCE_OTHER: user})
    assert qs.global_change(ONCE_TEXT, new) is None
    expected = None if reason is None else reached_once(reason, changed)
    assert cross_module(root, RULES, ONCE_TEXT, new) == expected


def test_once_check_doubts_and_budget_run_the_whole_group(tmp_path, monkeypatch):
    """An unparsable or unreadable checkout, a spent cap and an unexpected
    error each run the whole group with a reason; no changed function means
    no scan (#2844)."""
    new = ONCE_CHANGES["a"]
    root = checkout(tmp_path, {RULES: new, ONCE_OTHER: "X = (\n"})
    assert cross_module(root, RULES, ONCE_TEXT, new) == (
        "cannot be checked for code run once per process: "
        f"{ONCE_OTHER} cannot be parsed"
    )
    before, after = ast.parse(ONCE_TEXT), ast.parse(new)
    unreadable = qs.CheckoutScan(root, lambda: None)
    assert qs.once_change(
        before, after, None, lambda names, deadline: unreadable.run_once(RULES, names)
    ) == (
        "cannot be checked for code run once per process: cannot read the "
        "checkout's Python files"
    )

    def spent(names, deadline):
        """Find the deadline passed."""
        raise qs.ModuleBudget

    assert qs.once_change(before, after, {"seconds": 0.0}, spent).startswith(
        "was not checked for code run once per process: its "
        f"{qs.IMPORT_BUDGET_SECONDS} s cap was spent after "
    )
    clock = {"seconds": qs.IMPORT_BUDGET_SECONDS + 1.0}
    assert qs.once_change(before, after, clock, spent).startswith(
        "was not checked for code run once per process"
    )

    def broken(names, deadline):
        """An unexpected error."""
        raise RuntimeError("source text")

    assert qs.once_change(before, after, None, broken) == (
        "cannot be checked for code run once per process (RuntimeError)"
    )
    calls = []
    assert qs.once_change(before, before, None, calls.append) is None
    assert calls == []
    # The scan itself stops at its deadline.
    scan = qs.CheckoutScan(root, lambda: {}, deadline=time.monotonic() - 1)
    with pytest.raises(qs.ModuleBudget):
        scan.once_map()


def test_once_map_finds_the_real_break_07_and_help_topics():
    """The checkout's own cases: system_health's cached _image_migrations
    runs upgrade_check.disk_migrations, and help/centre's cached _centre
    reaches topics.read_topics (#2844's break 07 and its same-file twin)."""
    scan = qs.CheckoutScan(ROOT, lambda: {})
    reached = scan.once_map()
    assert reached[("src/parishkit/stewardship/upgrade_check.py", "disk_migrations")]
    assert reached[("src/parishkit/stewardship/help/topics.py", "read_topics")]
    # The same-file case needs no scan: load_topics is cached.
    topics = (ROOT / "src/parishkit/stewardship/help/topics.py").read_text()
    marker = "    topics, problems = {}, []\n"
    assert topics.count(marker) == 1
    changed = topics.replace(marker, marker + "    raise RuntimeError\n")
    assert qs.global_change(topics, changed) == (
        f"changes read_topics, which cached load_topics calls {ONCE_PER_PROCESS}"
    )


def test_module_rule_runs_what_other_files_run_at_import(tmp_path):
    """The module rule shares the cross-module check: a changed constant
    beside a body change to a class another file builds at import runs the
    whole group (#3031)."""
    old = "LIMIT = 1\n" + RULES_TEXT
    new = "LIMIT = 2\n" + RULE_INIT
    user = IMPORT_RULE + "\n\nclass Form:\n    field = Rule()\n"
    root = checkout(tmp_path, {RULES: new, RULE_USER: user})
    test_map = {**MODULE_MAP, "files": {RULES: [0], RULE_USER: [1]}}
    assert module_rules(root, {RULES: old}, test_map)(RULES) == (
        None,
        None,
        f"{RULES} {used_at_import(RULE_USER, 'Rule')}",
    )
    root = checkout(tmp_path / "unread", {RULES: new, RULE_USER: user})
    rules = module_rules(root, {RULES: old}, test_map, sources=lambda: None)
    assert rules(RULES) == (
        None,
        None,
        f"{RULES}: cannot scan which files use Rule of {RULES}",
    )
    # Built only in a function body: the constant's own rule applies.
    root = checkout(
        tmp_path / "idle",
        {RULES: new, RULE_USER: IMPORT_RULE + "\n\ndef build():\n    return Rule()\n"},
    )
    numbers, _, entry = module_rules(root, {RULES: old}, test_map)(RULES)
    assert numbers == {0} and entry["names"] == ["LIMIT"]


def test_decisions_run_the_whole_group_for_a_class_another_file_builds(tmp_path):
    """decide_shadow wires the cross-module check into the applied (strict)
    and every shadow decision, over the checkout (#3031)."""
    text = RULES_TEXT
    user = "src/parishkit/stewardship/accounts/rule_forms.py"
    built = "from parishkit.stewardship.forms import Rule\n\nDEFAULT = Rule()\n"
    root, mapped, base = pull_request(
        tmp_path,
        {},
        {FORMS: RULE_INIT},
        {FORMS: text, user: built},
    )
    row = {**run(7), "headSha": mapped}
    tools = RepoTools([row], maps={"7": MAP})
    strict, refined, _, own, _ = qs.decide_shadow(
        root, tmp_path / "maps", 14, tools, own=True
    )
    for decision in (strict, refined, own["strict"], own["refined"], own["module"]):
        assert decision[0] is None
        assert decision[1].endswith(f"{FORMS} {used_at_import(user, 'Rule')}")
    # Built only in a function body, the change stays narrow.
    idle = built.replace("DEFAULT = Rule()", "def f():\n    return Rule()")
    root, mapped, base = pull_request(
        tmp_path / "idle", {}, {FORMS: RULE_INIT}, {FORMS: text, user: idle}
    )
    row = {**run(7), "headSha": mapped}
    strict = qs.decide(
        root, tmp_path / "maps-idle", 14, RepoTools([row], maps={"7": MAP})
    )
    assert strict[0] is not None and strict[0]["tests"] == [TESTS[0]]


def test_decisions_run_the_whole_group_for_code_another_file_runs_once(tmp_path):
    """decide_shadow wires the once-per-process check into every decision,
    the applied own-diff template-aware one included: a changed function
    another file's cached function calls runs the whole group (#2844 break
    07; review A, mutant MH). Called from an ordinary function, the
    change stays narrow."""
    user = "src/parishkit/stewardship/accounts/form_cache.py"
    cached = (
        "from functools import cache\n\n"
        "from parishkit.stewardship.forms import f\n\n\n"
        "@cache\ndef c():\n    return f()\n"
    )
    changed = FORMS_TEXT.replace("return 1", "return 2")

    def decisions(where, text):
        """Every decision for a pull request changing f's body."""
        root, mapped, _ = pull_request(
            where, {}, {FORMS: changed}, {FORMS: FORMS_TEXT, user: text}
        )
        row = {**run(7), "headSha": mapped}
        tools = RepoTools([row], maps={"7": MAP})
        strict, refined, _, own, _ = qs.decide_shadow(
            root, where / "maps", 14, tools, own=True
        )
        return strict, refined, own

    strict, refined, own = decisions(tmp_path / "cached", cached)
    reason = f"{FORMS} changes f, which cached c in {user} reaches {ONCE_PER_PROCESS}"
    mine = (own[key] for key in ("strict", "refined", "template", "module"))
    for decision in (strict, refined, *mine):
        assert decision[0] is None
        assert decision[1].endswith(reason), decision[1]
    idle = cached.replace("@cache\n", "")
    _, _, own = decisions(tmp_path / "idle", idle)
    assert own["template"][0] is not None
    assert own["template"][0]["tests"] == [TESTS[0]]


def test_real_classes_other_files_build_at_import():
    """On the real tree, the issue's three examples run the whole group
    through the cross-module check and only through it (#3031):
    content_forms.py's class body builds RuleField, campaign_forms.py's
    TimezoneField, and parishsoft_source.py's module level a RetryPolicy."""
    cases = [
        (
            "src/parishkit/stewardship/web/field_rules.py",
            '        """Build the text field, then give it the rule\'s '
            'attributes."""\n',
            "RuleField.__init__",
            "src/parishkit/stewardship/accounts/content_forms.py",
        ),
        (
            "src/parishkit/stewardship/accounts/timezone_field.py",
            "        super().__init__(choices=canonical_choices, **kwargs)\n",
            "TimezoneField.__init__",
            "src/parishkit/stewardship/accounts/campaign_forms.py",
        ),
        (
            "src/parishkit/retry.py",
            '            raise ValueError("attempts must be at least 1")\n',
            "RetryPolicy.__post_init__",
            "src/parishkit/parishsoft_source.py",
        ),
    ]
    texts = {
        item.relative_to(ROOT).as_posix(): item.read_text()
        for item in qs._graph_files(ROOT)
    }
    scan = qs.CheckoutScan(ROOT, lambda: texts)
    for path, line, name, user in cases:
        text = (ROOT / path).read_text()
        assert text.count(line) == 1
        new = text.replace(line, line + line.replace(line.strip(), "pass"))
        assert qs.global_change(text, new) is None
        why = cross_module(ROOT, path, text, new)
        assert why.startswith(f"changes {name}, which src/") and why.endswith(
            "can run at import (as " + name.partition(".")[0] + ")"
        )
        # The issue's user reads the class at import itself.
        local = qs.local_names(
            scan.references(user), qs.module_name(path), name.partition(".")[0]
        )
        assert local & scan.summary(user)["calls"]
