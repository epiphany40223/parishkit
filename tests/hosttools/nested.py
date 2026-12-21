"""Run example tests in a pytest run of their own, inside this process.

The guard's and the gate's own tests use it to prove them as other tests
meet them: with real collection, fixtures and teardown. The run happens
inside the calling test, so under its guard. Its files are written to a
temporary directory with an empty ini file there, and no plugin is
loaded but the guard and those given (none from the environment), which
keeps this repository's conftests and settings out of the run.
"""

import sys

import pytest

from . import guard


class Reports:
    """A plugin collecting a run's reports: tests by name and phase."""

    def __init__(self):
        self.tests = {}
        self.collections = []

    def pytest_runtest_logreport(self, report):
        """Keep a test's report for one phase, by the test's name."""
        name = report.nodeid.rsplit("::", 1)[-1]
        self.tests.setdefault(name, {})[report.when] = report

    def pytest_collectreport(self, report):
        """Keep a collector's report."""
        self.collections.append(report)


def run(tmp_path, monkeypatch, files, args=None, plugins=(), guarded=True):
    """Write ``files`` ({relative path: text}) and run pytest over them.

    ``args`` are the paths to run, relative to the directory (all of it
    by default; a file whose name pytest would not collect must be named).
    With ``guarded`` the guard is registered for the whole directory;
    without, the files wire it themselves, as conftest.py does. Returns
    (exit status, ``Reports``). The guard's stack is checked to be as it
    was before the run, and the loaded modules are put back.
    """
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.delenv("PYTEST_PLUGINS", raising=False)
    reports = Reports()
    stack, depth = guard._armed, len(guard._armed)
    loaded = dict(sys.modules)
    try:
        status = pytest.main(
            [
                "-q",
                "-s",
                "-p",
                "no:cacheprovider",
                "--import-mode=importlib",
                "--rootdir",
                str(tmp_path),
                "-c",
                str(tmp_path / "pytest.ini"),
                *[str(tmp_path / arg) for arg in (args or ["."])],
            ],
            plugins=[
                *([guard.Plugin(tmp_path)] if guarded else []),
                reports,
                *plugins,
            ],
        )
    finally:
        for name, module in list(sys.modules.items()):
            if str(getattr(module, "__file__", "")).startswith(str(tmp_path)):
                del sys.modules[name]
        # pytest drops a loaded "conftest" before it imports the files'
        # own; later tests in this process need this repository's back.
        for name, module in loaded.items():
            sys.modules.setdefault(name, module)
    assert guard._armed is stack
    assert len(stack) == depth
    return status, reports
