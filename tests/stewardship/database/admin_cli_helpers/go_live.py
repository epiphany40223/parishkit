"""Helpers shared from ``test_admin_go_live_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from types import SimpleNamespace

from django.test import Client
from django.urls import reverse

from parishkit.stewardship.accounts.sessions import database_now, issue_admin

from ..automation_builders import approve_now, start
from ..test_withdrawal_postgresql import confirmed_campaign


def approved(service, login, *, scope="full"):
    """An automation session approved by the setup's Administrator; its secret.

    Approval needs a browser session signed in within five minutes, so the
    Administrator signs in again first, as on the approval page.
    """
    issue_admin(
        login,
        login.portal_session.principal_id,
        store=service.store,
        authenticated_at=database_now(),
    )
    secret, code = start(service, scope=scope)
    approve_now(service, code, scope={"read-only": "read_only"}.get(scope, scope))
    return secret


def page_browser(login):
    """A browser on the Administrator's current session."""
    browser = Client(enforce_csrf_checks=True)
    browser.cookies["pk_admin"] = login.session.session_key
    return browser


def confirmed(request, monkeypatch, *, days):
    """Install, clean, prepare and confirm a campaign starting ``days`` from now.

    As test_withdrawal_postgresql's ``scheduled`` fixture, with the dates
    relative to the SQL clock: a future start is confirmed as scheduled (no
    initial mail to prepare), a past one becomes active with a catch-up
    preparation. Both are built by test_withdrawal's ``confirmed_campaign``.
    """
    state = confirmed_campaign(request, monkeypatch, days)
    return SimpleNamespace(
        login=state.arguments[0],
        service=state.arguments[1],
        campaign=state.campaign,
        receipt=state.receipt,
        path=reverse("admin:production_progress"),
    )
