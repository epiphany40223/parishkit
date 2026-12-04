"""Purpose-specific admission for chosen-Family test sends; shared transport sends.

A test message is bound to its Admin ticket, not to a schedule occurrence, so
its dispatch can never move schedule state or write a fulfillment. Dates are
not checked: the test goes only to the Testing recipient, and the Family
portal keeps its own date gates.
"""

from django.db import connection

from parishkit.stewardship.accounts.content_models import ContentVersion
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.models import CampaignWorkGate
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.source.snapshot_models import SourceCurrent

from .admission import _scope
from .family_mail_models import FamilyMailTest
from .outbox_models import OutboxMessage
from .ownership import database_now

TICKET_FIELDS = (
    "id",
    "campaign_id",
    "configuration_id",
    "template_id",
    "requested_by_id",
    "rehearsal_epoch_id",
    "outbox_id",
    "state",
)


def bound_family_test(message):
    """Bind through the prepared ticket; the ticket itself no longer names a Family."""
    require_work_order()
    if (
        message.purpose != "family_test"
        or message.mode != "testing"
        or message.credential_namespace not in {"production", "rehearsal"}
    ):
        raise PermissionError("Family test delivery identity differs.")
    ticket = (
        FamilyMailTest.objects.only(*TICKET_FIELDS)
        .filter(
            pk=message.semantic_key,
            outbox_id=message.pk,
            campaign_id=message.campaign_id,
            rehearsal_epoch_id=message.rehearsal_epoch_id,
            state="prepared",
        )
        .first()
    )
    if ticket is None:
        raise PermissionError("Family test ticket binding differs.")
    return ticket


def family_test_template(message):
    """The stable template record the Admin ticket named; dispatch re-renders it."""
    ticket = bound_family_test(message)
    return ContentVersion.objects.values_list("record_id", flat=True).get(
        pk=ticket.template_id
    )


def _ticket_scope_live(ticket, configuration_id, template_version_id):
    """The ticket's durable SQL scope, judged against the current configuration.

    ``stewardship_family_test_scope_v1`` is the check the ticket guard, the
    preparation worker and the queued-ticket sweep already share: the
    requesting Administrator still holds live Administrator authority, and a
    current invitation or reminder schedule still uses the template. A
    prepared test re-renders from the active configuration, so it is checked
    with that configuration's version of the template record rather than the
    one the Admin reviewed; a later publish alone does not cancel it (#382 L6).
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_family_test_scope_v1(%s,%s,%s,%s,%s)",
            [
                configuration_id,
                ticket.campaign_id,
                template_version_id,
                ticket.requested_by_id,
                ticket.rehearsal_epoch_id,
            ],
        )
        return cursor.fetchone() == (True,)


def family_test_disposition(message):
    """Cancel a test whose scope is gone for good; hold only on temporary gates.

    An unsent test that nothing will ever settle would block Testing cleanup,
    so every durable loss (mode, campaign, epoch, template record, the
    template leaving every current invitation and reminder schedule, the
    requesting Administrator's authority, lasting Family ineligibility after
    a clean reconciliation) is a cancellation, recorded as definitely unsent.
    """
    from .family_mail_dispatch import FamilyDeliveryHeld

    ticket = bound_family_test(message)
    scope = _scope(message.campaign_id)
    runtime, campaign = scope.runtime, scope.campaign
    population = CampaignCredentialState.objects.filter(campaign=campaign).first()
    template = (
        ContentVersion.objects.filter(
            configuration_id=runtime.active_configuration_id,
            campaign_id=campaign.pk,
            kind="email",
            record_id=family_test_template(message),
        )
        .values_list("pk", flat=True)
        .first()
    )
    # Mode, campaign, draft state and epoch are irreversible for this message,
    # as is a configuration that no longer carries the ticket's template record.
    # So is the rehearsal namespace: mail from before #205, whose credential no
    # longer exists.
    if (
        message.credential_namespace == "rehearsal"
        or runtime.mode != "testing"
        or runtime.current_campaign_id != campaign.pk
        or campaign.state != "draft"
        or population is None
        or population.rehearsal_epoch_id != ticket.rehearsal_epoch_id
        or not RehearsalEpoch.objects.filter(
            pk=ticket.rehearsal_epoch_id, campaign=campaign, state="active"
        ).exists()
        or template is None
    ):
        return "scope_replaced"
    if (
        runtime.restore_review_required
        or population.go_live_gate
        or CampaignWorkGate.objects.filter(campaign=campaign)
        .exclude(state="released")
        .exists()
    ):
        raise FamilyDeliveryHeld("Family test awaits current campaign authority.")
    # Checked after the temporary gates: the shared SQL scope also refuses
    # during a go-live gate, which holds a test rather than cancelling it.
    if not _ticket_scope_live(ticket, runtime.active_configuration_id, template):
        return "scope_replaced"
    if (
        population.population_dirty
        or not SourceCurrent.objects.filter(
            snapshot_id=population.source_snapshot_id,
            generation=population.source_generation,
        ).exists()
    ):
        raise FamilyDeliveryHeld("Family test awaits source reconciliation.")
    # The population is clean and current, so ineligibility is not a wait for
    # reconciliation: the Family's real mail would not be sent either.
    if not FamilyCampaign.objects.filter(
        pk=message.family_id,
        campaign=campaign,
        source_generation=population.source_generation,
        active=True,
        portal_eligible=True,
        email_eligible=True,
        email_deliverable=True,
    ).exists():
        return "family_ineligible"
    if (
        OutboxMessage.objects.filter(
            family_id=message.family_id,
            campaign=campaign,
            mode=message.mode,
            state__in=("submitting", "delivery_unknown"),
        )
        .exclude(pk=message.pk)
        .exists()
    ):
        raise FamilyDeliveryHeld("Family test awaits an unresolved provider outcome.")
    if message.not_before > database_now():
        raise FamilyDeliveryHeld("Family test retry is not due.")
    return None
