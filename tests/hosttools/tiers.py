"""Which tier each host-tooling test file is in, and where each may run.

The tiers are the host-tooling spec's (Testing, Tiers): L, logic tests
against the fake host; S, structural tests over the source; P, process
tests; E, the end-to-end test. Tiers L and S start no program and send no
signal (the guard in ``guard.py`` proves it for every test here and in
each product's host tests), so they are built to be able to run on a
developer's machine. Whether they may is the maintainer's decision; the
lists are what that decision would name. They fail closed: off Linux, a
Python file in a gated directory that is on none of its lists is not
collected, and that directory's ``test_tiers.py`` fails until it is put
on one.

This module is the gate every directory of host tests uses (``Gate``,
wired into a conftest by ``install_in``), and this directory's lists:
the shared host modules' tests. A product's host tests have lists of
their own, and may have directories of tiers P and E (``gated``), each
collected only on Linux with its CI job's variable set (R-PROC-17), and
some only in GitHub Actions too (``ci_only``), where nothing but the
runner sandboxes them. Each product's own tiers module says which.
Anywhere else they are left out at collection, never skipped,
and pytest's summary says so. pytest does not ask
``pytest_ignore_collect`` about a file named on the command line, so
``Gate`` refuses such a file in ``pytest_collect_file``, before its
module is imported: a collection error, since it was asked for.

pytest imports the conftest of a directory named on the command line,
and a package's ``__init__.py`` found by ``--pyargs``, before any of this
runs. So every module of a gated directory, ``__init__.py`` and
``conftest.py`` included, calls its product's ``require`` first (its
``test_tiers.py`` checks), and refuses to load anywhere it may not run.
"""

import os
import sys
from pathlib import Path, PurePosixPath

import pytest

from . import words

HERE = Path(__file__).parent

# Paths relative to this directory: the shared host modules' tests.
LOGIC = frozenset(
    words(
        "test_bootstrap.py "
        "test_build.py test_cosign.py test_distro.py test_download.py "
        "test_durable.py test_engine.py test_fakecosign.py test_fakefs.py "
        "test_https.py test_jsondata.py "
        "test_fakehost.py test_guard.py test_handoff_recovery.py test_install.py "
        "test_install_steps.py test_locks.py test_output.py "
        "test_names.py test_platforms.py test_policy.py test_questions.py "
        "test_records.py test_releases.py "
        "test_replaced.py test_resolve.py "
        "test_runtime.py test_selfupdate.py test_statefiles.py "
        "test_supervise.py test_timer.py test_updater.py test_workdir.py"
    )
)
STRUCTURAL = frozenset(words("test_imports.py test_structure.py test_tiers.py"))
# Python files here that are not test modules. The examples are collected
# only by the guard's own tests, in pytest runs of their own.
HELPERS = frozenset(
    words(
        "__init__.py conftest.py fakecosign.py fakecurl.py fakefs.py fakehost.py "
        "fakeproduct.py fakeprogram.py guard.py guard_examples.py "
        "guard_stack_examples.py guarded.py imports.py nested.py neutral.py "
        "structure.py tiers.py"
    )
)

# The shared modules' own tier P (#3526): their calls against real
# programs (real cosign on a recorded release), collected only on Linux
# with its variable set, which only the sync-process CI job sets; that
# job's container installs what they run. Every module there calls
# ``require`` first, and the guard leaves the directory alone.
PROCESS = "PARISHKIT_RUN_HOST_PROCESS_TESTS"
GATED = ((PurePosixPath("process"), PROCESS, "tier P (process)"),)


def allowed(variable, platform, environ, ci_only=frozenset()):
    """Whether the tests gated by ``variable`` may run here: Linux, with
    the variable set to 1, and in GitHub Actions too if it is one of
    ``ci_only``."""
    return (
        platform == "linux"
        and environ.get(variable) == "1"
        and (variable not in ci_only or environ.get("GITHUB_ACTIONS") == "true")
    )


def needs(variable, ci_only=frozenset()):
    """Say what the tests gated by ``variable`` need, for messages."""
    if variable in ci_only:
        return f"Linux, {variable}=1 and GitHub Actions"
    return f"Linux and {variable}=1"


def require(variable, where, platform=sys.platform, environ=os.environ, ci_only=()):
    """Refuse to load a gated module where its tests may not run.

    Each module of a gated directory (tier P or E, say) calls its
    product's ``require`` before anything else, with its tier's variable;
    that gives this one ``where`` (the product's tiers module, for the
    message) and its ``ci_only``. On Linux with the variable set to 1 it
    does nothing; anywhere else the import fails, saying why.
    """
    if not allowed(variable, platform, environ, frozenset(ci_only)):
        raise pytest.UsageError(
            f"These tests run only with {needs(variable, frozenset(ci_only))} "
            f"(see {where})."
        )


class Gate:
    """The collection gate for one directory of host tests, as a plugin.

    Each directory's ``conftest.py`` uses one for that directory, given its
    lists (``eligible``), its gated directories (``gated``: each one's
    relative path, its variable and what the summary calls it) and which
    of their variables need GitHub Actions too (``ci_only``); ``label``
    names its tests in the summary. ``test_tiers.py`` runs others over
    temporary trees, with lists and a platform of their own.
    """

    def __init__(
        self,
        root,
        eligible=LOGIC | STRUCTURAL | HELPERS,
        platform=sys.platform,
        environ=os.environ,
        gated=(),
        ci_only=frozenset(),
        label="Shared host tests",
    ):
        self.root = Path(root)
        self.eligible = frozenset(eligible)
        self.platform = platform
        self.environ = environ
        self.gated = tuple(gated)
        self.ci_only = frozenset(ci_only)
        self.label = label
        self.reasons = set()

    def left_out(self, path):
        """Say why a path under the root may not be collected here, or None.

        A gated directory (tier P or E) is collected only on Linux with
        its variable set to 1. Off Linux, a Python file is collected only if
        it is on a list, and a directory only if something listed is in
        it. Paths outside the root are not this gate's.
        """
        path = Path(path)
        if not path.is_relative_to(self.root):
            return None
        relative = PurePosixPath(path.relative_to(self.root).as_posix())
        for directory, variable, tier in self.gated:
            if relative.is_relative_to(directory) and not allowed(
                variable, self.platform, self.environ, self.ci_only
            ):
                return f"{tier} tests need {needs(variable, self.ci_only)}"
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
                f"{self.label} left out here: " + "; ".join(sorted(self.reasons)) + "."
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
