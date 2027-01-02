"""Which tier each of Sync's host-tooling test files is in, and where each
may run.

The tiers, the gate and its rules are the shared ones
(``tests/hosttools/tiers.py``); this module holds Sync's lists for this
directory and its gated directories. They fail closed: off Linux, a
Python file here that is on none of the lists is not collected, and
``test_tiers.py`` fails until it is put on one.

Tiers P and E live in directories of their own, collected only on Linux
with their CI job's variable set (``PARISHKIT_RUN_SYNC_PROCESS_TESTS`` or
``PARISHKIT_RUN_SYNC_E2E_TESTS``, R-PROC-17), and so does the Podman fact
(``PARISHKIT_RUN_SYNC_PODMAN_TESTS``), which needs Podman and so runs in
its own CI job on the runner itself: tier P's job never runs Podman, and
the Podman job never collects tier P. Since nothing but the runner
sandboxes it, it also needs GitHub Actions (``GITHUB_ACTIONS=true``), so
a developer's Linux machine with the variable copied still leaves it out.
Every module of a gated directory, ``__init__.py`` and ``conftest.py``
included, calls ``require`` first (``test_tiers.py`` checks).
"""

import os
import sys
from pathlib import Path, PurePosixPath

from hosttools import tiers as shared

from . import words

HERE = Path(__file__).parent

# Paths relative to this directory. Each later pull request adds its
# test files to the tier they are in.
LOGIC = frozenset(
    words(
        "test_back.py test_back_database.py test_backup.py test_barrier.py "
        "test_calls.py test_change.py "
        "test_command.py test_drain.py test_failed.py test_hostfiles.py "
        "test_install_command.py "
        "test_install_config.py test_install_host.py test_install_questions.py "
        "test_install_server.py test_install_setup.py "
        "test_install_start.py test_installer.py test_needs.py test_notice.py "
        "test_oneoff.py test_preflight.py test_preflight_disk.py "
        "test_release.py test_release_assets.py test_release_record.py "
        "test_schema.py test_setup_codes.py test_snapshot.py test_state.py "
        "test_synchost.py test_tools.py test_units.py test_update.py "
        "test_update_before.py test_update_published.py"
    )
)
STRUCTURAL = frozenset(
    words("test_imports.py test_programs.py test_structure.py test_tiers.py")
)
# Python files here that are not test modules.
HELPERS = frozenset(
    words(
        "__init__.py conftest.py fakegetent.py "
        "fakepodman.py fakequadlet.py fakeserver.py fakesystemctl.py "
        "structure.py synchost.py tiers.py"
    )
)

# Directory (relative), its variable, and what the summary calls it.
GATED = (
    (PurePosixPath("process"), "PARISHKIT_RUN_SYNC_PROCESS_TESTS", "tier P (process)"),
    (PurePosixPath("e2e"), "PARISHKIT_RUN_SYNC_E2E_TESTS", "tier E (end-to-end)"),
    (PurePosixPath("podman"), "PARISHKIT_RUN_SYNC_PODMAN_TESTS", "the Podman fact"),
)
# The gated variables whose tests run only in GitHub Actions, on its
# runner: no container of their own sandboxes them.
CI_ONLY = frozenset({"PARISHKIT_RUN_SYNC_PODMAN_TESTS"})


def require(variable, platform=sys.platform, environ=os.environ):
    """Refuse to load a gated module where its tests may not run: the
    shared ``require``, with Sync's tests that need GitHub Actions."""
    shared.require(variable, "tests/sync/host/tiers.py", platform, environ, CI_ONLY)


def Gate(  # noqa: N802 (it stands for the shared class, with Sync's settings)
    root,
    eligible=LOGIC | STRUCTURAL | HELPERS,
    platform=sys.platform,
    environ=os.environ,
):
    """The shared ``Gate`` for ``root``, with Sync's gated directories."""
    return shared.Gate(
        root,
        eligible,
        platform,
        environ,
        gated=GATED,
        ci_only=CI_ONLY,
        label="Sync host tests",
    )


def install_in(namespace, root, **settings):
    """The shared ``install_in``, with Sync's lists and gated directories
    unless ``settings`` (a test's) say otherwise."""
    settings = {
        "eligible": LOGIC | STRUCTURAL | HELPERS,
        "gated": GATED,
        "ci_only": CI_ONLY,
        "label": "Sync host tests",
        **settings,
    }
    return shared.install_in(namespace, root, **settings)
