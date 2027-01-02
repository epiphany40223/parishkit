"""The per-product CI classifier keeps Stewardship's decisions exactly (#2207).

tools/ci/affected.py wraps parishkit.stewardship.quality_paths. These tests
replay every pinned quality_paths case through the wrapper, with and without
Sync paths mixed in, and pin the Sync-only, shared-only and documentation
decisions, the stdlib-only predicate release evidence loads (#2208), and the
workflow steps that read the outputs.
"""

import ast
import copy
import functools
import importlib.util
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import types
from pathlib import Path

import pytest
import yaml

# pytest imports tests/stewardship/test_quality_paths.py under this name, so
# this reuses its module (and its one browser-closure computation).
from stewardship import test_quality_paths as pinned

from parishkit.stewardship import quality_paths as paths
from parishkit.stewardship.quality_sharding import ALL_ENGINES_LABEL

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
AFFECTED = ROOT / "tools" / "ci" / "affected.py"
SPEC = importlib.util.spec_from_file_location("ci_affected", AFFECTED)
affected = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(affected)
# Plans sync-browser-engine's jobs (#3334).
SYNC_BROWSER = ROOT / "tools" / "ci" / "sync_browser.py"

# Every (changed, expected) case test_quality_paths.test_classify pins,
# read from its live parametrization so a new pin is replayed here too.
PINNED = next(
    mark.args[1]
    for mark in pinned.test_classify.pytestmark
    if mark.name == "parametrize"
)
SYNC_PATHS = ["src/parishkit/sync/views.py", "tests/sync/test_views.py"]
SKIP_STEWARDSHIP = {
    **pinned.NONE,
    "stewardship": False,
    "baseline": False,
    "statements": False,
}
SYNC_OUTPUTS = ("sync", "sync_browser", "sync_image")


def stewardship_groups(changed, root):
    """quality_paths' classification as test_classify pins it."""
    return paths.classify(
        changed, pinned.REACHABLE, pinned.inputs(), database=pinned.DATABASE
    )


def stewardship_part(decision):
    """The Stewardship groups of a decision."""
    return {group: decision[group] for group in paths.GROUPS}


def once_for_the_checkout(compute, checkout=None):
    """``compute(root)``, run once per process for ROOT.

    ``checkout``, when given, returns ROOT's result from a cache of its own.
    Any other root, such as a test's synthetic tmp_path tree that it edits
    between calls, still gets a fresh computation every time. Every case gets
    ROOT's one result, so it must be of a type none can change: the code under
    test uses ``|=`` on it, which would add to a plain set in place.
    """
    checkout = checkout or functools.cache(lambda: compute(ROOT))

    def scan(root):
        """``compute``'s result, shared for ROOT."""
        if root != ROOT:
            return compute(root)
        result = checkout()
        assert result is None or isinstance(
            result, frozenset | types.MappingProxyType
        ), f"a shared scan returned a {type(result).__name__}, which a case can change"
        return result

    return scan


# What a decision reads from the whole checkout: each takes from a third of a
# second to several seconds, which nearly every case paid again (#2785,
# #3864). Built here from the unpatched functions, before any fixture
# replaces them. once_for_the_checkout checks that no case can change what
# another gets. test_quality_paths computes the browser and database closures
# once for its own tests, so a process that runs both files shares them.
CHECKOUT_SCANS = (
    (affected, "sync_modules", once_for_the_checkout(affected.sync_modules)),
    (
        affected,
        "sync_browser_modules",
        once_for_the_checkout(affected.sync_browser_modules),
    ),
    (
        paths,
        "browser_modules",
        once_for_the_checkout(pinned.REAL_BROWSER_MODULES, pinned.reachable),
    ),
    (
        paths,
        "database_modules",
        once_for_the_checkout(pinned.REAL_DATABASE_MODULES, pinned.database),
    ),
    (paths, "compose_inputs", once_for_the_checkout(paths.compose_inputs)),
)


@pytest.fixture(autouse=True)
def checkout_scanned_once(monkeypatch):
    """Scan the checkout once for every case rather than in each.

    Nothing here edits the checkout, so one computation by the real function
    stands for them all, whatever the order of the cases.
    """
    for module, name, scan in CHECKOUT_SCANS:
        monkeypatch.setattr(module, name, scan)


def test_a_shared_scan_must_not_be_changeable():
    """A scan that starts to return a plain set fails where it is shared,
    rather than leaking one case's deleted paths into the next (#3864)."""
    for fixed in (None, frozenset({"a"}), types.MappingProxyType({"a": 1})):
        assert once_for_the_checkout(lambda root, found=fixed: found)(ROOT) is fixed
    changeable = once_for_the_checkout(lambda root: {"a"})
    with pytest.raises(AssertionError, match="returned a set"):
        changeable(ROOT)
    # Another root's result is fresh at every call, so it may be anything.
    assert changeable(ROOT / "elsewhere") == {"a"}


@pytest.mark.parametrize("changed,expected", PINNED)
def test_every_pinned_stewardship_decision_is_unchanged(changed, expected):
    """A change with no Sync path gets exactly quality_paths' groups."""
    decision = affected.decide_paths(changed, ROOT, stewardship_groups)
    assert stewardship_part(decision) == expected


@pytest.mark.parametrize("changed,expected", [c for c in PINNED if any(c[0])])
def test_sync_paths_never_change_a_stewardship_decision(changed, expected):
    """Adding Sync paths to a change leaves its Stewardship groups alone."""
    decision = affected.decide_paths([*changed, *SYNC_PATHS], ROOT, stewardship_groups)
    assert stewardship_part(decision) == expected
    assert decision["stewardship"] is True
    assert decision["sync"] is True


@pytest.mark.parametrize("changed,expected", PINNED)
def test_the_real_wrapper_matches_quality_paths(changed, expected):
    """With the real classifier and checkout, the wrapper adds nothing."""
    decision = affected.decide_paths(changed, ROOT)
    assert stewardship_part(decision) == paths.decide_paths(changed, ROOT)


def test_stewardship_output_names_quality_paths_groups():
    """The wrapper's copy of the group names matches quality_paths."""
    assert affected.GROUPS == paths.GROUPS
    assert (
        *paths.GROUPS,
        "stewardship",
        *SYNC_OUTPUTS,
        "baseline",
        "statements",
    ) == affected.OUTPUTS


@pytest.mark.parametrize(
    "path,kind",
    [
        ("src/parishkit/sync/__init__.py", "sync"),
        ("src/parishkit/sync/templates/sync/a.html", "sync"),
        ("tests/sync/test_smoke.py", "sync"),
        # Sync's image and the locks only it installs (#2209).
        ("deploy/sync/Dockerfile", "sync"),
        ("deploy/sync/caddy-image", "sync"),
        ("requirements/sync.txt", "sync"),
        ("requirements/sync-build.in", "sync"),
        ("requirements/sync-build.txt", "sync"),
        ("src/parishkit/stewardship/cli.py", "stewardship"),
        ("tests/stewardship/test_build.py", "stewardship"),
        ("deploy/stewardship/Dockerfile", "stewardship"),
        # Stewardship's image policy, at the root (#3334); no other root file.
        (".dockerignore", "stewardship"),
        (".gitignore", "infrastructure"),
        ("deploy/sync/Dockerfile.dockerignore", "sync"),
        ("docs/specs/stewardship/spec.md", "stewardship"),
        ("docs/plans/stewardship/overall.md", "stewardship"),
        ("docs/guides/stewardship-test-efficiency.md", "stewardship"),
        # Both products' browser jobs install it (#2458, #2463).
        ("requirements/browser.in", "infrastructure"),
        ("requirements/browser.txt", "infrastructure"),
        ("scripts/pk-stewardship/pk-stewardship", "stewardship"),
        ("tools/stewardship-ops/release_evidence.py", "stewardship"),
        ("src/parishkit/config.py", "shared"),
        ("src/parishkit/google/groups.py", "shared"),
        ("src/parishkit/ui/apps.py", "shared"),
        ("src/parishkit/ui/static/parishkit/parishkit.css", "shared"),
        ("tests/conftest.py", "shared"),
        ("tests/test_config.py", "shared"),
        # Everything else is infrastructure, which both products follow.
        ("tests/fixtures/a.json", "infrastructure"),
        (".github/workflows/ci.yml", "infrastructure"),
        ("tools/ci/affected.py", "infrastructure"),
        ("tools/ci/commitlint/commitlint.config.mjs", "infrastructure"),
        ("pyproject.toml", "infrastructure"),
        ("requirements.txt", "infrastructure"),
        ("requirements/stewardship.txt", "infrastructure"),
        ("requirements/dev.txt", "infrastructure"),
        ("requirements/stewardship-build.txt", "infrastructure"),
        # Sync's own documentation too (release evidence reads product_of);
        # only decide_paths narrows it out of Stewardship's steps (#2860).
        ("docs/specs/sync/spec.md", "infrastructure"),
        ("docs/guides/a.md", "infrastructure"),
        ("CLAUDE.md", "infrastructure"),
        ("newdir/module.py", "infrastructure"),
        # A name that merely starts like a product package is not one.
        ("src/parishkit/sync_ps_to_cc.py", "shared"),
        ("src/parishkit/synchronize.py", "shared"),
        ("deploy/synchronize/a", "infrastructure"),
        ("requirements/sync-other.txt", "infrastructure"),
        # Statements (#3413): its package, tests, spec and workflow, but not
        # its lock, which is packaging like the others'.
        ("src/parishkit/statements/pdf.py", "statements"),
        ("tests/statements/test_pdf.py", "statements"),
        ("docs/specs/statements/spec.md", "statements"),
        (".github/workflows/statements.yml", "statements"),
        ("requirements/statements.txt", "statements"),
        ("requirements/statements.in", "statements"),
        ("src/parishkit/statementsx.py", "shared"),
    ],
)
def test_product_of(path, kind):
    """Each path belongs to exactly one product, shared code or
    infrastructure, and only another product's paths cannot affect one."""
    assert affected.product_of(path) == kind
    for product in affected.PRODUCTS:
        own = (product, "shared", "infrastructure")
        assert affected.affects(product, path) is (kind in own)


def test_statements_paths_run_no_job_of_either_other_product():
    """Statements' own workflow tests and builds it (#3413), so a change to
    its paths alone selects nothing here but validate's shared tests of its
    files: ci.yml runs only those and the jobs every pull request runs
    (decide, validate's lint, commits)."""
    changed = [
        "src/parishkit/statements/__init__.py",
        "src/parishkit/statements/pdf.py",
        "tests/statements/test_pdf.py",
        "docs/specs/statements/spec.md",
        ".github/workflows/statements.yml",
        "requirements/statements.txt",
    ]
    assert affected.decide_paths(changed, ROOT) == {
        **dict.fromkeys(affected.OUTPUTS, False),
        "statements": True,
    }
    assert affected.PRODUCT_OUTPUTS["statements"] == ("statements",)
    # A one-product dispatch for it turns every other product's jobs off.
    everything = dict.fromkeys(affected.OUTPUTS, True)
    assert affected.for_product(everything, "statements") == {
        **dict.fromkeys(affected.OUTPUTS, False),
        "statements": True,
    }


@pytest.mark.parametrize(
    "changed",
    [
        ["src/parishkit/config.py"],
        ["tests/sync/test_views.py"],
        ["docs/specs/intro/spec.md"],
    ],
)
def test_only_statements_paths_run_its_shared_tests(changed):
    """Other paths that need them run the Stewardship steps, whose suite
    holds them (ci.yml's "Shared tests that read Statements' files")."""
    assert affected.decide_paths(changed, ROOT)["statements"] is False


def test_validate_runs_the_shared_tests_of_statements_files_when_needed():
    """Exactly when no Stewardship step runs them, and every test that reads
    Statements' files among them."""
    validate = workflow_jobs()["validate"]
    (step,) = [
        step
        for step in validate["steps"]
        if step.get("name") == "Shared tests that read Statements' files"
    ]
    assert step["if"] == (
        "${{ needs.decide.outputs.statements != 'false' && "
        "needs.decide.outputs.stewardship == 'false' }}"
    )
    assert set(STATEMENTS_SHARED_TESTS) <= set(step_files(step))


def step_files(step):
    """The test files a validate pytest step names, its options left out."""
    words = shlex.split(step["run"].replace("\\\n", " "))
    assert words[:3] == ["python", "-m", "pytest"]
    return [word for word in words[3:] if not word.startswith("-")]


# Statements' release files, and the manifest its release pull request
# changes beside them (affected.statements_release).
STATEMENTS_RELEASE_NAMES = (
    ".release-please-manifest.json",
    "src/parishkit/statements/version.py",
    "docs/changelog/statements.md",
)


def test_validate_runs_every_test_that_reads_a_statements_release_file():
    """Statements' release pull request alone runs none of the Stewardship
    steps (#3413), so every test that reads its files runs in validate's
    Statements step. A new reader fails here until it is added there, or to
    NAMES_ONLY with its reason."""
    readers = release_readers(
        versions={"parishkit.statements.version"}, named=STATEMENTS_RELEASE_NAMES
    )
    assert "tests/test_release_please.py" in readers
    step = validate_steps()["Shared tests that read Statements' files"]
    assert readers - set(NAMES_ONLY) <= set(step_files(step))


# The shared tests that read Statements' files: its package and tests, its
# workflow, and its Release Please setup and release files.
STATEMENTS_SHARED_TESTS = (
    "tests/test_import_boundary.py",
    "tests/test_child_start.py",
    "tests/test_container_only.py",
    "tests/test_ci_fetch_again.py",
    "tests/test_release_please.py",
)


def test_affects_refuses_an_unknown_product():
    """A typo in a product name must not read as "cannot affect"."""
    with pytest.raises(ValueError):
        affected.affects("stewardshp", "src/parishkit/sync/a.py")


def test_the_predicate_needs_only_the_standard_library():
    """release_evidence.py loads the file by path under a bare runner Python.

    ``-I -S`` drops site-packages, so PyYAML and parishkit are unavailable;
    loading the module and calling the predicate must still work.
    """
    code = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('a', {str(AFFECTED)!r})\n"
        "m = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(m)\n"
        "assert not {'yaml', 'parishkit'} & set(sys.modules)\n"
        "print(m.affects('stewardship', 'src/parishkit/sync/a.py'),"
        " m.affects('sync', 'src/parishkit/sync/a.py'),"
        " m.product_of('tests/sync/test_a.py'))\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["False", "True", "sync"]


def test_a_sync_only_change_runs_only_sync():
    """No Stewardship group or validate step runs for Sync's own paths."""
    decision = affected.decide_paths(SYNC_PATHS, ROOT)
    assert decision == {**SKIP_STEWARDSHIP, **dict.fromkeys(SYNC_OUTPUTS, True)}


def test_syncs_own_documentation_skips_stewardship():
    """Sync's specs, plans and guides run no Stewardship validate step or
    group (#2860): with Sync's host tooling, as in PR #2859, nothing of
    Stewardship's runs. Its prototypes run Sync's tests, which collect
    tests/test_prototypes.py, the one Stewardship-run test that reads them.
    product_of and affects, which release evidence reads, are unchanged."""
    for path in (
        "docs/specs/sync/spec.md",
        "docs/plans/sync/a.md",
        "docs/guides/sync-release.md",
        "docs/specs/sync/ui/prototypes/signin.html",
    ):
        assert not affected.stewardship_needs(path), path
        assert affected.affects("stewardship", path), path
    # Shared documentation, and names that merely start like Sync's, still
    # run Stewardship's steps.
    for path in (
        "docs/specs/ui-conventions/spec.md",
        "docs/specs/synchronize/spec.md",
        "docs/guides/synchronize.md",
        "docs/specs/sync.md",
    ):
        assert affected.stewardship_needs(path), path
    mixed = affected.decide_paths(["docs/specs/sync/spec.md", "docs/guides/a.md"], ROOT)
    assert mixed["stewardship"] is True
    host = [
        "src/parishkit/sync/host/paths.py",
        "tests/sync/host/test_structure.py",
        "docs/specs/sync/deployment/spec.md",
        "docs/specs/sync/deployment/tasks.md",
        "docs/specs/sync/host-tooling/spec.md",
    ]
    # The host package builds the image's host command (#2225 task 6.1).
    decision = affected.decide_paths(host, ROOT)
    assert decision == {
        **SKIP_STEWARDSHIP,
        "sync": True,
        "sync_browser": False,
        "sync_image": True,
    }
    docs = ["docs/specs/sync/spec.md", "docs/guides/sync-release.md"]
    assert affected.decide_paths(docs, ROOT) == {
        **SKIP_STEWARDSHIP,
        **dict.fromkeys(SYNC_OUTPUTS, False),
        "statements": False,
    }
    prototype = ["docs/specs/sync/ui/prototypes/signin.html"]
    assert affected.decide_paths(prototype, ROOT) == {
        **SKIP_STEWARDSHIP,
        "sync": True,
        "sync_browser": False,
        "sync_image": False,
    }


