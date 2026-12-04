"""Rehearsal epochs: go-live invalidation, gate release and bounded cleanup."""

import pytest
from django.db.models import F

from parishkit.stewardship.accounts.cryptography import (
    CodeMacKeyring,
    CryptographicError,
    Key,
)
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_keys import add_rotation_key
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyAccessToken,
    FamilyCampaign,
    FamilySession,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.mac_rotation import (
    backfill_mac_batch,
    collision_only,
)
from parishkit.stewardship.campaigns.rehearsals import (
    cleanup_rehearsal,
    invalidate_rehearsal,
    release_rehearsal_gate,
)
from parishkit.stewardship.storage import StorageInvariantError

from .campaign_builders import campaign_clock
from .credential_builders import family_campaign, rehearse, sign_in_testing

pytestmark = pytest.mark.django_db(transaction=True)


def invalidate(campaign):
    """Run the real storage invalidation under the synthetic owning gate admission."""
    return invalidate_rehearsal(campaign_id=campaign.pk, admit=lambda *args: True)


def test_invalid_epoch_pointer_cannot_emit_fictitious_transition(tmp_path):
    """Corrupt/stale durable epoch state fails before clearing its retained pointer."""
    _, campaign, _, _ = family_campaign(tmp_path)
    rehearse(campaign)
    scope = CampaignCredentialState.objects.get(campaign=campaign)
    original = scope.rehearsal_epoch_id, scope.version
    RehearsalEpoch.objects.filter(pk=scope.rehearsal_epoch_id).update(
        state="invalidated", invalidated_at=database_now(), version=F("version") + 1
    )
    with pytest.raises(StorageInvariantError, match="not active"):
        invalidate(campaign)
    scope.refresh_from_db()
    assert (scope.rehearsal_epoch_id, scope.version) == original
    assert not AuditEvent.objects.filter(event_type="rehearsal_invalidated").exists()


def test_invalidation_precedes_bounded_cleanup_and_keeps_every_code_and_link(tmp_path):
    """Cleanup deletes Testing sessions; no code or link changes, ever (#205)."""
    _, campaign, _, ring = family_campaign(tmp_path, count=3)
    epoch = rehearse(campaign, ring).pk
    links = list(FamilyAccessToken.objects.order_by("pk").values())
    codes = list(FamilyCampaign.objects.order_by("pk").values_list("code_ciphertext"))
    assert len(links) == 3
    with campaign_clock(campaign.active_configuration.starts_at):
        for family in FamilyCampaign.objects.all():
            sign_in_testing(ring, family)
    with pytest.raises(StorageInvariantError, match="active"):
        cleanup_rehearsal(epoch)
    assert invalidate(campaign) == epoch
    assert cleanup_rehearsal(epoch, batch_size=2) >= 2
    while cleanup_rehearsal(epoch, batch_size=2):
        pass
    assert not FamilySession.objects.exists()
    release_rehearsal_gate(campaign_id=campaign.pk, admit=lambda *args: True)
    assert rehearse(campaign, ring).pk != epoch
    # The next rehearsal has the same links and codes.
    with campaign_clock(campaign.active_configuration.starts_at):
        sign_in_testing(ring, FamilyCampaign.objects.first())
    assert list(FamilyAccessToken.objects.order_by("pk").values()) == links
    assert (
        list(FamilyCampaign.objects.order_by("pk").values_list("code_ciphertext"))
        == codes
    )


def test_a_mac_key_is_demoted_only_after_every_code_has_the_new_one(tmp_path):
    """Sign-in lookups survive a MAC rotation; demotion waits for the backfill."""
    _, campaign, _, ring = family_campaign(tmp_path)
    rotating = CodeMacKeyring(
        [Key("m1", "lookup-only", b"m" * 32), Key("m2", "active", b"n" * 32)]
    )
    add_rotation_key(ring.mac, rotating)
    demoted = CodeMacKeyring(
        [Key("m1", "collision-only", b"m" * 32), Key("m2", "active", b"n" * 32)]
    )
    with pytest.raises(CryptographicError, match="incomplete"):
        collision_only(rotating, demoted, admit=lambda: True)
    for expected in (1, 0):
        assert (
            backfill_mac_batch(
                campaign_id=campaign.pk,
                general=ring.general,
                mac=rotating,
                admit=lambda: True,
            )
            == expected
        )
    collision_only(rotating, demoted, admit=lambda: True)
