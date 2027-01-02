"""Opt-in machine-readable collection evidence for host/container parity.

Each product's tests run in their own pytest process under their own Django
settings (#2207), because one process can host only one settings module.
Under Sync's settings (``--ds parishkit.sync.settings.test``) only
``tests/sync``, the shared host modules' tests (``tests/hosttools``) and the
shared tests Sync names in ``SYNC_SHARED_TESTS`` are collected, and
Stewardship's CI plugin is not loaded. Under any other settings (the
``pyproject.toml`` default is Stewardship's) ``tests/sync`` is not
collected and everything else is, exactly as before Sync existed. The
shared host modules' tests run in both, since both products' host tools
are built from those modules (#3526).
``tests/statements`` belongs to neither run: Statements' own workflow runs
it, without this file (``--confcutdir``), since Statements uses no Django
and no other ParishKit code (#3413).
"""

import ast
import contextlib
import fnmatch
import functools
import json
import os
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SYNC_TESTS = TESTS / "sync"
# The shared host modules' tests (#3521): run with each product whose
# host tools are built from them, Sync's and Stewardship's (#3526).
HOSTTOOLS_TESTS = TESTS / "hosttools"
STATEMENTS_TESTS = TESTS / "statements"
# Top-level shared tests that the Sync run also runs.
SYNC_SHARED_TESTS = (
    TESTS / "test_import_boundary.py",
    TESTS / "test_browser_pins.py",
    TESTS / "test_browser_floor.py",
    TESTS / "test_prototypes.py",
    # These two read Sync's own source: the shell checks Sync's stylesheet
    # and base template, and the ARIA check scans src/parishkit/sync (#2864).
    TESTS / "test_ui_shell.py",
    TESTS / "test_no_aria_element_reflection.py",
    # The irreversible-caution guard reads every product's templates, Sync's
    # too (#3050).
    TESTS / "test_ui_irreversible_caution.py",
    # The Family/Member DUID wording guard reads Sync's templates and
    # modules too (#3233).
    TESTS / "test_ui_duid_wording.py",
    # Every product's host tools pin the same cosign: it reads Sync's pin
    # beside Stewardship's (#3526).
    TESTS / "test_host_cosign_pins.py",
    # Sync's credential store seals with this shared code (#2470).
    TESTS / "test_aead.py",
    # Sync's first look at real calendars compares Sync's answers with those of
    # today's tool (#2223).
    TESTS / "test_calendar_first_look.py",
)


def sync_run():
    """Whether this pytest process runs under Sync's Django settings.

    pytest-django exports the chosen module (``--ds``, the environment, or
    the ``pyproject.toml`` default) before it loads this conftest.
    """
    return os.environ.get("DJANGO_SETTINGS_MODULE", "").startswith("parishkit.sync.")


# Stewardship's CI evidence plugin (sharding, receipts, progress) serves only
# Stewardship's runs; a Sync run must not depend on Stewardship code.
pytest_plugins = () if sync_run() else ("parishkit.stewardship.quality_pytest",)


