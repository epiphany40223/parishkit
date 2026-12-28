"""Which tier each of Stewardship's host-tooling test files is in.

The tiers, the gate and its rules are the shared ones
(``tests/hosttools/tiers.py``); this module holds Stewardship's lists for
this directory. They fail closed: off Linux, a Python file here that is
on none of the lists is not collected, and ``test_tiers.py`` fails until
it is put on one. No directory here is gated yet (tiers P and E come
with the flows that need them), so ``require`` is not needed.
"""

from pathlib import Path

from hosttools import tiers as shared

from . import words

HERE = Path(__file__).parent

# Paths relative to this directory. Each later pull request adds its
# test files to the tier they are in.
LOGIC = frozenset(
    words(
        "test_before.py test_change.py test_check_host.py test_docker.py "
        "test_going_back.py "
        "test_install_cron.py test_install_docker.py test_install_end.py "
        "test_install_host.py test_install_questions.py "
        "test_install_server.py test_install_setup.py test_install_start.py "
        "test_installer.py test_installer_ci_words.py test_notice.py "
        "test_policy_form.py "
        "test_recovery_tools.py test_release.py test_schema.py "
        "test_settings_fault.py test_status_mount.py test_stewardshiphost.py "
        "test_tools.py test_update.py"
    )
)
STRUCTURAL = frozenset(words("test_imports.py test_structure.py test_tiers.py"))
# Python files here that are not test modules.
HELPERS = frozenset(
    words(
        "__init__.py conftest.py fakedocker.py stewardshiphost.py structure.py tiers.py"
    )
)


def install_in(namespace, root, **settings):
    """The shared ``install_in``, with Stewardship's lists unless
    ``settings`` (a test's) say otherwise."""
    settings = {
        "eligible": LOGIC | STRUCTURAL | HELPERS,
        "label": "Stewardship host tests",
        **settings,
    }
    return shared.install_in(namespace, root, **settings)
