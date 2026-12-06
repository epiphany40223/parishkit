"""Helpers shared from ``test_admin_roster_information_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

import pytest

from .task_retry import approved_by_browser, runner


@pytest.fixture
def cli(settings, monkeypatch):
    """``run(*argv, answer=b"")`` with a full-scope session from the browser.

    Returns (exit code, document); ``answer`` follows the preamble on
    standard input (a prompt's typed line, or a ``-`` input).
    """

    def build():
        """The runner and its session, once the browser has signed in."""
        commands = runner(settings.STEWARDSHIP_AUTH_RUNTIME, monkeypatch)
        secret = approved_by_browser(commands.service)

        def run(*argv, secret=secret, answer=b""):
            """One command that prints exactly one document."""
            code, document, _ = commands(*argv, secret=secret, answer=answer)
            return code, document

        run.service, run.secret = commands.service, secret
        return run

    return build
