"""Fresh exact-preview Production confirmation, without sending mail."""

from datetime import datetime, timedelta
from uuid import UUID, uuid4

from django.core import signing
from django.db import connection, connections

from parishkit.stewardship.campaigns.confirmation_models import ProductionConfirmation
from parishkit.stewardship.campaigns.production_models import ProductionTransitionEvent
from parishkit.stewardship.campaigns.runtime import _now, campaign_transaction
from parishkit.stewardship.observability import current_correlation
from parishkit.stewardship.storage import StaleRecordError, StorageInvariantError
from parishkit.stewardship.web.refusals import (
    CONTROL_PREVIEW_MAX_AGE,
    load_preview,
    return_link,
)

from . import go_live_commands
from .admin_caller import AUTOMATION, as_caller
from .admin_editing import editable_configuration, principal
from .confirmation_preview import collect_preview
from .confirmation_readiness import collect_readiness
from .sessions import sign_in_instant

SALT = "stewardship-production-confirmation-v1"


def preview_counts(preview):
    """The counts a confirmation binds: the ones its preview showed.

    The SQL confirmation token carries them, and ``ProductionConfirmation``
    records them. The Confirm Production dialog's Review signs them too, so
    Apply refuses when a send fell due since (#1585): the counts depend on
    the preview's instant, which no inputs digest covers.
    """
    families, digests = preview.families.counts, preview.digests
    return {
        "active_families": families.active,
        "eligible_families": families.email_eligible,
        "no_email_families": families.no_eligible_email,
        "family_messages": families.messages,
        "daily_messages": digests.daily_messages,
        "weekly_messages": digests.weekly_messages,
        "coalesced_slots": families.coalesced_slots + digests.coalesced_slots,
    }


def verify_preview(
    request, service, campaign_id, transition_id, generation_id, *, key=None
):
    """Verify the public origin outside SQL, then collect exact current impact.

    ``key`` is the confirmation's request key: the Confirm Production
    dialog's Apply (#1585) passes the one its Review named, so a resend of
    the same Apply is the same confirmation; otherwise a new one.
    ``generation_id`` is the campaign's active link generation the Prepare
    step checked (#205).
    """
    if connection.in_atomic_block:
        raise StorageInvariantError(
            "Confirmation verification must own its transaction."
        )
    actor = principal(request, service)
    editable_configuration(service)
    origin, profile = go_live_commands.configured_origin()
    connections.close_all()
    verified = go_live_commands.check_public_origin(origin, profile)
    preview = collect_preview(
        request, service, campaign_id, transition_id, generation_id
    )
    token = None
    if verified and not preview.problems:
        token = signing.dumps(
            {
                "actor": str(actor.identity),
                "campaign": str(campaign_id),
                "request": str(transition_id),
                "generation": str(generation_id),
                "key": str(key or uuid4()),
                "digest": preview.readiness.digest,
                "origin": origin,
                "profile": profile.value,
                "expires": preview.expires_at.isoformat(),
                "observed": preview.readiness.observed_at.isoformat(),
                "target": preview.readiness.target_state,
                "counts": preview_counts(preview),
            },
            salt=SALT,
        )
    return preview, verified, token


def _binding(token):
    """Parse only the server's closed preview shape; signatures do not authorize."""
    if type(token) is not str or len(token) > 8192:
        raise ValueError("Invalid Production confirmation preview.")
    value = signing.loads(token, salt=SALT)
    if (
        type(value) is not dict
        or set(value)
        != {
            "actor",
            "campaign",
            "request",
            "generation",
            "key",
            "digest",
            "origin",
            "profile",
            "expires",
            "observed",
            "target",
            "counts",
        }
        or any(type(item) is not str for key, item in value.items() if key != "counts")
        or type(value["counts"]) is not dict
    ):
        raise ValueError("Invalid Production confirmation preview.")
    return value


