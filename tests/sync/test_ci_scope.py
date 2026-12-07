"""Trip-wires for how CI scopes Sync's jobs (#2665), run in Sync's own run.

tools/ci/affected.py skips Sync's jobs for paths they cannot read: docs no
Sync test reads skip them all, and the browser and image jobs run only for
what they can see. tests/test_ci_affected.py pins those rules, but it runs
only in Stewardship's validate steps, which a Sync-only pull request skips.
The checks here guard what a Sync change alone can break, so sync-tests
runs them (#2665 review S1): a new docs read in Sync's run, and a Sync job
whose own tests would not run it. They read the repository only.
"""

import ast
import functools
import importlib.util
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def load_affected():
    """tools/ci/affected.py, loaded by path as CI and release_evidence.py
    load it (stdlib only, no Stewardship import)."""
    spec = importlib.util.spec_from_file_location(
        "sync_ci_scope_affected", ROOT / "tools" / "ci" / "affected.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


affected = load_affected()
# This private copy is called only on the checkout, so the parsed closures
# and ignore rules are built once rather than per changed file (#2665
# review S3: the job-target check took about 37 s, in every Sync run).
# decide_paths looks these up as module globals, so it uses the cache.
for _name in ("sync_modules", "sync_browser_modules", "image_rules"):
    setattr(affected, _name, functools.cache(getattr(affected, _name)))


def no_stewardship_groups(changed, root):
    """A Stewardship classification that runs nothing: these checks judge
    Sync's outputs, and Sync's run never imports Stewardship's classifier."""
    return dict.fromkeys(affected.GROUPS, False)


def string_constants(path):
    """Every string constant in one Python file but its docstrings."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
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
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


# A string that names something under docs/; the bare "docs" a path built
# from segments starts with is matched separately.
DOCS_NAME = re.compile(r"(?:^|/)docs/")
# Every module Sync's run loads that names docs/, and the names. Each names
# a path SYNC_READS_DOCS covers: the bare "docs" build
# ROOT / "docs" / "specs" / "sync" / "ui" / "prototypes" (and, in the shared
# tests/test_prototypes.py, Stewardship's prototypes too, which
# Stewardship's run also checks). A new docs read fails here until
# SYNC_READS_DOCS and this table name it.
SYNC_DOCS_READERS = {
    "tests/sync/test_prototype_family_layer.py": [
        "docs/specs/sync/ui/prototypes/static/parishkit.css"
    ],
    "tests/sync/test_prototype_family_script.py": ["docs"],
    "tests/test_browser_floor.py": ["docs/specs/ui-conventions/spec.md"],
    "tests/test_prototypes.py": ["docs", "docs"],
}
# These checks name docs/ paths themselves, and read none.
SELF = Path(__file__).resolve().relative_to(ROOT).as_posix()


def test_sync_reads_only_the_docs_it_declares():
    """The only docs Sync's run loads are SYNC_READS_DOCS, so a change to
    any other doc may skip every Sync job. Every module Sync's import
    closure reaches is scanned, the shared tests the Sync run collects
    (SYNC_SHARED_TESTS) among them."""
    modules = affected.sync_modules(ROOT)
    assert modules and "tests/test_prototypes.py" in modules
    found = {
        path: names
        for path in sorted(modules - {SELF})
        if (
            names := [
                text
                for text in string_constants(ROOT / path)
                if text == "docs" or DOCS_NAME.search(text)
            ]
        )
    }
    assert found == SYNC_DOCS_READERS
    for names in found.values():
        for name in names:
            assert name == "docs" or affected.matches(name, affected.SYNC_READS_DOCS)
    for path in (
        "tests/sync/test_prototype_family_script.py",
        "tests/test_prototypes.py",
    ):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert '"docs" / "specs" / "sync" / "ui" / "prototypes"' in text, path
    # Nothing the browser jobs load names docs/ at all.
    assert not set(found) & affected.sync_browser_modules(ROOT)


def test_sync_image_ships_no_documentation():
    """Nothing under docs/ reaches Sync's image, so no doc runs sync-image
    (README.md, at the root, is the package's long description)."""
    rules = affected.image_rules(ROOT)
    assert rules is not None
    docs = [
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "docs").rglob("*")
        if path.is_file()
    ]
    assert docs
    assert not [path for path in docs if affected.image_ships(path, rules)]
    assert affected.image_ships("README.md", rules)


# The validate output each Sync job follows, read from its `if`.
OUTPUT = re.compile(r"needs\.validate\.outputs\.(sync\w*) != 'false'")
# A test directory a job's pytest command runs, under tests/sync.
TARGET = re.compile(r"pytest (tests/sync[\w/]*)")


def sync_job_targets():
    """{job: (output, [test directories])} for every ci.yml job that follows
    a Sync output and runs pytest on part of tests/sync."""
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    found = {}
    for name, job in jobs.items():
        outputs = OUTPUT.findall(job.get("if", ""))
        targets = [
            target
            for step in job.get("steps", ())
            for target in TARGET.findall(step.get("run", ""))
        ]
        if outputs and targets:
            (output,) = outputs
            found[name] = (output, targets)
    return found


def test_every_sync_job_runs_for_its_own_tests():
    """A change to a Sync job's own test directory runs that job (#2665
    review B1): without it a broken test there would merge green, its job
    filter-skipped. Read from ci.yml, so a new job or test directory is
    checked too."""
    found = sync_job_targets()
    assert found == {
        "sync-process": ("sync", ["tests/sync/host"]),
        "sync-podman": ("sync", ["tests/sync/host/podman"]),
        "sync-browser-engine": ("sync_browser", ["tests/sync/browser"]),
        "sync-image": ("sync_image", ["tests/sync/image"]),
    }
    missed = []
    for job, (output, targets) in found.items():
        for target in targets:
            files = [
                path.relative_to(ROOT).as_posix()
                for path in (ROOT / target).rglob("*")
                if path.is_file() and "__pycache__" not in path.parts
            ]
            assert files, target
            for path in files:
                decision = affected.decide_paths([path], ROOT, no_stewardship_groups)
                if not decision[output]:
                    missed.append((job, path))
    assert not missed


@pytest.mark.parametrize(
    ("path", "output"),
    [
        ("tests/sync/image/test_new.py", "sync_image"),
        ("tests/sync/browser/test_new_browser.py", "sync_browser"),
    ],
)
def test_a_new_test_in_a_jobs_directory_runs_that_job(path, output):
    """A test file a pull request adds (absent from this checkout, so
    traced as deleted) runs its directory's job too."""
    decision = affected.decide_paths([path], ROOT, no_stewardship_groups)
    assert decision[output] is True
