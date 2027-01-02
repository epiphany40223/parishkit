"""Trip-wires for how CI scopes Sync's jobs (#2665), run in Sync's own run.

tools/ci/affected.py skips Sync's jobs for paths they cannot read: docs no
Sync test reads skip them all, and the browser and image jobs run only for
what they can see. tests/test_ci_affected.py pins those rules, but it runs
only in Stewardship's validate steps, which a Sync-only pull request skips.
The checks here guard what a Sync change alone can break, so sync-tests
runs them (#2665 review S1): a new docs read in Sync's run, and a Sync job
whose own tests would not run it, and a file the image's host command
zipapp packs that would not run the image job (#2225 task 6.1). They read
the repository only.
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


def load_by_path(name, *parts):
    """A host tools' module, loaded by path: nothing outside the host
    tests may import the host packages (tests/sync/host/test_imports.py,
    tests/hosttools/test_imports.py)."""
    path = ROOT.joinpath("src", "parishkit", *parts)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The shared build (standard-library only), and Sync's table of its tools
# that the image's build stage runs it with.
build = load_by_path("sync_ci_scope_build", "hosttools", "build.py")
tools = load_by_path("sync_ci_scope_tools", "sync", "host", "tools.py")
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
# A web link, such as a systemd unit's Documentation= line: nothing reads
# the repository's file through it.
WEB_LINK = re.compile(r"https://\S+")
# Every module Sync's run loads that names docs/, and the names. Each names
# a path SYNC_READS_DOCS covers: the bare "docs" build
# ROOT / "docs" / "specs" / "sync" / "ui" / "prototypes" (and, in the shared
# tests/test_prototypes.py, Stewardship's prototypes too, which
# Stewardship's run also checks). A new docs read fails here until
# SYNC_READS_DOCS and this table name it.
SYNC_DOCS_READERS = {
    "tests/sync/host/test_barrier.py": ["docs/specs/sync/deployment/tasks.md"],
    "tests/sync/host/test_calls.py": ["docs/specs/sync/deployment/spec.md"],
    "tests/sync/host/test_install_command.py": [
        "docs/specs/sync/host-tooling/spec.md",
        "docs/specs/sync/deployment/tasks.md",
    ],
    "tests/sync/host/test_install_setup.py": ["docs/specs/sync/deployment/tasks.md"],
    "tests/sync/host/test_install_start.py": ["docs/specs/sync/deployment/tasks.md"],
    "tests/sync/host/test_state.py": ["docs/specs/sync/host-tooling/spec.md"],
    "tests/sync/host/test_units.py": ["docs/specs/sync/deployment/tasks.md"],
    "tests/sync/test_prototype_family_layer.py": [
        "docs/specs/sync/ui/prototypes/static/parishkit.css"
    ],
    "tests/sync/test_prototype_family_script.py": ["docs"],
    "tests/test_browser_floor.py": ["docs/specs/ui-conventions/spec.md"],
    "tests/test_prototypes.py": ["docs", "docs"],
    "tests/test_ui_shell.py": ["docs/specs/ui-conventions/spec.md"],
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
                if text == "docs" or DOCS_NAME.search(WEB_LINK.sub("", text))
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


# The root ignore file, not a Dockerfile's own ("Dockerfile.dockerignore").
ROOT_IGNORE = re.compile(r"(?<![\w.-])\.dockerignore")


def test_no_sync_job_reads_the_root_ignore_file():
    """The root .dockerignore is Stewardship's alone (#3334): nothing Sync's
    run loads names it, nor does a Sync job in ci.yml, and Sync's Dockerfile
    has the ignore file Docker takes instead of it. So a change to it, which
    every Stewardship migration makes, may skip every Sync job."""
    modules = affected.sync_modules(ROOT)
    assert modules
    assert not [
        path
        for path in sorted(modules - {SELF})
        if any(ROOT_IGNORE.search(text) for text in string_constants(ROOT / path))
    ]
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    sync_jobs = {name: job for name, job in jobs.items() if name.startswith("sync")}
    assert "sync-image" in sync_jobs
    assert not ROOT_IGNORE.search(yaml.safe_dump(sync_jobs))
    own = ROOT / affected.SYNC_IMAGE_IGNORE
    assert own.is_file() and own.name == "Dockerfile.dockerignore"
    assert (own.parent / "Dockerfile").is_file()
    assert affected.product_of(".dockerignore") == "stewardship"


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


# The decide output each Sync job follows, read from its `if`.
OUTPUT = re.compile(r"needs\.decide\.outputs\.(sync\w*) != 'false'")
# The test directories a job's pytest command runs, under tests/sync, and
# the shared host modules' tests, which Sync's host jobs run (#3521). A job
# with lanes names them where it starts each lane; what a lane ignores is not
# one of them.
TARGET = re.compile(r"(?:pytest|\blane [a-z]+)((?: tests/(?:sync|hosttools)[\w/]*)+)")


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
            for found in TARGET.findall(step.get("run", ""))
            for target in found.split()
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
        "sync-tests": ("sync", ["tests/hosttools", "tests/sync/host"]),
        "sync-process": (
            "sync",
            [
                *("tests/hosttools", "tests/sync/host"),
                *("tests/hosttools/process", "tests/sync/host/process"),
            ],
        ),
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


def load_root_conftest():
    """tests/conftest.py, loaded by path (as tests/stewardship's release
    evidence test loads it) so its SYNC_SHARED_TESTS is read, not copied."""
    spec = importlib.util.spec_from_file_location(
        "sync_ci_scope_conftest", ROOT / "tests" / "conftest.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# A path through Sync's package, as text names it.
SYNC_SOURCE = re.compile(r"(?:^|/)parishkit/sync(?:/|$)")
# A product root built from a name (ROOT / "src" / "parishkit" / name), in
# the text built_paths gives, where "*" stands for the name.
PRODUCT_ROOT = re.compile(r"(?:^|/)parishkit/\*(?:/|$)")
# The package's own root, which a whole-package scan starts from
# (ROOT / "src" / "parishkit" or Path(parishkit.__file__), then .rglob):
# every product's source is in it. A directory merely named parishkit (the
# ui app's static/parishkit) is not.
PACKAGE_ROOT = re.compile(r"(?:^|/)src/parishkit$|^parishkit$")
# The same root in a plain string: "src/parishkit", or a glob over it
# ("src/parishkit/**/*.js"); a path to one place under it is not.
PACKAGE_GLOB = re.compile(r"(?:^|/)src/parishkit(?:/?$|/\*)")
# Sync's package named as a dotted module, an entry point's "module:attr"
# form included ("parishkit.sync.cli:main"), which affected's imports skip.
SYNC_MODULE = re.compile(r"(?:^|[^\w.])parishkit\.sync(?:[.:]|$)")
# Top-level tests that name Sync's source yet stay out of Sync's run, each
# with its reason, reviewed (#2864).
NOT_SYNC_SHARED = {
    # It imports Stewardship's quality_paths, so it cannot run under
    # Sync's settings. It classifies Sync path strings against the real
    # checkout: those classifications need no Sync file to exist, and the
    # Sync paths its SYNC_CLASSES names must exist, which
    # test_the_sync_paths_test_ci_affected_names_exist checks in Sync's
    # run. Its whole-tree checks (every tracked path, Sync's image ignore
    # file) are left to Stewardship's and the full runs: a Sync-only change
    # that breaks one merges green until then. Accepted, since the file
    # cannot run under Sync's settings.
    "tests/test_ci_affected.py",
    # It checks Sync's version file, which Release Please changes (#3241). A
    # change to that file always runs Stewardship's validate steps, which
    # run this test (test_ci_affected.py checks), and Sync's release runs it
    # too; what else it reads is infrastructure, which runs them as well.
    "tests/test_release_please.py",
    # It names parishkit.sync only to check that nothing it uploads with
    # imports it.
    "tests/test_upload.py",
    # It names Sync's settings only to run a child pytest over a synthetic
    # tree; every Sync test loads those settings, so a Sync change that
    # breaks them fails Sync's own run first.
    "tests/test_product_collection.py",
    # It sweeps every product's entry point under Stewardship's settings,
    # so it cannot be shared. Sync's own run checks Sync's entry point and
    # its --version (tests/sync/test_cli_entrypoint.py, #2747); importing
    # Sync's CLI under Stewardship's settings is left to the full runs.
    "tests/test_cli_entrypoints.py",
    # It scans the package's own code for ways of starting a child process
    # (PS-R-003, #2671) and skips Sync's package by name, so no Sync-only
    # change can break it; Sync's process starts are checked by Sync's own
    # rules (#2672).
    "tests/test_child_start.py",
    # It names Sync paths only as made-up git output, to check that
    # pr_ready's behind-main warning leaves Sync-only changes out (#3211);
    # it reads no Sync file, so no Sync-only change can break it.
    "tests/test_ci_pr_ready.py",
    # It names a Sync path only as a made-up changed file, to check that a
    # breaking change touches one product (#3241); it reads no Sync file, so
    # no Sync-only change can break it.
    "tests/test_commitlint.py",
}


def path_parts(node):
    """The operands of a ``/`` chain (``ROOT / "src" / name``), in order."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return [*path_parts(node.left), *path_parts(node.right)]
    return [node]


