"""Pause and resume mail in Testing (#531 Part 1), on a real Testing draft.

A real setup ready to go live (``ready_cleanup``) gives the current Testing
draft, its Admin and the restricted web login. The page's own functions
pause it: the current campaign's Testing mail is held, mail of the other
routing is not, new Testing mail is held as it is created, and a held
message is never submitted. Go-live waits for the resume, in readiness and
in the database's Start go-live guard. The Testing resume needs no sender
check and releases every held message (admin-portal specification, "Pause
and resume in Testing").
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

import dataclasses
from uuid import uuid4

import pytest
from django.db import DatabaseError

from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts import go_live_commands
from parishkit.stewardship.accounts.sessions import sign_in_instant
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.runtime import campaign_transaction
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.outbox_storage import create_message
from parishkit.stewardship.jobs.outbox_validation import DeliveryIdentity

from ..test_outbox_validation import rendering
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_configuration_service_postgresql import config_role  # noqa: F401
from .test_go_live_cleanup_postgresql import ready_cleanup  # noqa: F401
from .test_setup_mail_views_postgresql import web_login
from .test_setup_staging_postgresql import setup_service  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)


def message(campaign, *, routing="testing_override", purpose="weekly_digest"):
    """A new unsent campaign message of ``routing``, as its producer writes it."""
    configuration_id = campaign.active_configuration.configuration_id
    return OutboxMessage.objects.get(
        pk=create_message(
            identity=DeliveryIdentity(
                scope_id=campaign.pk,
                campaign_id=campaign.pk,
                semantic_key=uuid4(),
                mode="production" if routing == "production" else "testing",
                routing=routing,
                purpose=purpose,
            ),
            render=rendering(configuration_id=configuration_id),
            actor_id=uuid4(),
            correlation_id=uuid4(),
            command_id=uuid4(),
            admit=lambda *args: True,
        ).message_id
    )


def control(request, service, campaign, action, reason):
    """Preview and confirm ``action`` through the page's own functions."""
    preview = commands.preview_pause if action == "pause" else commands.preview_resume
    with web_login():
        binding, token = preview(request, service, campaign.pk, reason=reason)
        commands.confirm(request, service, campaign.pk, token=token)
    campaign.refresh_from_db()
    return binding


def held(*messages):
    """Whether each message carries a pause hold now."""
    return [
        OutboxMessage.objects.get(pk=item.pk).pause_hold_id is not None
        for item in messages
    ]


def test_a_testing_pause_holds_testing_mail_until_resumed(ready_cleanup):
    """Pause holds the Testing draft's Testing mail, new and old; Resume
    releases everything held with no sender check."""
    request, service, campaign = ready_cleanup
    # A production-routed message of the campaign (the other mode's) is not.
    before = message(campaign)
    live = message(campaign, routing="production")
    with web_login():
        page = commands.page(request, service, campaign.pk)
    assert page["available"] and page["testing"]
    assert page["inventory"]["queued"] >= 1

    binding = control(request, service, campaign, "pause", "Check the rehearsal")
    assert binding["selection"] == {}
    assert campaign.delivery_paused and campaign.pause_reason == "Check the rehearsal"
    # Every unsent Testing message of the campaign is held, the other
    # routing's is not, and new Testing mail is held as it is created.
    after = message(campaign)
    assert held(before, after, live) == [True, True, False]
    with web_login():
        page = commands.page(request, service, campaign.pk)
    assert page["resume_available"] and page["health"]["ready"]
    assert not page["health"]["required"]
    assert page["family_recovery"] is None and page["digest_recovery"] is None
    assert (
        page["inventory"]["held"]
        == OutboxMessage.objects.filter(
            campaign=campaign, mode="testing", pause_hold__isnull=False
        ).count()
    )

    # The Testing resume binds the plan "testing" and releases every held
    # message, with no test email first.
    binding = control(request, service, campaign, "resume", "Rehearsal checked")
    assert binding["selection"] == {"plan": "testing"}
    assert not campaign.delivery_paused
    assert held(before, after, live) == [False, False, False]


def test_go_live_waits_for_a_testing_resume(ready_cleanup, monkeypatch):
    """Readiness lists the pause, and Start go-live is refused in the
    database even when readiness is bypassed; after Resume both pass."""
    request, service, campaign = ready_cleanup
    control(request, service, campaign, "pause", "Check the rehearsal")
    with web_login():
        inputs, verified, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
    assert "testing_mail_paused" in inputs.problems and not token
    real = go_live_commands.collect_inputs

    def unpaused(*args):
        """Readiness as if the pause had not been noticed."""
        found = real(*args)
        return dataclasses.replace(
            found,
            problems=tuple(p for p in found.problems if p != "testing_mail_paused"),
        )

    monkeypatch.setattr(go_live_commands, "collect_inputs", unpaused)
    with web_login():
        inputs, verified, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
        assert not inputs.problems and token, inputs.problems
        with pytest.raises(DatabaseError, match="Testing email to be resumed"):
            go_live_commands.start_cleanup(
                request, service, campaign.pk, preview_token=token, acknowledge=True
            )
    monkeypatch.setattr(go_live_commands, "collect_inputs", real)
    assert not ProductionTransitionRequest.objects.exists()
    control(request, service, campaign, "resume", "Rehearsal checked")
    with web_login():
        inputs, _, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
    assert not inputs.problems and token, inputs.problems


def test_a_testing_resume_is_refused_without_the_testing_plan(ready_cleanup):
    """The guard admits a Testing resume only with the plan ``testing``."""
    request, service, campaign = ready_cleanup
    control(request, service, campaign, "pause", "Check the rehearsal")
    with web_login():
        binding, _ = commands.preview_resume(
            request, service, campaign.pk, reason="Forged"
        )
    forged = binding | {"selection": {"plan": "before_start", "health": {}}}
    with (
        web_login(),
        pytest.raises(DatabaseError, match="Testing resume requires"),
        campaign_transaction(campaign.pk, correlation_id=uuid4()),
    ):
        commands.DeliveryControlCommand.objects.create(
            id=uuid4(),
            campaign_id=campaign.pk,
            actor_id=request.portal_session.principal_id,
            action="resume",
            preview_at=commands.datetime.fromisoformat(forged["observed"]),
            expires_at=commands.datetime.fromisoformat(forged["expires"]),
            expected_campaign_version=forged["campaign_version"],
            expected_runtime_version=forged["runtime_version"],
            inventory=forged["inventory"],
            selection=forged["selection"],
            reason=forged["reason"],
            control_id=uuid4(),
            session_id=request.portal_session.pk,
            authenticated_at=sign_in_instant(request),
            correlation_id=uuid4(),
        )
    campaign.refresh_from_db()
    assert campaign.delivery_paused
