"""Helpers shared from ``test_admin_report_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from collections import Counter

import pytest

from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.deployment import ServiceRole

from ..test_background_grants_postgresql import task_login
from .task_retry import approved_by_browser, runner


def events(event_type):
    """The ``event_type`` events so far: (outcome, context members) counted."""
    return Counter(
        (context["outcome"], frozenset(context))
        for context in AuditContext.objects.filter(
            event__event_type=event_type
        ).values_list("context", flat=True)
    )


def parity(event_type, page, command):
    """A page view and a command record the same events of ``event_type``.

    ``page()`` views the page on the restricted web login and ``command()``
    runs the command; each must record events with the same outcomes and
    the same context members.
    """
    before = events(event_type)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        page()
    viewed = events(event_type) - before
    command()
    run = events(event_type) - before - viewed
    assert viewed and run == viewed, (viewed, run)


@pytest.fixture
def cli(settings, monkeypatch):
    """``run(*argv)`` with a full-scope session approved from the one browser.

    Returns (exit code, document). Built after the scenario's browser signed
    in, so the session acts as that page's own Administrator.
    """

    def build():
        """The runner and its session, once the browser has signed in."""
        commands = runner(settings.STEWARDSHIP_AUTH_RUNTIME, monkeypatch)
        secret = approved_by_browser(commands.service)

        def run(*argv, secret=secret):
            """One command that prints exactly one document."""
            code, document, _ = commands(*argv, secret=secret)
            return code, document

        run.service, run.secret = commands.service, secret
        return run

    return build