def built_paths(tree):
    """Each path a module builds with ``/`` or a join call, as text: its
    string parts joined by "/", an expression that mentions parishkit
    (``Path(parishkit.__file__).parent``) as "parishkit", and any other
    (a name, a call) as "*"."""
    # A chain's inner chains (ROOT / "src" inside ROOT / "src" / name) are
    # only its pieces: the whole chain is what it names.
    inner = {
        id(node.left)
        for node in ast.walk(tree)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
    }
    for node in ast.walk(tree):
        if id(node) in inner:
            continue
        # The package's own file or path (Path(parishkit.__file__).parent,
        # as tests/test_browser_floor.py scans the whole package from).
        if (
            isinstance(node, ast.Attribute)
            and node.attr in ("__file__", "__path__")
            and isinstance(node.value, ast.Name)
            and node.value.id == "parishkit"
        ):
            yield "parishkit"
            continue
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            parts = path_parts(node)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "joinpath":
                parts = [node.func.value, *node.args]
            elif node.func.attr == "join":
                parts = node.args
            else:
                continue
        else:
            continue
        yield "/".join(
            part.value
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
            else "parishkit"
            if "parishkit" in ast.unparse(part)
            else "*"
            for part in parts
        )


def names_sync_source(path, root):
    """Whether a module names Sync's source:

    - a path through parishkit/sync, as a string or built with ``/`` or a
      join call (in pieces such as "src/parishkit" / "sync");
    - a product root built from a name in a module that names "sync"
      (tests/test_ui_shell.py's ROOT / "src" / "parishkit" / name, for
      name in ("sync", ...));
    - the package's own root, which a whole-package scan reads every
      product from (ROOT / "src" / "parishkit", Path(parishkit.__file__));
    - Sync's package as a module: an import (as tools/ci/affected.py reads
      imports) or a dotted string, an entry point's "module:attr" too.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    texts = set(string_constants(path))
    built = list(built_paths(tree))
    imports = affected.imported_names(path, root)
    return (
        any(SYNC_SOURCE.search(text) for text in (*texts, *built))
        or ("sync" in texts and any(PRODUCT_ROOT.search(text) for text in built))
        or any(PACKAGE_ROOT.search(text) for text in built)
        or any(PACKAGE_GLOB.search(text) for text in texts)
        or any(SYNC_MODULE.search(text) for text in texts)
        or any(name.split(".")[:2] == ["parishkit", "sync"] for name in imports)
    )


def unshared_sync_readers(root, shared, exempt):
    """The top-level modules of ``root``'s tests/ (helpers too: a shared
    test may load one) that name Sync's source but are neither among
    ``shared`` nor ``exempt`` (paths relative to ``root``)."""
    return [
        name
        for path in sorted((root / "tests").glob("*.py"))
        if (name := path.relative_to(root).as_posix()) not in shared
        and name not in exempt
        and names_sync_source(path, root)
    ]


def test_every_shared_test_that_reads_sync_runs_in_syncs_run():
    """A top-level test that reads Sync's source must run in Sync's run
    (SYNC_SHARED_TESTS), or a Sync-only change that breaks it merges green
    (#2864): Sync-only changes skip Stewardship's steps, which run the rest
    of tests/."""
    shared = {
        path.relative_to(ROOT).as_posix()
        for path in load_root_conftest().SYNC_SHARED_TESTS
    }
    assert {
        "tests/test_ui_shell.py",
        "tests/test_no_aria_element_reflection.py",
    } <= shared
    # The root conftest is no test, and every run loads it, Sync's too.
    loaded = shared | {"tests/conftest.py"}
    assert unshared_sync_readers(ROOT, loaded, NOT_SYNC_SHARED) == []
    # And CI follows them: a change to any shared test runs sync-tests.
    assert shared <= set(affected.SYNC_ROOTS)
    # Each exemption is real and still names Sync's source.
    for name in NOT_SYNC_SHARED:
        assert names_sync_source(ROOT / name, ROOT), name
    # test_cli_entrypoints.py's exemption rests on Sync's own entry point
    # test, which imports Sync's CLI.
    own = ROOT / "tests" / "sync" / "test_cli_entrypoint.py"
    assert "parishkit.sync.cli" in affected.imported_names(own, ROOT)


def test_an_unshared_test_that_reads_sync_is_named(tmp_path):
    """Failing examples: each way of naming Sync's source is named unless
    shared or exempt; look-alikes are not."""
    tests = tmp_path / "tests"
    tests.mkdir()
    readers = {
        "helpers.py": 'TREE = "src/parishkit/sync"',
        "test_path.py": 'SHEET = "src/parishkit/sync/a.css"',
        "test_joined.py": 'TREE = ROOT / "src/parishkit" / "sync"',
        "test_relative.py": 'TREE = SOURCE / "parishkit" / "sync" / "core"',
        "test_package.py": 'TREE = Path(parishkit.__file__).parent / "sync"',
        "test_joinpath.py": 'TREE = ROOT.joinpath("src", "parishkit", "sync")',
        "test_name.py": (
            'TREES = [ROOT / "src" / "parishkit" / name for name in ("sync",)]'
        ),
        "test_import.py": "from parishkit.sync import views",
        "test_entry.py": 'EP = "parishkit.sync.cli:main"',
        "test_entry_root.py": 'EP = "parishkit.sync:main"',
        "test_module.py": 'SETTINGS = "parishkit.sync.settings.test"',
        "test_scan.py": 'FILES = (ROOT / "src" / "parishkit").rglob("*.css")',
        "test_package_root.py": "PACKAGE = Path(parishkit.__file__).parent",
        "test_glob.py": 'SCRIPTS = ROOT.glob("src/parishkit/**/*.js")',
        "test_root_string.py": 'TREE = "src/parishkit"',
        "test_shared.py": 'TREE = "src/parishkit/sync"',
        "test_exempt.py": 'TREE = "src/parishkit/sync"',
        # Look-alikes: another package, and the words apart.
        "test_syncx.py": 'TREE = "src/parishkit/syncx"',
        "test_words.py": 'A = "src"\nB = "parishkit"\nJOB = {"sync": 1}',
        "test_other_name.py": 'TREE = ROOT / "src" / "parishkit" / name',
        "test_other_module.py": 'EP = "parishkit.synchro:main"\nX = "myparishkit.sync"',
        "test_ui_file.py": "SHEETS = Path(ui.__file__).parent / 'static'",
        "test_static.py": 'SHEETS = UI / "static" / "parishkit"',
        "test_ui_string.py": 'SHEET = "src/parishkit/ui/static/parishkit/a.css"',
    }
    for name, text in readers.items():
        (tests / name).write_text(text + "\n")
    found = unshared_sync_readers(
        tmp_path, {"tests/test_shared.py"}, {"tests/test_exempt.py"}
    )
    assert found == [
        "tests/helpers.py",
        "tests/test_entry.py",
        "tests/test_entry_root.py",
        "tests/test_glob.py",
        "tests/test_import.py",
        "tests/test_joined.py",
        "tests/test_joinpath.py",
        "tests/test_module.py",
        "tests/test_name.py",
        "tests/test_package.py",
        "tests/test_package_root.py",
        "tests/test_path.py",
        "tests/test_relative.py",
        "tests/test_root_string.py",
        "tests/test_scan.py",
    ]


def assigned(nodes, name):
    """The literal values assigned to ``name`` (``name = ...``) among
    ``nodes``; the caller unpacks one, so a second assignment fails."""
    return [
        ast.literal_eval(node.value)
        for node in nodes
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == name
    ]


def test_the_sync_paths_test_ci_affected_names_exist():
    """tests/test_ci_affected.py stays out of Sync's run (NOT_SYNC_SHARED),
    yet its SYNC_CLASSES examples must exist (its
    test_the_sync_classes_name_real_paths), so a Sync-only rename of one
    would break it unseen until a full run. Sync's run checks its Sync
    paths here, read from its source rather than imported."""
    tree = ast.parse((ROOT / "tests" / "test_ci_affected.py").read_text("utf-8"))
    (classes,) = assigned(tree.body, "SYNC_CLASSES")
    (check,) = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "test_the_sync_classes_name_real_paths"
    ]
    (invented,) = assigned(ast.walk(check), "invented")
    paths = [path for path, *_ in classes if affected.product_of(path) == "sync"]
    assert "src/parishkit/sync/core/templates/sync/base.html" in paths
    assert [
        path for path in paths if path not in invented and not (ROOT / path).exists()
    ] == []


class Source:
    """A source tree that records each file ``build`` reads from it, as a
    repository path, and gives back empty bytes: ``build.entries`` over
    it names exactly what the zipapp packs, ``runtime.py`` included."""

    def __init__(self, parts=(), seen=None):
        self.parts = parts
        self.seen = set() if seen is None else seen

    def __truediv__(self, name):
        return Source((*self.parts, *name.split("/")), self.seen)

    def read_bytes(self):
        self.seen.add("/".join(("src", *self.parts)))
        return b""


def zipapp_inputs(tool):
    """Every repository file the image's build stage reads to build
    ``tool``'s zipapp: what ``build.entries`` reads, computed from the tool
    itself (its modules, the packages' parents, runtime.py), and build.py
    and Sync's tools.py, which it runs, with the platform table tools.py
    takes its tools' platform words from."""
    source = Source()
    build.entries(tool, "1.2.3", source)
    modules = (
        Path(module.__file__).resolve() for module in (build, tools, tools.platforms)
    )
    return {*source.seen, *(path.relative_to(ROOT).as_posix() for path in modules)}


def test_the_command_line_tools_do_not_run_sync():
    """Nothing in Sync's run loads a command-line tool, so a change to one
    starts none of Sync's jobs. A Sync test that names the cron runner by its
    dotted path in a string would bring them all in: affected.py follows such
    a string like an import (#4513)."""
    tool = "src/parishkit/pk_print_ps_ministries.py"
    assert (ROOT / tool).is_file()
    assert affected.decide_paths([tool], ROOT)["sync"] is False


@pytest.mark.parametrize(
    ("tool", "entry"),
    [("parishkit-sync", "command.py"), ("parishkit-sync-update", "update.py")],
)
def test_what_a_zipapp_of_the_image_packs_runs_the_image_job(tool, entry):
    """The image's build stage runs build.py, which packs the zipapps of the
    host command and the updater, and the image ships them (#2225 task 6.1,
    #2226): a change to any file that goes into one must run sync-image, or
    a broken build or zipapp merges unseen. The files come from tools.TOOLS,
    not a copy."""
    dockerfile = (ROOT / "deploy" / "sync" / "Dockerfile").read_text("utf-8")
    assert f"python -m parishkit.sync.host.tools {tool} " in dockerfile
    inputs = zipapp_inputs(tools.TOOLS[tool])
    host, shared = "src/parishkit/sync/host/", "src/parishkit/hosttools/"
    assert {
        *(shared + name for name in ("build.py", "runtime.py", "durable.py")),
        *(host + name for name in ("tools.py", entry)),
    } <= inputs
    assert all((ROOT / path).is_file() for path in inputs)
    missed = [
        path
        for path in sorted(inputs)
        if not affected.decide_paths([path], ROOT, no_stewardship_groups)["sync_image"]
    ]
    assert missed == []


def test_a_module_the_zipapp_comes_to_carry_runs_the_image_job_unchanged():
    """The rule covers the package, not today's list: a module a tool
    comes to carry is read by the build (so zipapp_inputs follows the tool
    it is given), and runs sync-image with no change to affected.py."""
    host, shared = "parishkit.sync.host", "parishkit.hosttools"
    tool = build.Tool(
        "x",
        (f"{host}.command", f"{host}.later", f"{shared}.later"),
        f"{host}.command",
        platform=tools.PLATFORM,
    )
    for new in ("src/parishkit/sync/host/later.py", "src/parishkit/hosttools/later.py"):
        assert new in zipapp_inputs(tool)
        assert affected.sync_image_needs(new, affected.image_rules(ROOT))
    # The host tooling's tests are not in the image: they run no image job.
    assert not affected.sync_image_needs(
        "tests/sync/host/test_command.py", affected.image_rules(ROOT)
    )
