"""Helpers shared from ``test_admin_roster_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from dataclasses import replace

from parishkit.stewardship.accounts import sessions
from parishkit.stewardship.reports import ministry_roster_views


def with_roles(monkeypatch, roles, ministries=frozenset()):
    """Give the session's principal these roles from now on.

    Pairing needs an Administrator, so the admission's principal is changed
    afterwards, as a Staff member's or a Ministry leader's would be. The
    page's module holds its own reference to the admission, so it is
    patched there too.
    """
    real = sessions.authenticated_admin

    def changed(*arguments, **options):
        """The real admission, its principal holding only ``roles``."""
        principal = real(*arguments, **options)
        if principal is None:
            return None
        return replace(principal, roles=frozenset(roles), ministries=ministries)

    monkeypatch.setattr(sessions, "authenticated_admin", changed)
    monkeypatch.setattr(ministry_roster_views, "authenticated_admin", changed)
