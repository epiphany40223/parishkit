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
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SYNC_TESTS = TESTS / "sync"
# Top-level shared tests that the Sync run also runs.
SYNC_SHARED_TESTS = (
    TESTS / "test_import_boundary.py",
    TESTS / "test_browser_pins.py",
    TESTS / "test_browser_floor.py",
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


def pytest_report_header(config):
    """Say how to run the tests this process leaves to the other product."""
    if sync_run():
        return "Sync run: Stewardship and shared tests run in plain `pytest`."
    return (
        "tests/sync runs separately: "
        "python -m pytest tests --ds parishkit.sync.settings.test"
    )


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
    running under the wrong Django settings.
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
