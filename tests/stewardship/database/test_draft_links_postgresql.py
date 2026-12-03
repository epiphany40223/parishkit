"""The Testing draft's Family links: source promotion's link step (#205 PR 1).

Real source promotions on the general worker's login make the links, through
``stewardship_draft_links_v1``, and later promotions extend the same set. A
draft already rehearsed before the upgrade, with rehearsal credentials and
Testing submissions, gets its links from its next promotion and loses
nothing. The definer refuses every other caller, state and input, and the
campaign's pointer cannot be set any other way. Frozen file 0212 refuses to
run while a go-live is open or the draft has an unfinished link preparation,
and its closing DO block refuses each definition it replaces. Going live and
Cancel go-live on the same links are in test_confirmation_readiness and
test_withdrawal.
"""

import re
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from parishkit.stewardship.accounts.cryptography import (
    Key,
    TokenPrivateKeyring,
)
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_keys import inventory_digest
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    DeploymentCredentialState,
    FamilyAccessToken,
    FamilyAccessTokenGeneration,
    FamilyCampaign,
    RehearsalCredential,
)
from parishkit.stewardship.campaigns.link_tokens import (
    covers_population,
    make_draft_links,
    new_token,
    token_context,
    token_digest,
)
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.source.models import SourceCurrent, SourceMutationLease

from ..test_source_corpus import source
from .auth_builders import unguarded
from .credential_builders import without_draft_links
from .test_background_grants_postgresql import task_login
from .test_cleanup_tasks_postgresql import queued
from .test_response_submission_postgresql import form_and_answers, submit
from .test_source_families_postgresql import prepare, promote, setup

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).parents[3]
    / "src/parishkit/stewardship/schema/migrations/0212_draft_links.sql"
)
DEFINER = (
    "public.stewardship_draft_links_v1(uuid,text,text,uuid[],uuid[],text[],text[],uuid)"
)


@pytest.fixture
def draft(tmp_path):
    """A Testing draft with a population and no links, and its key rings."""
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)
    campaign, ring = setup(tmp_path)
    snapshot, claim = prepare()
    promote(snapshot, claim, campaign, ring)
    without_draft_links(campaign)
    return campaign, ring


def stored_links(campaign):
    """Every link row of ``campaign``, whole, to prove none changed."""
    return set(
        FamilyAccessToken.objects.filter(campaign=campaign).values_list(
            "pk", "generation_id", "family_id", "digest", "ciphertext", "version"
        )
    )


def stored_codes(campaign):
    """Every Family's stored code, to prove none changed."""
    return set(
        FamilyCampaign.objects.filter(campaign=campaign).values_list(
            "pk", "code_ciphertext"
        )
    )


def proposed(campaign, ring, **changes):
    """The definer's arguments for every Portal-eligible Family, then changed."""
    families = list(
        FamilyCampaign.objects.filter(
            campaign=campaign, portal_eligible=True
        ).values_list("pk", flat=True)
    )
    identifiers = [uuid4() for _ in families]
    values = [new_token() for _ in families]
    return {
        "campaign": campaign.pk,
        "key": ring.public.active.id,
        "key_digest": inventory_digest(ring.public),
        "ids": identifiers,
        "families": families,
        "ciphertexts": [
            ring.public.encrypt(value.encode("ascii"), context=token_context(pk))
            for pk, value in zip(identifiers, values, strict=True)
        ],
        "digests": [token_digest(value, campaign.pk) for value in values],
        "correlation": uuid4(),
    } | changes


def call(arguments):
    """Call the definer as it stands, on this connection."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_draft_links_v1(%s,%s,%s,%s::uuid[],"
            "%s::uuid[],%s::text[],%s::text[],%s)",
            list(arguments.values()),
        )
        return cursor.fetchone()[0]


def lock(key, *, shared=False):
    """Take one advisory lock of the promotion's order on this transaction."""
    suffix = "_shared" if shared else ""
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT pg_advisory_xact_lock{suffix}(%s,1)", [key])


def refused(arguments, *, state="23514", match=None):
    """The definer refuses ``arguments`` under the promotion's own locks."""
    with (
        pytest.raises(DatabaseError, match=match) as failure,
        work_transaction(),
    ):
        lock(736226, shared=True)
        call(arguments)
    assert failure.value.__cause__.sqlstate == state
    assert not FamilyAccessTokenGeneration.objects.filter(
        campaign_id=arguments["campaign"], state="active"
    ).exists()


