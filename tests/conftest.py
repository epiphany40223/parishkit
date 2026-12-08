"""Opt-in machine-readable collection evidence for host/container parity.

Each product's tests run in their own pytest process under their own Django
settings (#2207), because one process can host only one settings module.
Under Sync's settings (``--ds parishkit.sync.settings.test``) only
``tests/sync`` and the shared tests Sync names in ``SYNC_SHARED_TESTS`` are
collected, and Stewardship's CI plugin is not loaded. Under any other settings
(the ``pyproject.toml`` default is Stewardship's) ``tests/sync`` is not
collected and everything else is, exactly as before Sync existed.
"""

import functools
import json
import os
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SYNC_TESTS = TESTS / "sync"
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
    """The ``container_only`` gate (#2743), registered as a plugin.

    A test is marked ``container_only`` when it runs a tool or script as a
    program that can reach a real kill (PS-R-017's isolated-only case), when
    the code it drives signals anything but an unreaped ``Popen`` it started
    itself (a PID from a table, a process group), or when its author or the
    maintainers' standing rules call it container-only. Code that only kills
    its own unreaped ``Popen`` child, such as a helper stopped at its
    deadline, is the safe handle PS-R-006 allows and is not marked. A module
    that exists to run a real script is marked whole (``pytestmark``), so a
    test added to it later is covered too. See
    docs/specs/process-safety/spec.md#tests.

    Marked tests run only on Linux with ``PARISHKIT_CONTAINER_TESTS=1``, as
    in a test container or CI (the workflows and the Compose test service
    set it; ``tests/test_container_only.py`` checks). Both conditions are
    deliberate: the variable is never set by accident, and a developer's Mac
    fails the platform check even with the variable copied onto it. Like
    Sync's host-tooling tiers (``tests/sync/host/tiers.py``), the value must
    be exactly ``1``.

    Anywhere else they are skipped with a reason, before any fixture or
    test body runs: a skip marker at collection, and a skip in setup ahead
    of every other setup hook (so ``-p no:skipping`` cannot run them). A run
    that refuses skips (``--require-no-skips``, ``--require-postgresql-tests``)
    leaves them out instead (deselected, with a summary line), as PS-R-018
    asks. In GitHub Actions a run that would leave them out is refused, so
    CI never silently drops them; collect-only runs are exempt.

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

    def __init__(self, platform=sys.platform, environ=os.environ):
        self.platform = platform
        self.environ = environ
        self.left_out = 0

    def isolated(self):
        """Whether this run may start the marked tests."""
        return self.platform == "linux" and self.environ.get(self.VARIABLE) == "1"

    def marked(self, item):
        """Whether a collected test carries the marker."""
        return item.get_closest_marker(self.MARKER) is not None

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_modifyitems(self, config, items):
        """Skip, or leave out, the marked tests of a run that is not isolated.

        It runs before every other collection hook, so the sharding and
        evidence plugins and the required-path check see the final list.
        """
        if self.isolated():
            return
        marked = [item for item in items if self.marked(item)]
        if not marked:
            return
        if self.environ.get("GITHUB_ACTIONS") == "true" and not config.getoption(
            "collectonly", False
        ):
            raise pytest.UsageError(
                f"{len(marked)} container_only tests would not run: this CI run "
                f"must set {self.VARIABLE}=1 on Linux (tests/conftest.py)"
            )
        if any(config.getoption(name, False) for name in self.REFUSING_SKIPS):
            items[:] = [item for item in items if not self.marked(item)]
            config.hook.pytest_deselected(items=marked)
            self.left_out = len(marked)
            return
        for item in marked:
            item.add_marker(pytest.mark.skip(reason=self.REASON))

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item):
        """Never set up a marked test where it may not run."""
        if not self.isolated() and self.marked(item):
            pytest.skip(self.REASON)

    def pytest_terminal_summary(self, terminalreporter):
        """Say how many marked tests a skip-refusing run left out."""
        if self.left_out:
            terminalreporter.write_line(
                f"{self.left_out} container_only tests left out (deselected): "
                f"they run only on Linux with {self.VARIABLE}=1"
            )


@functools.cache
def elsewhere(collection_path):
    """Whether a path under tests/ belongs to the other product's run."""
    path = Path(collection_path).resolve()
    in_sync = path == SYNC_TESTS or path.is_relative_to(SYNC_TESTS)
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
    isolated (#2743)."""
    config.addinivalue_line("markers", ContainerOnlyGate.DESCRIPTION)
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
            "container_only tests are skipped: they run only on Linux with "
            f"{ContainerOnlyGate.VARIABLE}=1 (a test container or CI)"
        )
    return lines


@pytest.fixture(autouse=True)
def _fresh_yaml_parse_cache():
    """Start each test without strict YAML parses cached by an earlier test."""
    from parishkit import config

    config._parse_cache.clear()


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
    one that belongs to the other product's run is refused here instead of
    running under the wrong Django settings. ``ContainerOnlyGate`` has
    already skipped or left out the ``container_only`` tests (#2743).
    """
    foreign = [item.nodeid for item in items if elsewhere(item.path)]
    if foreign:
        raise pytest.UsageError(
            f"{foreign[0]} belongs to the other product's run; Sync's tests run "
            "only with --ds parishkit.sync.settings.test, the rest only without it"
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
    """Emit actual selected node IDs, including skips and duplicate occurrences."""
    if session.config.getoption("--collection-manifest"):
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        reporter.write_line(
            "PARISHKIT_TEST_NODEIDS="
            + json.dumps([item.nodeid for item in session.items], ensure_ascii=True)
        )
