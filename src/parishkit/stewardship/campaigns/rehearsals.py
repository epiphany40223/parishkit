"""Rehearsal epochs: go-live invalidation, gate release and bounded cleanup.

A rehearsal scopes only Testing data (sessions, submissions, occurrences and
so on); Testing uses each Family's real code and link (#205).
"""

from django.contrib.sessions.models import Session
from django.db.models import F

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.storage import StorageInvariantError

from .credential_models import CampaignCredentialState, FamilySession, RehearsalEpoch
from .models import Campaign
from .runtime import _now
from .work_locks import lock_campaign_exports, work_transaction


def invalidate_rehearsal(*, campaign_id, admit):
    """Go-live admission clears authority before any asynchronous cleanup starts."""
    with work_transaction():
        # Closing the go-live gate stops this campaign's export admission.
        lock_campaign_exports(campaign_id)
        campaign = Campaign.objects.get(pk=campaign_id)
        scope = CampaignCredentialState.objects.select_for_update().get(
            campaign=campaign
        )
        if admit(campaign) is not True:
            raise PermissionError("Rehearsal invalidation is not admitted.")
        epoch_id = scope.rehearsal_epoch_id
        scope.go_live_gate, scope.rehearsal_epoch_id = True, None
        scope.version += 1
        scope.save(update_fields=("go_live_gate", "rehearsal_epoch", "version"))
        if epoch_id:
            changed = RehearsalEpoch.objects.filter(pk=epoch_id, state="active").update(
                state="invalidated", invalidated_at=_now(), version=F("version") + 1
            )
            if changed != 1:
                raise StorageInvariantError(
                    "The current rehearsal epoch is not active."
                )
            AuditEvent.objects.create(
                event_type="rehearsal_invalidated", subject_id=epoch_id
            )
        return epoch_id


def release_rehearsal_gate(*, campaign_id, admit):
    """Cancellation/withdrawal can allow a new epoch, never revive the previous one."""
    with work_transaction():
        campaign = Campaign.objects.get(pk=campaign_id)
        scope = CampaignCredentialState.objects.select_for_update().get(
            campaign=campaign
        )
        if admit(campaign) is not True:
            raise PermissionError("Rehearsal gate release is not admitted.")
        if scope.rehearsal_epoch_id is not None:
            raise StorageInvariantError(
                "An invalidated rehearsal pointer must remain clear."
            )
        if scope.go_live_gate:
            scope.go_live_gate, scope.version = False, scope.version + 1
            scope.save(update_fields=("go_live_gate", "version"))
            AuditEvent.objects.create(
                event_type="rehearsal_gate_released", subject_id=scope.pk
            )


def cleanup_rehearsal(epoch_id, *, batch_size=500):
    """Delete the sensitive detail of an invalidated rehearsal, in batches."""
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Rehearsal cleanup requires a bounded batch size.")
    with work_transaction():
        epoch = RehearsalEpoch.objects.select_for_update().get(pk=epoch_id)
        if (
            epoch.state != "invalidated"
            or CampaignCredentialState.objects.filter(rehearsal_epoch=epoch).exists()
        ):
            raise StorageInvariantError("An active rehearsal cannot be cleaned up.")
        from parishkit.stewardship.responses.cleanup import cleanup_test_responses

        response_count = cleanup_test_responses(epoch_id, batch_size=batch_size)
        sessions = list(
            FamilySession.objects.select_for_update(skip_locked=True)
            .filter(rehearsal_epoch=epoch)
            .order_by("pk")[:batch_size]
        )
        from parishkit.stewardship.accounts.sessions import revoke_family_sessions

        revoke_family_sessions(sessions, now=_now())
        FamilySession.objects.filter(pk__in=[item.pk for item in sessions]).delete()
        Session.objects.filter(pk__in=[item.session_id for item in sessions]).delete()
        return len(sessions) + response_count