def test_the_first_promotion_makes_every_link_and_later_ones_extend_the_set(tmp_path):
    """One active generation, a link per Portal-eligible Family, never remade.

    A second promotion that brings another eligible Family adds its link to
    the same generation; every earlier link and code is kept exactly.
    """
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)
    campaign, ring = setup(tmp_path)
    snapshot, claim = prepare()
    promote(snapshot, claim, campaign, ring)
    campaign.refresh_from_db()
    generation = FamilyAccessTokenGeneration.objects.get()
    assert campaign.active_token_generation_id == generation.pk
    assert campaign.state == "draft" and generation.state == "active"
    assert SystemConfiguration.objects.get().mode == "testing"
    eligible = FamilyCampaign.objects.filter(campaign=campaign, portal_eligible=True)
    assert generation.coverage_count == eligible.count() > 0
    assert set(FamilyAccessToken.objects.values_list("family_id", flat=True)) == set(
        eligible.values_list("pk", flat=True)
    )
    link = FamilyAccessToken.objects.first()
    value = ring.private.decrypt(link.ciphertext, context=token_context(link.pk))
    assert token_digest(value.decode("ascii"), campaign.pk) == link.digest
    event = AuditEvent.objects.get(event_type="family_tokens_ready")
    assert event.subject_id == generation.pk
    assert covers_population(campaign)
    links, codes = stored_links(campaign), stored_codes(campaign)

    data = source()
    data.families[9] = data.families[1] | {"familyDUID": 9}
    data.members[90] = data.members[next(iter(data.members))] | {
        "memberDUID": 90,
        "familyDUID": 9,
    }
    snapshot, claim = prepare(data)
    promote(snapshot, claim, campaign, ring)
    campaign.refresh_from_db()
    assert campaign.active_token_generation_id == generation.pk
    assert FamilyAccessTokenGeneration.objects.count() == 1
    added = FamilyCampaign.objects.get(campaign=campaign, family_duid=9)
    assert added.portal_eligible
    assert links < stored_links(campaign)
    assert {row[2] for row in stored_links(campaign) - links} == {added.pk}
    assert codes < stored_codes(campaign)
    assert covers_population(campaign)
    assert AuditEvent.objects.filter(event_type="family_tokens_ready").count() == 1


def test_a_draft_rehearsed_before_the_upgrade_gets_its_links(response_service):
    """The second parish's case: rehearsal credentials and a Testing answer.

    The draft has no link until its next source promotion after the
    upgrade, which makes one for every eligible Family and changes no code,
    rehearsal credential or Testing submission. The migration's own refusals
    do not mind Testing data.
    """
    harness = response_service
    form, answers = form_and_answers(harness)
    submit(harness, form, answers)
    without_draft_links(harness.campaign)
    codes = stored_codes(harness.campaign)
    rehearsal = set(
        RehearsalCredential.objects.values_list("pk", "code_ciphertext", "token_digest")
    )
    assert rehearsal and Submission.objects.filter(mode="test").count() == 1
    assert not covers_population(harness.campaign)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(refusals())
    from .response_builders import response_source

    snapshot, claim = prepare(response_source())
    promote(snapshot, claim, harness.campaign, harness.rings)
    harness.campaign.refresh_from_db()
    assert covers_population(harness.campaign)
    assert FamilyAccessToken.objects.filter(
        generation_id=harness.campaign.active_token_generation_id
    ).exists()
    assert stored_codes(harness.campaign) == codes
    assert (
        set(
            RehearsalCredential.objects.values_list(
                "pk", "code_ciphertext", "token_digest"
            )
        )
        == rehearsal
    )
    assert Submission.objects.filter(mode="test").count() == 1


def test_the_worker_login_makes_the_links_and_no_other_login_may(draft):
    """The general worker calls the definer; web and the scheduler cannot."""
    campaign, ring = draft
    for service in (ServiceRole.WEB, ServiceRole.SCHEDULER):
        with (
            pytest.raises(DatabaseError) as failure,
            task_login(service),
            work_transaction(),
        ):
            call(proposed(campaign, ring))
        assert failure.value.__cause__.sqlstate == "42501", service
    with task_login(ServiceRole.WORKER), work_transaction():
        generation = make_draft_links(
            campaign, public=ring.public, correlation_id=uuid4()
        )
    campaign.refresh_from_db()
    assert campaign.active_token_generation_id == generation
    assert covers_population(campaign)
    # The worker holds no direct write on any of it.
    for statement in (
        "UPDATE stewardship_campaign SET active_token_generation_id=NULL",
        "UPDATE stewardship_family_token SET version=version+1",
    ):
        with (
            pytest.raises(DatabaseError),
            task_login(ServiceRole.WORKER),
            work_transaction(),
            connection.cursor() as cursor,
        ):
            cursor.execute(statement)