def test_the_shared_host_tests_run_both_products_tests():
    """The shared host modules' tests (tests/hosttools, #3521) are shared
    code's, and both products' runs collect them (tests/conftest.py,
    #3526), so they run Sync's tests and Stewardship's validate steps, but
    neither image: nothing in either image runs them. The shared host
    package itself runs both products' jobs too, and Sync's image, whose
    host command it builds. No database or browser test loads host
    tooling (quality_paths' host tooling rule), so neither runs Stewardship's
    heavy groups but compose-core, which builds its image from src/."""
    tests = ["tests/hosttools/test_durable.py", "tests/hosttools/guard.py"]
    for path in tests:
        assert affected.product_of(path) == "shared", path
        assert affected.affects("stewardship", path), path
        assert affected.stewardship_needs(path), path
    assert affected.decide_paths(tests, ROOT) == {
        **pinned.NONE,
        "stewardship": True,
        "baseline": True,
        "statements": False,
        "sync": True,
        "sync_browser": False,
        "sync_image": False,
    }
    source = ["src/parishkit/hosttools/durable.py"]
    assert affected.stewardship_needs(source[0])
    decision = affected.decide_paths(source, ROOT)
    assert decision["stewardship"] and decision["sync"] and decision["sync_image"]
    assert not decision["sync_browser"]
    assert stewardship_part(decision) == {**pinned.NONE, "compose": True}


def test_stewardships_host_tooling_runs_only_validate_and_compose_for_src():
    """Stewardship's host package and its tests (#3526) are Stewardship's
    alone, and no database or browser test loads them: validate, and
    compose-core for the source the image is built from."""
    for path, compose in (
        ("tests/stewardship/host/test_update.py", False),
        ("src/parishkit/stewardship/host/update.py", True),
    ):
        decision = affected.decide_paths([path], ROOT)
        assert decision["stewardship"] and decision["baseline"], path
        assert not any(decision[name] for name in SYNC_OUTPUTS), path
        assert stewardship_part(decision) == {**pinned.NONE, "compose": compose}


