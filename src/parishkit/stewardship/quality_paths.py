"""Decide which heavy CI job groups a change's paths can affect.

The full suite costs about 280 runner minutes, and the free plan runs only 20
jobs at once (issues #158 and #626). A change that touches only documentation,
for example, cannot change what the PostgreSQL shards or browser engines
observe, so CI may skip them. Every rule here errs toward running. Each changed
path maps to the groups it needs, and a group is skipped only when no changed
path needs it. Unknown paths, CI and test infrastructure, schema, migrations,
settings, deployment files, a failed or unexpected diff, and any event other
than a pull request or an explicitly "affected" dispatch run every group. A
false positive only costs runner time; a false negative would let an untested
change merge. Two exact checks spare only the PostgreSQL group (#2975,
``database_free``): a ci.yml change confined to Sync's jobs, and a change to
the shared UI component checks no database test reaches.

Documentation is not free of tests: several non-database tests read docs,
workflows and deployment files (traceability, build and release contracts).
The ``validate`` and ``stewardship-baseline`` jobs therefore run the complete
non-database suite, half each, whenever the PostgreSQL group is skipped, because
shards one to three normally run it (``quality_ci baseline``, #3573).
Compose-core builds the image, smokes it, runs the few tests that need the
image (#2790) and then its host-side container tests. It runs for what it can
observe (``compose_inputs``, #2800): the image's inputs (``src/``, packaging,
locks and ``deploy/``, which the rules below already send to every group),
whatever the development ``tests`` service bind-mounts into the image, every
checkout file the compose-core job's commands in ci.yml name, and the test
modules, sibling files and checkout paths those host-side tests import or
name. The mounts are read from the Compose file and the commands from ci.yml,
so neither list can drift. Other test, tool, script and documentation changes
skip compose-core; any doubt runs it.

Browser tests render templates and import application forms, views and helpers
directly. An application Python change therefore skips the browser engines
only when the browser tests cannot reach it: the module is outside the static
import closure of the browser tests, their conftests and Django's implicit
entry points (settings, template tag libraries, and each app's ``apps``,
``models`` and ``admin`` modules). The closure is computed from the checkout,
so it cannot drift from the tests.

Test code imports other test code by bare names too, because pytest puts
``tests/`` on the import path (``from test_parishsoft_source import
initialized``, ``import shared_ui.toggletip``). Every closure here resolves
those names the way pytest's ``sys.path`` does (``pytest_path``, #2981). A
top-level ``tests/test_*.py`` module needs only the operational scenarios
unless a database test or a browser test can load it (``database_modules``,
``browser_modules``); one they can load runs their group too.

When the operational group runs, a pull request that changes only pages, help,
documents and tests runs two of its eight scenarios (#4127):
``operational_scenarios`` decides by a short list of paths that qualify, and
anything else, or any doubt, runs all eight. By the same decision compose-core
leaves out its two long steps, the whole update and the runtime and
provisioning tests (#4271).
"""

import argparse
import ast
import errno
import functools
import importlib.util
import os
import re
import subprocess
import sys
import time
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

import yaml

from . import quality_process

GROUPS = ("postgresql", "browser", "compose", "operational")
EVERY = frozenset(GROUPS)

# fnmatchcase's "*" also matches "/", so "dir/*" covers a whole subtree.
# Paths that decide what runs, how it installs, or what every group exercises:
# the workflows, the pip retry wrapper, deployment and image files, Django
# settings, the schema and migrations, and the CI quality tooling itself.
ALWAYS_RUN = (
    ".github/*",
    "deploy/*",
    "tools/ci-pip-install.sh",
    # The per-product classifier that wraps this module (#2207).
    "tools/ci/*",
    "src/*/settings/*",
    "src/*/schema/*",
    "src/*/migrations/*",
    "src/parishkit/stewardship/quality*.py",
    "tests/conftest.py",
    "tests/stewardship/conftest.py",
)

# Paths a database test reads directly from the checkout. They also keep
# whatever their own category below needs.
DATABASE_INPUTS = (
    # test_ops_sql_postgresql.py runs these operator SQL files, and
    # test_source_drop_examples_postgresql.py runs pk-restore's SQL.
    "tools/stewardship-ops/*",
    # test_mail_send_report_postgresql.py runs the guide's SQL.
    "docs/guides/stewardship-mail-send-report.md",
    # test_answers_after_backup_postgresql.py runs the guide's query.
    "docs/guides/stewardship-answers-after-backup.md",
    # test_upgrade_parity_postgresql.py loads the release tag rule (#2203).
    "tools/release_tags.py",
)

# The commit message check's pinned commitlint, configuration and samples
# (#3241). Only CI's commits job, which runs on every pull request whatever
# its paths, and validate's tests/test_commitlint.py read them, so they run
# no heavy group, although the rest of tools/ci is in ALWAYS_RUN.
# tools/ci/affected.py's COMMIT_CHECK spares Sync's jobs the same way.
# The whole-install test's two files (#3688) likewise: a workflow of their own
# runs them, and validate has their unit test. So too the two files of the run
# by hand of chosen test files (#4408).
COMMIT_CHECK = (
    "tools/ci/commitlint/*",
    ".github/workflows/stewardship-install.yml",
    "tools/ci/stewardship_install_e2e.py",
    ".github/workflows/stewardship-chosen-tests.yml",
    "tools/ci/chosen_tests.py",
)

# A Release Please pull request's version files (#3241), which
# tests/test_release_please.py holds to nothing but version numbers: they
# run no heavy group. tools/ci/affected.py's RELEASE_FILES is the same list.
RELEASE_FILES = (
    ".release-please-manifest.json",
    "src/parishkit/stewardship/version.py",
    "src/parishkit/sync/version.py",
    "src/parishkit/statements/version.py",
)

DOCUMENTATION = (
    "docs/*",
    "AGENTS.md",
    "CLAUDE.md",
    "LICENSE",
    ".pymarkdown.json",
    "scripts/*/README.md",
)