class ContainerOnlyGate:
    """The ``container_only`` gate (#2743, #2890), registered as a plugin.

    A test file is container-only when it runs a tool or script as a program
    that can reach a real kill (PS-R-017's isolated-only case), when the code
    it drives signals anything but an unreaped ``Popen`` it started itself (a
    PID from a table, a process group), or when its author or the
    maintainers' standing rules call it container-only. Code that only kills
    its own unreaped ``Popen`` child, such as a helper stopped at its
    deadline, is the safe handle PS-R-006 allows and is not marked. Such a
    file is listed in ``FILES``, marked whole (``pytestmark``) and starts
    with ``GUARD``; ``tests/test_container_only.py`` checks all three. See
    docs/specs/process-safety/spec.md#tests (PS-R-018).

    Container-only files run only on Linux with ``PARISHKIT_CONTAINER_TESTS=1``,
    as in a test container or CI (the workflows and the Compose test service
    set it; ``tests/test_container_only.py`` checks). Both conditions are
    deliberate: the variable is never set by accident, and a developer's Mac
    fails the platform check even with the variable copied onto it. Like
    Sync's host-tooling tiers (``tests/sync/host/tiers.py``), the value must
    be exactly ``1``.

    Anywhere else no code of theirs runs, collect-only runs included:

    - collected as part of a directory, a file is left out before it is
      imported (``pytest_ignore_collect``, not a skip, so runs that refuse
      skips still pass), and the summary says how many were;
    - named on the command line, it is refused with a usage error before it
      is imported (``pytest_collection``; ``pytest_collect_file`` catches any
      other way in, such as ``--pyargs``);
    - imported anyway, its ``GUARD`` raises.

    The list fails closed: a test file outside it that carries the marker,
    or whose text the gate cannot read or parse to rule the marker out, is
    container-only too. So a new or renamed file that is marked but not yet
    listed is left out, never run; only a listed file needs no mark to stay
    out.

    Inside a collected file a marked test is still skipped with a reason
    before any fixture or test body runs (a skip marker at collection, and a
    skip in setup ahead of every other setup hook, so ``-p no:skipping``
    cannot run it), or left out (deselected) where a run refuses skips
    (``--require-no-skips``, ``--require-postgresql-tests``): a third line
    of defence, for a mark the file scan cannot see. In GitHub Actions a
    run that would leave out or skip any of them is refused, so CI never
    silently drops them; collect-only runs are exempt. Stewardship's CI
    also checks its whole-suite collection holds every listed file
    (``--collection-manifest`` prints them; ``quality_ci.collection``).

    This lives here, not in a module of its own, because several tests copy
    this conftest alone into a synthetic tree.
    """

    MARKER = "container_only"
    VARIABLE = "PARISHKIT_CONTAINER_TESTS"
    DESCRIPTION = (
        "container_only: starts a real script or signals a real process "
        "(PS-R-017); runs only on Linux with PARISHKIT_CONTAINER_TESTS=1"
    )
    REASON = (
        "container_only: starts a real script or signals a real process, so "
        "it runs only on Linux with PARISHKIT_CONTAINER_TESTS=1 (a test "
        "container or CI; PS-R-017)"
    )
    REFUSING_SKIPS = ("--require-no-skips", "--require-postgresql-tests")
    # PS-R-018's explicit list of the test files that may run only isolated,
    # relative to this directory. Every other test file may run on a
    # developer's machine unless it carries the marker (see the docstring).
    FILES = (
        "stewardship/test_dev_deploy_guard.py",
        "stewardship/test_install_script_terminal.py",
        "stewardship/test_local_script.py",
        # Runs functions cut from the scripts with kill stubbed; the
        # maintainers' standing rules still treat it as container-only.
        "stewardship/test_ops_pid_checks.py",
        "stewardship/test_ops_scripts.py",
        "stewardship/test_pk_admin.py",
        "stewardship/test_pk_restore.py",
        "stewardship/test_prune_images_script.py",
        # These four hold tests that signal real processes among others
        # that do not; a file is container-only whole (PS-R-018).
        "stewardship/test_quality_ci.py",
        "stewardship/test_quality_select.py",
        "stewardship/test_updater_recovery.py",
        "stewardship/test_upgrade_host_progress.py",
        "stewardship/test_upgrade_script.py",
        "stewardship/test_web_supervisor.py",
        "stewardship/test_whole_update.py",
        "stewardship/test_worker_fatal_exit.py",
        # These two start, stop and kill real steps of a run (#2214).
        "sync/test_jobs_supervise_process.py",
        "sync/test_jobs_worker_process.py",
        # smoke.sh runs the real timeout with a kill after it (#2838).
        "sync/test_smoke_script.py",
        # Stops real process groups through run_job (#2723).
        "test_runner_processes.py",
    )
    # Files the maintainers' standing safety rule names container-only (the
    # Sync install-script tests, 2026-12-03) that do not exist now. One added
    # under such a name is left out like the rest, and belongs in FILES.
    RESERVED = (
        "sync/test_host_command.py",
        "sync/test_install.py",
        "sync/test_install_e2e.py",
        "sync/test_install_faults.py",
    )
    # The first code of every listed file, after its docstring: the second
    # line of defence if something imports the file outside the container.
    # The ruff directive lets the file's own imports follow it.
    GUARD = """\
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
"""

    def __init__(self, platform=sys.platform, environ=os.environ, files=None):
        self.platform = platform
        self.environ = environ
        # Absolute paths of the listed files; tests pass synthetic ones.
        self.files = (
            [TESTS / name for name in (*self.FILES, *self.RESERVED)]
            if files is None
            else [Path(path) for path in files]
        )
        self.deselected = 0
        # The container-only files left out, and the directories this run
        # collects (only files under them count as left out).
        self.left_out = set()
        self.scope = []

    def isolated(self):
        """Whether this run may start the marked tests."""
        return self.platform == "linux" and self.environ.get(self.VARIABLE) == "1"

    def marked(self, item):
        """Whether a collected test carries the marker."""
        return item.get_closest_marker(self.MARKER) is not None

    @functools.cached_property
    def listed(self):
        """The listed files that exist, as (device, inode) pairs, so another
        spelling of the same file (a symlink, a case change) still matches."""
        identities = set()
        for path in self.files:
            with contextlib.suppress(OSError):
                status = path.stat()
                identities.add((status.st_dev, status.st_ino))
        return identities

    def container_only_file(self, path):
        """Whether the Python file at ``path`` may run only isolated: listed,
        or failing closed (``carries_marker``). A missing file is not: there
        is nothing to import. (Not named ``container_only``: the file scan
        would take a call of that name for the marker.)"""
        try:
            status = Path(path).stat()
        except OSError:
            return False
        if (status.st_dev, status.st_ino) in self.listed:
            return True
        return carries_marker(Path(path), status.st_mtime_ns, status.st_size)

    def required(self, root):
        """The listed files this product's run must collect where isolated,
        relative to ``root``, for the collection manifest.

        Both sides are resolved: a rootdir reached through a symlink (such
        as macOS's /tmp) would otherwise match none of the files. A listed
        file that exists outside ``root`` is a usage error, not a silent
        omission: the manifest would come out empty, and CI's check
        (``quality_ci.collection``) would pass on nothing. A synthetic tree
        that copies this conftest holds no listed file, so its list is
        rightly empty.
        """
        root = Path(root).resolve()
        existing = [path.resolve() for path in self.files if path.is_file()]
        if outside := [path for path in existing if not path.is_relative_to(root)]:
            raise pytest.UsageError(
                f"the rootdir {root} does not hold the container_only file "
                f"{outside[0]}, so the collection manifest cannot name it "
                "(PS-R-018, tests/conftest.py)"
            )
        return sorted(
            path.relative_to(root).as_posix()
            for path in existing
            if not elsewhere(path)
        )

    def refusal(self, path):
        """The usage error for a container-only file named outside one."""
        return (
            f"{path} is container_only: it runs only on Linux with "
            f"{self.VARIABLE}=1 (a test container or CI), so it is refused "
            "here before import (PS-R-018, tests/conftest.py)"
        )

    def pytest_ignore_collect(self, collection_path, config):
        """Leave a container-only test file out before it is imported.

        Only test modules (``python_files``) are considered; files the
        other product's run collects are left to ``elsewhere``.
        """
        if (
            self.isolated()
            or not is_test_module(collection_path, config)
            or elsewhere(collection_path)
            or not self.container_only_file(collection_path)
        ):
            return None
        # Pytest also asks about the siblings of a file named on the command
        # line, which it would not collect anyway: count only what a
        # directory this run collects would have held.
        if any(collection_path.resolve().is_relative_to(d) for d in self.scope):
            self.left_out.add(collection_path)
        return True

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection(self, session):
        """Refuse a container-only file named on the command line.

        Pytest skips the ignore hook for such a file, so it is refused here,
        before any collection starts (and before ``elsewhere``'s check,
        which comes only after import).
        """
        if self.isolated():
            return
        config = session.config
        for argument in config.args:
            path = config.invocation_params.dir / str(argument).split("::", 1)[0]
            if path.is_dir():
                self.scope.append(path.resolve())
            if (
                path.suffix == ".py"
                and path.is_file()
                and self.container_only_file(path)
            ):
                raise pytest.UsageError(self.refusal(path))

    @pytest.hookimpl(tryfirst=True)
    def pytest_collect_file(self, file_path, parent):
        """Refuse a container-only file reached any other way (such as
        ``--pyargs``) before the Python plugin imports it."""
        if (
            not self.isolated()
            and file_path.suffix == ".py"
            and (
                parent.session.isinitpath(file_path)
                or is_test_module(file_path, parent.config)
            )
            and self.container_only_file(file_path)
        ):
            raise pytest.UsageError(self.refusal(file_path))

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_modifyitems(self, config, items):
        """Skip, or leave out, the marked tests of a run that is not isolated.

        It runs before every other collection hook, so the sharding and
        evidence plugins and the required-path check see the final list.
        """
        if self.isolated():
            return
        marked = [item for item in items if self.marked(item)]
        if (
            (marked or self.left_out)
            and self.environ.get("GITHUB_ACTIONS") == "true"
            and not config.getoption("collectonly", False)
        ):
            raise pytest.UsageError(
                f"{len(self.left_out)} container_only test files and "
                f"{len(marked)} container_only tests would not run: this CI run "
                f"must set {self.VARIABLE}=1 on Linux (tests/conftest.py)"
            )
        if not marked:
            return
        if any(config.getoption(name, False) for name in self.REFUSING_SKIPS):
            items[:] = [item for item in items if not self.marked(item)]
            config.hook.pytest_deselected(items=marked)
            self.deselected = len(marked)
            return
        for item in marked:
            item.add_marker(pytest.mark.skip(reason=self.REASON))

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item):
        """Never set up a marked test where it may not run."""
        if not self.isolated() and self.marked(item):
            pytest.skip(self.REASON)

    def pytest_terminal_summary(self, terminalreporter):
        """Say how many container-only files, and marked tests of a
        skip-refusing run, this run left out."""
        if self.left_out:
            terminalreporter.write_line(
                f"{len(self.left_out)} container_only test files left out before "
                f"import: they run only on Linux with {self.VARIABLE}=1"
            )
        if self.deselected:
            terminalreporter.write_line(
                f"{self.deselected} container_only tests left out (deselected): "
                f"they run only on Linux with {self.VARIABLE}=1"
            )


