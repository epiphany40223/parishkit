"""Helpers shared from ``test_admin_content_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from dataclasses import replace
from uuid import uuid4

from parishkit.stewardship.accounts import sessions
from parishkit.stewardship.campaigns.models import Campaign

from ..campaign_builders import add_draft


def draft(store):
    """A real applied current draft campaign and its first mail schedule."""
    result, _, schedule = add_draft(store, store.active(), uuid4())
    assert result.state == "applied"
    return Campaign.objects.get(), schedule


def as_staff(monkeypatch):
    """Give the session's principal only Staff, as a non-Administrator.

    Pairing needs an Administrator, so the admission's principal is changed
    afterwards; the pages' ``CONFIGURE`` check refuses it.
    """
    real = sessions.authenticated_admin

    def staff(*arguments, **options):
        """The real admission, its principal holding only Staff."""
        principal = real(*arguments, **options)
        if principal is None:
            return None
        return replace(principal, roles=frozenset({"staff"}))

    monkeypatch.setattr(sessions, "authenticated_admin", staff)