# Ordered (patterns, groups) rules; the first matching rule wins. A path that
# matches none of them runs every group. A path compose-core observes also
# runs it (``compose_inputs``; see classify).
RULES = (
    # Documentation needs only validate and stewardship-baseline, which then
    # run the complete non-database suite, half each (traceability and
    # documentation contracts, #3573), plus
    # compose-core for what the image's tests read. README.md is not here:
    # the application image and package metadata include it.
    (DOCUMENTATION, frozenset()),
    # Templates: the browser engines exercise them, compose-core builds them
    # into the image, and many database tests render pages and mail from
    # them. Only the operational bootstrap scenarios do not depend on markup.
    (("src/*/templates/*",), frozenset({"postgresql", "browser", "compose"})),
    # Static assets are served to browsers, never rendered by a database test.
    (("src/*/static/*",), frozenset({"browser", "compose"})),
    # Help topics (#2606): the non-database suite checks them, and
    # compose-core runs it in the image that ships them. Since the help
    # centre (#2614), pages show them: the browser tests render every topic
    # (help_components.py), and test_admin_help_postgresql.py checks each
    # topic's links and audience through the portal. Both read the topics
    # at run time (``topics.load_topics``), so no import edge or coverage
    # record ties a topic to them (#2844 verification).
    (
        ("src/parishkit/stewardship/help/*.md",),
        frozenset({"postgresql", "browser", "compose"}),
    ),
    # Browser-only and database-only tests keep the operational scenarios,
    # as before #2800, which only narrowed compose-core.
    (
        ("tests/stewardship/browser/*",),
        frozenset({"browser", "operational"}),
    ),
    (
        ("tests/stewardship/database/*",),
        frozenset({"postgresql", "operational"}),
    ),
    # Non-stewardship tools, wrappers and their tests: the complete
    # non-database suite covers them on the host; the operational scenarios
    # keep them, as before #2800. (A top-level test module a database or
    # browser test imports also runs that group; see ``needs``, #2981.)
    (
        ("tools/*", "scripts/*", "tests/test_*.py"),
        frozenset({"operational"}),
    ),
    # Host tooling (#3216, #3526): the shared host modules, Stewardship's
    # host package and their tests, standard-library code a host runs as a
    # zipapp, which no database or browser test loads (test_quality_paths
    # holds both closures free of them). validate's non-database suite runs
    # their tests; compose-core still sees the source through
    # compose_inputs (the image ships src/). Revisit the operational
    # scenarios once an image or installer carries the updater.
    (
        (
            "src/parishkit/hosttools/*",
            "src/parishkit/stewardship/host/*",
            "tests/hosttools/*",
            "tests/stewardship/host/*",
            # A release recorded for the shared tier P (#3526).
            "tests/fixtures/hosttools/*",
        ),
        frozenset(),
    ),
)

# The only paths a pull request may change and still run two of the eight
# operational scenarios (#4127, Administrator, 2026-12-28) and leave out
# compose-core's two long steps (#4271, Administrator, 2026-12-29): pages,
# static files, help, documents and test Python. A path on no line here runs
# everything, so a new kind of file does until someone lists it; so does
# Python outside tests/, wherever it lies, and a test file that the scenarios
# (``scenario_files``) or those steps (``long_step_files``) load. ci.yml names
# the two scenarios.
FEWER_SCENARIOS = (
    "src/*/templates/*.html",
    "src/*/static/*.css",
    "src/*/static/*.js",
    "src/*/static/*.svg",
    "src/parishkit/stewardship/help/*.md",
    *DOCUMENTATION,
    "tests/*.py",
)
SCENARIO_TEST = Path("tests/stewardship/test_operational_compose.py")

# The host tooling's paths (the rule above), which no database or browser
# test may load.
HOST_TOOLING = RULES[-1][0]

# Top-level test modules. Other test code may import one by its bare name
# (pytest puts tests/ on the path), so one a database or browser test can
# load runs that group too (#2981).
TOP_LEVEL_TESTS = ("tests/test_*.py",)

# Test modules and helpers reach compose-core only through compose_inputs
# (#2800). Fixtures stay with it: its host-side tests read them by name.
TEST_TREE = ("tests/*",)
TEST_FIXTURES = ("tests/stewardship/fixtures/*",)

# Application Python, and stewardship test modules and helpers, outside the
# browser tests' reach skip only the engines. (The browser and database test
# trees matched their own rules above.)
APPLICATION_PYTHON = ("src/*.py", "tests/stewardship/*.py")

# Where the browser tests' import closure starts: the tests and every conftest
# pytest loads for them, plus Django's implicit entry points (settings,
# template tag libraries, and what django.setup() and the admin autodiscover
# import from each app). These are pathlib glob patterns; "**" spans
# directories.
BROWSER_ROOTS = (
    "tests/conftest.py",
    "tests/stewardship/conftest.py",
    "tests/stewardship/browser/**/*.py",
    "src/**/settings/*.py",
    "src/**/templatetags/*.py",
    "src/**/apps.py",
    "src/**/models.py",
    "src/**/models/*.py",
    "src/**/admin.py",
)
# Sync's own tree never starts the closure (#2208): the Stewardship
# browser tests do not load it (Sync's settings and apps belong to Sync's
# own test run), and the import-boundary test keeps Stewardship from
# importing it, so Sync's files cannot reach the browser engines.
BROWSER_EXCLUDED = ("src/parishkit/sync",)

# Where the database tests' import closure starts (``database_modules``,
# #2981, which ``database_reaches_shared_ui`` reuses, #2975): every module
# of the database tree and the conftests pytest loads above it. pathlib glob
# patterns; "**" spans directories.
DATABASE_ROOTS = (
    "tests/conftest.py",
    "tests/stewardship/conftest.py",
    "tests/stewardship/database/**/*.py",
)

