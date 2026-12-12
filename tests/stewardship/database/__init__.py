"""Explicitly opted-in disposable PostgreSQL verification.

The builders below hold asserts moved out of test modules (#3068). They are
registered for pytest's assertion rewriting, as they were when they lived
in test modules, so a failing ``assert`` in one still reports its values
(as ``admin_cli_helpers`` does, #2780). Registering here, in the package
itself, runs before any of its modules is imported.
"""

import pytest

pytest.register_assert_rewrite(
    *(
        f"{__name__}.{name}"
        for name in (
            "confirmation_builders",
            "response_builders",
            "role_grants",
            "setup_builders",
            "source_builders",
            "taskrun_builders",
        )
    )
)
