"""Which tier each host-tooling test file is in, and where each may run.

The tiers are the host-tooling spec's (Testing, Tiers): L, logic tests
against the fake host; S, structural tests over the source; P, process
tests; E, the end-to-end test. Tiers L and S start no program and send no
signal (the guard in ``guard.py`` proves it for every test here), so they
are built to be able to run on a developer's machine. Whether they may is
the maintainer's decision; these lists are what that decision would name.
They fail closed: off Linux, a Python file here that is on none of them
is not collected, and ``test_tiers.py`` fails until it is put on one.

Tiers P and E live in directories of their own, collected only on Linux
with their CI job's variable set (``PARISHKIT_RUN_SYNC_PROCESS_TESTS`` or
``PARISHKIT_RUN_SYNC_E2E_TESTS``, R-PROC-17). Anywhere else they are left
out at collection, never skipped, and pytest's summary says so. pytest
does not ask ``pytest_ignore_collect`` about a file named on the command
line, so ``Gate`` refuses such a file in ``pytest_collect_file``, before
its module is imported: a collection error, since it was asked for.

pytest imports the conftest of a directory named on the command line,
and a package's ``__init__.py`` found by ``--pyargs``, before any of this
runs. So every module of a tier P or E directory, ``__init__.py`` and
``conftest.py`` included, calls ``require`` first (``test_tiers.py``
checks), and refuses to load anywhere it may not run.
"""

import os
import sys
from pathlib import Path, PurePosixPath

import pytest

from . import words

HERE = Path(__file__).parent

# Paths relative to this directory. Each later pull request adds its
# test files to the tier they are in.
LOGIC = frozenset(
    words(
        "test_build.py test_guard.py test_output.py test_runtime.py test_supervise.py"
    )
)
STRUCTURAL = frozenset(words("test_imports.py test_structure.py test_tiers.py"))
# Python files here that are not test modules. The examples are collected
# only by the guard's own tests, in pytest runs of their own.
HELPERS = frozenset(
    words(
        "__init__.py conftest.py guard.py guard_examples.py "
        "guard_stack_examples.py nested.py structure.py tiers.py"
    )
)

# Directory (relative), its variable, and what the summary calls it.
GATED = (
    (PurePosixPath("process"), "PARISHKIT_RUN_SYNC_PROCESS_TESTS", "tier P (process)"),
    (PurePosixPath("e2e"), "PARISHKIT_RUN_SYNC_E2E_TESTS", "tier E (end-to-end)"),
)


def require(variable, platform=sys.platform, environ=os.environ):
    """Refuse to load a tier P or E module where its tests may not run.

    Each module of a tier P or E directory calls this before anything
    else, with its tier's variable: on Linux with it set to 1 it does
    nothing; anywhere else the import fails, saying why.
    """
    if platform != "linux" or environ.get(variable) != "1":
        raise pytest.UsageError(
            f"These tests run only on Linux with {variable}=1 (see "
            "tests/sync/host/tiers.py)."
        )


class Gate:
    """The collection gate for one directory of host tests, as a plugin.

    ``conftest.py`` uses one for this directory. ``test_tiers.py`` runs
    others over temporary trees, with lists and a platform of their own.
    """

    def __init__(
        self,
        root,
        eligible=LOGIC | STRUCTURAL | HELPERS,
        platform=sys.platform,
        environ=os.environ,
    ):
        self.root = Path(root)
        self.eligible = frozenset(eligible)
        self.platform = platform
        self.environ = environ
        self.reasons = set()

    def left_out(self, path):
        """Say why a path under the root may not be collected here, or None.

        A tier P or E directory is collected only on Linux with its
        variable set to 1. Off Linux, a Python file is collected only if
        it is on a list, and a directory only if something listed is in
        it. Paths outside the root are not this gate's.
        """
        path = Path(path)
        if not path.is_relative_to(self.root):
            return None
        relative = PurePosixPath(path.relative_to(self.root).as_posix())
        for directory, variable, tier in GATED:
            if relative.is_relative_to(directory) and (
                self.platform != "linux" or self.environ.get(variable) != "1"
            ):
                return f"{tier} tests need Linux and {variable}=1"
        if self.platform == "linux" or path.name == "__pycache__":
            return None
        if path.suffix == ".py":
            if str(relative) not in self.eligible:
                return "files on no tier L or S list run only on Linux"
        elif str(relative) != "." and not any(
            name.startswith(f"{relative}/") for name in self.eligible
        ):
            # A directory (or anything else) holding nothing listed: not
            # entered, so its conftest is never imported either.
            return "files on no tier L or S list run only on Linux"
        return None

    def pytest_ignore_collect(self, collection_path, config):
        """Leave out what may not run here, saying why in the summary."""
        reason = self.left_out(collection_path)
        if reason is None:
            return None
        self.reasons.add(reason)
        return True

    def pytest_collect_file(self, file_path, parent):
        """Refuse a file named on the command line that may not run here."""
        reason = self.left_out(file_path)
        if reason is not None:
            raise pytest.UsageError(f"{file_path} is not collected here: {reason}.")

    def pytest_terminal_summary(self, terminalreporter):
        """Say which host tests this run left out, and why, in one line."""
        if self.reasons:
            terminalreporter.write_line(
                "Sync host tests left out here: "
                + "; ".join(sorted(self.reasons))
                + "."
            )


def install_in(namespace, root, **settings):
    """Wire a ``Gate`` for ``root`` into a conftest's namespace (as ``GATE``).

    ``settings`` are ``Gate``'s other arguments (tests give their own).
    pytest consults a conftest's collection hooks only for what is under
    its directory, and the gate checks the path too.
    """
    gate = Gate(root, **settings)

    def pytest_ignore_collect(collection_path, config):
        return gate.pytest_ignore_collect(collection_path, config)

    def pytest_collect_file(file_path, parent):
        return gate.pytest_collect_file(file_path, parent)

    def pytest_terminal_summary(terminalreporter):
        gate.pytest_terminal_summary(terminalreporter)

    namespace.update(
        GATE=gate,
        pytest_ignore_collect=pytest_ignore_collect,
        pytest_collect_file=pytest_collect_file,
        pytest_terminal_summary=pytest_terminal_summary,
    )
    return gate