def test_the_definer_requires_the_promotions_locks(draft):
    """Neither lock, or only one of the two, is refused with nothing made."""
    campaign, ring = draft
    arguments = proposed(campaign, ring)
    for held in ((), (736220,), (736226,)):
        with (
            pytest.raises(DatabaseError, match="lock order") as failure,
            transaction.atomic(),
        ):
            for key in held:
                lock(key, shared=key == 736226)
            call(arguments)
        assert failure.value.__cause__.sqlstate == "42501", held
    assert not FamilyAccessTokenGeneration.objects.exists()


def unfinished(campaign, ring, state):
    """A retired go-live preparation's generation in ``state``, not saved."""
    population = CampaignCredentialState.objects.get(campaign=campaign)
    deployment = DeploymentCredentialState.objects.get()
    return FamilyAccessTokenGeneration(
        operation_id=uuid4(),
        credential_epoch=deployment.family_link_epoch,
        restore_id=deployment.restore_id,
        preparation_revision=1,
        source_snapshot_id=population.source_snapshot_id,
        source_generation=population.source_generation,
        key_id=ring.public.active.id,
        key_inventory_digest=inventory_digest(ring.public),
        coverage_digest=population.eligibility_digest,
        coverage_count=population.eligible_count,
        campaign=campaign,
        configuration_id=campaign.active_configuration_id,
        state=state,
        completed_at=timezone.now() if state == "ready" else None,
    )


def test_the_definer_refuses_every_other_state(draft):
    """Only the clean, current Testing draft without links, on current keys.

    Each state is a superuser's, set outside the guards and put back.
    """
    campaign, ring = draft
    arguments = proposed(campaign, ring)

    def changed(model, **values):
        """Set ``values`` on the one row of ``model``; return the old ones."""
        with unguarded():
            rows = model.objects.all()
            (before,) = rows.values(*values)
            rows.update(**values)
        return before

    for model, values in (
        (SystemConfiguration, {"mode": "production"}),
        (SystemConfiguration, {"current_campaign": None}),
        (Campaign, {"state": "closed"}),
        (CampaignCredentialState, {"population_dirty": True}),
        (CampaignCredentialState, {"source_generation": 0}),
    ):
        before = changed(model, **values)
        refused(arguments, match="current Testing draft")
        changed(model, **before)
    refused(arguments | {"campaign": uuid4()}, match="current Testing draft")
    refused(arguments | {"key_digest": "0" * 64}, match="current Testing draft")
    # A retired preparation's generation, still building or ready, is too.
    for state in ("building", "ready"):
        with unguarded():
            FamilyAccessTokenGeneration.objects.bulk_create(
                [unfinished(campaign, ring, state)]
            )
        refused(arguments, match="current Testing draft")
        with unguarded():
            FamilyAccessTokenGeneration.objects.all()._raw_delete("default")
    # So is a draft that already has its links.
    with work_transaction():
        make_draft_links(campaign, public=ring.public, correlation_id=uuid4())
    links = stored_links(campaign)
    with (
        pytest.raises(DatabaseError, match="current Testing draft"),
        work_transaction(),
    ):
        lock(736226, shared=True)
        call(proposed(campaign, ring))
    assert stored_links(campaign) == links


def test_the_definer_refuses_links_it_cannot_prove(draft):
    """One sealed link under this key, with its digest, per eligible Family."""
    campaign, ring = draft
    arguments = proposed(campaign, ring)
    other = TokenPrivateKeyring([Key("t2", "active", b"u" * 32)]).public()
    foreign = [other.encrypt(b"x", context=token_context(arguments["ids"][0]))]
    sealed = "sealed with the current token key"
    refused(arguments | {"digests": ["A" * 64]}, match=sealed)
    refused(arguments | {"digests": ["a" * 63]}, match=sealed)
    refused(arguments | {"digests": [None]}, match=sealed)
    refused(arguments | {"ciphertexts": ["plain"]}, match=sealed)
    refused(arguments | {"ciphertexts": [None]}, match=sealed)
    refused(arguments | {"ciphertexts": foreign}, match=sealed)
    refused(arguments | {"key": "t2"}, match=sealed)
    refused(
        arguments | {"ids": [], "families": [], "ciphertexts": [], "digests": []},
        match=sealed,
    )
    refused(arguments | {"families": []}, match=sealed)
    # A Family of the draft that is not Portal-eligible, or no Family at all.
    outside = FamilyCampaign.objects.filter(
        campaign=campaign, portal_eligible=False
    ).first()
    for family in (outside.pk, uuid4()):
        with pytest.raises(DatabaseError), work_transaction():
            lock(736226, shared=True)
            call(arguments | {"families": [family]})
    assert not FamilyAccessTokenGeneration.objects.exists()