def is_test_module(path, config):
    """Whether pytest collects ``path`` as a test module (``python_files``)."""
    return path.suffix == ".py" and any(
        fnmatch.fnmatch(path.name, pattern) for pattern in config.getini("python_files")
    )


@functools.cache
def carries_marker(path, mtime_ns, size):
    """Whether a test file's code uses the ``container_only`` marker.

    Read as text, never imported: any ``….container_only`` attribute in its
    code (``pytestmark``, a decorator, ``pytest.param(marks=…)``), not a
    mention in a string or comment. It fails closed: a file that names the
    marker but cannot be parsed, or cannot be read at all, counts as marked.
    ``mtime_ns`` and ``size`` only key the cache to the file's contents.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return True
    if ContainerOnlyGate.MARKER not in text:
        return False
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return True
    return any(
        isinstance(node, ast.Attribute) and node.attr == ContainerOnlyGate.MARKER
        for node in ast.walk(tree)
    )


@functools.cache
def elsewhere(collection_path):
    """Whether a path under tests/ belongs to another product's run."""
    path = Path(collection_path).resolve()
    if path.is_relative_to(STATEMENTS_TESTS):
        return True
    if path.is_relative_to(HOSTTOOLS_TESTS):
        return None
    in_sync = path.is_relative_to(SYNC_TESTS)
    if not sync_run():
        return True if in_sync else None
    if in_sync or path == TESTS or path in SYNC_SHARED_TESTS:
        return None
    # Everything else under tests/ belongs to the Stewardship run.
    return True if path.is_relative_to(TESTS) else None


