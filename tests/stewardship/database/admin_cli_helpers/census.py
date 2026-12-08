"""Helpers shared from ``test_admin_census_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes;
``approved`` came from ``test_admin_census_update_cli_postgresql.py``,
which #2780 retired with the ``census update-*`` commands.
"""

from dataclasses import replace

from parishkit.stewardship.accounts import automation_sessions as automation
from parishkit.stewardship.accounts import sessions
from parishkit.stewardship.accounts.policy import current_principal
from parishkit.stewardship.reports import census_change_views

from ..automation_builders import pairing
from ..automation_builders import start as start_pairing
from ..response_builders import activate_response_service
from ..test_census_changes_postgresql import submit_live
from ..test_ministry_responses_postgresql import start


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
    monkeypatch.setattr(census_change_views, "authenticated_admin", changed)


def submitted(response_service):
    """A live response with an automatic Member rename and a By-hand address."""
    harness = response_service
    start(harness)
    harness = activate_response_service(harness)
    submit_live(harness)
    return harness


def approved(service, browser_session, *, scope="full"):
    """An automation session approved from the signed-in browser's session."""
    from django.db import transaction

    secret, code = start_pairing(service, scope=scope)
    principal = current_principal(service.store, browser_session.principal_id)
    with transaction.atomic():
        automation.approve(
            principal,
            browser_session,
            pairing(service).request(code),
            scope="full" if scope == "full" else "read_only",
            days=30,
        )
    return secret
