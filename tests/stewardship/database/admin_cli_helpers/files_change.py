"""Helpers shared from ``test_admin_files_change_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from dataclasses import replace

from parishkit.stewardship.accounts import sessions


def as_staff(monkeypatch):
    """Give every admission the session's principal holding only Staff.

    Pairing needs an Administrator, so the page's ``CONFIGURE`` check is
    shown a Staff principal this way.
    """
    real = sessions.authenticated_admin

    def staff(*arguments, **options):
        """The real admission, its principal holding only Staff."""
        principal = real(*arguments, **options)
        if principal is None:
            return None
        return replace(principal, roles=frozenset({"staff"}))

    monkeypatch.setattr(sessions, "authenticated_admin", staff)
