"""Helpers shared from ``test_admin_followup_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from dataclasses import replace

from parishkit.stewardship.accounts import admin_editing, sessions
from parishkit.stewardship.reports import ministry_followup_views

from ..test_ministry_responses_postgresql import ministry_source


def member_names():
    """The harness Member's first and last name, which no document prints."""
    member = ministry_source().members[3]
    return [member["firstName"], member["lastName"]]


def with_roles(monkeypatch, roles, ministries=frozenset()):
    """Give the session's principal these roles from now on (as Staff's).

    Pairing needs an Administrator, so the admission's principal is changed
    afterwards. The page's module and the role-first check
    (``admin_editing``) hold their own references to the admission, so both
    are patched too.
    """
    real = sessions.authenticated_admin

    def changed(*arguments, **options):
        """The real admission, its principal holding only ``roles``."""
        principal = real(*arguments, **options)
        if principal is None:
            return None
        return replace(principal, roles=frozenset(roles), ministries=ministries)

    monkeypatch.setattr(sessions, "authenticated_admin", changed)
    monkeypatch.setattr(ministry_followup_views, "authenticated_admin", changed)
    monkeypatch.setattr(admin_editing, "authenticated_admin", changed)
