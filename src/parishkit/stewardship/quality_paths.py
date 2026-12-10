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
The ``validate`` job therefore runs the complete non-database suite whenever
the PostgreSQL group is skipped, because shards one and two normally run that
suite; it runs the suite's parts all at once (``quality_ci baseline``, #2860).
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
"""

import argparse
import ast
import errno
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
    # test_ops_sql_postgresql.py runs these operator SQL files.
    "tools/stewardship-ops/*",
    # test_mail_send_report_postgresql.py runs the guide's SQL.
    "docs/guides/stewardship-mail-send-report.md",
    # test_upgrade_parity_postgresql.py loads the release tag rule (#2203).
    "tools/release_tags.py",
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
    # Documentation needs only validate, which then runs the complete
    # non-database suite (traceability and documentation contracts), plus
    # compose-core for what the image's tests read. README.md is not here:
    # the application image and package metadata include it.
    (DOCUMENTATION, frozenset()),
    # Templates: the browser engines exercise them, compose-core builds them
    # into the image, and many database tests render pages and mail from
    # them. Only the operational bootstrap scenarios do not depend on markup.
    (("src/*/templates/*",), frozenset({"postgresql", "browser", "compose"})),
    # Static assets are served to browsers, never rendered by a database test.
    (("src/*/static/*",), frozenset({"browser", "compose"})),
    # Help topics (#2606): validate's non-database suite checks them, and
    # compose-core runs it in the image that ships them. No page shows one
    # yet; the rule gains the browser engines when one does.
    (
        ("src/parishkit/stewardship/help/*.md",),
        frozenset({"compose"}),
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
    # Non-stewardship tools, wrappers and their tests: validate's complete
    # non-database suite covers them on the host; the operational scenarios
    # keep them, as before #2800.
    (
        ("tools/*", "scripts/*", "tests/test_*.py"),
        frozenset({"operational"}),
    ),
)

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

# A dotted application path in a string, such as a settings entry, include()
# or import_string() target, is followed like an import.
DOTTED = re.compile(r"(?:parishkit|tests)(?:\.\w+)+")

COMPOSE_DEVELOPMENT = Path("deploy/stewardship/compose.development.yaml")
WORKFLOW = Path(".github/workflows/ci.yml")
COMPOSE_JOB = "stewardship-compose-core"

# Sync's jobs in ci.yml: its test, process, Podman, browser and image jobs
# and its "sync" aggregate (#2207). A change to ci.yml that leaves every
# other job and every top-level key as it was cannot change what a database
# shard runs (``sync_only_workflow``, #2975).
SYNC_JOBS = ("sync", "sync-*")

# The shared UI component checks (#2610). Both products' browser and
# non-database tests run them; a database test may not (#2975).
SHARED_UI = ("tests/shared_ui/*",)
# Where the database tests' import closure starts: every module of the
# database tree and the conftests pytest loads above it. pathlib glob
# patterns; "**" spans directories.
DATABASE_ROOTS = (
    "tests/conftest.py",
    "tests/stewardship/conftest.py",
    "tests/stewardship/database/**/*.py",
)

# A git query that runs longer than this is abandoned (and logged), which
# runs every group.
GIT_TIMEOUT_SECONDS = 60


def _matches(path, patterns):
    """Match a repository-relative path; ``dir/*`` covers the whole subtree."""
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def _module_files(root, name):
    """Return the files of a dotted module name and every parent package."""
    parts = name.split(".")
    files = []
    for end in range(1, len(parts) + 1):
        for base in (root / "src", root):
            stem = base.joinpath(*parts[:end])
            for candidate in (stem / "__init__.py", stem.with_suffix(".py")):
                if candidate.is_file():
                    files.append(candidate)
    return files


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


def import_closure(root, start, prefixes):
    """Return the files reachable from ``start`` through imports of modules
    whose dotted names begin with ``prefixes``, ``start`` included.

    Raises OSError, SyntaxError, UnicodeDecodeError or ValueError when a file
    cannot be read or parsed; callers turn that into "run the group".
    """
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
    return seen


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


def compose_job_files(root):
    """Return the checkout files the compose-core job's commands name.

    Each whitespace-separated word of each ``run`` step in ci.yml's
    compose-core job that names an existing file counts: its test files, the
    CI helpers it runs and the Compose files it builds from. A pytest node ID
    counts by its file. Returns None when the workflow cannot be read or the
    job names no test file, which makes compose-core run for every change.
    """
    try:
        document = yaml.safe_load((root / WORKFLOW).read_text())
        steps = document["jobs"][COMPOSE_JOB]["steps"]
        words = [
            word.strip("\"'").split("::", 1)[0]
            for step in steps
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


def database_reaches_shared_ui(root):
    """Whether any database test can load or read ``tests/shared_ui`` (#2975).

    Walks the static import closure from ``DATABASE_ROOTS``: ``tests.…``
    names and relative imports, and bare names pytest resolves from
    ``tests/`` (it puts that directory on the path, so test modules import
    ``shared_ui.toggletip`` or ``stewardship.…``). Any module in the closure
    that names ``shared_ui`` at all, in an import, a dotted string or a
    path, counts as reaching it. True (keep the PostgreSQL group) when a
    file cannot be read or parsed, or no root exists.

    The walk does not follow ``parishkit.…`` imports into ``src/``. That is
    safe while no application module a database test runs reads
    ``shared_ui``: only ``quality_paths`` and ``quality_select`` name it, and
    no database test builds ``quality_select``'s import graph (``snapshots``
    imports only its ``SNAPSHOT_USE`` constant). Revisit this if that changes.
    """
    pending = [path for pattern in DATABASE_ROOTS for path in root.glob(pattern)]
    if not pending:
        return True
    seen = set()
    try:
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            if "shared_ui" in path.read_text(encoding="utf-8"):
                return True
            for name in _imported_names(path, root):
                pending.extend(_module_files(root / "tests", name))
                if name.startswith("tests."):
                    pending.extend(_module_files(root, name))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return True
    return False


def database_free(paths, root, workflow_base=None):
    """Return the changed paths no database test can observe (#2975).

    Two kinds, which ``needs`` alone would send to the PostgreSQL group:

    - ci.yml, when ``workflow_base`` (its text at the diff's base) is known
      and the change touches only Sync's jobs (``sync_only_workflow``);
    - files under ``tests/shared_ui/``, when no database test reaches that
      directory (``database_reaches_shared_ui``). Its helpers read each
      other and their sibling pages, so the check is for the whole
      directory, not per file.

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
    if shared_ui and not database_reaches_shared_ui(root):
        free |= shared_ui
    return frozenset(free)


def _mounted(path, inputs):
    """Whether a path is an input file or lies under an input directory."""
    return any(path == item or path.startswith(f"{item}/") for item in inputs)


def needs(path, reachable):
    """Return the groups one changed path needs."""
    if _matches(path, ALWAYS_RUN):
        return EVERY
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


def classify(paths, reachable=None, inputs=None, spared=frozenset()):
    """Return ``{group: must_run}`` for one change's paths.

    ``reachable`` is the browser tests' module closure (``browser_modules``);
    without it every application Python change runs the browser engines.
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
            needs(path, reachable) - ({"postgresql"} if path in spared else set())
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
    free = database_free(paths, root, workflow_base)
    inputs = compose_inputs(root)
    if inputs is not None:
        # A deleted or renamed file a compose-core test still names is no
        # longer found in this tree, so any deleted path but documentation
        # runs compose-core.
        inputs |= {
            path
            for path in paths
            if not (root / path).exists() and not _matches(path, DOCUMENTATION)
        }
    # Parsing the application takes a few seconds; only Python needs it.
    if not any(_matches(path, APPLICATION_PYTHON) for path in paths):
        return classify(paths, inputs=inputs, spared=free)
    reachable = browser_modules(root)
    if reachable is not None:
        # A deleted module's former importers cannot be traced in this tree,
        # so a deleted application module runs the browser engines too.
        reachable |= {path for path in paths if not (root / path).exists()}
    return classify(paths, reachable, inputs, free)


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
