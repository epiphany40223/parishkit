"""Purpose-specific receipt admission; shared Family transport owns SMTP fencing."""

from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
)
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.family_delivery import FamilyDeliveryMail
from parishkit.stewardship.responses.models import (
    Submission,
    SubmissionReceiptOccurrence,
)

from .family_mail_inputs import load_family_mail_source
from .hold_facts import DISPATCH, address_hold, unsettled_hold
from .mail_holds import FamilyDeliveryHeld, Hold
from .outbox_storage import _status
from .receipt_rendering import current_receipt_render

SUBMISSION_FIELDS = (
    "id",
    "family_id",
    "campaign_id",
    "mode",
    "rehearsal_epoch_id",
    "submitted_at",
    "configuration_id",
)


def bound_receipt(message):
    """Bind through immutable intent and submission metadata, never response answers."""
    require_work_order()
    if message.purpose != "receipt" or message.credential_namespace != "none":
        raise PermissionError("Receipt delivery identity differs.")
    if not SubmissionReceiptOccurrence.objects.filter(
        outbox_id=message.pk, submission_id=message.semantic_key, disposition="queued"
    ).exists():
        raise PermissionError("Receipt submission binding differs.")
    return Submission.objects.only(*SUBMISSION_FIELDS).get(
        pk=message.semantic_key,
        campaign_id=message.campaign_id,
        family_id=message.family_id,
        mode="live" if message.mode == "production" else "test",
    )


def receipt_disposition(message, *, paused_ok=False, facts=DISPATCH):
    """Post-close live receipts remain obligations; only obsolete Testing is cancelled.

    A receipt has no schedule revision or Family access credential. Its original
    rehearsal epoch comes from the submission, never from a new current epoch.
    Only resend admission passes ``paused_ok``: it checks everything else while
    the pause hold, not this check, keeps the resent receipt unsent. Each
    hold names its reason, which Sent mail reads by running this with a
    page's ``facts`` (``hold_facts``).
    """
    response = facts.receipt(message)
    scope = facts.scope(message.campaign_id)
    runtime, campaign = scope.runtime, scope.campaign
    population = facts.population(campaign.pk)
    if population is None:
        raise CampaignCredentialState.DoesNotExist
    if message.mode == "testing" and (
        runtime.mode != "testing"
        or runtime.current_campaign_id != campaign.pk
        or population.rehearsal_epoch_id != response.rehearsal_epoch_id
        or not facts.epoch_active(response.rehearsal_epoch_id, campaign.pk)
    ):
        return "scope_replaced"
    if (
        runtime.current_campaign_id != campaign.pk
        or runtime.mode != message.mode
        or runtime.restore_review_required
        or population.go_live_gate
        or campaign.state
        not in (
            {"draft"}
            if message.mode == "testing"
            else {"scheduled", "active", "closed"}
        )
        or facts.gated(campaign.pk)
    ):
        raise FamilyDeliveryHeld(
            "Receipt delivery awaits current campaign authority.", Hold.CAMPAIGN
        )
    # A Testing pause holds Testing receipts too (#531).
    if campaign.delivery_paused and not paused_ok and not facts.released(message):
        return "delivery_paused"
    if population.population_dirty or not facts.source_current(population):
        raise FamilyDeliveryHeld(
            "Receipt delivery awaits source reconciliation.", Hold.SOURCE
        )
    if reason := address_hold(facts.family(message), population):
        raise FamilyDeliveryHeld(
            "Receipt delivery awaits deliverable source recipients.", reason
        )
    if reason := unsettled_hold(facts.unsettled(message)):
        raise FamilyDeliveryHeld(
            "Receipt delivery awaits an unresolved provider outcome.", reason
        )
    if message.not_before > facts.now():
        raise FamilyDeliveryHeld("Receipt delivery retry is not due.", Hold.NOT_DUE)
    return None


def current_receipt_content(message, scope, *, public_origin):
    """Render current source/configuration without reading any credential key."""
    response = bound_receipt(message)
    family = FamilyCampaign.objects.only(
        "id", "campaign_id", "family_duid", "source_generation"
    ).get(pk=message.family_id)
    render = current_receipt_render(
        _status(message).identity,
        response,
        runtime=scope.runtime,
        campaign=scope.campaign,
        source=load_family_mail_source(family),
        public_origin=public_origin,
    )
    mail = FamilyDeliveryMail(
        message.semantic_key,
        render.sender,
        render.reply_to,
        render.routed_recipients,
        render.subject,
        render.html,
        render.text,
        banner_origin=public_origin,
    )
    return render, None, mail