def test_a_changed_keyring_leaves_the_promotion_and_makes_no_link(draft):
    """The public ring no longer matches the recorded inventory: logged, only
    the links roll back, and the next promotion under the right ring makes
    them."""
    campaign, ring = draft

    class OtherRing:
        """The draft's code rings with another public token ring."""

        general, mac = ring.general, ring.mac
        public = TokenPrivateKeyring([Key("t9", "active", b"z" * 32)]).public()

    snapshot, claim = prepare()
    promoted = promote(snapshot, claim, campaign, OtherRing)
    assert SourceCurrent.objects.get().snapshot_id == promoted.pk
    campaign.refresh_from_db()
    assert campaign.active_token_generation_id is None
    assert not FamilyAccessTokenGeneration.objects.exists()
    snapshot, claim = prepare()
    promote(snapshot, claim, campaign, ring)
    campaign.refresh_from_db()
    assert covers_population(campaign)


def test_no_other_write_sets_or_replaces_the_drafts_links(draft):
    """The campaign's pointer is the definer's alone.

    A plain update, one under another marker, one naming the marker but also
    changing another column, and a replacement or removal of the pointer are
    each refused.
    """
    campaign, ring = draft
    with work_transaction():
        generation = make_draft_links(
            campaign, public=ring.public, correlation_id=uuid4()
        )
    with unguarded():
        Campaign.objects.filter(pk=campaign.pk).update(active_token_generation_id=None)
    for marker, assignment in (
        ("", "active_token_generation_id=%s,version=version+1"),
        (str(uuid4()), "active_token_generation_id=%s,version=version+1"),
        (
            str(generation),
            "active_token_generation_id=%s,version=version+1,ever_active=true",
        ),
    ):
        with (
            pytest.raises(DatabaseError),
            work_transaction(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "SELECT set_config('stewardship.draft_links',%s,true)", [marker]
            )
            cursor.execute(
                f"UPDATE stewardship_campaign SET {assignment} WHERE id=%s",
                [generation, campaign.pk],
            )
    with unguarded():
        Campaign.objects.filter(pk=campaign.pk).update(
            active_token_generation_id=generation
        )
    links = stored_links(campaign)
    for pointer in (None, uuid4()):
        with (
            pytest.raises(DatabaseError),
            work_transaction(),
            connection.cursor() as cursor,
        ):
            cursor.execute(
                "SELECT set_config('stewardship.draft_links',%s,true)",
                [str(pointer or "")],
            )
            cursor.execute(
                "UPDATE stewardship_campaign SET active_token_generation_id=%s,"
                "version=version+1 WHERE id=%s",
                [pointer, campaign.pk],
            )
    assert stored_links(campaign) == links


# ------------------------------------------------------------- the frozen file


def refusals():
    """0212's opening DO block, which refuses to run over a go-live."""
    text = FROZEN.read_text(encoding="utf-8")
    return re.search(r"^DO \$refuse\$.*?^\$refuse\$;$", text, re.M | re.S)[0]


def test_the_migration_refuses_an_open_go_live_or_an_unfinished_preparation(
    response_service,
):
    """Stop the go-live, or finish its link discard, before upgrading."""
    harness = response_service
    block = refusals()
    without_draft_links(harness.campaign)
    status = queued(harness)
    with (
        pytest.raises(DatabaseError, match="needs no go-live in progress"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(block)
    with unguarded():
        ProductionTransitionRequest.objects.filter(pk=status.request_id).update(
            state="cancelled"
        )
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(block)
    row = unfinished(harness.campaign, harness.rings, "building")
    with unguarded():
        FamilyAccessTokenGeneration.objects.bulk_create([row])
    with (
        pytest.raises(DatabaseError, match="needs no Family link preparation left"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(block)


def statement(text, name):
    """``name``'s whole CREATE statement in ``text`` (the last one), or None."""
    found = list(
        re.finditer(
            rf"^CREATE (OR REPLACE )?FUNCTION public\.{name}\(", text, re.MULTILINE
        )
    )
    if not found:
        return None
    start = found[-1].start()
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    end = text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1
    return text[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def earlier(name):
    """``name``'s latest statement in a frozen file before 0212, or None."""
    latest = None
    for path in sorted(FROZEN.parent.glob("*.sql")):
        if path.name < FROZEN.name:
            latest = statement(path.read_text(encoding="utf-8"), name) or latest
    return latest


# The replaced functions no frozen file defined before 0212: their earlier
# bodies are the baseline's, which now carries 0212's. Each is 0212's
# statement with its #205 change undone (the old text is the baseline's).
UNDONE = {
    "stewardship_campaign_runtime_v1": (
        r"\n {12}-- The Testing draft's own links.*?restore_review_required\)\) THEN",
        " THEN",
    ),
    "stewardship_token_issuance_v1": (
        r"\n {10}-- A live campaign in Production, or.*?s\.mode='testing'\)\)",
        "\n          AND c.state IN('scheduled','active') AND s.mode='production'",
    ),
    "stewardship_token_gate_release_v1": (
        r"IF OLD\.state='draft' AND NEW\.state IN \('scheduled','active'\) THEN",
        "IF NEW.active_token_generation_id IS NOT NULL AND"
        " NEW.active_token_generation_id IS DISTINCT FROM"
        " OLD.active_token_generation_id THEN",
    ),
    "stewardship_campaign_transition_effect_v1": (
        r"WHEN NEW\.action='close' THEN NULL",
        "WHEN NEW.action IN ('close','withdraw') THEN NULL",
    ),
    "stewardship_production_confirmation_effect_v1": (
        r"source_snapshot_id=\(SELECT source_snapshot_id FROM"
        r" public\.stewardship_campaign_credentials\s+WHERE"
        r" campaign_id=request\.campaign_id\)",
        "source_snapshot_id=(SELECT source_snapshot_id FROM"
        " public.stewardship_production_tokens WHERE id=NEW.preparation_id)",
    ),
    "stewardship_catchup_allocation_v1": (
        r"d\.source_snapshot_id=p\.source_snapshot_id",
        "d.source_snapshot_id=g.source_snapshot_id",
    ),
}
DEFINERS = {
    "stewardship_token_gate_release_v1",
    "stewardship_token_campaign_effects_v1",
    "stewardship_production_confirmation_guard_v1",
    "stewardship_production_confirmation_effect_v1",
}


def old_definitions(text):
    """Each earlier function body 0212 replaces, as statements to install.

    Each keeps 0212's rights, so only its body differs.
    """
    names = re.findall(r"^CREATE OR REPLACE FUNCTION public\.(\w+)\(", text, re.M)
    assert len(names) == 10
    found = []
    for name in names:
        new, old = statement(text, name), earlier(name)
        if old is None:
            old, count = re.subn(*UNDONE[name], new, count=1, flags=re.DOTALL)
            assert count == 1, name
        assert old != new, name
        rights = "SECURITY DEFINER" if name in DEFINERS else "SECURITY INVOKER"
        found.append(f"{old}\nALTER FUNCTION public.{name}() {rights};")
    return found


def test_0212s_do_block_passes_installed_and_refuses_each_old_definition():
    """0212's closing block passes as installed and refuses each earlier
    body, a definer that lost its rights, its search_path or itself, and the
    old confirmation columns, each in a transaction that rolls back."""
    text = FROZEN.read_text(encoding="utf-8")
    block = text[text.index("DO $check$") :]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(block)
    table = "public.stewardship_production_confirmation"
    undo = old_definitions(text) + [
        f"ALTER FUNCTION {DEFINER} SECURITY INVOKER",
        f"ALTER FUNCTION {DEFINER} SET search_path TO public, pg_catalog",
        f"GRANT EXECUTE ON FUNCTION {DEFINER} TO PUBLIC",
        f"DROP FUNCTION {DEFINER}",
        f"ALTER TABLE {table} ALTER COLUMN preparation_id SET NOT NULL",
        f"ALTER TABLE {table} ADD CONSTRAINT old_shape UNIQUE (generation_id)",
        *(
            f"ALTER FUNCTION public.{name}() SECURITY INVOKER"
            for name in sorted(DEFINERS)
        ),
    ]
    assert len(undo) == 20
    for old in undo:
        with (
            pytest.raises(DatabaseError, match="Migration 0212"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(old)
            cursor.execute(block)
