"""Prepare and confirm a go-live request for the PostgreSQL tests."""

from types import SimpleNamespace

from parishkit.stewardship.accounts.authentication import runtime
from parishkit.stewardship.accounts.confirmation_commands import confirm, verify_preview
from parishkit.stewardship.accounts.sessions import database_now, issue_admin
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)

from .dated_setup import dated_setup
from .snapshots import applied_patches, chain, current_recipe, freeze_level, patch_names
from .task_logins import web_login


def prepare(ready_links):
    """The newest go-live request and its final owners' arguments.

    The draft's links are the ones setup's own promotion made (#205):
    nothing prepares them for go-live.
    """
    login = ready_links[3]
    transition = ProductionTransitionRequest.objects.select_related("campaign").latest(
        "created_at"
    )
    generation = transition.campaign.active_token_generation_id
    assert generation is not None
    return transition, (
        login,
        runtime(),
        transition.campaign_id,
        transition.pk,
        generation,
    )


def fresh(arguments):
    """Use the actual session issuer, then obtain current signed preview evidence."""
    login, service = arguments[:2]
    issue_admin(
        login,
        login.portal_session.principal_id,
        store=service.store,
        authenticated_at=database_now(),
    )
    return verify_preview(*arguments)


def confirmed_campaign(request, monkeypatch, days):
    """Install, clean, prepare and confirm a campaign starting ``days`` from now.

    The one builder behind ``scheduled`` and the Admin go-live command
    tests' ``confirmed`` (``admin_cli_helpers/go_live.py``): a future
    start is confirmed as scheduled, a past one becomes active with a
    catch-up preparation. Returns the ``ready_links`` tuple, the final
    owners' arguments, the confirmation receipt, the signed preview token
    it used and the refreshed campaign.

    The top ``Chain`` level, ``confirmed`` (#2742): when ``ready_cleanup``
    restored its snapshot this replays the confirmation's IDs and objects;
    otherwise it confirms and, when the chain allows, freezes. Called from
    a test body, it restores but never freezes (``Snapshots.in_setup``).
    This level leaves no patch or setting of its own; a replay checks that
    by name, as the levels below do.
    """
    dated_setup(monkeypatch, days)
    state = chain(request.node)
    joined = not state.ran
    if joined:
        state.wanted.append("confirmed")
    links = request.getfixturevalue("ready_links")
    settings = request.getfixturevalue("settings")
    since, _ = applied_patches(monkeypatch, settings)
    if joined and state.replays("confirmed"):
        part = state.recipe["confirmed"]
        arguments = (links[3], runtime(), *part["ids"])
        receipt, token, campaign = part["receipt"], part["token"], part["campaign"]
        patches = patch_names(monkeypatch, settings, since)
        assert patches == part["patches"], patches
    else:
        transition, arguments = prepare(links)
        with web_login():
            _, _, token = fresh(arguments)
            receipt = confirm(*arguments, token=token, typed="Production")
        campaign = transition.campaign
        campaign.refresh_from_db()
        if joined and state.usable:
            state.recipe = dict(
                current_recipe(state),
                confirmed={
                    "ids": arguments[2:],
                    "receipt": receipt,
                    "token": token,
                    "campaign": campaign,
                    "patches": patch_names(monkeypatch, settings, since),
                },
            )
            freeze_level(request, "confirmed", state.recipe)
    return SimpleNamespace(
        links=links,
        arguments=arguments,
        receipt=receipt,
        token=token,
        campaign=campaign,
    )