def confirm(
    request,
    service,
    campaign_id,
    transition_id,
    generation_id,
    *,
    token,
    typed,
    record=None,
):
    """Atomically consume one exact preview under installation/work/lifecycle order.

    Current authority also gates replays. No external checks, impact enumeration,
    token creation or per-Family mail writes occur in this final transaction.
    The private confirmation effect owns all privileged database changes.

    As with the existing privileged web command owners, this compiled adapter
    is trusted to enforce browser intent, DNS verification and configuration
    readiness. The SQL login identifies the web service, not a browser user;
    its guard independently enforces durable scope/session/version invariants,
    but is not a second verifier of Django signatures or external DNS evidence.

    ``record(actor, confirmation)`` runs after a new confirmation is
    created (never for a replay), in this transaction: ``pk-admin go-live
    confirm`` records its own event there (#1809).
    """
    if type(typed) is not str or typed.strip() != "Production":
        raise ValueError("Type Production to confirm this transition.")
    binding = _binding(token)
    with campaign_transaction(campaign_id, correlation_id=current_correlation()) as (
        campaign,
        runtime,
    ):
        actor = principal(request, service)
        configuration = editable_configuration(service)
        if (
            binding["actor"],
            binding["campaign"],
            binding["request"],
            binding["generation"],
        ) != (
            str(actor.identity),
            str(campaign_id),
            str(transition_id),
            str(generation_id),
        ) or configuration.current_campaign_id != campaign_id:
            raise PermissionError("Production confirmation belongs to another scope.")
        previous = ProductionConfirmation.objects.filter(
            request_key=UUID(binding["key"])
        ).first()
        if previous is not None:
            if (
                previous.request_id != transition_id
                or previous.generation_id != generation_id
                or previous.actor_id != actor.identity
                or previous.readiness_digest != binding["digest"]
                or previous.preview_counts != binding["counts"]
                or previous.target_state != binding["target"]
                or previous.preview_at.isoformat() != binding["observed"]
                or previous.expires_at.isoformat() != binding["expires"]
            ):
                raise PermissionError("Confirmation replay belongs to another intent.")
            return previous
        # A committed replay needs current authority, not renewed DNS evidence.
        origin, profile = go_live_commands.configured_origin()
        if (origin, profile.value) != (binding["origin"], binding["profile"]):
            raise StaleRecordError("Public origin changed after preview.")
        # The parse above has no lifetime so an identical replay still
        # finds its receipt; a new intent must be under five minutes old.
        load_preview(
            token,
            salt=SALT,
            link=return_link(request),
            max_age=CONTROL_PREVIEW_MAX_AGE,
        )
        state = collect_readiness(
            request, service, campaign_id, transition_id, generation_id
        )
        if (
            state.problems
            or state.digest != binding["digest"]
            or state.target_state != binding["target"]
        ):
            raise StaleRecordError("Review a fresh Production confirmation preview.")
        # An automation session's irreversible notice names the campaign, as
        # the retired go-live confirm command's did (#2780).
        caller = as_caller(request)
        if caller.channel == AUTOMATION:
            caller.campaign_id = campaign_id
        authenticated = sign_in_instant(request, irreversible=True)
        # Cleanup must be complete, as the SQL guard also requires; a sign-in
        # of any age, before or after it, confirms (#1547).
        ProductionTransitionEvent.objects.filter(
            request_id=transition_id, action="complete"
        ).latest("created_at")
        expires = datetime.fromisoformat(binding["expires"])
        observed = datetime.fromisoformat(binding["observed"])
        if any(value.utcoffset() != timedelta(0) for value in (expires, observed)):
            raise ValueError("Confirmation evidence requires UTC instants.")
        if _now() >= expires:
            raise StaleRecordError("Confirmation preview expired; verify it again.")
        created = ProductionConfirmation.objects.create(
            request_id=transition_id,
            # No go-live preparation since #205: the confirmation carries
            # the draft's active link generation.
            activation_id=uuid4(),
            generation_id=state.generation_id,
            request_key=UUID(binding["key"]),
            session_id=request.portal_session.pk,
            authenticated_at=authenticated,
            expires_at=expires,
            preview_at=observed,
            preview_counts=binding["counts"],
            expected_request_version=state.transition.version,
            expected_campaign_version=campaign.version,
            expected_runtime_version=runtime.version,
            impact_revision=state.impact_revision,
            readiness_digest=state.digest,
            target_state=state.target_state,
            actor_id=actor.identity,
            correlation_id=current_correlation(),
        )
        if record is not None:
            record(actor, created)
        return created
