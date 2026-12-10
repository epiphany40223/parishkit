"""Keep specification headings, work packages, and scenario ownership in sync."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from parishkit.config import load_yaml_config

ROOT = Path(__file__).resolve().parents[2]
SPECS = ROOT / "docs/specs/stewardship"
PLANS = ROOT / "docs/plans/stewardship"
# A file Stewardship's whole-suite run collects: pytest's default
# python_files patterns under tests/, outside Sync's tree (which its own run
# collects) and outside any node_modules.
COLLECTED_FILE = re.compile(r"tests/(?:[^/]+/)*(?:test_[^/]*|[^/]*_test)\.py")


def collect_test_nodes(root, paths=("tests",)):
    """Resolve exact pytest IDs without executing tests or inheriting selections.

    ``paths`` are what pytest collects, relative to ``root``: the whole
    ``tests`` tree by default, or only some test files (#2732).
    """
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PYTEST_", "COVERAGE_", "COV_CORE_"))
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *paths,
            "--collect-only",
            "--collection-manifest",
            "-q",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
        ],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    prefix = "PARISHKIT_TEST_NODEIDS="
    manifests = [
        json.loads(line[len(prefix) :])
        for line in result.stdout.splitlines()
        if line.startswith(prefix)
    ]
    assert len(manifests) == 1 and manifests[0], "Missing test collection evidence"
    assert isinstance(manifests[0], list)
    assert all(isinstance(node, str) for node in manifests[0])
    return set(manifests[0])


def referenced_test_files(nodes):
    """The existing test files that hold ``nodes``, for ``collect_test_nodes``.

    Collecting only these files proves what collecting the whole suite would
    (#2732): node IDs are relative to the rootdir, and the same conftests
    load. Pytest collects any file named on its command line, though, so a
    path the whole-suite run would not collect (see COLLECTED_FILE), or a
    file that does not exist, is left out, and its nodes stay uncollected.
    """
    return sorted(
        path
        for path in {node.split("::", 1)[0] for node in nodes}
        if COLLECTED_FILE.fullmatch(path)
        and not path.startswith("tests/sync/")
        and "node_modules" not in path.split("/")
        and (ROOT / path).is_file()
    )


def checkable_here(nodes, gate):
    """The ``nodes`` this process may collect under the container-only
    ``gate`` (PS-R-018, #2890).

    Outside a test container the gate refuses a container-only file named
    on the command line, so a scenario reference into one would break this
    check (and release.sh's docs checks) on a developer's machine. Such
    references are checked only where the gate is lifted, as in CI.
    """
    if gate.isolated():
        return set(nodes)
    return {
        node
        for node in nodes
        if not gate.container_only_file(ROOT / node.split("::", 1)[0])
    }


def test_references_into_container_only_files_wait_for_the_container(request):
    """A reference into a listed file is left to the container, where it is
    checked like any other; a missing file is never container-only."""
    gate_class = type(request.config.pluginmanager.get_plugin("container_only"))
    # A real, unmarked file stands in for a listed one.
    listed = "tests/test_import_boundary.py"
    nodes = {
        f"{listed}::test_one",
        "tests/stewardship/test_traceability.py::test_two",
        "tests/stewardship/test_no_such_file.py::test_gone",
    }
    for platform, environ, kept in (
        ("darwin", {}, False),
        ("darwin", {"PARISHKIT_CONTAINER_TESTS": "1"}, False),
        ("linux", {}, False),
        ("linux", {"PARISHKIT_CONTAINER_TESTS": "1"}, True),
    ):
        gate = gate_class(platform, environ, files=[ROOT / listed])
        expected = nodes if kept else nodes - {f"{listed}::test_one"}
        assert checkable_here(nodes, gate) == expected, (platform, environ)


def test_references_use_exact_collected_parameter_and_class_ids(tmp_path):
    """Fixtures, nested closures, and stale parameter IDs cannot satisfy a ref."""
    tests = tmp_path / "tests"
    tests.mkdir()
    shutil.copyfile(ROOT / "tests/conftest.py", tests / "conftest.py")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tests / "test_sample.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', ['one', 'two'])\n"
        "def test_top(value):\n"
        "    def test_renamed():\n"
        "        pass\n"
        "    raise AssertionError('collection must not execute tests')\n"
        "@pytest.fixture\n"
        "def test_fixture():\n"
        "    pass\n"
        "class TestGroup:\n"
        "    def test_method(self):\n"
        "        raise AssertionError('collection must not execute tests')\n"
    )
    expected = {
        "tests/test_sample.py::test_top[one]",
        "tests/test_sample.py::test_top[two]",
        "tests/test_sample.py::TestGroup::test_method",
    }
    assert collect_test_nodes(tmp_path) == expected
    # Naming the file gives the same IDs as collecting the tree (#2732).
    assert collect_test_nodes(tmp_path, ["tests/test_sample.py"]) == expected


def test_collection_honours_the_container_only_gate(tmp_path, monkeypatch):
    """PS-R-018: outside a test container this check's collect-only run
    leaves a container_only file out before import, and refuses it named.
    The synthetic marked file fails on import, so a pass proves it was
    never imported."""
    monkeypatch.delenv("PARISHKIT_CONTAINER_TESTS", raising=False)
    tests = tmp_path / "tests"
    tests.mkdir()
    shutil.copyfile(ROOT / "tests/conftest.py", tests / "conftest.py")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tests / "test_plain.py").write_text("def test_plain():\n    pass\n")
    (tests / "test_isolated.py").write_text(
        "import pytest\n"
        "pytestmark = pytest.mark.container_only\n"
        "raise AssertionError('a container_only file was imported')\n"
        "def test_isolated():\n"
        "    pass\n"
    )
    assert collect_test_nodes(tmp_path) == {"tests/test_plain.py::test_plain"}
    with pytest.raises(subprocess.CalledProcessError) as refused:
        collect_test_nodes(tmp_path, ["tests/test_isolated.py"])
    assert refused.value.returncode == 4
    assert "test_isolated.py is container_only" in refused.value.stderr


def test_only_files_the_whole_suite_collects_are_named():
    """Pytest collects any file named on its command line, so a reference to
    a helper module, Sync's tree or a missing file is never collected alone
    and stays an uncollected reference (#2732)."""
    real = "tests/stewardship/test_traceability.py"
    assert referenced_test_files(
        [
            f"{real}::test_only_files_the_whole_suite_collects_are_named",
            f"{real}::test_references_use_exact_collected_parameter_and_class_ids",
            "tests/stewardship/source_scope.py::test_helper",
            "tests/sync/test_appearance.py::test_page",
            "tests/stewardship/test_no_such_file.py::test_gone",
        ]
    ) == [real]


def specification_headings(path):
    """Extract section headings outside fenced examples, retaining nested scope."""
    headings = []
    fence = None
    for line in path.read_text().splitlines():
        if line.startswith(("```", "~~~")):
            marker = line[:3]
            fence = None if fence == marker else marker if fence is None else fence
        elif fence is None and re.match(r"^#{2,6} ", line):
            headings.append(line.split(" ", 1)[1])
    return headings


def test_every_spec_section_package_and_scenario_has_an_owner(request):
    """New requirements cannot silently bypass the maintained acceptance map."""
    manifest = load_yaml_config(
        ROOT / "docs/development/stewardship-acceptance.yaml",
        required=True,
        reject_duplicate_keys=True,
    )
    assert manifest["schema_version"] == 1
    packages = set()
    for plan in PLANS.glob("*.md"):
        packages.update(
            re.findall(r"^### ([A-Z]+-\d{2}):", plan.read_text(), re.MULTILINE)
        )
    assert len(packages) == 74
    specs = {
        path.relative_to(SPECS).as_posix(): path for path in SPECS.rglob("spec.md")
    }
    assert set(manifest["sections"]) == specs.keys()
    owned = set()
    for name, path in specs.items():
        headings = specification_headings(path)
        assert len(headings) == len(set(headings)), (
            "disambiguate duplicate section titles"
        )
        mappings = manifest["sections"][name]
        assert mappings.keys() == set(headings), name
        for owners in mappings.values():
            assert owners and len(owners) == len(set(owners))
            assert set(owners) <= packages
            owned.update(owners)
    assert owned == packages
    operations = (SPECS / "operations/spec.md").read_text()
    scenarios = operations.split("## Acceptance scenarios\n", 1)[1].split("\n## ", 1)[0]
    numbers = {
        int(value) for value in re.findall(r"^(\d+)\. ", scenarios, re.MULTILINE)
    }
    assert manifest["scenarios"].keys() == numbers
    referenced_nodes = set()
    for scenario in manifest["scenarios"].values():
        assert scenario["owners"] and set(scenario["owners"]) <= packages
        assert scenario["status"] in {"planned", "partial", "complete"}
        tests = scenario["tests"]
        assert isinstance(tests, list) and len(tests) == len(set(tests))
        assert bool(tests) == (scenario["status"] != "planned")
        assert all(isinstance(node, str) for node in tests)
        referenced_nodes.update(tests)
    referenced_nodes = checkable_here(
        referenced_nodes, request.config.pluginmanager.get_plugin("container_only")
    )
    if referenced_nodes:
        # Only the referenced files: the whole suite took about 50 s (#2732).
        files = referenced_test_files(referenced_nodes)
        missing = referenced_nodes - (
            collect_test_nodes(ROOT, files) if files else set()
        )
        assert not missing, f"Uncollected scenario test references: {sorted(missing)}"