def test_a_shared_host_module_nothing_imports_still_runs_syncs_tests(tmp_path):
    """Sync's run holds the whole shared host package to its rules
    (standard library only, the structural tests), reading the directory
    rather than following imports, so a module of it that nothing imports
    yet runs Sync's tests as when it was Sync's own (#3521). Other shared
    Python outside Sync's closure still does not."""
    files = {
        "src/parishkit/__init__.py": "",
        "src/parishkit/other.py": "",
        "src/parishkit/sync/__init__.py": "",
        "src/parishkit/sync/host/__init__.py": "",
        "src/parishkit/sync/host/tool.py": "from parishkit.hosttools import used\n",
        "src/parishkit/hosttools/__init__.py": "",
        "src/parishkit/hosttools/used.py": "",
        "src/parishkit/hosttools/unused.py": "import yaml\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    closure = affected.sync_modules(tmp_path)
    assert "src/parishkit/hosttools/used.py" in closure
    assert "src/parishkit/hosttools/unused.py" not in closure
    for path in ("src/parishkit/hosttools/unused.py", "src/parishkit/hosttools/x.py"):
        decision = affected.decide_paths([path], tmp_path, no_stewardship_groups)
        assert decision["sync"], path
    decision = affected.decide_paths(
        ["src/parishkit/other.py"], tmp_path, no_stewardship_groups
    )
    assert not decision["sync"]


def test_only_test_prototypes_reads_syncs_documentation_outside_sync():
    """No Python file outside Sync's own trees names a path under Sync's
    documentation (affected.SYNC_DOCS) but tests/test_prototypes.py, which
    Sync's run collects too, and the classifier and this test, which name
    them to classify them (#2860). So skipping Stewardship's steps for those
    paths skips no Stewardship test that names them. A new one fails here:
    Sync's run must collect it too, or SYNC_DOCS must shrink. A reader that
    builds its path another way (an f-string, a variable) is not seen; see
    the next test for readers that start from a docs/ root."""
    assert affected.SYNC_DOCS == (
        "docs/specs/sync/*",
        "docs/plans/sync/*",
        "docs/guides/sync-*",
    )
    readers, _ = docs_namers()
    assert sorted(readers) == [
        "tests/test_ci_affected.py",
        "tests/test_prototypes.py",
        "tools/ci/affected.py",
    ]
    assert "tests/test_prototypes.py" in affected.sync_modules(ROOT)


# Every Python file outside Sync's trees that names a docs/ root itself (a
# string that is exactly "docs", "docs/specs", "docs/plans" or "docs/guides",
# with or without a trailing "/"), where a reader that walks the tree, such
# as a repository-wide link check, would start, and why none reads Sync's
# documentation (#2860). A new file fails the next test until it is
# reviewed and listed here.
DOCS_ROOT_NAMERS = {
    # Hashes docs/ to bind CI evidence to a tree, not for any test's check.
    "src/parishkit/stewardship/quality_sharding.py": "tree_digest",
    # Each builds a path to a Stewardship guide or spec from pieces.
    "tests/stewardship/database/test_mail_send_report_postgresql.py": "guide",
    "tests/stewardship/host/test_check_host.py": "guide",
    "tests/stewardship/test_local_branch_inventory.py": "spec",
    "tests/stewardship/test_local_script.py": "guide and spec",
    "tests/stewardship/test_ops_scripts.py": "guides; temporary trees",
    "tests/stewardship/test_upgrade_script.py": "guide",
    # A workflow step's id and a run's name, not paths.
    "tests/stewardship/test_build.py": "step id",
    # Path names to classify, and temporary trees.
    "tests/stewardship/test_quality_paths.py": "top-level entries",
    "tests/stewardship/test_release_evidence.py": "temporary trees",
    "tools/ci/affected.py": "classifier",
    "tools/stewardship-ops/release_evidence.py": "classifier",
    # Checks that a manual prerequisite's guide is one named file under
    # docs/ (#3517); it walks nothing.
    "tools/ci/release_record.py": "guide path",
    # Links docs/ beside a copy of that tool, as release.sh copies it.
    "tests/stewardship/test_release_record.py": "the files of release.sh",
    # Reads Sync's prototypes; Sync's run collects it too.
    "tests/test_prototypes.py": "prototypes",
}
DOCS_ROOTS = {"docs", "docs/specs", "docs/plans", "docs/guides"}


def test_every_file_naming_a_docs_root_is_reviewed():
    """A Python file outside Sync's trees that starts a path at a docs/ root
    could walk into Sync's documentation, which runs no Stewardship step
    (#2860), so each is reviewed in DOCS_ROOT_NAMERS. Only a new file is
    caught; a listed one is trusted."""
    _, namers = docs_namers()
    assert namers - {"tests/test_ci_affected.py"} == set(DOCS_ROOT_NAMERS)


@functools.cache
def docs_namers():
    """One scan of non_sync_python, for the two tests above: the files that
    name a path under Sync's documentation (SYNC_DOCS_NAME), and those that
    name a docs/ root (DOCS_ROOTS)."""
    readers, namers = set(), set()
    for relative, path in non_sync_python():
        text = path.read_text(encoding="utf-8")
        if not may_name_docs(text):
            continue
        values = strings(text)
        if SYNC_DOCS_NAME.search(joined(values)):
            readers.add(relative)
        if any(value.strip("/") in DOCS_ROOTS for value in values):
            namers.add(relative)
    return frozenset(readers), frozenset(namers)


def may_name_docs(text):
    """Whether a file's text holds the words either check above looks for.

    Parsing every file took most of the scan's time (#3864), and one without
    these words has no string either check would match. Only a word itself
    written in pieces ("do" "cs") or with escapes would be missed.
    """
    return "docs" in text or (
        "sync" in text and any(word in text for word in ("specs", "plans", "guides"))
    )


def non_sync_python():
    """Yield (relative, path) for each Python file of the checkout's code,
    tests, tools and scripts outside Sync's own trees."""
    for tree in ("src", "tests", "tools", "scripts"):
        for path in sorted((ROOT / tree).rglob("*.py")):
            relative = path.relative_to(ROOT).as_posix()
            if (
                "node_modules" not in path.parts
                and affected.product_of(relative) != "sync"
            ):
                yield relative, path


# A name under one of SYNC_DOCS: docs/specs/sync/, docs/plans/sync/ or
# docs/guides/sync-*, however the path's pieces are joined.
SYNC_DOCS_NAME = re.compile(r"\b(?:specs/sync|plans/sync)\b|\bguides/sync-")


def strings(text):
    """The string constants of a Python file's text but its docstrings, in
    source order."""
    tree = ast.parse(text)
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    constants = sorted(
        (node.lineno, node.col_offset, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    )
    return [value for *_, value in constants]


def joined(values):
    """A file's ``strings`` joined by "/", repeated slashes collapsed, so a
    path built from pieces (ROOT / "docs/specs/" / "sync") reads as one
    ("docs/specs/sync")."""
    return re.sub("/+", "/", "/".join(values))


def test_a_stewardship_only_change_skips_sync():
    """Stewardship's own paths keep today's groups and skip Sync's tests."""
    changed = [
        pinned.WORKER,
        "tests/stewardship/test_x.py",
        "docs/specs/stewardship/a.md",
    ]
    decision = affected.decide_paths(changed, ROOT)
    assert stewardship_part(decision) == paths.decide_paths(changed, ROOT)
    assert decision["stewardship"] is True
    assert decision["sync"] is False


# The rules of deploy/sync/Dockerfile.dockerignore, written into a temporary
# tree by the test below, so it needs no deploy/sync (Stewardship's image
# ships none). In a checkout the copy must equal the file;
# tests/sync/test_image.py checks the file
# itself against Docker's semantics and Stewardship's paths.
SYNC_IMAGE_RULES = """\
**
!pyproject.toml
!README.md
!requirements/sync.txt
!requirements/sync-build.txt
!src/**/*.py
!src/**/*.html
!src/**/*.css
!src/**/*.js
!src/**/*.svg
!deploy/sync/Caddyfile
!deploy/sync/host/*.container
!deploy/sync/host/*.volume
!deploy/sync/host/*.network
deploy/sync/host/*/**
src/parishkit/statements/**
src/parishkit/stewardship/**
"""


def test_the_image_job_also_follows_what_the_image_ships(tmp_path, monkeypatch):
    """sync_image (#2209) is sync_browser's decision plus anything Sync's
    image ships: shared Python outside Sync's import closure changes the
    image without changing Sync's tests, so it runs the image job alone, and
    Stewardship's own paths run neither."""
    real = ROOT / affected.SYNC_IMAGE_IGNORE
    if real.is_file():
        rules = [
            line
            for line in real.read_text().splitlines()
            if line and not line.startswith("#")
        ]
        assert rules == SYNC_IMAGE_RULES.splitlines()
    ignore = tmp_path / affected.SYNC_IMAGE_IGNORE
    ignore.parent.mkdir(parents=True)
    ignore.write_text(SYNC_IMAGE_RULES)
    # The repository's tree decides everything else (the import closure);
    # only the ignore rules come from the copy.
    read_rules = affected.image_rules
    monkeypatch.setattr(affected, "image_rules", lambda root: read_rules(tmp_path))
    outside = "src/parishkit/pk_print_ps_ministries.py"
    assert (ROOT / outside).is_file()
    decision = affected.decide_paths([outside], ROOT)
    assert decision["sync"] is False
    assert decision["sync_image"] is True
    decision = affected.decide_paths([pinned.WORKER], ROOT)
    assert decision["sync"] is False
    assert decision["sync_image"] is False
    # Nor does Statements' own (#3413), which no image ships.
    statements = "src/parishkit/statements/__init__.py"
    assert (ROOT / statements).is_file()
    decision = affected.decide_paths([statements], ROOT)
    assert decision == {**dict.fromkeys(affected.OUTPUTS, False), "statements": True}


def test_the_image_job_runs_when_the_ignore_file_cannot_be_read(tmp_path):
    """Errs toward running: without readable ignore rules every path counts
    as shipped (the closure needs no Python here: none changed)."""
    decision = affected.decide_paths(
        ["src/parishkit/stewardship/x.html"], tmp_path, lambda *a: pinned.NONE
    )
    assert decision["sync"] is False
    assert decision["sync_image"] is True


def test_documentation_runs_only_stewardships_validate_steps():
    """General docs run Stewardship's non-database suite, which reads them,
    and no Sync job: no Sync test reads them (#2665)."""
    decision = affected.decide_paths(["docs/guides/a.md", "CLAUDE.md"], ROOT)
    assert decision == {
        **pinned.NONE,
        "stewardship": True,
        "baseline": True,
        **dict.fromkeys(SYNC_OUTPUTS, False),
        "statements": False,
    }


def test_the_commit_message_check_runs_only_validate():
    """A change to the commit message check's files (#3241) runs only
    Stewardship's validate steps, whose non-database suite has
    tests/test_commitlint.py, and the commits job, which runs on every pull
    request anyway: no heavy group of either product. Both classifiers name
    the same files, and release evidence still counts them as
    infrastructure."""
    assert affected.COMMIT_CHECK == paths.COMMIT_CHECK
    changed = [
        "tools/ci/commitlint/commitlint.config.mjs",
        "tools/ci/commitlint/commitlint.test.mjs",
        "tools/ci/commitlint/package-lock.json",
    ]
    assert affected.decide_paths(changed, ROOT) == {
        **pinned.NONE,
        "stewardship": True,
        "baseline": True,
        **dict.fromkeys(SYNC_OUTPUTS, False),
        "statements": False,
    }
    assert {affected.product_of(path) for path in changed} == {"infrastructure"}


@pytest.mark.parametrize(
    ("driver", "workflow"),
    [
        (
            "tools/ci/stewardship_install_e2e.py",
            ".github/workflows/stewardship-install.yml",
        ),
        ("tools/ci/chosen_tests.py", ".github/workflows/stewardship-chosen-tests.yml"),
    ],
)
def test_a_workflow_of_its_own_runs_no_heavy_group_but_compose(driver, workflow):
    """A change to Stewardship's whole-install test (#3688), or to the run by
    hand of chosen test files (#4408), runs validate, which has its unit test.
    Its workflow file also runs compose, whose test service mounts the
    workflows. An installer module still runs its own."""
    light = {
        **pinned.NONE,
        "stewardship": True,
        "baseline": True,
        **dict.fromkeys(SYNC_OUTPUTS, False),
        "statements": False,
    }
    assert affected.decide_paths([driver], ROOT) == light
    both = affected.decide_paths([driver, workflow], ROOT)
    assert both == {**light, "compose": True}
    module = "src/parishkit/hosttools/install.py"
    assert affected.decide_paths([driver, module], ROOT)["sync_image"]
    for path in (driver, workflow):
        assert (ROOT / path).is_file()
        assert affected.product_of(path) == "infrastructure"


@pytest.mark.parametrize("product", affected.PRODUCTS)
def test_a_release_pull_request_runs_only_the_tests_that_read_its_files(product):
    """A Release Please pull request (#3241) changes a version file, the
    manifest and a changelog. It runs no heavy group, compose-core included
    (#3334), and validate runs the tests that read those files instead of
    its fast contracts and complete non-database suite (``baseline``).
    Statements' runs none of Stewardship's steps: validate's Statements
    step runs the one test that reads its files (#3413). Both classifiers
    name the same version files."""
    assert affected.RELEASE_FILES == paths.RELEASE_FILES
    changed = [
        ".release-please-manifest.json",
        f"src/parishkit/{product}/version.py",
        f"docs/changelog/{product}.md",
    ]
    ours = product == "statements"
    release = {
        **pinned.NONE,
        "stewardship": not ours,
        "baseline": False,
        **dict.fromkeys(SYNC_OUTPUTS, False),
        "statements": ours,
    }
    assert affected.decide_paths(changed, ROOT) == release
    # Any part of it alone, the version file (Sync's own path for Sync) too.
    # The manifest alone could be any product's, so it runs the Stewardship
    # steps; Statements' version file or changelog alone does not.
    for path in changed:
        alone = ours and path != ".release-please-manifest.json"
        expected = {**release, "stewardship": not alone, "statements": alone}
        assert affected.decide_paths([path], ROOT) == expected, path


@pytest.mark.parametrize(
    "other", ["src/parishkit/sync/version.py", "docs/changelog/stewardship.md"]
)
def test_statements_release_beside_another_release_runs_the_stewardship_steps(
    other,
):
    """Statements' release files beside another product's are no Statements
    release alone: the Stewardship steps run, as for any release."""
    changed = [
        ".release-please-manifest.json",
        "src/parishkit/statements/version.py",
        "docs/changelog/statements.md",
        other,
    ]
    decision = affected.decide_paths(changed, ROOT)
    assert affected.statements_release(changed) is False
    assert decision["stewardship"] is True
    assert decision["baseline"] is False


@pytest.mark.parametrize("product", affected.PRODUCTS)
@pytest.mark.parametrize(
    "other",
    [
        "pyproject.toml",
        "docs/guides/stewardship-operator-scripts.md",
        "tests/stewardship/test_scaffold.py",
        "src/parishkit/stewardship/cli.py",
        "src/parishkit/sync/cli.py",
    ],
)
def test_release_files_beside_another_change_run_what_they_did_before(
    monkeypatch, product, other
):
    """A release pull request's files beside any other path are no release
    pull request: the decision is the one made before #3334, compose-core
    for Stewardship's version file included, and validate runs its fast
    contracts and the baseline (half of it, with stewardship-baseline, when
    the shards skip, #3573)."""
    changed = [
        ".release-please-manifest.json",
        f"src/parishkit/{product}/version.py",
        f"docs/changelog/{product}.md",
        other,
    ]
    decision = affected.decide_paths(changed, ROOT)
    monkeypatch.setattr(affected, "release_only", lambda paths: False)
    assert decision == affected.decide_paths(changed, ROOT)
    assert decision["baseline"] is True
    if product == "stewardship":
        assert decision["compose"] is True


def test_the_release_changelogs_are_release_pleases():
    """RELEASE_CHANGELOGS names each product's changelog-path exactly."""
    found = set()
    for config in sorted((ROOT / ".github/release-please").glob("*.json")):
        packages = json.loads(config.read_text())["packages"]
        for prefix, package in packages.items():
            # A leading "/" is the repository's root, else the package's.
            path = package["changelog-path"]
            if not path.startswith("/"):
                path = f"{prefix}/{path}"
            found.add(os.path.normpath(path.lstrip("/")))
    assert sorted(found) == sorted(affected.RELEASE_CHANGELOGS)


def collected(relative):
    """Whether pytest collects ``relative`` as a test module (its default
    python_files, which pyproject.toml keeps)."""
    name = Path(relative).name
    return name.startswith("test_") or name.endswith("_test.py")


# Every file release_readers can look for.
RELEASE_NAMES = (*affected.RELEASE_FILES, *affected.RELEASE_CHANGELOGS)


def release_facts(root):
    """What release_readers reads of each test file of ``root``, by path: the
    names it imports, and the release files and changelogs its text names."""
    facts = {}
    for path in (root / "tests").rglob("*.py"):
        relative = path.relative_to(root).as_posix()
        if "node_modules" in path.parts or relative.startswith(
            (
                "tests/sync/",
                "tests/statements/",
                "tests/stewardship/database/",
                "tests/stewardship/browser/",
            )
        ):
            continue
        text = path.read_text(encoding="utf-8")
        facts[relative] = (
            frozenset(affected.imported_names(path, root)),
            frozenset(name for name in RELEASE_NAMES if name in text),
        )
    return types.MappingProxyType(facts)


# Three tests ask for the checkout's readers: they share one read-only scan
# (#3864).
scanned_release_facts = once_for_the_checkout(release_facts)


def release_readers(root=ROOT, versions=None, named=None):
    """Test files of Stewardship's non-database run that read a release file.

    A file reads one when it imports a product's version module or names a
    version file, the manifest or a changelog in its text. A helper module
    or conftest.py that does so is no test: it stands for the test files
    that import it, or for every test file below a conftest, through
    helpers of helpers too. Sync's tests are Sync's run, which a release
    pull request does not start; the database and browser tests are groups
    it does not run.

    It sees direct reads only. It misses a test that reads the version
    through an application module, and a path built from parts. For
    example tests/stewardship/test_archive_export.py (about line 420)
    compares the export's converter with ``export.CONVERTER``, which holds
    VERSION: harmless, since it compares the value with itself. Counting
    every importer of an application module that imports a version (cli,
    backup, archive.export and others) would flag 56 test files that call
    those modules, nearly all for something else; such a reader is added to
    the step by hand. ``versions`` and ``named`` narrow it to some release
    files: by default, every product's. Statements' tests are its own
    workflow's, which neither run collects.
    """
    if versions is None:
        versions = {f"parishkit.{product}.version" for product in affected.PRODUCTS}
    named = set(RELEASE_NAMES if named is None else named)
    assert named <= set(RELEASE_NAMES), "release_facts looks for no other name"
    facts = scanned_release_facts(root)
    imports = {relative: names for relative, (names, _) in facts.items()}
    found = {
        relative
        for relative, (names, files) in facts.items()
        if names & versions or files & named
    }
    pending, resolved = [path for path in found if not collected(path)], set()
    while pending:
        helper = pending.pop()
        if helper in resolved:
            continue
        resolved.add(helper)
        found.discard(helper)
        if Path(helper).name == "conftest.py":
            folder = f"{Path(helper).parent.as_posix()}/"
            users = {path for path in imports if path.startswith(folder)}
        else:
            # Imported relatively (tests.stewardship.x) or from the tests
            # root, which pytest puts on sys.path (stewardship.x).
            module = helper.removesuffix(".py").removesuffix("/__init__")
            module = module.replace("/", ".")
            names = {module, module.removeprefix("tests.")}
            users = {path for path, imported in imports.items() if imported & names}
        found |= {path for path in users if collected(path)}
        pending += [path for path in users if not collected(path)]
    return found


# Test files that name a release file but read none, and why. Every other
# reader must be in validate's "Tests that read the release files".
NAMES_ONLY = {
    "tests/test_ci_affected.py": "classifies the paths",
    "tests/stewardship/test_quality_paths.py": "classifies the paths",
    "tests/stewardship/test_release_evidence.py": "judges the paths as evidence",
    "tests/stewardship/test_build.py": "reads release.yml, which names one",
    "tests/stewardship/test_ops_scripts.py": "writes its own in temporary trees",
    "tests/test_older_release.py": "writes its own in temporary trees",
    "tests/stewardship/test_release_fingerprint_container.py": "compose-core's, "
    "needs Docker; the release makes the same comparison itself",
}


def test_validate_runs_every_test_that_reads_a_release_file():
    """A release pull request's change alone runs, in validate, exactly the
    tests that read what it changes (#3334): test_release_please.py reads
    the files themselves, and the others import a version, whose value
    they compare with what the code prints, records or links. A new
    reader fails here until it is added to the step, or to NAMES_ONLY with
    its reason."""
    readers = release_readers()
    assert set(NAMES_ONLY) <= readers, "stale NAMES_ONLY entries"
    step = validate_steps()["Tests that read the release files"]
    assert step["if"] == (
        "${{ needs.decide.outputs.stewardship != 'false' && "
        "needs.decide.outputs.baseline == 'false' }}"
    )
    words = shlex.split(step["run"].replace("\\\n", " "))
    assert words[:3] == ["python", "-m", "pytest"]
    files, deselected, options = [], [], []
    rest = iter(words[3:])
    for word in rest:
        if word == "--deselect":
            deselected.append(next(rest))
        elif word.startswith("-"):
            options.append(word)
        else:
            files.append(word)
    assert files and sorted(files) == sorted(readers - set(NAMES_ONLY))
    # Literal paths: an empty list would run the whole tests tree.
    assert all((ROOT / path).is_file() for path in files)
    # An unexpected skip fails. Only the OpenSSL interop test, which skips
    # without OpenSSL 3.5 and reads no version, is left out: compose-core
    # runs it in the image.
    assert options == ["--require-no-skips", "-q"]
    assert deselected == [OPENSSL_INTEROP]
    assert OPENSSL_INTEROP in image_tests()


# The one test of a release file reader that skips on CI's runners.
OPENSSL_INTEROP = (
    "tests/stewardship/test_backup_sealing.py"
    "::test_the_openssl_commands_agree_with_the_server"
)


def image_tests():
    """test_compose.IMAGE_TESTS, the tests compose-core runs in the image,
    read without importing that module (it loads Django)."""
    source = ROOT / "tests/stewardship/test_compose.py"
    for node in ast.parse(source.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and [
            getattr(target, "id", None) for target in node.targets
        ] == ["IMAGE_TESTS"]:
            return ast.literal_eval(node.value)
    raise AssertionError("test_compose.py has no IMAGE_TESTS")


def test_a_helper_that_reads_a_release_file_stands_for_its_tests(tmp_path):
    """A helper module or conftest.py that reads a release file is resolved
    to the test files that use it: those must be in the step, not the
    helper, which collects no tests (#3334)."""
    files = {
        # Read through a helper, imported relatively.
        "tests/stewardship/reading.py": "from parishkit.stewardship import version\n",
        "tests/stewardship/test_uses.py": "from .reading import version\n",
        # A helper of that helper, imported from the tests root.
        "tests/stewardship/again.py": "from stewardship.reading import version\n",
        "tests/test_top.py": "from stewardship import again\n",
        # A conftest stands for every test below it.
        "tests/stewardship/deep/conftest.py": "PATH = 'docs/changelog/sync.md'\n",
        "tests/stewardship/deep/test_below.py": "import os\n",
        # A direct reader, and a file that reads nothing.
        "tests/stewardship/test_direct.py": "from parishkit.sync.version import V\n",
        "tests/stewardship/test_other.py": "import os\n",
        # Not this run's.
        "tests/sync/test_sync.py": "from parishkit.sync.version import V\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    assert release_readers(tmp_path) == {
        "tests/stewardship/test_uses.py",
        "tests/test_top.py",
        "tests/stewardship/deep/test_below.py",
        "tests/stewardship/test_direct.py",
    }


def evidence_constant(name):
    """A tuple constant of tools/stewardship-ops/release_evidence.py, read
    without importing that module (it loads this classifier again)."""
    source = ROOT / "tools/stewardship-ops/release_evidence.py"
    for node in ast.parse(source.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and [
            getattr(target, "id", None) for target in node.targets
        ] == [name]:
            return ast.literal_eval(node.value)
    raise AssertionError(f"release_evidence.py has no {name}")


def test_release_yml_trims_its_docs_check_to_the_release_files_readers():
    """When only release files differ from the evidence tree, release.yml's
    documentation check runs RELEASE_DOCS_TESTS alone (#3334): exactly the
    documentation tests (DOCS_TESTS) that release_readers finds, less
    NAMES_ONLY, as for validate's step above. A documentation test that
    starts importing a version module or naming a release file's path fails
    here until it is added there, or to NAMES_ONLY with its reason.

    It catches no more than release_readers does: not a read through an
    application module, by a path built from parts or by a glob (such as a
    link checker over every Markdown file in docs/, which would read the
    changelogs), and not test_build.py or test_ops_scripts.py, which are in
    NAMES_ONLY. Such a reader is added to RELEASE_DOCS_TESTS by hand."""
    docs = set(evidence_constant("DOCS_TESTS"))
    trimmed = evidence_constant("RELEASE_DOCS_TESTS")
    readers = (release_readers() & docs) - set(NAMES_ONLY)
    assert trimmed and sorted(trimmed) == sorted(readers)


def test_a_stewardship_migration_runs_none_of_syncs_jobs():
    """A migration lists its frozen SQL file in both of Stewardship's ignore
    files, the root one included, and still runs every Stewardship group but
    nothing of Sync's (#3334). A shared module beside it runs Sync's again."""
    migration = [
        ".dockerignore",
        "deploy/stewardship/Dockerfile.dockerignore",
        "src/parishkit/stewardship/schema/migrations/0002_family_engagement.sql",
        "src/parishkit/stewardship/campaigns/migrations/0002_family_engagement.py",
        "tests/stewardship/test_schema_migration_files.py",
    ]
    assert not [path for path in migration if not (ROOT / path).exists()]
    decision = affected.decide_paths(migration, ROOT)
    assert decision == {
        **dict.fromkeys(affected.OUTPUTS, True),
        **dict.fromkeys(SYNC_OUTPUTS, False),
        "statements": False,
    }
    shared = affected.decide_paths([*migration, "src/parishkit/config.py"], ROOT)
    assert shared == {**dict.fromkeys(affected.OUTPUTS, True), "statements": False}


def no_stewardship_groups(changed, root):
    """A Stewardship classification that never runs a group: these tests
    judge Sync's outputs only."""
    return pinned.NONE


# One path of each class, and what Sync's three outputs do with it (#2665):
# (path, sync, sync_browser, sync_image).
SYNC_CLASSES = [
    # Docs no Sync test reads run no Sync job (#2814's review N3).
    ("docs/specs/sync/spec.md", False, False, False),
    ("docs/guides/sync-release.md", False, False, False),
    ("docs/development/stewardship-acceptance.yaml", False, False, False),
    ("docs/guides/new.yml", False, False, False),
    ("CLAUDE.md", False, False, False),
    ("AGENTS.md", False, False, False),
    # The package's long description: Sync's image ships it.
    ("README.md", False, False, True),
    # Docs Sync's run reads run its tests, never its browsers or image.
    ("docs/specs/ui-conventions/spec.md", True, False, False),
    ("docs/specs/sync/ui/prototypes/static/parishkit.css", True, False, False),
    ("docs/specs/sync/ui/prototypes/signin.html", True, False, False),
    # The two that give the installer's commands (#2225 task 7.1a).
    ("docs/specs/sync/host-tooling/spec.md", True, False, False),
    ("docs/specs/sync/deployment/tasks.md", True, False, False),
    # The one that gives the image's commands for the host (#2226).
    ("docs/specs/sync/deployment/spec.md", True, False, False),
    # Any other file under docs/ errs toward running Sync's tests.
    ("docs/guides/diagram.png", True, False, False),
    # Host tooling: nothing the browsers load imports it, but the image's
    # build stage runs Sync's tools.py and the shared build.py, and ships
    # the host command's zipapp, which packs the shared runtime.py and
    # modules of both packages (#2225 task 6.1, #3521).
    ("src/parishkit/sync/host/paths.py", True, False, True),
    ("src/parishkit/sync/host/tools.py", True, False, True),
    ("src/parishkit/sync/host/command.py", True, False, True),
    ("src/parishkit/sync/host/__init__.py", True, False, True),
    ("src/parishkit/hosttools/build.py", True, False, True),
    ("src/parishkit/hosttools/runtime.py", True, False, True),
    ("src/parishkit/hosttools/durable.py", True, False, True),
    ("src/parishkit/hosttools/__init__.py", True, False, True),
    ("src/parishkit/hosttools/layout.py", True, False, True),
    # Its tests: Sync's tests only; the image runs none of them.
    # A host module the checkout lacks (new or deleted) cannot be traced, so
    # it runs everything: the browser decision checks imports, not
    # directories (#2665 review S1).
    ("src/parishkit/sync/host/gone.py", True, True, True),
    ("tests/sync/host/structure.py", True, False, False),
    ("tests/hosttools/guard.py", True, False, False),
    ("tests/hosttools/test_durable.py", True, False, False),
    ("tests/hosttools/fakehost.py", True, False, False),
    ("tests/sync/host/test_command.py", True, False, False),
    ("tests/sync/host/fixtures/unit.json", True, False, False),
    # Tests the browser jobs do not load.
    ("tests/sync/test_identity.py", True, False, False),
    ("tests/test_import_boundary.py", True, False, False),
    # The browser pins and floor run in sync-tests, not the browser shards.
    ("tests/test_browser_pins.py", True, False, False),
    ("tests/test_browser_floor.py", True, False, False),
    # Shared tests that read Sync's source run in sync-tests too (#2864).
    ("tests/test_ui_shell.py", True, False, False),
    ("tests/test_no_aria_element_reflection.py", True, False, False),
    # The image's own inputs.
    ("deploy/sync/Dockerfile", True, False, True),
    ("deploy/sync/smoke.sh", True, False, True),
    ("requirements/sync.txt", True, False, True),
    ("requirements/sync-build.txt", True, False, True),
    # sync-image's own tests run it (#2665 review B1).
    ("tests/sync/image/test_built_image.py", True, False, True),
    # What Sync's UI or its browser tests can see.
    ("src/parishkit/sync/urls.py", True, True, True),
    ("src/parishkit/sync/settings/base.py", True, True, True),
    ("src/parishkit/sync/setup/middleware.py", True, True, True),
    ("src/parishkit/sync/core/templates/sync/base.html", True, True, True),
    ("src/parishkit/sync/core/static/sync/sync.js", True, True, True),
    ("src/parishkit/ui/static/parishkit/parishkit.css", True, True, True),
    ("src/parishkit/config.py", True, True, True),
    ("src/parishkit/aead.py", True, True, True),
    ("tests/sync/browser/test_axe.py", True, True, True),
    ("tests/sync/browser/package.json", True, True, True),
    ("tests/sync/wizard_client.py", True, True, True),
    ("tests/sync/conftest.py", True, True, True),
    ("tests/conftest.py", True, True, True),
    ("tests/shared_ui/toggletip.py", True, True, True),
    # A deleted Sync module's importers cannot be traced.
    ("tests/sync/gone.py", True, True, True),
    # Infrastructure, the browser pins both products install included.
    ("pyproject.toml", True, True, True),
    ("requirements/browser.txt", True, True, True),
    ("requirements.txt", True, True, True),
    (".github/workflows/ci.yml", True, True, True),
    ("tools/ci/affected.py", True, True, True),
    # The commit message check's files (#3241): no Sync job reads them.
    ("tools/ci/commitlint/commitlint.config.mjs", False, False, False),
    ("tools/ci/commitlint/package-lock.json", False, False, False),
    # Shared Python outside Sync's closure: only the image ships it.
    ("src/parishkit/pk_print_ps_ministries.py", False, False, True),
    # Stewardship's own paths, its prototypes included (Stewardship's run
    # collects tests/test_prototypes.py too).
    ("src/parishkit/stewardship/views.py", False, False, False),
    # Its image policy too, at the root (#3334); Sync's image has its own.
    (".dockerignore", False, False, False),
    ("deploy/sync/Dockerfile.dockerignore", True, False, True),
    ("docs/specs/stewardship/ui/prototypes/a.css", False, False, False),
]


@pytest.mark.parametrize(("path", "sync", "browser", "image"), SYNC_CLASSES)
def test_each_sync_job_runs_only_for_what_it_reads(path, sync, browser, image):
    """sync-tests, the browser shards and sync-image each follow their own
    output (#2665), here for one changed path of each class."""
    decision = affected.decide_paths([path], ROOT, no_stewardship_groups)
    got = (decision["sync"], decision["sync_browser"], decision["sync_image"])
    assert got == (sync, browser, image)


def test_the_sync_classes_name_real_paths():
    """Every example above but the deliberately new or deleted ones exists,
    so a rename cannot leave a class tested on a path that is gone."""
    invented = {
        "docs/guides/new.yml",
        "docs/guides/diagram.png",
        "src/parishkit/sync/host/gone.py",
        "tests/sync/host/fixtures/unit.json",
        "tests/sync/gone.py",
        "docs/specs/stewardship/ui/prototypes/a.css",
    }
    missing = [
        path
        for path, *_ in SYNC_CLASSES
        if path not in invented and not (ROOT / path).exists()
    ]
    assert not missing
    assert not [path for path in invented if (ROOT / path).exists()]


def test_a_change_runs_each_sync_job_any_of_its_paths_needs():
    """Outputs combine over a change's paths: host tooling's tests with
    docs stay tests-only, a host module adds the image, and adding a
    template runs the browsers and the image."""
    tests_only = ["tests/sync/host/structure.py", "docs/specs/sync/spec.md"]
    decision = affected.decide_paths(tests_only, ROOT, no_stewardship_groups)
    assert (decision["sync_browser"], decision["sync_image"]) == (False, False)
    image = [*tests_only, "src/parishkit/sync/host/paths.py"]
    decision = affected.decide_paths(image, ROOT, no_stewardship_groups)
    assert (decision["sync_browser"], decision["sync_image"]) == (False, True)
    ui = [*tests_only, "src/parishkit/sync/core/templates/sync/base.html"]
    decision = affected.decide_paths(ui, ROOT, no_stewardship_groups)
    assert (decision["sync_browser"], decision["sync_image"]) == (True, True)


def tracked_paths():
    """Every file git tracks in the checkout."""
    listed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        capture_output=True,
        check=True,
        timeout=60,
    )
    return [path for path in listed.stdout.decode().split("\0") if path]


def test_each_sync_output_implies_the_next_for_every_tracked_path():
    """For every tracked path, sync_browser implies sync and sync_image:
    the browser jobs see nothing Sync's tests cannot, and the image job
    runs whenever they do."""
    wrong = []
    for path in tracked_paths():
        decision = affected.decide_paths([path], ROOT, no_stewardship_groups)
        if decision["sync_browser"] and not (
            decision["sync"] and decision["sync_image"]
        ):
            wrong.append(path)
    assert not wrong


def test_the_browser_closure_lies_inside_syncs():
    """The browser jobs' closure lies inside Sync's and follows the browser
    tests' helpers, not Sync's other tests. (Whether it reaches host tooling
    needs no check: a host module it imports runs the browsers, #2665
    review S1. tests/sync/test_ci_scope.py holds the trip-wires a Sync-only
    change must run.)"""
    browser = affected.sync_browser_modules(ROOT)
    assert browser
    assert browser <= affected.sync_modules(ROOT)
    assert "tests/sync/wizard_client.py" in browser
    assert "tests/sync/test_identity.py" not in browser
    assert "src/parishkit/sync/host/paths.py" in affected.sync_modules(ROOT)


def test_the_browser_closure_follows_imports_but_starts_nowhere_in_host(tmp_path):
    """A synthetic tree pins the browser closure's roots (#2665): host
    tooling is no root but is followed once imported (and a change to it
    then runs the browsers), Sync's other tests are neither, dotted
    ``sync.…`` strings are followed, and an unparsable file runs the
    browsers for any Python."""
    files = {
        "src/parishkit/__init__.py": "",
        "src/parishkit/sync/__init__.py": "",
        "src/parishkit/sync/views.py": "",
        "src/parishkit/sync/host/__init__.py": "",
        "src/parishkit/sync/host/tool.py": "",
        "tests/sync/browser/test_page.py": "import page_helpers\n",
        "tests/page_helpers.py": "",
        "tests/sync/test_unit.py": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    assert affected.sync_browser_modules(tmp_path) == {
        "src/parishkit/sync/__init__.py",
        "src/parishkit/sync/views.py",
        "tests/sync/browser/test_page.py",
        "tests/page_helpers.py",
    }
    decision = affected.decide_paths(
        ["tests/sync/test_unit.py"], tmp_path, no_stewardship_groups
    )
    assert (decision["sync"], decision["sync_browser"]) == (True, False)
    host = ["src/parishkit/sync/host/tool.py"]
    decision = affected.decide_paths(host, tmp_path, no_stewardship_groups)
    assert decision["sync_browser"] is False
    # Once the UI imports host tooling, a change to it runs the browsers:
    # the decision follows imports, not the host directory (#2665 S1).
    (tmp_path / "src/parishkit/sync/views.py").write_text("from .host import tool\n")
    assert host[0] in affected.sync_browser_modules(tmp_path)
    decision = affected.decide_paths(host, tmp_path, no_stewardship_groups)
    assert decision["sync_browser"] is True
    # A dotted string a browser test names, as pytest_plugins or
    # monkeypatch.setattr do, is followed from tests/ too (#2665 S2).
    (tmp_path / "tests/sync/fake_mod").mkdir()
    (tmp_path / "tests/sync/fake_mod/__init__.py").write_text("")
    (tmp_path / "tests/sync/fake_mod/shapes.py").write_text("")
    (tmp_path / "tests/sync/browser/test_page.py").write_text(
        'import page_helpers\nPLUGINS = ["sync.fake_mod.shapes"]\n'
    )
    assert "tests/sync/fake_mod/shapes.py" in affected.sync_browser_modules(tmp_path)
    (tmp_path / "src/parishkit/sync/views.py").write_text("def broken(:\n")
    assert affected.sync_browser_modules(tmp_path) is None
    decision = affected.decide_paths(
        ["tests/sync/test_unit.py"], tmp_path, no_stewardship_groups
    )
    assert decision["sync_browser"] is True


@pytest.mark.parametrize(
    "changed,sync",
    [
        # Sync's run imports parishkit.config (tests/conftest.py).
        (["src/parishkit/config.py"], True),
        # Nothing Sync's run loads imports the print tool.
        # (A Sync change alone can break this, so tests/sync/test_ci_scope.py
        # holds it too.)
        (["src/parishkit/pk_print_ps_ministries.py"], False),
        # Shared tests run in Stewardship's run unless Sync names them.
        (["tests/test_config.py"], False),
        (["tests/test_import_boundary.py"], True),
        # The browser floor reads Sync's sheets too (UI-B-001, #2660).
        (["tests/test_browser_floor.py"], True),
        (["tests/conftest.py"], True),
        # Shared non-Python files always run Sync.
        (["src/parishkit/data.json"], True),
        # A deleted shared module's importers cannot be traced.
        (["src/parishkit/gone.py"], True),
    ],
)
def test_shared_changes_run_sync_only_within_its_import_closure(changed, sync):
    """Shared code keeps Stewardship's groups and runs Sync when it can reach it."""
    decision = affected.decide_paths(changed, ROOT)
    assert stewardship_part(decision) == paths.decide_paths(changed, ROOT)
    assert decision["stewardship"] is True
    assert decision["sync"] is sync


def test_top_level_tests_database_tests_import_run_postgresql():
    """The wrapper keeps quality_paths' answer for a top-level test module
    database tests import by its bare name (#2981): the PostgreSQL group
    runs for it, and not for one nothing imports."""
    shared = affected.decide_paths(["tests/test_parishsoft_source.py"], ROOT)
    assert shared["stewardship"] is True and shared["postgresql"] is True
    plain = affected.decide_paths(["tests/test_config.py"], ROOT)
    assert plain["postgresql"] is False and plain["operational"] is True


def test_a_family_layer_change_runs_both_products():
    """The UI family layer (#2600) is shared code both images ship, so any
    change under src/parishkit/ui runs both products (and Sync's image job),
    and a static file runs Stewardship's browser and compose groups."""
    ui = ROOT / "src" / "parishkit" / "ui"
    files = [
        path.relative_to(ROOT).as_posix()
        for path in sorted(ui.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    ]
    assert "src/parishkit/ui/apps.py" in files
    assert "src/parishkit/ui/static/parishkit/parishkit.css" in files
    for path in [*files, "src/parishkit/ui/static/parishkit/new.js"]:
        decision = affected.decide_paths([path], ROOT)
        for output in ("stewardship", *SYNC_OUTPUTS):
            assert decision[output] is True, (path, output)
        if "/static/" in path:
            assert decision["browser"] is True, path
            assert decision["compose"] is True, path


@pytest.mark.parametrize("name", ["toggletip.js", "toggletip.css"])
def test_the_shared_toggletip_runs_stewardships_browser_group(name):
    """Stewardship's pages run the shared toggletip and keep no copy of their
    own (#2728), so Stewardship Production depends on it: a change to its
    script or sheet runs Stewardship's browser group, not only Sync's."""
    path = f"src/parishkit/ui/static/parishkit/{name}"
    assert (ROOT / path).is_file()
    decision = affected.decide_paths([path], ROOT)
    assert decision["stewardship"] is True
    assert decision["browser"] is True


def test_a_shared_component_check_change_runs_both_products():
    """tests/shared_ui (#2610) holds component checks both products' browser
    jobs run, so a change to any of its files, its page included, runs both.
    The shared shell's own files (shell*, and contract.py, its markup checker,
    #2627) are the shell's unit tests, not a browser job's, so they are left
    out. No database test reaches the directory, so none of them runs the
    PostgreSQL group (#2975)."""
    directory = ROOT / "tests" / "shared_ui"
    files = [
        path.relative_to(ROOT).as_posix()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
        and "__pycache__" not in path.parts
        and not path.name.startswith(("shell", "contract"))
    ]
    assert "tests/shared_ui/toggletip.py" in files
    assert "tests/shared_ui/toggletip.html" in files
    for path in files:
        decision = affected.decide_paths([path], ROOT)
        for output in ("stewardship", "sync", "sync_browser", "browser", "compose"):
            assert decision[output] is True, (path, output)
        assert decision["postgresql"] is False, path


def test_sync_closure_follows_imports_but_not_stewardship(tmp_path):
    """A synthetic tree pins each edge of Sync's closure, and parse failures."""
    files = {
        "src/parishkit/__init__.py": "",
        "src/parishkit/sync/__init__.py": "from . import views\n",
        "src/parishkit/sync/views.py": "from .. import retry\n",
        "src/parishkit/retry.py": "APP = 'parishkit.files'\n",
        "src/parishkit/files.py": "",
        "src/parishkit/unused.py": "",
        "tests/conftest.py": "PLUGINS = ('parishkit.stewardship.plugin',)\n",
        "src/parishkit/stewardship/__init__.py": "",
        "src/parishkit/stewardship/plugin.py": "import parishkit.unused\n",
        # pytest puts tests/ on the path, so a bare name reaches a helper.
        "tests/sync/test_a.py": "import helpers\nimport yaml\n",
        "tests/helpers.py": "",
        # Settings naming a shared app make Django import its app modules.
        "src/parishkit/sync/settings.py": "APPS = ['parishkit.portal']\n",
        "src/parishkit/portal/__init__.py": "",
        "src/parishkit/portal/apps.py": "",
        "src/parishkit/portal/models/__init__.py": "",
        "src/parishkit/portal/models/page.py": "",
        "src/parishkit/portal/templatetags/tags.py": "",
        "src/parishkit/portal/admin.py": "",
        "src/parishkit/portal/migrations/0001_initial.py": "",
        "src/parishkit/portal/management/commands/seed.py": "",
        "src/parishkit/portal/views.py": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    assert affected.sync_modules(tmp_path) == {
        "src/parishkit/__init__.py",
        "src/parishkit/sync/__init__.py",
        "src/parishkit/sync/views.py",
        "src/parishkit/retry.py",
        "src/parishkit/files.py",
        "tests/conftest.py",
        "tests/sync/test_a.py",
        "tests/helpers.py",
        "src/parishkit/sync/settings.py",
        "src/parishkit/portal/__init__.py",
        "src/parishkit/portal/apps.py",
        "src/parishkit/portal/models/__init__.py",
        "src/parishkit/portal/models/page.py",
        "src/parishkit/portal/templatetags/tags.py",
        "src/parishkit/portal/admin.py",
        "src/parishkit/portal/migrations/0001_initial.py",
        "src/parishkit/portal/management/commands/seed.py",
    }
    groups = dict.fromkeys(paths.GROUPS, True)
    unused = affected.decide_paths(
        ["src/parishkit/unused.py"], tmp_path, lambda changed, root: groups
    )
    assert unused["sync"] is False
    (tmp_path / "src/parishkit/files.py").write_text("def broken(:\n")
    assert affected.sync_modules(tmp_path) is None
    unknown = affected.decide_paths(
        ["src/parishkit/unused.py"], tmp_path, lambda changed, root: groups
    )
    assert unknown["sync"] is True


def test_sync_roots_name_the_shared_tests_the_sync_run_collects():
    """SYNC_ROOTS and tests/conftest.py's SYNC_SHARED_TESTS stay in step."""
    import conftest

    shared = {path.relative_to(ROOT).as_posix() for path in conftest.SYNC_SHARED_TESTS}
    roots = set(affected.SYNC_ROOTS)
    assert shared <= roots
    assert {
        root for root in roots if root.startswith("tests/") and "*" not in root
    } == {
        "tests/conftest.py",
        *shared,
    }


@pytest.mark.parametrize("changed", [[], [""]])
def test_an_empty_change_runs_everything(changed):
    """A diff that lists nothing is suspicious, never a free pass."""
    assert affected.decide_paths(changed, ROOT) == dict.fromkeys(affected.OUTPUTS, True)


@pytest.mark.parametrize(
    "event,jobs",
    [("push", ""), ("workflow_dispatch", "all"), ("schedule", "")],
)
def test_other_events_run_everything_without_git(event, jobs):
    """Only a pull request or an "affected" dispatch may skip anything."""

    def git(root, *args):
        raise AssertionError("git must not be consulted")

    assert affected.decide(event, ROOT, jobs, git) == dict.fromkeys(
        affected.OUTPUTS, True
    )


def test_a_pull_request_classifies_its_merge_commit_diff():
    """The pull request's paths come from quality_paths' merge-commit diff."""
    answers = {"rev-list": ["m b h"], "diff": SYNC_PATHS}

    def git(root, *args):
        return answers[args[0]]

    assert affected.decide("pull_request", ROOT, "", git) == {
        **SKIP_STEWARDSHIP,
        **dict.fromkeys(SYNC_OUTPUTS, True),
    }
    answers["diff"] = None
    assert affected.decide("pull_request", ROOT, "", git) == dict.fromkeys(
        affected.OUTPUTS, True
    )


@pytest.mark.parametrize(
    "old,new,postgresql",
    [
        # Only a Sync job differs from the base: the shards skip (#2975).
        ("\n  sync-podman:\n", "\n  sync-podman-old:\n", False),
        # validate differs: every group, as for any other ci.yml change.
        ("\n  validate:\n", "\n  validate-old:\n", True),
    ],
)
def test_a_pull_requests_ci_yml_change_is_judged_against_its_base(old, new, postgresql):
    """The wrapper passes ci.yml's text at the merge commit's first parent to
    quality_paths, so a Sync-only ci.yml change skips only the shards."""
    workflow = ROOT / ".github/workflows/ci.yml"
    current = workflow.read_text()
    assert current.count(old) == 1
    calls = []
    answers = {
        "rev-list": ["merge parent head"],
        "diff": [".github/workflows/ci.yml"],
        "show": current.replace(old, new),
    }

    def git(root, *args, lines=True):
        calls.append(args)
        # ci.yml's base text is asked for whole, as git wrote it.
        assert lines is (args[0] != "show")
        return answers[args[0]]

    decision = affected.decide("pull_request", ROOT, "", git)
    assert decision == {
        **dict.fromkeys(affected.OUTPUTS, True),
        "postgresql": postgresql,
        "statements": False,
    }
    assert ("show", "parent:.github/workflows/ci.yml") in calls


def test_main_writes_step_outputs(tmp_path, monkeypatch, capsys):
    """``--paths`` prints each path's kind, then every output for the step."""
    monkeypatch.chdir(ROOT)
    output = tmp_path / "github-output"
    assert affected.main(["--paths", *SYNC_PATHS, "--output", str(output)]) == 0
    expected = [
        f"{name}={'true' if name in SYNC_OUTPUTS else 'false'}"
        for name in affected.OUTPUTS
    ]
    # Which operational scenarios Stewardship's job would run (#4127).
    expected += [
        "operational_scenarios=all",
        f"operational_reason={SYNC_PATHS[0]} is not a page, help, a document or a test",
    ]
    assert output.read_text().splitlines() == expected
    assert capsys.readouterr().out.splitlines() == [
        f"# {SYNC_PATHS[0]}: sync",
        f"# {SYNC_PATHS[1]}: sync",
        *expected,
    ]


@functools.cache
def parsed_ci_workflow():
    """ci.yml parsed once per process; ci_workflow gives out its copies."""
    return yaml.safe_load(WORKFLOW.read_text())


def ci_workflow():
    """The CI workflow, a copy of the caller's own to change."""
    return copy.deepcopy(parsed_ci_workflow())


def workflow_jobs():
    """The CI workflow's jobs, a copy as ci_workflow's."""
    return ci_workflow()["jobs"]


def needed_by(jobs, name):
    """The ids of the jobs whose needs name job ``name`` exactly."""
    return [
        other
        for other, job in jobs.items()
        if name
        in (
            [job["needs"]]
            if isinstance(job.get("needs"), str)
            else job.get("needs", [])
        )
    ]


def validate_steps():
    """The validate job's steps by name."""
    return {step.get("name"): step for step in workflow_jobs()["validate"]["steps"]}


def test_decide_classifies_with_the_per_product_wrapper():
    """CI's job selection comes from this classifier, run from the checkout
    in a job of its own (#3334)."""
    steps = {step["name"]: step for step in workflow_jobs()["decide"]["steps"]}
    classify = steps["Classify changed paths"]
    assert classify["id"] == "paths"
    assert classify["run"] == (
        'python tools/ci/affected.py --event "$EVENT" --jobs "$JOBS" '
        '--product "$PRODUCT" --ref "$REF" --output "$GITHUB_OUTPUT"'
    )
    assert classify["env"]["PRODUCT"] == "${{ inputs.product }}"
    assert classify["env"]["REF"] == "${{ github.ref }}"


@pytest.mark.parametrize(
    ("product", "off"),
    [
        ("", set()),
        ("all", set()),
        ("stewardship", {*SYNC_OUTPUTS, "statements"}),
        ("sync", {*affected.GROUPS, "stewardship", "baseline", "statements"}),
        ("statements", {*affected.GROUPS, "stewardship", "baseline", *SYNC_OUTPUTS}),
    ],
)
def test_a_one_product_dispatch_runs_only_that_products_jobs(product, off):
    """--product turns the other products' outputs off, and nothing else
    (#2208)."""
    everything = dict.fromkeys(affected.OUTPUTS, True)
    assert affected.for_product(everything, product) == {
        output: output not in off for output in affected.OUTPUTS
    }
    # Narrowing never turns an output on.
    nothing = dict.fromkeys(affected.OUTPUTS, False)
    assert affected.for_product(nothing, product) == nothing


def test_main_narrows_a_dispatch_to_one_product(tmp_path, monkeypatch):
    """A full dispatch of Sync alone writes Stewardship's outputs false."""
    monkeypatch.chdir(ROOT)
    output = tmp_path / "github-output"
    argv = ["--event", "workflow_dispatch", "--jobs", "all", "--product", "sync"]
    argv += ["--ref", "refs/heads/main"]
    assert affected.main([*argv, "--output", str(output)]) == 0
    assert output.read_text().splitlines() == [
        *(
            f"{name}={'true' if name in SYNC_OUTPUTS else 'false'}"
            for name in affected.OUTPUTS
        ),
        "operational_scenarios=all",
        "operational_reason=every workflow_dispatch run has all eight",
    ]


@pytest.mark.parametrize("ref", ["refs/heads/pr/topic", "refs/tags/x", ""])
@pytest.mark.parametrize("jobs", ["all", "affected"])
def test_a_sync_dispatch_off_main_is_refused(tmp_path, monkeypatch, capsys, ref, jobs):
    """A Sync-only dispatch is for main only (#2208, #2787).

    On a branch it would skip every Stewardship job whatever the branch
    changes, so decide fails at once and nothing reads as green.
    """
    monkeypatch.chdir(ROOT)
    output = tmp_path / "github-output"
    argv = ["--event", "workflow_dispatch", "--jobs", jobs, "--product", "sync"]
    with pytest.raises(SystemExit) as raised:
        affected.main([*argv, "--ref", ref, "--output", str(output)])
    assert raised.value.code == 2
    assert "product=sync dispatches are Sync evidence runs on refs/heads/main" in (
        capsys.readouterr().err
    )
    assert not output.exists()
    # A Stewardship-only or every-product dispatch of a branch is fine.
    for product in ("stewardship", "all"):
        argv = ["--event", "workflow_dispatch", "--jobs", "all", "--product", product]
        assert affected.main([*argv, "--ref", ref]) == 0


def test_sync_tests_are_their_own_job_outside_validate():
    """A Sync failure must never fail Stewardship's gates.

    Every gate needs validate, so Sync's tests run in a
    job of their own that follows decide's ``sync`` output. Only Sync's
    aggregate, sync (#2814), needs it.
    """
    jobs = workflow_jobs()
    assert jobs["decide"]["outputs"]["sync"] == "${{ steps.paths.outputs.sync }}"
    assert not any(
        "parishkit.sync" in step.get("run", "") for step in validate_steps().values()
    )
    sync = jobs["sync-tests"]
    assert sync["needs"] == "decide"
    assert sync["if"] == (
        "${{ github.event_name != 'push' && needs.decide.outputs.sync != 'false' }}"
    )
    # The same checkout and installation as validate.
    validate = validate_steps()
    setup = {step["name"]: step for step in sync["steps"][:-1]}
    for name in ("Set up Python", "Install dependencies"):
        assert setup[name] == validate[name], name
    assert sync["steps"][0]["uses"] == validate["Check out repository"]["uses"]
    run = sync["steps"][-1]["run"]
    (command,) = [line for line in run.splitlines() if "python -m pytest" in line]
    assert '"$@"' in command
    assert "--ds=parishkit.sync.settings.test" in command
    assert "--require-no-skips" in command
    # Two lanes at once (#4553). The second is the whole run without exactly
    # the first's paths, so each test is in one of them, and in one only.
    # It is in the foreground, where SIGINT isn't ignored, as child_start.py's
    # direct start needs it.
    host = ["tests/hosttools", "tests/sync/host"]
    others = ["tests", *(f"--ignore={path}" for path in host)]
    assert all((ROOT / path).is_dir() for path in host)
    lines = [line for line in run.splitlines() if not line.startswith("#")]
    assert lines[lines.index("}") + 1 :] == [
        f"lane host {' '.join(host)} &",
        "host=$!",
        "status=0",
        f"lane others {' '.join(others)} || status=1",
        'wait "$host" || status=1',
        'exit "$status"',
    ]
    # With the 30 s after which a lane is killed, and a minute for the setup.
    limit = int(sync["steps"][-1]["env"]["LANE_LIMIT"])
    assert limit + 30 + 60 <= sync["timeout-minutes"] * 60
    assert needed_by(jobs, "sync-tests") == ["sync"]


@pytest.mark.parametrize("failing", ["", "hosttools", "ignore", "both", "output"])
def test_a_failure_in_either_lane_of_sync_tests_fails_it(tmp_path, failing):
    """The step itself, as CI's bash runs it, with a pytest that only
    answers: it waits for both lanes, and passes only if both did and the
    output of both was kept."""
    python = tmp_path / "python"
    python.write_text(
        "#!/bin/bash\n"
        'echo "ran $*"\n'
        'case "$FAILING: $* " in\n'
        '  "both: "*) exit 1 ;;\n'
        '  "hosttools: "*" tests/hosttools "*) exit 1 ;;\n'
        '  "ignore: "*" --ignore="*) sleep 1; exit 1 ;;\n'
        "esac\n"
    )
    python.chmod(0o755)
    limit = tmp_path / "timeout"
    limit.write_text('#!/bin/bash\necho "limit $1 $2"\nshift 2\nexec "$@"\n')
    limit.chmod(0o755)
    if failing == "output":
        (tmp_path / "sed").write_text("#!/bin/bash\ncat\nexit 1\n")
        (tmp_path / "sed").chmod(0o755)
    step = workflow_jobs()["sync-tests"]["steps"][-1]
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        env={
            **step["env"],
            "FAILING": failing,
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "RUNNER_TEMP": str(tmp_path),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == (1 if failing else 0), result.stdout + result.stderr
    for lane in ("host", "others"):
        assert f"[{lane}] END exit " in result.stdout
        if failing != "output":
            assert f"[{lane}] ran -m pytest tests" in result.stdout
            limited = f"[{lane}] limit --kill-after=30 {step['env']['LANE_LIMIT']}"
            assert limited in result.stdout


SYNC_PROCESS_GATE = "PARISHKIT_RUN_SYNC_PROCESS_TESTS"
# The shared host modules' own tier P (tests/hosttools/process, #3526).
HOST_PROCESS_GATE = "PARISHKIT_RUN_HOST_PROCESS_TESTS"
SYNC_PODMAN_GATE = "PARISHKIT_RUN_SYNC_PODMAN_TESTS"


def gate_elsewhere(workflow, gate, owner):
    """Whether anything but job ``owner`` sets ``gate``: another job, or a
    workflow-level env that every job would inherit."""
    jobs = {name: job for name, job in workflow["jobs"].items() if name != owner}
    return gate in yaml.safe_dump({**workflow, "jobs": jobs})


def process_gate_elsewhere(workflow):
    """Whether anything but the sync-process job sets the tier P gate."""
    return gate_elsewhere(workflow, SYNC_PROCESS_GATE, "sync-process")


def test_sync_process_runs_the_host_process_tests_in_a_container():
    """sync-process (#2225) runs Sync's host process tests (tier P), which
    start real children and send real signals, in a container of their own
    (a PID namespace) on Ubuntu 24.04's own python3 (3.12.3, the hosts').

    It follows decide's sync output as sync-tests does, with a time
    limit, contents: read only, a pinned image run with --init and a PID
    limit, and its gate, which nothing else in the workflow sets. Its
    image comes through the registry mirror and apt retries a slow mirror
    (#892, #2053). It runs the whole of tests/sync/host and the shared
    host modules' tests (tests/hosttools, #3521) with no skip allowed,
    in two lanes at once, each bounded inside the step so a hang fails with
    its log (#2912), its output in a file a leftover process cannot hold
    open, and both logs, results and the leftovers kept whatever the end;
    then it checks the process tests and the guard's were collected. Only
    the sync aggregate needs it. It also runs the shared host modules' tier
    P, real cosign on a recorded release (#3526), under a gate of its own
    that nothing else sets, with the cosign the hosts pin installed by its
    sha256.
    """
    workflow = ci_workflow()
    jobs = workflow["jobs"]
    job = jobs["sync-process"]
    assert job["needs"] == "decide"
    assert job["if"] == jobs["sync-tests"]["if"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert 0 < job["timeout-minutes"] <= 20
    assert job["permissions"] == {"contents": "read"}
    image = job["container"]["image"]
    assert image.startswith("mirror.gcr.io/library/ubuntu:24.04@sha256:")
    assert job["container"]["options"].split() == ["--init", "--pids-limit", "512"]
    assert job["env"] == {SYNC_PROCESS_GATE: "1", HOST_PROCESS_GATE: "1"}
    assert not process_gate_elsewhere(workflow)
    assert not gate_elsewhere(workflow, HOST_PROCESS_GATE, "sync-process")
    # Mutation check: a workflow-level env, which every job inherits, is caught.
    assert process_gate_elsewhere({**workflow, "env": {SYNC_PROCESS_GATE: "1"}})
    steps = {step["name"]: step for step in job["steps"]}
    install = steps["Install Ubuntu's Python"]["run"]
    assert "3.12.3" in install
    # By the script that retries a stale mirror (#4209), which the checkout
    # before it fetches without git (tests/test_ci_fetch_again.py).
    packages = install.splitlines()[0].split()
    assert packages[:2] == ["tools/ci-apt-install.sh", "--no-install-recommends"]
    names = [step["name"] for step in job["steps"]]
    assert names[:3] == [
        "Fetch the package script",
        "Install Ubuntu's Python",
        "Check out repository",
    ]
    # With git by then, so that the second is a repository.
    assert "git" in packages
    # The installer downloads with /usr/bin/curl (#2225 7.2c), so tier P's
    # download tests need it in the container.
    assert "curl" in packages
    step = steps["Sync host tests, process tests included"]
    run = step["run"]
    # $SECONDS is bash's: under another shell elapsed would be 0 and the
    # limit's error line would never print.
    assert step["shell"] == "bash"
    # Bounded inside the step (#2912): an INT at LIMIT, well below the
    # job's own limit, so a hang ends the step with its log and the test
    # it was in, never the job's cancel, which keeps no log.
    limit = int(step["env"]["LIMIT"])
    assert 0 < limit <= job["timeout-minutes"] * 60 - 180
    # The whole line, so that nothing in it leaves a test out or ends early.
    # timeout gives its command INT's default back; env is a safeguard.
    assert [
        line.strip() for line in run.splitlines() if "pytest" in line.split("#")[0]
    ] == [
        'timeout --signal=INT --kill-after=60 "$LIMIT" '
        'env --default-signal=INT python -m pytest "$@" '
        '--basetemp "/tmp/sync-process-$name" '
        "--ds=parishkit.sync.settings.test -p no:cacheprovider --require-no-skips "
        '-v --durations=30 --junitxml="test-results/sync-process-$name.xml" '
        '>"test-results/sync-process-$name.log" 2>&1 || status=$?'
    ]
    # Its failure is the job's, and nothing keeps it from running.
    assert not {"if", "continue-on-error"} & step.keys()
    assert "continue-on-error" not in job
    # Two lanes at once. The second is the whole run without exactly the
    # first's paths, so each test is in one of them, and in one only. The
    # first is in the foreground, as its tests are about signals.
    process = ["tests/hosttools/process", "tests/sync/host/process"]
    others = ["tests/hosttools", "tests/sync/host"]
    others += [f"--ignore={path}" for path in process]
    assert all((ROOT / path).is_dir() for path in process)
    lines = run.splitlines()
    assert lines[lines.index("}") + 1 :][:5] == [
        f"lane others {' '.join(others)} &",
        "others=$!",
        f"lane process {' '.join(process)}",
        'wait "$others" || true',
        "for p in /proc/[0-9]*; do",  # What is left, once both have ended.
    ]
    assert 'exit "$failed"' in run
    # The stop is told by timeout's statuses (124, 137 after the kill),
    # never by elapsed time, which $SECONDS rounds down.
    assert '[ "$status" = 124 ] || [ "$status" = 137 ]' in run
    assert '-ge "$LIMIT"' not in run
    # No watchdog thread in pytest: a tier P test forks from it (#2913).
    assert "faulthandler_timeout" not in run
    # pytest's output goes to a file, never the step's own: a process a
    # test leaves behind would hold that open and the step never end
    # (#2912's second hang). What is left is listed from /proc, never
    # killed, and the log's end is shown.
    assert "test-results/sync-process-left.txt" in run
    assert 'tail -n 300 "test-results/sync-process-$name.log"' in run
    commands = [line for line in run.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in commands if re.search(r"(?<![-\w])p?kill\s", line)]
    names = [step["name"] for step in job["steps"]]
    keep = steps["Retain the host tests' log and results"]
    assert names.index("Retain the host tests' log and results") == (
        names.index("Sync host tests, process tests included") + 1
    )
    assert keep["if"] == "${{ always() }}"
    assert keep["uses"].startswith("actions/upload-artifact@")
    kept = set(keep["with"]["path"].split())
    assert kept == {
        *(
            f"test-results/sync-process-{lane}.{kind}"
            for lane in ("process", "others")
            for kind in ("log", "xml")
        ),
        "test-results/sync-process-left.txt",
    }
    # Each in the results of its own lane, so both have to be there.
    check = steps["Check the process tests were collected"]["run"].splitlines()
    assert check == [
        f"grep -q 'classname=\"{module}\"' test-results/sync-process-{lane}.xml"
        for module, lane in (
            ("tests.sync.host.process.test_syscalls", "process"),
            ("tests.hosttools.process.test_recorded_release", "process"),
            ("tests.hosttools.test_guard", "others"),
        )
    ]
    assert needed_by(jobs, "sync-process") == ["sync"]


@pytest.mark.parametrize(
    ("process", "others", "failed"),
    [
        *((0, 0, 0), (1, 0, 1), (0, 1, 1), (124, 2, 1), (2, 137, 1)),
        # No test was collected.
        *((5, 0, 1), (0, 5, 1)),
        *((0, None, 1), (None, 0, 1)),
    ],
)
def test_a_failure_in_either_lane_of_sync_process_fails_it(
    tmp_path, process, others, failed
):
    """The step itself, as CI's bash runs it, with a pytest that only answers:
    both lanes end and are shown, whatever the other's end. With None the lane
    cannot write how it ended."""
    ends = {
        lane: f"mkdir test-results/sync-process-{lane}.end"
        if status is None
        else f"exit {status}"
        for lane, status in (("process", process), ("others", others))
    }
    fakes = {
        # As timeout's own: the program's status, or its own at the limit.
        "timeout": 'echo "limit $*"\nshift 3\nexec "$@"\n',
        "env": 'shift\nexec "$@"\n',
        "python": 'echo "ran $*"\ncase "$*" in\n'
        f"*--ignore=*) sleep 1; {ends['others']} ;;\n"
        f"*) {ends['process']} ;;\nesac\n",
    }
    for name, script in fakes.items():
        (tmp_path / name).write_text(f"#!/bin/bash\n{script}")
        (tmp_path / name).chmod(0o755)
    steps = {step["name"]: step for step in workflow_jobs()["sync-process"]["steps"]}
    step = steps["Sync host tests, process tests included"]
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={**step["env"], "PATH": f"{tmp_path}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    said = result.stdout
    assert result.returncode == failed, said + result.stderr
    for lane, status in (("process", process), ("others", others)):
        assert f"== lane {lane}: status {'none' if status is None else status} " in said
        stopped = f"::error::Sync host tests, lane {lane}, stopped: "
        assert (stopped in said) is (status in (124, 137))
        assert (
            "ran -m pytest tests/hosttools"
            in (tmp_path / f"test-results/sync-process-{lane}.log").read_text()
        )
    # The list of what is left comes last, once both lanes have ended.
    assert "== processes still in the container" in said.split("== lane process")[1]


def test_sync_process_installs_the_cosign_the_hosts_pin():
    """The shared tier P runs real cosign (tests/hosttools/process, #3526):
    sync-process installs the release and amd64 sha256 every product's host
    tools pin, checks the download against that sha256 before keeping it,
    and does so before the tests run."""
    from test_host_cosign_pins import pinned

    workflow = ci_workflow()
    steps = workflow["jobs"]["sync-process"]["steps"]
    names = [step["name"] for step in steps]
    install = steps[names.index("Install the pinned cosign")]
    assert names.index("Install the pinned cosign") < names.index(
        "Sync host tests, process tests included"
    )
    for product in ("sync", "stewardship"):
        version, pins = pinned(product)
        assert install["env"]["COSIGN_VERSION"] == version
        assert install["env"]["COSIGN_SHA256"] == pins["x86_64"][1]
    run = install["run"]
    assert "--proto =https" in run and "/cosign-linux-amd64" in run
    assert run.index("sha256sum -c") < run.index("/usr/local/bin/cosign")


def test_the_whole_update_test_has_a_container_of_its_own():
    """PS-R-018 and PS-R-019 for its recipe (#3830): run by compose-core
    alone, once the image it starts from is built."""
    recipe, test = (
        "tools/ci/whole-update-test.sh",
        "tests/stewardship/test_whole_update.py",
    )
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    steps = yaml.safe_load(ci)["jobs"]["stewardship-compose-core"]["steps"]
    runs = [step.get("run", "") for step in steps]
    built = next(n for n, run in enumerate(runs) if run.endswith("build web tests"))
    assert built < runs.index(f"{recipe} {test}")
    assert ci.count(recipe) == 1
    script = (ROOT / recipe).read_text()
    command = script.partition("\ndocker run ")[2]
    for part in (
        "--rm --init ",
        '--name "$name" ',
        "--network none ",
        "--pids-limit 512 ",
        "--user 0:0 --env HOME=/root ",
        "--cap-drop ALL ",
        "--security-opt no-new-privileges ",
        "source=$PWD,target=/checkout,readonly",
        "--env PARISHKIT_RUN_WHOLE_UPDATE_TEST=1 ",
        "--require-no-skips",
    ):
        assert part in command
    # And nothing that would loosen it.
    assert re.findall(r"--(?:cap-add|mount|security-opt)[ =](\S+)", command) == [
        *("CHOWN", "DAC_OVERRIDE", "FOWNER", "no-new-privileges"),
        '"type=bind,source=$PWD,target=/checkout,readonly"',
        '"type=bind,source=$older,target=/older-release,readonly"',
    ]
    for part in ("docker.sock", "--privileged", "--pid ", "--pid=", "--volume"):
        assert part not in script
    # A name no other run has; this build's own image, not the tag's; and the
    # exception to PS-R-019, explained.
    assert "$(date -u +%Y%m%dT%H%M%SZ)-$$" in script and '"$image" --signal' in command
    words = script.replace("\n# ", " ")
    assert "refuses anyone else" in words and "PS-R-019's proposed exception" in words
    # The image's marker, without which the test touches nothing.
    marker = re.search(r'^MARKER = Path\("(.+)"\)$', (ROOT / test).read_text(), re.M)
    assert f"touch {marker[1]}\nDOCKERFILE\n" in script
    # The one test that is left out without an older release, by its name.
    older = re.search(r"^older_test=(\w+)$", script, re.M)
    assert f"\ndef {older[1]}(" in (ROOT / test).read_text()


def test_a_change_to_what_the_whole_update_test_runs_runs_it():
    """compose-core runs for a change to any of it (#3830). The test loads the
    scripts and the modules it borrows from by their files' names, so that a
    rename could drop them from the path rules with nothing said."""
    runs = {
        "tools/ci/older_release.py",
        "tools/ci/whole-update-test.sh",
        "tools/release_tags.py",
        "tools/stewardship-prune-images.sh",
        "tools/stewardship-upgrade-host.sh",
        "tools/stewardship-ops/predeploy.sql",
        "tests/stewardship/test_whole_update.py",
        "tests/stewardship/test_prune_images_script.py",
        "tests/stewardship/test_upgrade_script.py",
    }
    for path in runs:
        assert (ROOT / path).exists(), path
        assert paths.classify([path], inputs=pinned.inputs())["compose"], path
        # A change since the last release has it update from that (#3842).
        assert f'"{path}"' in (ROOT / "tools/ci/older_release.py").read_text(), path


def test_sync_podman_runs_only_the_podman_fact_on_the_runner():
    """sync-podman (#2225) proves the Podman fact: conmon and aardvark-dns
    leave the Podman client's process group. It needs Podman, so it runs on
    the runner itself, with no container (the one named departure from
    R-PROC-16, which its harness narrows by refusing every signal).

    It follows decide's sync output as sync-tests does, with a time
    limit and contents: read only. Its gate is set by it alone, it never
    sets tier P's, and it runs only the Podman fact's directory, as root
    (as on the hosts), with no skip allowed, then checks it was
    collected. No other job needs it.
    """
    workflow = ci_workflow()
    jobs = workflow["jobs"]
    job = jobs["sync-podman"]
    assert job["needs"] == "decide"
    assert job["if"] == jobs["sync-tests"]["if"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert "container" not in job
    assert 0 < job["timeout-minutes"] <= 15
    assert job["permissions"] == {"contents": "read"}
    assert job["env"] == {SYNC_PODMAN_GATE: "1"}
    assert not gate_elsewhere(workflow, SYNC_PODMAN_GATE, "sync-podman")
    # Mutation check: the gate set at the workflow level is caught.
    assert gate_elsewhere(
        {**workflow, "env": {SYNC_PODMAN_GATE: "1"}}, SYNC_PODMAN_GATE, "sync-podman"
    )
    steps = {step["name"]: step for step in job["steps"]}
    run = steps["The Podman fact"]["run"]
    # As root, as on the hosts: sudo before pytest, once. (sudo before each
    # podman call would start a new session for it.)
    assert run.startswith(
        'sudo -E env "PATH=$PATH" python -m pytest tests/sync/host/podman '
    )
    assert run.count("sudo") == 1
    assert "--ds=parishkit.sync.settings.test" in run
    assert "--require-no-skips" in run
    check = steps["Check the Podman fact was collected"]["run"]
    assert "tests.sync.host.podman." in check
    # And the installer's facts (#2225 7.2e, 7.2f), in a file of their own.
    assert "tests.sync.host.podman.test_installer_facts" in check
    assert needed_by(jobs, "sync-podman") == []


# The command that runs Sync's browser and axe tests, and its collection
# gate: tests/sync/conftest.py collects tests/sync/browser only with it.
SYNC_BROWSER_GATE = "PARISHKIT_RUN_SYNC_BROWSER_TESTS"
SYNC_BROWSER_COMMAND = (
    "python -m pytest tests/sync/browser --ds=parishkit.sync.settings.test "
    "-p no:cacheprovider --require-no-skips -v "
    "--junitxml=test-results/sync-browser.xml"
)
# Every sync-browser-engine job of a full run, as (engine, shard), in the
# order they start: WebKit holds the gate.
SYNC_BROWSER_JOBS = [
    ("webkit", "1/5"),
    ("webkit", "2/5"),
    ("webkit", "3/5"),
    ("webkit", "4/5"),
    ("webkit", "5/5"),
    ("firefox", "1/6"),
    ("firefox", "2/6"),
    ("firefox", "3/6"),
    ("firefox", "4/6"),
    ("firefox", "5/6"),
    ("firefox", "6/6"),
    ("chromium", "1/4"),
    ("chromium", "2/4"),
    ("chromium", "3/4"),
    ("chromium", "4/4"),
]
ALL_ENGINES = "chromium firefox webkit"


def test_sync_browser_runs_sync_ui_checks_in_stewardships_browser_image():
    """sync-browser-engine runs Sync's browser and axe tests in every engine
    (#2458, #2490), one job per shard of an engine's tests (#2531).

    It follows decide's sync_browser output (#2665) in sync-tests' if
    shape, in Stewardship's
    pinned Playwright image (no second toolchain), and no skip passes. Each
    job has its own pytest process. No job but sync-browser needs it, so a
    red shard never skips anything else.
    """
    jobs = workflow_jobs()
    job = jobs["sync-browser-engine"]
    assert job["needs"] == "decide"
    assert job["if"] == jobs["sync-tests"]["if"].replace(
        "outputs.sync ", "outputs.sync_browser "
    )
    assert jobs["decide"]["outputs"]["sync_browser"] == (
        "${{ steps.paths.outputs.sync_browser }}"
    )
    assert job["timeout-minutes"] == 15
    engine = jobs["stewardship-browser-engine"]
    for key in ("container", "defaults"):
        assert job[key] == engine[key], key
    assert job["env"] == {"HOME": "/root"}
    steps = {step.get("name"): step for step in job["steps"]}
    names = list(steps)
    install = steps["Install browser test dependencies"]
    assert install["env"] == {"ENGINE": "${{ matrix.run.engine }}"}
    assert "-r requirements/browser.txt" in install["run"]
    assert "npm ci --ignore-scripts --prefix tests/sync/browser" in install["run"]
    assert 'python -m playwright install "$ENGINE"' in install["run"]
    node = next(
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/setup-node")
    )
    assert (
        node["with"]["cache-dependency-path"] == "tests/sync/browser/package-lock.json"
    )
    run = steps["Sync browser and accessibility tests"]
    assert run["env"] == {
        SYNC_BROWSER_GATE: "1",
        "PARISHKIT_SYNC_BROWSER_ENGINES": "${{ matrix.run.engine }}",
        "PARISHKIT_SYNC_BROWSER_SHARD": "${{ matrix.run.shard }}",
        "LIMIT": "660",
    }
    # The tests' own limit, with the time to end after it, leaves the job at
    # least three minutes for setup and the results.
    assert job["timeout-minutes"] * 60 >= 660 + 30 + 180
    (command,) = [row for row in run["run"].splitlines() if "pytest" in row]
    assert command == (
        f'timeout --signal=INT --kill-after=30 "$LIMIT" {SYNC_BROWSER_COMMAND}'
        " || status=$?"
    )
    # Nothing follows the tests but the failed shard's results, whose name
    # no other shard uses.
    assert names[-2:] == [
        "Sync browser and accessibility tests",
        "Retain the shard's results",
    ]
    retain = steps["Retain the shard's results"]
    assert retain["if"] == "${{ failure() }}"
    assert retain["uses"].startswith("actions/upload-artifact@")
    assert retain["with"]["name"] == (
        "sync-browser-${{ matrix.run.engine }}-${{ strategy.job-index }}"
    )
    assert f"--junitxml={retain['with']['path']}" in run["run"]
    # The fonts are checked before the tests they protect.
    assert names.index("Require the runner's DejaVu fonts") < names.index(
        "Sync browser and accessibility tests"
    )
    assert needed_by(jobs, "sync-browser-engine") == ["sync-browser"]


def test_sync_browser_runs_exactly_the_planned_jobs():
    """The matrix is decide's plan (tools/ci/sync_browser.py, #3334),
    written on every run, and the label that asks for every engine is
    Stewardship's (#2788): one label, both products. max-parallel limits a
    dispatched run, which shares the runner pool with Stewardship's jobs, to
    3, and lets a pull request run every shard at once."""
    jobs = workflow_jobs()
    assert jobs["sync-browser-engine"]["strategy"] == {
        "fail-fast": False,
        "max-parallel": "${{ github.event_name == 'pull_request' && 8 || 3 }}",
        "matrix": {"run": "${{ fromJSON(needs.decide.outputs.sync_browser_jobs) }}"},
    }
    for output in ("sync_browser_jobs", "sync_browser_engines"):
        assert jobs["decide"]["outputs"][output] == (
            f"${{{{ steps.sync_browser.outputs.{output} }}}}"
        )
    steps = {step.get("id"): step for step in jobs["decide"]["steps"]}
    plan = steps["sync_browser"]
    assert set(plan) == {"name", "id", "env", "run"}  # Unconditional.
    assert plan["env"] == steps["browser"]["env"]
    assert ALL_ENGINES_LABEL in plan["env"]["ALL_ENGINES"]
    assert plan["run"] == (
        'python tools/ci/sync_browser.py --event "$EVENT" '
        '--all-engines "$ALL_ENGINES" --output "$GITHUB_OUTPUT"'
    )


@pytest.mark.parametrize(
    ("event", "label", "jobs", "engines"),
    [
        ("pull_request", "false", SYNC_BROWSER_JOBS[-4:], "chromium"),
        ("pull_request", "true", SYNC_BROWSER_JOBS, ALL_ENGINES),
        # Every other run tests every engine, whatever the label says.
        ("workflow_dispatch", "false", SYNC_BROWSER_JOBS, ALL_ENGINES),
        ("workflow_dispatch", "true", SYNC_BROWSER_JOBS, ALL_ENGINES),
        ("push", "false", SYNC_BROWSER_JOBS, ALL_ENGINES),
        ("PULL_REQUEST", "false", SYNC_BROWSER_JOBS, ALL_ENGINES),
        ("", "false", SYNC_BROWSER_JOBS, ALL_ENGINES),
    ],
)
def test_only_a_pull_request_narrows_syncs_browser_engines(
    tmp_path, event, label, jobs, engines
):
    """A pull request's run tests Chromium alone unless labelled; any other
    run every shard of every engine (#3334). A missing shard's tests would
    never run, and nothing else would show it (#2531). Run as validate does,
    with the standard library only."""
    output = tmp_path / "output"
    output.write_text("sync_browser=true\n")
    result = subprocess.run(
        [
            *(sys.executable, "-I", "-S", str(SYNC_BROWSER), "--event", event),
            *("--all-engines", label, "--output", str(output)),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    first, planned, tested = output.read_text().splitlines()
    assert first == "sync_browser=true"
    name, _, value = planned.partition("=")
    assert name == "sync_browser_jobs"
    # The keys' order gives the jobs' names: "(webkit, 2/3)".
    assert [tuple(job.items()) for job in json.loads(value)] == [
        (("engine", engine), ("shard", shard)) for engine, shard in jobs
    ]
    assert tested == f"sync_browser_engines={engines}"
    assert result.stdout == (
        f"CI_SYNC_BROWSER_PLAN {event}: {len(jobs)} job(s) testing {engines}\n"
    )


@pytest.mark.parametrize("label", ["", "yes"])
def test_syncs_browser_plan_refuses_an_unknown_label_value(tmp_path, label):
    """Anything but true or false fails validate rather than narrowing."""
    output = str(tmp_path / "output")
    result = subprocess.run(
        [
            *(sys.executable, "-I", str(SYNC_BROWSER), "--event", "pull_request"),
            *("--all-engines", label, "--output", output),
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 2
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize(
    ("status", "elapsed", "stopped"),
    [
        (0, 0, False),
        (1, 5, False),
        (124, 660, True),
        (124, 659, True),
        (137, 690, True),
        (0, 661, False),
        (1, 700, False),
    ],
)
def test_a_sync_browser_run_past_its_limit_says_so(tmp_path, status, elapsed, stopped):
    """The step fails as pytest did; a run its limit ended says what was
    stopped, the limit and the time spent. ``timeout`` is a stand-in, which
    ends at once and moves bash's clock on."""
    (step,) = [
        step
        for step in workflow_jobs()["sync-browser-engine"]["steps"]
        if step.get("name") == "Sync browser and accessibility tests"
    ]
    stand_in = f"timeout() {{ SECONDS=$((SECONDS + {elapsed})); return {status}; }}\n"
    result = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", stand_in + step["run"]],
        env={**os.environ, "LIMIT": step["env"]["LIMIT"]},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == status, result.stderr
    # Told by timeout's statuses, never by elapsed time, which $SECONDS
    # rounds down (#2929).
    assert '[ "$status" -eq 124 ] || [ "$status" -eq 137 ]' in step["run"]
    assert '-ge "$LIMIT"' not in step["run"]
    message = re.search(
        r"^::error::Sync browser tests stopped: limit 660s, elapsed (\d+)s "
        rf"\(status {status}\)$",
        result.stdout,
        re.M,
    )
    assert bool(message) == stopped
    if stopped:
        assert int(message[1]) >= elapsed


def test_sync_browser_requires_every_engine():
    """sync-browser keeps one check name for every engine's result, as
    stewardship-browser does (release evidence requires it by name), but it
    can only pass when decide, validate and every planned job passed, and, outside
    a pull request, only when every engine was planned (#3334). When no path the
    browser jobs can see changed (sync_browser, #2665) it is skipped by its
    own if, never green: Sync evidence reads
    its success as "the engines ran" (#2490). Only the sync aggregate needs
    it, and judges that skip."""
    jobs = workflow_jobs()
    job = jobs["sync-browser"]
    assert "name" not in job and "name" not in jobs["sync-browser-engine"]
    assert job["needs"] == ["decide", "validate", "sync-browser-engine"]
    assert job["if"] == (
        "${{ always() && github.event_name != 'push' && "
        "needs.decide.outputs.sync_browser != 'false' }}"
    )
    step, engines = job["steps"]
    # The second step runs whenever the first passed; nothing may bypass it.
    assert set(engines) == {"name", "env", "run"}
    assert engines["env"] == {
        "EVENT": "${{ github.event_name }}",
        "ENGINES": "${{ needs.decide.outputs.sync_browser_engines }}",
    }
    assert step["env"] == {
        "ENGINE_RESULT": "${{ needs.sync-browser-engine.result }}",
        "DECIDE_RESULT": "${{ needs.decide.result }}",
        "VALIDATE_RESULT": "${{ needs.validate.result }}",
    }
    script = step["run"]
    # One way out but failure: every result success. No skip path.
    assert "exit 0" not in script
    assert "skipped" not in script
    for results in itertools.product(RESULTS, repeat=3):
        names = ("DECIDE_RESULT", "VALIDATE_RESULT", "ENGINE_RESULT")
        completed = subprocess.run(
            ["bash", "-e", "-c", script],
            env={"PATH": os.environ["PATH"], **dict(zip(names, results, strict=True))},
            capture_output=True,
            text=True,
            timeout=30,
        )
        passes = results == ("success",) * 3
        assert (completed.returncode == 0) is passes, results
    assert needed_by(jobs, "sync-browser") == ["sync"]


def test_syncs_browser_gate_requires_every_engine_outside_a_pull_request():
    """sync-browser fails a run whose plan lacks an engine (#3334), unless
    it is a pull request's, which then names the label that adds them."""
    step = workflow_jobs()["sync-browser"]["steps"][1]
    plans = [ALL_ENGINES, "chromium", "chromium firefox", "", "webkit firefox chromium"]
    for event in ("pull_request", "workflow_dispatch", "push", ""):
        for engines in plans:
            completed = subprocess.run(
                ["bash", "-e", "-c", step["run"]],
                env={"PATH": os.environ["PATH"], "EVENT": event, "ENGINES": engines},
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            # An empty plan is a fault in decide, in a pull request too.
            passes = engines == ALL_ENGINES or (event == "pull_request" and engines)
            assert (completed.returncode == 0) is bool(passes), (event, engines)
            if event == "pull_request" and engines != ALL_ENGINES:
                assert ALL_ENGINES_LABEL in completed.stdout


def test_sync_image_builds_and_smoke_tests_without_publishing():
    """sync-image (#2209) builds Sync's image as the release does and runs
    the built-image tests and the smoke test under Podman on Ubuntu 24.04
    (the VMs' Podman 4.9; ubuntu-latest is newer).

    Stewardship's conditions: sync-tests' ``if`` shape (no ``||``) over its
    own output, sync_image, which is sync_browser's plus the image's own
    inputs and whatever else the image ships (#2665); a time limit;
    contents: read only; and no registry login, push or secret. Only the
    sync aggregate needs it, so a red image never skips anything else. Its
    built-image gate is set nowhere else, so no other run collects those
    tests (they would fail under --require-no-skips without an image).
    """
    jobs = workflow_jobs()
    job = jobs["sync-image"]
    assert job["needs"] == "decide"
    assert job["if"] == jobs["sync-tests"]["if"].replace(
        "outputs.sync ", "outputs.sync_image "
    )
    assert "||" not in job["if"]
    assert jobs["decide"]["outputs"]["sync_image"] == (
        "${{ steps.paths.outputs.sync_image }}"
    )
    assert job["runs-on"] == "ubuntu-24.04"
    assert 0 < job["timeout-minutes"] <= 30
    assert job["permissions"] == {"contents": "read"}
    # bash (not the implicit bash -e) so each step's pipes fail with pipefail.
    assert job["defaults"] == {"run": {"shell": "bash"}}
    assert all("shell" not in step for step in job["steps"])
    text = yaml.safe_dump(job)
    for forbidden in ("secrets.", "docker login", "podman login", " push", "GH_TOKEN"):
        assert forbidden not in text, forbidden
    assert needed_by(jobs, "sync-image") == ["sync"]
    steps = {step.get("name"): step for step in job["steps"]}
    names = list(steps)
    # Docker Hub pulls go through the mirror, and the daemon uses its
    # classic store (whose image ID podman load keeps), before any pull.
    mirror = steps["Pull Docker Hub images through a mirror"]["run"]
    assert "tools/ci-docker-mirror.sh" in mirror
    assert 'location = "mirror.gcr.io"' in mirror
    assert names.index("Pull Docker Hub images through a mirror") < names.index(
        "Build the Sync image"
    )
    build = steps["Build the Sync image"]["run"]
    assert "--file deploy/sync/Dockerfile" in build and "--iidfile" in build
    assert "docker save" in steps["Load the image into Podman"]["run"]
    tests = steps["Built-image tests"]
    assert tests["env"]["PARISHKIT_RUN_SYNC_IMAGE_TESTS"] == "1"
    assert tests["env"]["SYNC_IMAGE_RUNTIME"] == "podman"
    assert "--require-no-skips" in tests["run"]
    smoke = steps["Smoke test behind the paired Caddy"]
    assert smoke["run"] == 'deploy/sync/smoke.sh "$IMAGE" "$VERSION"'
    assert smoke["env"]["SYNC_IMAGE_RUNTIME"] == "podman"
    workflow = ci_workflow()
    del workflow["jobs"]["sync-image"]
    assert "PARISHKIT_RUN_SYNC_IMAGE_TESTS" not in yaml.safe_dump(workflow)


def test_sync_tests_never_collect_the_browser_tests():
    """sync-tests runs without the browser gate, so it collects none of them.

    Under --require-no-skips a collected-but-skipped browser test would fail
    sync-tests; the gate keeps tests/sync/browser out of that run instead.
    """
    workflow = ci_workflow()
    # Only sync-browser-engine sets the gate: not another job, nor a
    # workflow-level env that every job (sync-tests among them) would inherit.
    del workflow["jobs"]["sync-browser-engine"]
    assert SYNC_BROWSER_GATE not in yaml.safe_dump(workflow)


def test_a_sync_only_change_runs_only_lint_and_sync_jobs():
    """Every validate step after the lint steps follows Stewardship's output.

    Checkout, installation and lint run for everything; each pytest or
    Django step is skipped when its output is false, as are the heavy jobs
    (their groups are all false for a Sync-only change, as
    test_a_sync_only_change_runs_only_sync shows), which leaves Sync's own
    jobs, sync-tests, sync-process, sync-podman, sync-browser-engine,
    sync-browser and sync-image, and their aggregate, sync.
    """
    steps = validate_steps()
    gated = {
        "Fast contracts beside the non-database suite or its split",
        "Tests that read the release files",
        "Migration drift",
    }
    for name in gated:
        assert "needs.decide.outputs.stewardship != 'false'" in steps[name]["if"], name
    # And one only Statements' own paths run (#3413).
    statements = "Shared tests that read Statements' files"
    assert "needs.decide.outputs.statements != 'false'" in steps[statements]["if"]
    # Nor does decide select database tests (#3334).
    (select,) = [
        step
        for step in workflow_jobs()["decide"]["steps"]
        if step.get("id") == "select"
    ]
    assert "steps.paths.outputs.postgresql == 'true'" in select["if"]
    # The complete non-database suite runs pytest through quality_ci (#2860).
    runners = {
        name
        for name, step in steps.items()
        if any(
            word in step.get("run", "")
            for word in ("pytest", "django", "quality_ci baseline ")
        )
    }
    assert runners == {*gated, statements}


def test_the_help_check_is_a_pull_request_job_nothing_needs():
    """The help check (#3017) reads a pull request's description, which a
    dispatch has none of: run there it would fail every nightly and release
    evidence run. It is a job of its own that no job needs, so a missing
    description line never skips the heavy jobs; it follows decide's
    Stewardship output, reports even when decide failed, and never goes
    advisory. The pull request's number comes through env, never
    interpolated into its script."""
    jobs = workflow_jobs()
    job = jobs["help-check"]
    assert jobs["decide"]["outputs"]["stewardship"] == (
        "${{ steps.paths.outputs.stewardship }}"
    )
    assert job["needs"] == "decide"
    assert job["if"] == (
        "${{ !cancelled() && github.event_name == 'pull_request' "
        "&& needs.decide.outputs.stewardship != 'false' }}"
    )
    assert needed_by(jobs, "help-check") == []
    assert job["timeout-minutes"] <= 10
    assert job["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert "pull-requests" not in jobs["validate"]["permissions"]
    assert "continue-on-error" not in job
    assert not [step for step in job["steps"] if "continue-on-error" in step]
    (check,) = [step for step in job["steps"] if step.get("id") == "help"]
    assert "if" not in check
    assert check["env"]["NUMBER"] == "${{ github.event.pull_request.number }}"
    assert "${{" not in check["run"]
    assert "--base HEAD^1 --body-file" in check["run"]
    assert check["run"].rstrip().endswith('exit "$status"')
    assert job["steps"][0]["with"]["fetch-depth"] == 2
    # The same installation as validate.
    validate = validate_steps()
    setup = {step["name"]: step for step in job["steps"]}
    for name in ("Set up Python", "Install dependencies"):
        assert setup[name] == validate[name], name
    assert not any("help.coverage" in step.get("run", "") for step in validate.values())


# The sync aggregate's (#2814) result variables and the decide output
# variable that may skip each job on purpose.
SYNC_GATE = {
    "TESTS_RESULT": "SYNC_RUN",
    "PROCESS_RESULT": "SYNC_RUN",
    "BROWSER_RESULT": "BROWSER_RUN",
    "IMAGE_RESULT": "IMAGE_RUN",
}
# Each job's skip variable, every one of which a case sets.
SYNC_RUNS = ("SYNC_RUN", "BROWSER_RUN", "IMAGE_RUN")
RESULTS = pinned.RESULTS
MAIN = "refs/heads/main"
# Stewardship's gate contexts plus the Stewardship-only dispatches, the
# ones that skip Sync's jobs whatever the paths.
SYNC_CONTEXTS = (
    *pinned.CONTEXTS,
    ("workflow_dispatch", "", "affected", "stewardship"),
    ("pull_request", "false", "", "stewardship"),
)


def sync_gate_passes(env):
    """The sync aggregate's contract: every job passed or was skipped on purpose.

    Nothing passes unless decide and validate did, even when every job ran
    and succeeded beside them (#3334), nor when decide's output for a job is
    neither true nor false. A skip is on purpose only when that output is
    false, in a ready pull request, an "affected" dispatch or a
    Stewardship-only dispatch of main. A Stewardship-only dispatch of any
    other ref (even an "affected" one) skips Sync's jobs whatever its paths,
    so it fails, as do drafts, default dispatches, and
    failed, cancelled or missing results.
    """
    if not env["DECIDE_RESULT"] == env["VALIDATE_RESULT"] == "success":
        return False
    if any(env[run] not in ("true", "false") for run in SYNC_RUNS):
        return False
    allowed = (
        (env["EVENT"] == "pull_request" and env["DRAFT"] == "false")
        or (
            env["EVENT"] == "workflow_dispatch"
            and (env["JOBS"] == "affected" or env["PRODUCT"] == "stewardship")
        )
    ) and not (env["PRODUCT"] == "stewardship" and env["REF"] != MAIN)
    return all(
        env[result] == "success"
        or (allowed and env[run] == "false" and env[result] == "skipped")
        for result, run in SYNC_GATE.items()
    )


def sync_gate_step():
    """The sync aggregate's only step."""
    (step,) = workflow_jobs()["sync"]["steps"]
    return step


def sync_gate_cases():
    """The gate's inputs in two crossings, each small enough to run quickly.

    The context crossing judges when a skip may be on purpose: every
    context, ref and validate result, with every job filter-skipped, every
    job passed, or one failed. The job crossing judges each job's result
    against its own output: each job's every result (the others passed),
    and every result shared by all four, with each of the three outputs
    true, false or missing and validate passed or failed, in a ready pull
    request (where a skip may be on purpose) and a draft (where none is).
    """
    skipped = {
        **dict.fromkeys(SYNC_GATE, "skipped"),
        **dict.fromkeys(SYNC_RUNS, "false"),
    }
    passed = {**dict.fromkeys(SYNC_GATE, "success"), **dict.fromkeys(SYNC_RUNS, "true")}
    failed = {**passed, "TESTS_RESULT": "failure"}
    for jobs, validate, context, ref in itertools.product(
        (skipped, passed, failed),
        ("success", "failure"),
        SYNC_CONTEXTS,
        pinned.REFS,
    ):
        yield {
            **jobs,
            "DECIDE_RESULT": "success",
            "VALIDATE_RESULT": validate,
            **dict(zip(("EVENT", "DRAFT", "JOBS", "PRODUCT"), context, strict=True)),
            "REF": ref,
        }
    results = [
        {**dict.fromkeys(SYNC_GATE, "success"), name: value}
        for name in SYNC_GATE
        for value in RESULTS
    ]
    results += [dict.fromkeys(SYNC_GATE, value) for value in RESULTS]
    for result, runs, validate, draft in itertools.product(
        results,
        itertools.product(("true", "false", ""), repeat=len(SYNC_RUNS)),
        ("success", "failure"),
        ("false", "true"),
    ):
        yield {
            **result,
            **dict(zip(SYNC_RUNS, runs, strict=True)),
            "DECIDE_RESULT": "success",
            "VALIDATE_RESULT": validate,
            "EVENT": "pull_request",
            "DRAFT": draft,
            "JOBS": "",
            "PRODUCT": "",
            "REF": "refs/pull/1/merge",
        }


def run_sync_gate(env):
    """Run the gate step as Actions does (bash -e); return the process."""
    return subprocess.run(
        ["bash", "-e", "-c", sync_gate_step()["run"]],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_sync_aggregate_is_one_gate_over_every_sync_job():
    """sync (#2814) needs decide, validate and Sync's four other jobs, sync-browser
    standing for its engines, and always runs but on a push, so the branch
    ruleset can require it: it reports on every pull request. sync-podman is
    not needed (a runner fact, #2225), and nothing needs sync."""
    jobs = workflow_jobs()
    job = jobs["sync"]
    assert "name" not in job
    assert job["needs"] == [
        "decide",
        "validate",
        "sync-tests",
        "sync-process",
        "sync-browser",
        "sync-image",
    ]
    assert job["if"] == "${{ always() && github.event_name != 'push' }}"
    assert 0 < job["timeout-minutes"] <= 5
    assert job["permissions"] == {"contents": "read"}
    assert needed_by(jobs, "sync") == []
    assert sync_gate_step()["env"] == {
        "TESTS_RESULT": "${{ needs.sync-tests.result }}",
        "PROCESS_RESULT": "${{ needs.sync-process.result }}",
        "BROWSER_RESULT": "${{ needs.sync-browser.result }}",
        "IMAGE_RESULT": "${{ needs.sync-image.result }}",
        "DECIDE_RESULT": "${{ needs.decide.result }}",
        "VALIDATE_RESULT": "${{ needs.validate.result }}",
        "SYNC_RUN": "${{ needs.decide.outputs.sync }}",
        "BROWSER_RUN": "${{ needs.decide.outputs.sync_browser }}",
        "IMAGE_RUN": "${{ needs.decide.outputs.sync_image }}",
        "EVENT": "${{ github.event_name }}",
        "DRAFT": "${{ github.event.pull_request.draft }}",
        "JOBS": "${{ inputs.jobs }}",
        "PRODUCT": "${{ inputs.product }}",
        "REF": "${{ github.ref }}",
    }


def test_sync_aggregate_truth_table():
    """The gate's exit status matches sync_gate_passes on every case.

    As test_quality_paths does for Stewardship's gates: the cases run in
    one shell, each in its own ``set -e`` subshell that assigns every input,
    with only PATH inherited (no GITHUB_OUTPUT to write to).
    """
    step = sync_gate_step()
    cases = list(sync_gate_cases())
    script = "".join(
        "(set -e; "
        + " ".join(f"{name}={shlex.quote(value)};" for name, value in env.items())
        + ' eval "$1") >/dev/null 2>&1; echo $?\n'
        for env in cases
    )
    completed = subprocess.run(
        ["sh", "-s", step["run"]],
        input=script,
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    codes = completed.stdout.split()
    assert len(codes) == len(cases)
    wrong = [
        env
        for env, code in zip(cases, codes, strict=True)
        if (code == "0") is not sync_gate_passes(env)
    ]
    assert not wrong, (len(wrong), wrong[:3])


# A ready pull request whose paths cannot affect Sync: every Sync job
# filter-skipped.
FILTER_SKIP = {
    **dict.fromkeys(SYNC_GATE, "skipped"),
    **dict.fromkeys(SYNC_RUNS, "false"),
    "DECIDE_RESULT": "success",
    "VALIDATE_RESULT": "success",
    "EVENT": "pull_request",
    "DRAFT": "false",
    "JOBS": "",
    "PRODUCT": "",
    "REF": "refs/pull/1/merge",
}


def test_sync_aggregate_passes_a_filter_skip():
    """A Stewardship-only pull request's skipped Sync jobs pass, and say so."""
    completed = run_sync_gate(FILTER_SKIP)
    assert completed.returncode == 0, completed.stdout
    assert completed.stdout.count("skipped intentionally") == 4


def test_sync_aggregate_judges_each_job_by_its_own_output():
    """Shared code outside Sync's closure runs only sync-image (sync=false,
    sync_image=true): the other skips pass and the image must pass."""
    env = {**FILTER_SKIP, "IMAGE_RUN": "true", "IMAGE_RESULT": "success"}
    assert run_sync_gate(env).returncode == 0
    completed = run_sync_gate({**env, "IMAGE_RESULT": "skipped"})
    assert completed.returncode == 1
    assert "::error::sync-image did not pass: skipped" in completed.stdout


def test_sync_aggregate_passes_the_browser_and_image_skips_of_a_tests_only_change():
    """A host-tooling or tests-only Sync change (#2665) runs sync-tests and
    sync-process but neither the browser shards nor the image: with
    sync_browser and sync_image false those skips pass as filter skips,
    each judged by its own output, while the jobs that ran must pass."""
    env = {
        **FILTER_SKIP,
        "SYNC_RUN": "true",
        "TESTS_RESULT": "success",
        "PROCESS_RESULT": "success",
    }
    completed = run_sync_gate(env)
    assert completed.returncode == 0, completed.stdout
    for job in ("sync-browser", "sync-image"):
        assert f"No changed path can affect {job}" in completed.stdout
    # The browser skip passes on sync_browser alone, not on sync's output:
    # with sync_browser true a skipped sync-browser is a needs skip.
    completed = run_sync_gate({**env, "BROWSER_RUN": "true"})
    assert completed.returncode == 1
    assert "::error::sync-browser did not pass: skipped" in completed.stdout
    # A docs-only change that only Stewardship reads skips every Sync job.
    assert run_sync_gate(FILTER_SKIP).returncode == 0


@pytest.mark.parametrize("result", ["failure", "cancelled"])
@pytest.mark.parametrize("job", ["sync-tests", "sync-process", "sync-browser"])
def test_sync_aggregate_fails_a_failed_or_cancelled_need(job, result):
    """A Sync job that failed or was cancelled fails the gate, and the jobs
    a failed or cancelled need skipped (outputs true) fail it too."""
    variable = {
        "sync-tests": "TESTS_RESULT",
        "sync-process": "PROCESS_RESULT",
        "sync-browser": "BROWSER_RESULT",
    }[job]
    env = {
        **FILTER_SKIP,
        **dict.fromkeys(SYNC_GATE, "success"),
        **dict.fromkeys(SYNC_RUNS, "true"),
        variable: result,
    }
    completed = run_sync_gate(env)
    assert completed.returncode == 1
    assert f"::error::{job} did not pass: {result}" in completed.stdout
    # A needs skip: the job was skipped though its output said run.
    completed = run_sync_gate({**env, variable: "skipped"})
    assert completed.returncode == 1


def test_sync_aggregate_requires_decide_and_validate():
    """Whatever Sync's jobs did, nothing passes without both (#3334): not
    the skips a failed decide leaves, its outputs empty, not a filter's
    skips, and not jobs that all passed beside a validate that failed."""
    skipped = {**FILTER_SKIP, **dict.fromkeys(SYNC_RUNS, "")}
    passed = {
        **FILTER_SKIP,
        **dict.fromkeys(SYNC_GATE, "success"),
        **dict.fromkeys(SYNC_RUNS, "true"),
    }
    for decided, validated in itertools.product(RESULTS, RESULTS):
        results = {"DECIDE_RESULT": decided, "VALIDATE_RESULT": validated}
        both = decided == validated == "success"
        for env in (skipped, FILTER_SKIP, passed):
            completed = run_sync_gate({**env, **results})
            passes = both and env is not skipped
            assert (completed.returncode == 0) is passes, (results, env)
            if not both:
                named = f"(decide: {decided}, validate: {validated})"
                assert named in completed.stdout
    # An empty decision passes nothing, though every job ran.
    completed = run_sync_gate({**passed, "IMAGE_RUN": ""})
    assert completed.returncode == 1
    assert "decide did not say whether to run sync-image" in completed.stdout


@pytest.mark.parametrize(
    ("event", "draft", "jobs", "product", "ref", "passes"),
    [
        # A ready pull request: the filter's skip is intentional.
        ("pull_request", "false", "", "", "refs/pull/1/merge", True),
        # A draft's is not (drafts are not merge evidence).
        ("pull_request", "true", "", "", "refs/pull/1/merge", False),
        # An "affected" dispatch, on a branch or main.
        ("workflow_dispatch", "", "affected", "all", "refs/heads/pr/topic", True),
        ("workflow_dispatch", "", "affected", "all", MAIN, True),
        # A Stewardship-only dispatch of main skips Sync's jobs on purpose.
        ("workflow_dispatch", "", "all", "stewardship", MAIN, True),
        ("workflow_dispatch", "", "affected", "stewardship", MAIN, True),
        # Off main it skips them whatever the branch changed: red.
        ("workflow_dispatch", "", "all", "stewardship", "refs/heads/pr/x", False),
        ("workflow_dispatch", "", "affected", "stewardship", "refs/heads/x", False),
        # A full dispatch never skips on purpose, nor does a Sync-only one.
        ("workflow_dispatch", "", "all", "all", MAIN, False),
        ("workflow_dispatch", "", "all", "sync", MAIN, False),
    ],
)
def test_sync_aggregate_accepts_a_skip_only_in_its_three_contexts(
    event, draft, jobs, product, ref, passes
):
    """Each leg of the skip rule, and the Stewardship-only dispatch off main."""
    env = {
        **FILTER_SKIP,
        "EVENT": event,
        "DRAFT": draft,
        "JOBS": jobs,
        "PRODUCT": product,
        "REF": ref,
    }
    completed = run_sync_gate(env)
    assert (completed.returncode == 0) is passes, completed.stdout
    if passes and product == "stewardship":
        assert completed.stdout.count("this run is not Sync evidence") == 4
    # Off main, the red gate says why rather than only that each job skipped.
    off_main = product == "stewardship" and ref != MAIN
    assert ("Sync evidence only on main, not on " + ref in completed.stdout) is (
        off_main
    )