# The modules pytest imports itself, each of which puts its base directory
# (the first directory above it without an __init__.py) on sys.path under
# pytest's default "prepend" import mode. pyproject.toml sets no
# python_files, import mode or pythonpath; test_quality_paths.py pins that.
PYTEST_FILES = ("test_*.py", "*_test.py", "conftest.py")

# Quoted strings that may name a module test code loads without an import
# statement (``database_modules``' backstop, #2981): a dotted module name,
# and, in a file that calls a path loader, a path to a .py file. A file
# name such as "test_x.py" is a path, not a module name.
MODULE_STRING = re.compile(r"""["'](?:tests\.)?(\w+)(?:\.\w+)*(?<!\.py)["']""")
PATH_STRING = re.compile(r"""["'/](\w+)\.py["']""")
PATH_LOADERS = ("spec_from_file_location", "SourceFileLoader", "run_path")

# A dotted application path in a string, such as a settings entry, include()
# or import_string() target, is followed like an import.
DOTTED = re.compile(r"(?:parishkit|tests)(?:\.\w+)+")

COMPOSE_DEVELOPMENT = Path("deploy/stewardship/compose.development.yaml")
WORKFLOW = Path(".github/workflows/ci.yml")
COMPOSE_JOB = "stewardship-compose-core"
# The decision that compose-core's two long steps name in their ``if``, by
# which ``long_step_files`` finds them (#4271).
LONG_STEP = "outputs.operational_scenarios"

# Sync's jobs in ci.yml: its test, process, Podman, browser and image jobs
# and its "sync" aggregate (#2207). A change to ci.yml that leaves every
# other job and every top-level key as it was cannot change what a database
# shard runs (``sync_only_workflow``, #2975).
SYNC_JOBS = ("sync", "sync-*")

# The shared UI component checks (#2610). Both products' browser and
# non-database tests run them; a database test may not (#2975).
SHARED_UI = ("tests/shared_ui/*",)

# A git query that runs longer than this is abandoned (and logged), which
# runs every group.
GIT_TIMEOUT_SECONDS = 60


def _matches(path, patterns):
    """Match a repository-relative path; ``dir/*`` covers the whole subtree."""
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def _files_under(base, name):
    """Return the files of a dotted module name and every parent package
    under one import path entry."""
    parts = name.split(".")
    files = []
    for end in range(1, len(parts) + 1):
        stem = base.joinpath(*parts[:end])
        for candidate in (stem / "__init__.py", stem.with_suffix(".py")):
            if candidate.is_file():
                files.append(candidate)
    return files


def _module_files(root, name):
    """Return the files of a dotted module name and every parent package."""
    return [*_files_under(root / "src", name), *_files_under(root, name)]


def pytest_path(root):
    """Return the import path entries pytest gives test code (#2981).

    That is the checkout root (``python -m pytest`` puts its working
    directory first, which is how ``tests.…`` names resolve) and the base
    directory of every module pytest imports itself (``PYTEST_FILES``):
    the first directory above it without an ``__init__.py``, which the
    default "prepend" import mode puts on ``sys.path``. For this checkout
    that is ``tests/``, so ``from test_parishsoft_source import
    initialized`` loads ``tests/test_parishsoft_source.py`` and ``import
    shared_ui.toggletip`` loads ``tests/shared_ui/toggletip.py``.
    """
    bases = set()
    for parent, directories, files in os.walk(root / "tests"):
        directories[:] = [
            name for name in directories if name not in ("node_modules", "__pycache__")
        ]
        if any(
            fnmatchcase(name, pattern) for name in files for pattern in PYTEST_FILES
        ):
            base = Path(parent)
            while (base / "__init__.py").is_file():
                base = base.parent
            bases.add(base)
    return (root, *sorted(bases - {root}))


def bare_module_files(name, entries):
    """Return the files test code's import of ``name`` can load (#2981).

    ``entries`` are ``pytest_path``'s. The module and every parent package
    count under each entry that holds them (Python loads only the first,
    but counting every one only follows more). A name no entry holds, such
    as the standard library, an installed package or ``parishkit``,
    returns nothing.
    """
    return [path for entry in entries for path in _files_under(entry, name)]


def unresolved(name, entries):
    """Whether test code's import of ``name`` may load a file no walk sees.

    True when the name's top-level module is in none of pytest's import
    path ``entries`` (``pytest_path``; a namespace directory such as
    ``tests`` counts, since the classifier's own ``sys.path`` need not hold
    the checkout root), and ``importlib.util.find_spec`` finds no standard
    library module or installed package by that name: such an import may
    load a test file this module cannot place, so a closure holding it
    cannot vouch for what it reaches (#2981). A deleted test module that
    test code still imports is one. find_spec looks the top-level name up
    without importing it; any error it raises counts as unresolved.

    A name shaped like a module pytest imports itself (``PYTEST_FILES``:
    ``test_*``, ``*_test``, ``conftest``) is a test module, never a library,
    so outside the entries it is unresolved whatever find_spec says: an
    installed package or a stray module of that name elsewhere on the
    classifier's own path must not vouch for a deleted test module.
    """
    top = name.partition(".")[0]
    if not top:
        return False
    if any(
        (entry / top).is_dir() or bare_module_files(top, [entry]) for entry in entries
    ):
        return False
    if any(fnmatchcase(f"{top}.py", pattern) for pattern in PYTEST_FILES):
        return True
    try:
        return importlib.util.find_spec(top) is None
    except (ImportError, ValueError):
        return True


