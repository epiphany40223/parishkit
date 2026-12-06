"""Synthetic key material over the real installer/campaign and credential schema."""

from dataclasses import dataclass
from uuid import uuid4, uuid5

from django.contrib.sessions.backends.db import SessionStore
from django.db import transaction

from parishkit.stewardship.accounts.cryptography import (
    CodeMacKeyring,
    GeneralKeyring,
    Key,
    TokenPrivateKeyring,
)
from parishkit.stewardship.accounts.family_authentication import _mint_session
from parishkit.stewardship.campaigns.credential_keys import initialize_key_inventories
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyAccessToken,
    FamilyAccessTokenGeneration,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.family_identity import (
    FamilyStatus,
    code_context,
    reconcile_families,
)
from parishkit.stewardship.campaigns.link_tokens import (
    draft_links_due,
    make_draft_links,
    token_context,
)
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.outbox_validation import SealedSubstitutions

from .campaign_builders import draft_campaign


@dataclass(frozen=True)
class TestKeys:
    """Test-only service bundle; web production never gets the private component."""

    __test__ = False
    general: GeneralKeyring
    mac: CodeMacKeyring
    private: TokenPrivateKeyring

    @property
    def public(self):
        return self.private.public()


def key_ring():
    """The unrelated deterministic test keys, without recording them anywhere.

    Every call gives equal keys, so a fixture restored from a database
    snapshot (#2742) gets the ring its build installed.
    """
    return TestKeys(
        GeneralKeyring([Key("g1", "active", b"g" * 32)]),
        CodeMacKeyring([Key("m1", "active", b"m" * 32)]),
        TokenPrivateKeyring([Key("t1", "active", b"t" * 32)]),
    )


def keys():
    """Initialize key-coherence records with unrelated deterministic test keys."""
    result = key_ring()
    initialize_key_inventories(result.general, result.mac, result.public)
    return result


def admitted_population(campaign):
    """Storage integration test only; real source-promotion admission is DAT-03."""
    assert campaign.state in {"draft", "scheduled", "active"}
    return True


def populate(campaign, ring, statuses=None, *, generation=1, actor_id=None):
    """Outer atomic transaction mirrors the future immutable snapshot promotion."""
    statuses = (
        [FamilyStatus(1, True, True, True, True)] if statuses is None else statuses
    )
    with transaction.atomic():
        return reconcile_families(
            campaign_id=campaign.pk,
            source_snapshot_id=uuid5(campaign.pk, str(generation)),
            source_generation=generation,
            statuses=statuses,
            general=ring.general,
            mac=ring.mac,
            public=ring.public,
            admit=admitted_population,
            actor_id=actor_id,
        )


def rehearse(campaign, ring=None, actor_id=None):
    """Open the campaign's Testing rehearsal, or return the open one.

    The scheduler does this in the application; a rehearsal scopes only
    Testing data, so no credential comes with it (#205). With ``ring``, the
    draft also gets the links a source promotion makes, if it has none:
    ``populate`` does not hold the promotion's locks, so it makes none.
    """
    with work_transaction():
        if ring is not None and draft_links_due(campaign):
            make_draft_links(campaign, public=ring.public, correlation_id=uuid4())
            campaign.refresh_from_db()
        scope = CampaignCredentialState.objects.select_for_update().get(
            campaign=campaign
        )
        if scope.rehearsal_epoch_id is None:
            scope.rehearsal_epoch = RehearsalEpoch.objects.create(
                campaign=campaign, actor_id=actor_id
            )
            scope.version += 1
            scope.save(update_fields=("rehearsal_epoch", "version"))
        return scope.rehearsal_epoch


def sealed_for(campaign, ciphertext):
    """Wrap test substitutions as sealed from the campaign's active links."""
    generation = FamilyAccessTokenGeneration.objects.get(
        pk=Campaign.objects.get(pk=campaign.pk).active_token_generation_id
    )
    return SealedSubstitutions(ciphertext, generation.pk, generation.credential_epoch)


def family_code(ring, family):
    """Return the one code a Family signs in with, in Testing and Production."""
    return ring.general.decrypt(
        family.code_ciphertext, context=code_context(family.pk)
    ).decode()


def family_link(ring, family):
    """Return the token of the Family's one link."""
    link = FamilyAccessToken.objects.get(
        family=family, generation_id=family.campaign.active_token_generation_id
    )
    return ring.private.decrypt(
        link.ciphertext, context=token_context(link.pk)
    ).decode()


def sign_in_testing(ring, family):
    """Sign a Family in to Testing with its link; returns the session's id.

    The caller sets a campaign clock within the campaign's dates.
    """
    store = SessionStore()
    store.save()
    with transaction.atomic():
        identifier = _mint_session(
            store.session_key, family.pk, token=family_link(ring, family)
        )
    assert identifier is not None
    return identifier


def without_draft_links(campaign):
    """Put a Testing draft back as it was before #205: no link, no generation.

    Only a superuser could. The draft's Families, codes, rehearsal and
    Testing data stay, as a campaign rehearsed before the upgrade has them.
    """
    from .auth_builders import unguarded

    with unguarded():
        Campaign.objects.filter(pk=campaign.pk).update(active_token_generation_id=None)
        FamilyAccessToken.objects.filter(campaign=campaign)._raw_delete("default")
        FamilyAccessTokenGeneration.objects.filter(campaign=campaign)._raw_delete(
            "default"
        )
    campaign.refresh_from_db()


def family_campaign(tmp_path, *, count=1):
    """Create stable campaign identities through their actual bulk allocator."""
    store, campaign, actor = draft_campaign(tmp_path)
    ring = keys()
    populate(
        campaign,
        ring,
        [FamilyStatus(n + 1, True, True, True, True) for n in range(count)],
    )
    return store, campaign, actor, ring