def pytest_ignore_collect(collection_path, config):
    """Collect only the tests that belong to this run's Django settings."""
    return elsewhere(collection_path)


def pytest_configure(config):
    """Register the marker and the gate for tests that may run only
    isolated (#2743).

    ``-p no:container_only`` (on the command line or in ``PYTEST_ADDOPTS``)
    would block the registration silently and let every container-only file
    run, so a blocked gate is a usage error instead (PS-R-018).
    """
    config.addinivalue_line("markers", ContainerOnlyGate.DESCRIPTION)
    if config.pluginmanager.is_blocked("container_only"):
        raise pytest.UsageError(
            "the container_only gate cannot be disabled (-p no:container_only): "
            "it keeps container-only test files off this machine (PS-R-018, "
            "tests/conftest.py)"
        )
    config.pluginmanager.register(ContainerOnlyGate(), "container_only")


def pytest_report_header(config):
    """Say how to run the tests this process leaves to the other product,
    and whether it skips the ``container_only`` tests (#2743)."""
    lines = [
        "Sync run: Stewardship and shared tests run in plain `pytest`."
        if sync_run()
        else (
            "tests/sync runs separately: "
            "python -m pytest tests --ds parishkit.sync.settings.test"
        )
    ]
    if not config.pluginmanager.get_plugin("container_only").isolated():
        lines.append(
            "container_only test files are left out before import (the summary "
            "counts them) and refused if named: they run only on Linux with "
            f"{ContainerOnlyGate.VARIABLE}=1 (a test container or CI)"
        )
    return lines