def _imported_names(path, root):
    """List the dotted names one file imports or names as a module string."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = path.relative_to(root).with_suffix("").parts
    if package[0] == "src":
        package = package[1:]
    # A module's relative imports resolve from its package; a package's
    # __init__ is its own package.
    package = package[:-1]
    names = []
    # One type test per node: this loop runs for every node of every test
    # file, and under CI's coverage each extra line per node cost seconds
    # (#2794). ast.parse makes nodes of exactly these classes.
    for node in ast.walk(tree):
        kind = type(node)
        if kind is ast.Constant:
            if isinstance(node.value, str) and DOTTED.fullmatch(node.value):
                names.append(node.value)
        elif kind is ast.Import:
            names.extend(alias.name for alias in node.names)
        elif kind is ast.ImportFrom:
            base = node.module or ""
            if node.level:
                anchor = package[: len(package) - node.level + 1]
                base = ".".join([*anchor, *([base] if base else [])])
            names.append(base)
            names.extend(f"{base}.{alias.name}" for alias in node.names)
    return names


def import_closure(root, start, prefixes, missing=None):
    """Return the files reachable from ``start`` through imports of modules
    whose dotted names begin with ``prefixes``, ``start`` included.

    Every name pytest's import path resolves is followed too
    (``bare_module_files``, #2981), such as a bare ``import
    shared_ui.toggletip`` in a test module. (Under pytest an application
    module's bare import would find the same files, so those are followed
    as well; none resolves to one today.) When ``missing`` is a dict, each
    top-level module name a file in the closure imports but ``unresolved``
    cannot place is added to it, mapped to the first such file.

    Raises OSError, SyntaxError, UnicodeDecodeError or ValueError when a file
    cannot be read or parsed; callers turn that into "run the group".
    """
    entries = pytest_path(root)
    # Hundreds of test modules import the same names; look each up once.
    resolved, lost = {}, {}
    pending = list(start)
    seen = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        for name in _imported_names(path, root):
            if name.startswith(prefixes):
                pending.extend(_module_files(root, name))
            if name not in resolved:
                resolved[name] = bare_module_files(name, entries)
            pending.extend(resolved[name])
            if missing is None:
                continue
            top = name.partition(".")[0]
            if top not in lost:
                lost[top] = unresolved(top, entries)
            if lost[top]:
                missing.setdefault(top, path)
    return seen


def _string_loads(text):
    """Return the top-level module names a file's quoted strings may load.

    A quoted dotted name (``"test_x"``, ``"test_x.helper"``,
    ``"tests.test_x"``) gives its first non-``tests`` part, and when the
    file names a path loader (``PATH_LOADERS``), a quoted path ending in a
    ``.py`` file (``"test_x.py"``, ``"…/test_x.py"``) gives that file's
    stem. The text is scanned, not parsed: an f-string or a comment that
    looks like one only counts more.
    """
    names = {match[1] for match in MODULE_STRING.finditer(text)}
    if any(loader in text for loader in PATH_LOADERS):
        names |= {match[1] for match in PATH_STRING.finditer(text)}
    return names


def database_modules(root):
    """Return the test-tree files the database tests can load, or None (#2981).

    That is the static import closure of ``DATABASE_ROOTS`` through
    ``tests.…`` names, relative imports and the bare names pytest resolves
    (``import_closure``); ``parishkit.…`` application imports are not
    followed (the rules judge application code by itself). None, which
    makes every top-level test module run the PostgreSQL group, when a file
    cannot be read or parsed, no root exists, or a module in the closure
    imports a name ``unresolved`` cannot place (logged on stderr): it may
    load a test file the walk cannot see.

    Test code can also load a module without an import statement, which
    the parse cannot see: by name (``importlib.import_module("test_x")``,
    ``__import__``, ``pytest.importorskip``, a ``pytest_plugins`` string) or
    by path (``spec_from_file_location``). As a cheap backstop
    (``_string_loads``), a top-level test module a closure file names in a
    quoted module name, or in a quoted ``….py`` path when the file uses a
    path loader, counts as loaded, and its own imports are followed in turn.
    A path alone is not a load: tests/conftest.py lists top-level modules by
    path to steer collection, and counting those would pull unrelated
    modules (and the shared UI checks they name) into the closure.
    """
    start = [path for pattern in DATABASE_ROOTS for path in root.glob(pattern)]
    if not start:
        return None
    top_level = [path for pattern in TOP_LEVEL_TESTS for path in root.glob(pattern)]
    missing = {}
    seen = set()
    try:
        while start:
            found = import_closure(root, start, ("tests",), missing) - seen
            seen |= found
            # A module named only in an earlier round's files was added then.
            named = set()
            for path in found:
                named |= _string_loads(path.read_text(encoding="utf-8"))
            start = [
                path for path in top_level if path not in seen and path.stem in named
            ]
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None
    for name, path in sorted(missing.items()):
        print(
            f"quality_paths: {path.relative_to(root).as_posix()} imports "
            f"{name!r}, which no test path, standard library module or "
            "installed package holds; every top-level test module runs the "
            "PostgreSQL group",
            file=sys.stderr,
        )
    if missing:
        return None
    return frozenset(path.relative_to(root).as_posix() for path in seen)


def browser_modules(root):
    """Return repository-relative Python files the browser tests can reach.

    Returns None when any file is unreadable or unparsable, or when no root
    exists at all (an empty closure would otherwise look like "reaches
    nothing"); None makes every application Python change run the browser
    engines.
    """
    start = [
        path
        for pattern in BROWSER_ROOTS
        for path in root.glob(pattern)
        if "node_modules" not in path.parts
        and not any(path.relative_to(root).is_relative_to(x) for x in BROWSER_EXCLUDED)
    ]
    try:
        seen = import_closure(root, start, ("parishkit", "tests"))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None
    return frozenset(path.relative_to(root).as_posix() for path in seen) or None


def _probe(check, path):
    """Run ``check`` (Path.exists or Path.is_file) on a candidate path; a
    name too long to exist counts as absent.

    Linux refuses to stat a name over NAME_MAX bytes (ENAMETOOLONG), which a
    long string constant such as an SQL statement or a ``python -c`` script
    becomes when tried as a file name; macOS reports such a name missing.
    Any other error still propagates, so its caller runs compose-core.
    """
    try:
        return check(path)
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG:
            return False
        raise


def compose_mounts(root):
    """Return repository-relative paths bind-mounted into the tests service.

    Sources are relative to the Compose file's directory. Any parse problem,
    or a mount of the whole repository (which normalises to ""), returns
    None, which makes the compose group run for every change.
    """
    try:
        document = yaml.safe_load((root / COMPOSE_DEVELOPMENT).read_text())
        volumes = document["services"]["tests"]["volumes"]
        base = COMPOSE_DEVELOPMENT.parent
        mounts = []
        for volume in volumes:
            source = PurePosixPath(base.as_posix(), volume["source"])
            parts = []
            for part in source.parts:
                if part == "..":
                    parts.pop()
                elif part != ".":
                    parts.append(part)
            mounts.append("/".join(parts))
    except (OSError, yaml.YAMLError, KeyError, TypeError, IndexError):
        return None
    if "" in mounts:
        return None
    return tuple(mounts) or None


def compose_job_files(root, condition=""):
    """Return the checkout files the compose-core job's commands name.

    Each whitespace-separated word of each ``run`` step in ci.yml's
    compose-core job that names an existing file counts: its test files, the
    CI helpers it runs and the Compose files it builds from. A pytest node ID
    counts by its file. With ``condition``, only steps whose ``if`` holds that
    text count. Returns None when the workflow cannot be read or those steps
    name no test file, which makes compose-core run for every change.
    """
    try:
        document = yaml.safe_load((root / WORKFLOW).read_text())
        steps = document["jobs"][COMPOSE_JOB]["steps"]
        words = [
            word.strip("\"'").split("::", 1)[0]
            for step in steps
            if condition in str(step.get("if", ""))
            for word in str(step.get("run", "")).split()
        ]
        files = {
            word
            for word in words
            if word
            and not PurePosixPath(word).is_absolute()
            and ".." not in PurePosixPath(word).parts
            and _probe(Path.is_file, root / word)
        }
    except (OSError, yaml.YAMLError, KeyError, TypeError, AttributeError):
        return None
    if not any(_matches(word, ("tests/*.py",)) for word in files):
        return None
    return frozenset(files)


def _joined_strings(tree):
    """Yield each string constant, and each ``a / "b" / "c"`` chain's
    trailing string pieces joined as ``"b/c"``.

    Only a whole chain is joined (never its inner ``a / "b"``), so
    ``ROOT / "tools" / "x.sh"`` yields "tools/x.sh" but not "tools".
    """
    inner = {
        id(node.left)
        for node in ast.walk(tree)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value
        elif (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Div)
            and id(node) not in inner
        ):
            pieces = []
            while isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                right = node.right
                if not isinstance(right, ast.Constant) or not isinstance(
                    right.value, str
                ):
                    break
                pieces.insert(0, right.value)
                node = node.left
            if len(pieces) > 1:
                yield "/".join(pieces)


def _references(path, root):
    """List checkout paths one test module names in string constants.

    Host-side container tests run sibling scripts and read sibling data
    (``Path(__file__).with_name("probe.py")``) and checkout files
    (``ROOT / "tools/stewardship-ops/pk-inspect"``, or the same path in
    pieces). A string without a slash counts when it names a file beside the
    module; one with a slash counts when it names an existing checkout file
    or directory. A path assembled any other way (a variable piece, an
    f-string) is missed; a full run before each release catches that.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = set()
    for value in _joined_strings(tree):
        value = value.split("::", 1)[0]
        pure = PurePosixPath(value)
        if not value or "\n" in value or pure.is_absolute() or ".." in pure.parts:
            continue
        if "/" in value:
            if _probe(Path.exists, root / value):
                found.add(pure.as_posix())
        elif _probe(Path.is_file, path.parent / value):
            found.add((path.parent / value).relative_to(root).as_posix())
    return found


def compose_inputs(root):
    """Return the checkout paths (files, or directories as prefixes) whose
    change compose-core can observe beyond the image inputs the rules send it.

    That is the ``tests`` service's mounts (what the in-image tests read),
    the files the compose-core job's commands name, and the test modules
    those host-side tests import with the sibling files and checkout paths
    they name. Returns None when any part cannot be read, which makes
    compose-core run for every change.
    """
    mounts = compose_mounts(root)
    named = compose_job_files(root)
    if mounts is None or named is None:
        return None
    start = [root / name for name in named if _matches(name, ("tests/*.py",))]
    try:
        modules = import_closure(root, start, ("tests",))
        references = set().union(*(_references(path, root) for path in modules))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None
    files = {path.relative_to(root).as_posix() for path in modules}
    return frozenset({*mounts, *named, *files, *references})


def scenario_files(root):
    """Return the checkout paths the operational scenarios load, or None
    (``_loaded_files``)."""
    return _loaded_files(root, {root / SCENARIO_TEST})


def long_step_files(root):
    """Return the checkout paths compose-core's two long steps load, or None.

    A change to one must run those steps (#4271). They are the files the
    steps' commands name and what their tests load (``_loaded_files``). The
    whole package, src/parishkit, is left out: tests name it to build the
    updater from and to search its Python, never for a page or a help topic.
    None, when a part cannot be read or no step names the decision.
    """
    named = compose_job_files(root, LONG_STEP)
    if named is None:
        return None
    loaded = _loaded_files(
        root, {root / name for name in named if _matches(name, ("tests/*.py",))}
    )
    if loaded is None:
        return None
    return (named | loaded) - {"src/parishkit"}


def _loaded_files(root, tests):
    """Return the checkout paths these container tests load, or None.

    That is the import closure of ``tests`` and of every conftest pytest
    loads for it, imports inside functions included, with the sibling
    scripts and checkout paths those files name (``_references``, such as a
    probe the test runs in a container) and what those import in turn. It is
    computed from the checkout, so a new helper joins by being used. A
    conftest's paths count only when it calls a path loader: tests/conftest.py
    lists test modules and directories to steer collection, not to load them.
    None, which runs everything, when a file cannot be read or
    parsed, or imports a name ``unresolved`` cannot place.

    Missed, as by ``_references``: a path from an f-string, a glob or a
    variable piece, or one with ``..``; and a module loaded by a computed,
    bare or relative name in a call, which test_quality_paths.py refuses in
    these files.
    """

    def references(path):
        """The checkout paths one file names and may load."""
        if path.name == "conftest.py" and not any(
            loader in path.read_text(encoding="utf-8") for loader in PATH_LOADERS
        ):
            return set()
        return _references(path, root)

    conftests = {
        parent / "conftest.py"
        for test in tests
        for parent in test.parents
        if parent.is_relative_to(root)
    }
    pending = {*tests, *(path for path in conftests if path.is_file())}
    files, named, missing = set(), set(), {}
    try:
        while pending:
            found = import_closure(root, pending, ("tests",), missing) - files
            files |= found
            new = set().union(*map(references, found))
            named |= new
            pending = {
                root / name for name in new if _matches(name, ("tests/*.py",))
            } - files
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return None
    if missing:
        return None
    return frozenset({*(path.relative_to(root).as_posix() for path in files), *named})


def scenario_choice(paths, root):
    """Return ``("two" or "all", reason)`` for a pull request's changed paths.

    "two" also leaves out compose-core's two long steps (#4271). It is the
    answer only when every path is in ``FEWER_SCENARIOS``, none is a file the
    scenarios or those steps load, and no test file was deleted: this tree
    cannot show whether one of them loaded it. A deleted page or document
    counts as loaded when a loaded file still names its path. No path at all
    is a doubt (#4127).
    """
    paths = [path for path in paths or () if path]
    if not paths:
        return "all", "the changed paths are unknown"
    for path in paths:
        python = path.endswith(".py")
        if not _matches(path, FEWER_SCENARIOS) or (
            python and not _matches(path, TEST_TREE)
        ):
            return "all", f"{path} is not a page, help, a document or a test"
        if python and not (root / path).is_file():
            return "all", f"{path} was deleted, and a scenario may have loaded it"
    scenarios, long_steps = scenario_files(root), long_step_files(root)
    if scenarios is None or long_steps is None:
        return "all", "cannot tell which files the container tests load"
    loaded = scenarios | long_steps
    deleted = {path for path in paths if not (root / path).exists()}
    if deleted:
        for name in loaded:
            if name.endswith(".py"):
                tree = ast.parse((root / name).read_text(encoding="utf-8"))
                loaded |= deleted.intersection(_joined_strings(tree))
    for path in paths:
        if _mounted(path, loaded):
            return "all", f"the container tests load {path}"
    return "two", "only pages, help, documents or tests changed"


def operational_scenarios(event, root, git=None):
    """Return which operational scenarios a run needs, and why (#4127).

    Only a pull request may run two of the eight. Every other event, an
    "affected" dispatch included, runs all of them: its run is, or could be
    taken for, a release's evidence.
    """
    if event != "pull_request":
        return "all", f"every {event} run has all eight"
    return scenario_choice(changed_paths(root, git or run_git), root)


def _sync_job(name):
    """Whether a ci.yml job name is one of Sync's jobs (``SYNC_JOBS``)."""
    return isinstance(name, str) and _matches(name, SYNC_JOBS)


def _without_sync_jobs(document):
    """Return a parsed workflow without Sync's jobs, or None when in doubt.

    None when the document is not a mapping with a ``jobs`` mapping, when a
    remaining job is not a mapping, or when one ``needs`` a Sync job: then
    a Sync job's outputs could reach it, so Sync's jobs are not separable.
    """
    if not isinstance(document, dict) or not isinstance(document.get("jobs"), dict):
        return None
    jobs = {name: job for name, job in document["jobs"].items() if not _sync_job(name)}
    for job in jobs.values():
        if not isinstance(job, dict):
            return None
        required = job.get("needs", [])
        required = [required] if isinstance(required, str) else required
        if not isinstance(required, list) or any(map(_sync_job, required)):
            return None
    return {**document, "jobs": jobs}


def sync_only_workflow(old, new):
    """Whether a ci.yml change touches nothing but Sync's jobs (#2975).

    ``old`` and ``new`` are the file's text at the diff's base and in the
    checkout. Both are parsed (which expands YAML aliases, so an anchor
    shared with another job shows up in that job) and compared whole: every
    top-level key (``on``, ``env``, ``permissions``, ``concurrency``, ...)
    and every job but Sync's must be equal. Any parse problem is a doubt,
    and a doubt returns False, which keeps ci.yml running every group.

    Each side is parsed twice and both comparisons must be equal. PyYAML's
    YAML 1.1 types make different text compare equal in Python (``1`` and
    ``true`` or ``1.0``, ``yes`` and ``on``, ``false`` and ``0``, ``40`` and
    ``40.0``), so BaseLoader keeps every scalar as its exact text (a merge
    key stays a ``<<`` entry holding the aliased mapping). That text drops
    quoting, which changes a value's type (``3.10`` is a number, ``"3.10"``
    a string), so SafeLoader's typed values are compared too.
    """
    try:
        for loader in (yaml.BaseLoader, yaml.SafeLoader):
            before = _without_sync_jobs(yaml.load(old, Loader=loader))
            after = _without_sync_jobs(yaml.load(new, Loader=loader))
            if before is None or before != after:
                return False
    except yaml.YAMLError:
        return False
    return True


def database_reaches_shared_ui(root, closure=None):
    """Whether any database test can load or read ``tests/shared_ui`` (#2975).

    The database tests' closure is ``database_modules``' (``tests.…`` names,
    relative imports, and the bare names pytest resolves from ``tests/``,
    such as ``shared_ui.toggletip``); ``closure``, when given, returns it
    from the caller's cache. Any file in it that names ``shared_ui`` at all,
    in an import, a dotted string or a path, counts as reaching the
    directory. True (keep the PostgreSQL group) when the closure is unknown
    or a file in it cannot be read.

    The closure does not follow ``parishkit.…`` imports into ``src/``. That
    is safe while no application module a database test runs reads
    ``shared_ui``: only ``quality_paths`` and ``quality_select`` name it, and
    no database test builds ``quality_select``'s import graph (``snapshots``
    imports only its ``SNAPSHOT_USE`` constant). Revisit this if that changes.
    """
    found = closure() if closure else database_modules(root)
    if found is None:
        return True
    try:
        return any(
            "shared_ui" in (root / path).read_text(encoding="utf-8") for path in found
        )
    except (OSError, UnicodeDecodeError):
        return True


def database_free(paths, root, workflow_base=None, closure=None):
    """Return the changed paths no database test can observe (#2975).

    Two kinds, which ``needs`` alone would send to the PostgreSQL group:

    - ci.yml, when ``workflow_base`` (its text at the diff's base) is known
      and the change touches only Sync's jobs (``sync_only_workflow``);
    - files under ``tests/shared_ui/``, when no database test reaches that
      directory (``database_reaches_shared_ui``, given ``closure``). Its
      helpers read each other and their sibling pages, so the check is for
      the whole directory, not per file.

    Every doubt leaves a path out, so it keeps the group.
    """
    free = set()
    workflow = WORKFLOW.as_posix()
    if workflow in paths and workflow_base is not None:
        try:
            current = (root / WORKFLOW).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            current = None
        if current is not None and sync_only_workflow(workflow_base, current):
            free.add(workflow)
    shared_ui = {path for path in paths if _matches(path, SHARED_UI)}
    if shared_ui and not database_reaches_shared_ui(root, closure):
        free |= shared_ui
    return frozenset(free)


def _mounted(path, inputs):
    """Whether a path is an input file or lies under an input directory."""
    return any(path == item or path.startswith(f"{item}/") for item in inputs)


def needs(path, reachable, database=None):
    """Return the groups one changed path needs.

    ``reachable`` is the browser tests' module closure and ``database`` the
    database tests' (``browser_modules``, ``database_modules``); either one
    None counts every module as reached. A top-level test module needs the
    operational scenarios, and the group of each closure holding it (#2981).
    """
    if _matches(path, COMMIT_CHECK) or path in RELEASE_FILES:
        return frozenset()
    if _matches(path, ALWAYS_RUN):
        return EVERY
    if _matches(path, TOP_LEVEL_TESTS):
        groups = {"operational"}
        if database is None or path in database:
            groups.add("postgresql")
        if reachable is None or path in reachable:
            groups.add("browser")
        return frozenset(groups)
    extra = {"postgresql"} if _matches(path, DATABASE_INPUTS) else set()
    for patterns, groups in RULES:
        if _matches(path, patterns):
            return groups | extra
    if _matches(path, APPLICATION_PYTHON):
        groups = EVERY
        if reachable is not None and path not in reachable:
            groups -= {"browser"}
        if _matches(path, TEST_TREE) and not _matches(path, TEST_FIXTURES):
            groups -= {"compose"}
        return groups
    return EVERY


def classify(paths, reachable=None, inputs=None, *, database=None, spared=frozenset()):
    """Return ``{group: must_run}`` for one change's paths.

    ``reachable`` is the browser tests' module closure (``browser_modules``);
    without it every application Python change, and every top-level test
    module, runs the browser engines. ``database`` is the database tests'
    (``database_modules``); without it every top-level test module runs the
    PostgreSQL group (#2981).
    ``inputs`` are the paths compose-core observes (``compose_inputs``); any
    changed path under one runs compose-core, and without them compose-core
    always runs. ``spared`` names changed paths no database test can
    observe (``database_free``, #2975), which then do not run the
    PostgreSQL group whatever ``needs`` says. An empty change set runs
    everything: a diff that lists nothing is more likely a checkout problem
    than a no-op change.
    """
    paths = [path for path in paths if path]
    if not paths:
        return dict.fromkeys(GROUPS, True)
    required = set().union(
        *(
            needs(path, reachable, database)
            - ({"postgresql"} if path in spared else set())
            for path in paths
        )
    )
    if inputs is None or any(_mounted(path, inputs) for path in paths):
        required.add("compose")
    return {group: group in required for group in GROUPS}


def run_git(root, *args, timeout=GIT_TIMEOUT_SECONDS, lines=True):
    """Run one git query, returning its stdout lines or None on any failure.

    ``lines=False`` returns stdout as git wrote it, for a file's content
    (``git show``), which line splitting would alter.

    Every failure is logged on stderr, which the CI job log keeps: a query
    past its time limit is stopped and logged with the limit and the elapsed
    time, and a missing git or a non-zero exit is logged with its reason. The
    None returned runs every group.
    """
    start = time.monotonic()
    try:
        # TERM, a grace, then KILL to git's own group (#2671 I4).
        result = quality_process.run(
            ["git", *args],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        print(
            f"quality_paths: stopped 'git {' '.join(args)}' after "
            f"{time.monotonic() - start:.1f}s (limit {timeout}s); "
            "running every job group",
            file=sys.stderr,
        )
        return None
    except OSError as error:
        print(
            f"quality_paths: cannot run 'git {' '.join(args)}' ({error}); "
            "running every job group",
            file=sys.stderr,
        )
        return None
    if result.returncode:
        print(
            f"quality_paths: 'git {' '.join(args)}' exited {result.returncode}: "
            f"{result.stderr.strip()}; running every job group",
            file=sys.stderr,
        )
        return None
    return result.stdout.splitlines() if lines else result.stdout


def merge_parent(root, git=run_git):
    """The checked-out test merge commit's first parent, or None.

    Only a two-parent HEAD (GitHub's ``pull_request`` test merge) has one;
    anything else (a single-parent commit, a git failure) returns None.
    ``quality_select.own_base`` shares this check.
    """
    parents = git(root, "rev-list", "--parents", "-n", "1", "HEAD")
    if parents is None or len(parents) != 1 or len(parents[0].split()) != 3:
        return None
    return parents[0].split()[1]


def changed_paths(root, git=run_git):
    """List paths the checked-out pull request merge commit changes.

    For ``pull_request`` events, actions/checkout checks out GitHub's test
    merge commit, whose first parent is the base branch head, so that diff is
    exactly what merging would change. Anything else (a single-parent commit,
    a missing parent in a shallow clone, a git failure) returns None, so a
    diff of only the last commit can never be mistaken for the whole PR.
    """
    if merge_parent(root, git) is None:
        return None
    return git(root, "diff", "--name-only", "--no-renames", "HEAD^1", "HEAD")


def branch_paths(root, git=run_git):
    """List paths the checked-out branch changes relative to ``origin/main``.

    A dispatched run checks out a branch head, not a test merge, so the diff
    starts at the merge base with main (which the workflow fetches first). A
    commit that is already on main when the run starts has itself as the
    merge base and an empty diff, which runs everything. A commit that only
    reaches main later (a fast-forward) can still have had a thinned run, so
    the release checks also refuse "affected" runs. A git failure returns None.
    """
    base = git(root, "merge-base", "origin/main", "HEAD")
    if base is None or len(base) != 1:
        return None
    return git(root, "diff", "--name-only", "--no-renames", base[0], "HEAD")


def event_paths(event, root, jobs="all", git=run_git):
    """List a pull request's or an "affected" dispatch's changed paths.

    Every other event (including a default "all" dispatch and main pushes),
    and any git failure, returns None, which runs every group.
    """
    if event == "pull_request":
        return changed_paths(root, git)
    if event == "workflow_dispatch" and jobs == "affected":
        return branch_paths(root, git)
    return None


def decide(event, root, jobs="all", git=run_git):
    """Classify a pull request's or an "affected" dispatch's paths.

    Every other event (including a default "all" dispatch and main pushes)
    runs every group.
    """
    paths = event_paths(event, root, jobs, git)
    if paths is None:
        return dict.fromkeys(GROUPS, True)
    return decide_paths(paths, root, base_workflow(event, root, jobs, paths, git))


def base_workflow(event, root, jobs, paths, git=run_git):
    """Return ci.yml's text at the commit an event's paths are diffed from.

    That is the base ``event_paths`` diffed from: a pull request's test merge
    commit's first parent (the base branch head, so a ci.yml change main made
    after the pull request's own base is on both sides and never counts as
    the pull request's), or an "affected" dispatch's merge base with main.
    None, which keeps ci.yml running every group, when ci.yml is not among
    ``paths`` (git is not asked), for any other event, or when git fails,
    such as for a ci.yml the change adds.
    """
    if WORKFLOW.as_posix() not in paths:
        return None
    if event == "pull_request":
        base = merge_parent(root, git)
    elif event == "workflow_dispatch" and jobs == "affected":
        found = git(root, "merge-base", "origin/main", "HEAD")
        base = found[0] if found is not None and len(found) == 1 else None
    else:
        base = None
    if base is None:
        return None
    return git(root, "show", f"{base}:{WORKFLOW.as_posix()}", lines=False)


def decide_paths(paths, root, workflow_base=None):
    """Classify known changed paths against the checkout at ``root``.

    tools/ci/affected.py calls this with the paths that can affect
    Stewardship (#2207), so both callers share one decision.
    ``workflow_base`` is ci.yml's text at the diff's base (``base_workflow``),
    or None when unknown; see ``database_free``.
    """
    # The database tests' closure takes seconds to parse: computed on first
    # use, once, for both the shared UI check and the top-level test modules.
    closure = functools.cache(lambda: database_modules(root))
    free = database_free(paths, root, workflow_base, closure)
    deleted = {path for path in paths if not (root / path).exists()}
    inputs = compose_inputs(root)
    if inputs is not None:
        # A deleted or renamed file a compose-core test still names is no
        # longer found in this tree, so any deleted path but documentation
        # and the commit message check's files runs compose-core.
        unread = (*DOCUMENTATION, *COMMIT_CHECK)
        inputs |= {path for path in deleted if not _matches(path, unread)}
    # A top-level test module runs the PostgreSQL group only when the
    # database tests can load it (#2981); only such a change needs their
    # closure. A deleted one counts as loaded: a test may still import it
    # in a form ``unresolved`` cannot catch, such as ``tests.test_gone``
    # inside a function (whose top-level name, ``tests``, resolves).
    top_level = any(_matches(path, TOP_LEVEL_TESTS) for path in paths)
    database = closure() if top_level else frozenset()
    if database is not None:
        database |= deleted
    # Parsing the application takes a few seconds; only Python needs it.
    if not top_level and not any(_matches(path, APPLICATION_PYTHON) for path in paths):
        return classify(paths, inputs=inputs, database=database, spared=free)
    reachable = browser_modules(root)
    if reachable is not None:
        # A deleted module's former importers cannot be traced in this tree,
        # so a deleted application or top-level test module runs the browser
        # engines too.
        reachable |= deleted
    return classify(paths, reachable, inputs, database=database, spared=free)


def main(argv=None):
    """Write ``group=true|false`` lines for the GitHub Actions step output."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--event", required=True)
    # A pull request has no dispatch inputs, so the workflow passes "".
    parser.add_argument("--jobs", choices=("", "all", "affected"), default="all")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    decision = decide(args.event, Path.cwd(), args.jobs)
    lines = [f"{group}={str(decision[group]).lower()}" for group in GROUPS]
    for line in lines:
        print(line)
    if args.output is not None:
        with args.output.open("a", encoding="utf-8") as stream:
            stream.write("".join(f"{line}\n" for line in lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
