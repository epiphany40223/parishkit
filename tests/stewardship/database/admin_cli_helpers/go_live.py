"""Helpers shared from ``test_admin_go_live_cli_postgresql.py`` (#2780).

Moved unchanged so other test files no longer import from an Admin
command line test file that the command line retirement deletes.
"""

from datetime import timedelta
from types import SimpleNamespace

from django.test import Client
from django.urls import reverse

from parishkit.stewardship.accounts.confirmation_commands import confirm
from parishkit.stewardship.accounts.sessions import database_now, issue_admin

from .. import test_setup_preparation_postgresql as setup_inputs
from ..automation_builders import approve_now, start
from ..test_confirmation_readiness_postgresql import prepare
from ..test_confirmation_sql_postgresql import fresh
from ..test_setup_mail_views_postgresql import web_login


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
    preparation.
    """
    start_date = database_now().date() + timedelta(days=days)
    original_campaign, original_schedule = (
        setup_inputs.first_campaign,
        setup_inputs.schedule,
    )
    monkeypatch.setattr(
        setup_inputs,
        "first_campaign",
        lambda *args, **kwargs: original_campaign(
            *args,
            **(
                kwargs
                | {
                    "start_date": start_date.isoformat(),
                    "end_date": (start_date + timedelta(days=30)).isoformat(),
                }
            ),
        ),
    )
    monkeypatch.setattr(
        setup_inputs,
        "schedule",
        lambda *args, **kwargs: original_schedule(
            *args, **(kwargs | {"date": start_date.isoformat()})
        ),
    )
    links = request.getfixturevalue("ready_links")
    transition, arguments = prepare(links)
    with web_login():
        _, _, token = fresh(arguments)
        receipt = confirm(*arguments, token=token, typed="Production")
    campaign = transition.campaign
    campaign.refresh_from_db()
    return SimpleNamespace(
        login=arguments[0],
        service=arguments[1],
        campaign=campaign,
        receipt=receipt,
        path=reverse("admin:production_progress"),
    )