@pytest.fixture(autouse=True)
def _fresh_yaml_parse_cache():
    """Start each test without strict YAML parses cached by an earlier test."""
    from parishkit import config

    config._parse_cache.clear()


@pytest.fixture(autouse=True)
def _restore_parishkit_loggers():
    """Undo what a test's ``setup_logging`` did to the ``parishkit`` loggers.

    A tool's ``main`` that calls ``setup_logging(logger_name="parishkit...")``
    gives the ``parishkit`` logger a console handler on the test's captured
    stderr and stops it propagating. Left in place, a later test that logs
    through any ``parishkit.*`` logger writes to that closed capture instead
    ("--- Logging error ---" on stderr), so its output assertions fail
    depending on which shard ran which test first. Restore each such logger's
    handlers, level and propagation after every test.

    The root logger needs a gentler repair: a test that first sets Django up
    (or calls ``configure_logging``) leaves Django's console ``StreamHandler``
    there, pointing at that test's captured stderr. The handler itself is
    wanted (Sync's tests check it), so only its stream is repaired: a plain
    console handler whose stream is now closed is pointed at the current
    ``sys.stderr`` (pytest's session capture). The level is restored.
    """
    import logging

    def loggers():
        """The ``parishkit`` logger and every ``parishkit.*`` logger so far."""
        names = [
            name
            for name in list(logging.root.manager.loggerDict)
            if name == "parishkit" or name.startswith("parishkit.")
        ]
        return [logging.getLogger(name) for name in ["parishkit", *names]]

    saved = {
        logger.name: (list(logger.handlers), logger.level, logger.propagate)
        for logger in loggers()
    }
    root = logging.getLogger()
    root_level = root.level
    yield
    for logger in loggers():
        handlers, level, propagate = saved.get(logger.name, ([], logging.NOTSET, True))
        logger.handlers[:] = handlers
        logger.setLevel(level)
        logger.propagate = propagate
    for handler in root.handlers:
        if type(handler) is logging.StreamHandler and getattr(
            handler.stream, "closed", False
        ):
            # Assigned directly: setStream would flush the closed stream.
            handler.stream = sys.stderr
    root.setLevel(root_level)


def pytest_addoption(parser):
    """Expose collection evidence without changing normal test selection."""
    parser.addoption(
        "--collection-manifest",
        action="store_true",
        help="Print a JSON node-ID manifest for host/container parity checks",
    )
    parser.addoption(
        "--require-postgresql-tests",
        action="store_true",
        help="Fail unless disposable PostgreSQL tests are selected and none skip",
    )
    parser.addoption(
        "--require-no-skips",
        action="store_true",
        help="Fail if any selected runtime verification is skipped",
    )


def pytest_collection_modifyitems(config, items):
    """A database CI gate must not pass on a pure-profile or empty selection.

    A test file named directly on the command line skips the ignore hook, so
    one that belongs to another product's run is refused here instead of
    running under the wrong Django settings. ``ContainerOnlyGate`` has
    already refused or left out the ``container_only`` files, and skipped or
    left out any marked test that got in (#2743, #2890).
    """
    foreign = [item.nodeid for item in items if elsewhere(item.path)]
    if foreign:
        raise pytest.UsageError(
            f"{foreign[0]} belongs to another product's run; Sync's tests run "
            "only with --ds parishkit.sync.settings.test, Statements' only with "
            "--confcutdir tests/statements (statements.yml), the rest only "
            "without either"
        )
    if config.getoption("--require-no-skips"):
        for argument in config.args:
            selected = Path(str(argument).split("::", 1)[0]).resolve()
            if not any(
                item.path.resolve() == selected
                or item.path.resolve().is_relative_to(selected)
                for item in items
            ):
                raise pytest.UsageError("Required verification path collected no tests")
    if not config.getoption("--require-postgresql-tests"):
        return
    from django.conf import settings

    directory = Path(__file__).parent / "stewardship" / "database"
    if (
        settings.SETTINGS_MODULE != "parishkit.stewardship.settings.database_test"
        or settings.DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql"
        or not any(item.path.is_relative_to(directory) for item in items)
    ):
        raise pytest.UsageError(
            "Required disposable PostgreSQL tests are not configured"
        )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """Do not turn skipped database verification into a successful CI run."""
    report = yield
    if (
        item.config.getoption("--require-postgresql-tests")
        or item.config.getoption("--require-no-skips")
    ) and report.skipped:
        report.outcome = "failed"
        report.longrepr = (
            "A required PostgreSQL verification was skipped."
            if item.config.getoption("--require-postgresql-tests")
            else "A required verification was skipped."
        )
    return report


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    """An opt-in gate cannot silently drop a module during collection."""
    report = yield
    if collector.config.getoption("--require-no-skips") and report.skipped:
        report.outcome = "failed"
        report.longrepr = "A required verification was skipped during collection."
    return report


def pytest_collection_finish(session):
    """Emit actual selected node IDs, including skips and duplicate occurrences.

    The manifest also names the listed ``container_only`` files this run's
    product owns, relative to the rootdir, so CI can check its collection
    held each of them (PS-R-018; ``quality_ci.collection``).
    """
    if session.config.getoption("--collection-manifest"):
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        reporter.write_line(
            "PARISHKIT_TEST_NODEIDS="
            + json.dumps([item.nodeid for item in session.items], ensure_ascii=True)
        )
        gate = session.config.pluginmanager.get_plugin("container_only")
        reporter.write_line(
            "PARISHKIT_CONTAINER_ONLY_FILES="
            + json.dumps(gate.required(session.config.rootpath), ensure_ascii=True)
        )
