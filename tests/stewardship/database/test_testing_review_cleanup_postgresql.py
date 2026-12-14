"""Go-live deletes every record a review could make from a Testing answer (#3151).

Slice 2 of #3151: before any review action works on a Testing answer, the
go-live cleanup inventories, protects and deletes what one could make (a
census change's reviews and resolutions, parish-added changes, Ministry
follow-up and roster entries, pledge and Limitations reviews, Additional
information and its history, ParishSoft update plans made in Testing, the
review wizard's runs), and leaves every live row beside them alone.

The review paths still refuse a Testing answer, so each record is built
directly, as only the schema owner could (``unguarded``: the row guards are
off for those statements alone). Every live counterpart hangs off a live
submission of another Family in the same campaign, forged the same way: the
cleanup must tell the two apart by what they hang off, not by campaign.
"""

import json
import re
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.campaigns import cleanup_tasks
from parishkit.stewardship.campaigns.cleanup_catalog import (
    CleanupCategory,
    any_testing_record_left,
    iter_inventory,
)
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.reports.pledge_models import (
    PledgeOpenCheck,
    PledgeRefreshCheck,
    PledgeReview,
)
from parishkit.stewardship.reports.review_run_models import ReviewRun
from parishkit.stewardship.responses.models import (
    AddedMemberLink,
    AdditionalInformationItem,
    AdditionalInformationRevision,
    CensusAddition,
    CensusAdditionResolution,
    LimitationReview,
    ProposalResolution,
    ProposalReview,
    ProposedChange,
    Submission,
)
from parishkit.stewardship.responses.publication_models import (
    PublicationEntity,
    PublicationField,
    PublicationPlan,
)
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryRosterEntry,
    MinistryWorkflowRevision,
    RefreshCheck,
)

from .auth_builders import unguarded
from .cleanup_builders import queued, run
from .test_response_submission_postgresql import form_and_answers, submit

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)

# Each new category's model, as the cleanup names it.
MODELS = {
    CleanupCategory.PROPOSAL_REVIEW: ProposalReview,
    CleanupCategory.PROPOSAL_RESOLUTION: ProposalResolution,
    CleanupCategory.ADDED_MEMBER_LINK: AddedMemberLink,
    CleanupCategory.REFRESH_CHECK: RefreshCheck,
    CleanupCategory.CENSUS_ADDITION: CensusAddition,
    CleanupCategory.CENSUS_ADDITION_RESOLUTION: CensusAdditionResolution,
    CleanupCategory.MINISTRY_REVISION: MinistryWorkflowRevision,
    CleanupCategory.MINISTRY_ROSTER: MinistryRosterEntry,
    CleanupCategory.PLEDGE_REVIEW: PledgeReview,
    CleanupCategory.PLEDGE_REFRESH_CHECK: PledgeRefreshCheck,
    CleanupCategory.PLEDGE_OPEN_CHECK: PledgeOpenCheck,
    CleanupCategory.LIMITATION_REVIEW: LimitationReview,
    CleanupCategory.INFORMATION_ITEM: AdditionalInformationItem,
    CleanupCategory.INFORMATION_REVISION: AdditionalInformationRevision,
    CleanupCategory.PUBLICATION_PLAN: PublicationPlan,
    CleanupCategory.PUBLICATION_ENTITY: PublicationEntity,
    CleanupCategory.PUBLICATION_FIELD: PublicationField,
    CleanupCategory.REVIEW_RUN: ReviewRun,
}


def clone(table, source_id, **changes):
    """Copy one row with new values for ``changes`` and a new id; return the id.

    The caller holds ``unguarded``: this is the schema owner's fixture, not a
    path any login has.
    """
    new = uuid4()
    with connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} SELECT (jsonb_populate_record(NULL::{table}, "
            f"to_jsonb(t) || %s::jsonb)).* FROM {table} t WHERE id=%s",
            [json.dumps({"id": str(new), **changes}, default=str), source_id],
        )
        assert cursor.rowcount == 1
    return new


def live_submission(testing, family):
    """A live submission of ``family`` in the Testing one's campaign, with its
    own live form session and baseline, so nothing of it hangs off a Testing
    record."""
    baseline = testing.baseline
    key = uuid4().hex
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO django_session (session_key,session_data,expire_date) "
            "VALUES (%s,'',now()+interval '1 hour')",
            [key],
        )
    session = clone(
        "stewardship_family_session",
        baseline.family_session_id,
        family_id=family.pk,
        mode="production",
        rehearsal_epoch_id=None,
        session_id=key,
    )
    live_baseline = clone(
        "stewardship_family_form_baseline",
        baseline.pk,
        family_id=family.pk,
        family_session_id=session,
        mode="live",
        rehearsal_epoch_id=None,
        prior_submission_id=None,
    )
    return Submission.objects.get(
        pk=clone(
            "stewardship_submission",
            testing.pk,
            family_id=family.pk,
            baseline_id=live_baseline,
            mode="live",
            rehearsal_epoch_id=None,
            prior_submission_id=None,
            campaign_sequence=1000 + testing.campaign_sequence,
        )
    )


def review_records(submission, proposal, *, snapshot, testing):
    """One record of every review category hanging off ``submission`` (and
    ``proposal``, one of its census changes); return {category: {ids}}.

    A Ministry request is added in the place of another, so the cleanup's
    order for that self-reference is exercised too.
    """
    actor = uuid4()
    family = submission.family
    made = {}

    def keep(category, row):
        made.setdefault(category, set()).add(row.pk)
        return row

    ministry = MinistryRequest.objects.create(
        submission=submission,
        entity_kind="member",
        entity_key="3",
        ministry_duid=901,
        action="join",
    )
    added = MinistryRequest.objects.create(
        submission=submission,
        entity_kind="member",
        entity_key="3",
        ministry_duid=902,
        action="join",
        parish_added=True,
        added_in_place_of=ministry,
    )
    made[CleanupCategory.MINISTRY] = {ministry.pk, added.pk}
    keep(
        CleanupCategory.PROPOSAL_REVIEW,
        ProposalReview.objects.create(
            proposal=proposal,
            expected_version=1,
            request_key=uuid4(),
            decision="ignored",
            actor_id=actor,
        ),
    )
    keep(
        CleanupCategory.PROPOSAL_RESOLUTION,
        ProposalResolution.objects.create(
            proposal=proposal,
            expected_version=2,
            request_key=uuid4(),
            action="ignored",
            actor_id=actor,
        ),
    )
    keep(
        CleanupCategory.ADDED_MEMBER_LINK,
        AddedMemberLink.objects.create(
            family=family,
            proposed_key=str(uuid4()),
            member_key="77",
            proposal=proposal,
            snapshot_id=snapshot.pk,
        ),
    )
    for target in ({"proposal": proposal}, {"request": ministry}):
        keep(
            CleanupCategory.REFRESH_CHECK,
            RefreshCheck.objects.create(
                snapshot_id=snapshot.pk,
                full_refresh=True,
                item_version=1,
                outcome="unchanged",
                **target,
            ),
        )
    addition = keep(
        CleanupCategory.CENSUS_ADDITION,
        CensusAddition.objects.create(
            family=family,
            entity_kind="member",
            entity_key="3",
            field="nickname",
            value="Added",
            request_key=uuid4(),
            in_place_of=proposal,
            actor_id=actor,
        ),
    )
    keep(
        CleanupCategory.CENSUS_ADDITION_RESOLUTION,
        CensusAdditionResolution.objects.create(
            addition=addition,
            sequence=1,
            action="entered",
            request_key=uuid4(),
            actor_id=actor,
        ),
    )
    keep(
        CleanupCategory.MINISTRY_REVISION,
        MinistryWorkflowRevision.objects.create(
            request=ministry,
            expected_version=1,
            request_key=uuid4(),
            state="in_progress",
            actor_id=actor,
        ),
    )
    keep(
        CleanupCategory.MINISTRY_ROSTER,
        MinistryRosterEntry.objects.create(
            request=ministry,
            sequence=1,
            entered=True,
            request_key=uuid4(),
            actor_id=actor,
        ),
    )
    pledge = keep(
        CleanupCategory.PLEDGE_REVIEW,
        PledgeReview.objects.create(
            family=family,
            submission=submission,
            sequence=1,
            request_key=uuid4(),
            action="accept",
            decision="accepted",
            entered=False,
            answer={},
            marked_pledge_known=False,
            actor_id=actor,
        ),
    )
    keep(
        CleanupCategory.PLEDGE_REFRESH_CHECK,
        PledgeRefreshCheck.objects.create(
            snapshot_id=snapshot.pk,
            full_refresh=True,
            review=pledge,
            item_version=1,
            outcome="unchanged",
            observed=Decimal("0"),
        ),
    )
    keep(
        CleanupCategory.PLEDGE_OPEN_CHECK,
        PledgeOpenCheck.objects.create(
            snapshot_id=snapshot.pk,
            full_refresh=True,
            family=family,
            submission=submission,
            item_version=1,
            outcome="unchanged",
            observed=Decimal("0"),
        ),
    )
    keep(
        CleanupCategory.LIMITATION_REVIEW,
        LimitationReview.objects.create(
            family=family,
            submission=submission,
            kind="family",
            expected_version=1,
            request_key=uuid4(),
            decision="accepted",
            actor_id=actor,
        ),
    )
    item = keep(
        CleanupCategory.INFORMATION_ITEM,
        AdditionalInformationItem.objects.create(
            submission=submission, text="Please call us."
        ),
    )
    keep(
        CleanupCategory.INFORMATION_REVISION,
        AdditionalInformationRevision.objects.create(
            item=item,
            expected_version=1,
            request_key=uuid4(),
            follow_up_needed=True,
            followed_up=False,
            actor_id=actor,
        ),
    )
    plan = keep(
        CleanupCategory.PUBLICATION_PLAN,
        PublicationPlan.objects.create(
            campaign=submission.campaign,
            source_snapshot=snapshot,
            organization_id=1,
            testing=testing,
            request_key=uuid4(),
            actor_id=actor,
        ),
    )
    entity = keep(
        CleanupCategory.PUBLICATION_ENTITY,
        PublicationEntity.objects.create(
            plan=plan, entity_kind="member", entity_key="3", blocked=False
        ),
    )
    keep(
        CleanupCategory.PUBLICATION_FIELD,
        PublicationField.objects.create(
            entity=entity,
            proposal=proposal,
            proposal_version=1,
            field=proposal.field,
            outcome="write",
        ),
    )
    return made


@pytest.fixture
def both(response_service):
    """A Testing submission and a live one beside it, each with every review
    record; returns (harness, {category: Testing ids}, {category: live ids}).

    A review wizard run belongs to its campaign, a Testing draft here, which
    has no live answer to start one on, so it has no live counterpart.
    """
    harness = response_service
    form, answers = form_and_answers(harness)
    answers["members"]["3"]["first_name"] = "Disposable test answer"
    testing = submit(harness, form, answers).submission
    proposal = ProposedChange.objects.filter(submission=testing).first()
    assert proposal is not None
    other = (
        FamilyCampaign.objects.filter(campaign=harness.campaign)
        .exclude(pk=testing.family_id)
        .order_by("family_duid")
        .first()
    )
    with unguarded():
        live = live_submission(testing, other)
        live_proposal = ProposedChange.objects.get(
            pk=clone(
                "stewardship_proposed_change",
                proposal.pk,
                submission_id=live.pk,
                superseded_by_id=None,
            )
        )
        made = review_records(
            testing, proposal, snapshot=harness.snapshot, testing=True
        )
        kept = review_records(
            live, live_proposal, snapshot=harness.snapshot, testing=False
        )
        user = PortalUser.objects.order_by("pk").values_list("pk", flat=True).first()
        run_row = ReviewRun.objects.create(
            user_id=user or uuid4(),
            campaign=harness.campaign,
            stream="census",
            sort="name",
            subjects=[{"family": str(testing.family_id), "items": [str(proposal.pk)]}],
        )
        made[CleanupCategory.REVIEW_RUN] = {run_row.pk}
    kept[CleanupCategory.SUBMISSION] = {live.pk}
    kept[CleanupCategory.PROPOSAL] = {live_proposal.pk}
    return harness, made, kept


def selected(campaign_id):
    """The Python inventory and the SQL one, as {category: {ids}} each."""
    with work_transaction():
        python = {}
        for target in iter_inventory(campaign_id):
            python.setdefault(target.category.value, set()).add(target.identifier)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT category,target_id FROM stewardship_cleanup_inventory_v1(%s)",
                [campaign_id],
            )
            database = {}
            for category, identifier in cursor.fetchall():
                database.setdefault(category, set()).add(identifier)
    return python, database


def test_every_testing_review_record_is_selected_and_no_live_one(both):
    """Python and SQL select the same rows: every Testing review record, and
    none of the live ones hanging off a live submission in the same campaign."""
    harness, made, kept = both
    python, database = selected(harness.campaign.pk)
    assert python == database
    for category, identifiers in made.items():
        assert identifiers <= python[category.value], category
    for category, identifiers in kept.items():
        assert not identifiers & python.get(category.value, set()), category


@pytest.mark.parametrize("maximum", [500, 2])
def test_go_live_deletes_testing_review_records_and_keeps_live_ones(
    both, monkeypatch, maximum
):
    """The real cleanup worker deletes every Testing review record in an
    order its foreign keys and guards admit, and every live row stays.

    The worker's own batch holds every row here, and the foreign keys are
    checked only at its end; batches of 2 commit between the records.
    ``test_a_record_waits_for_each_record_made_from_it`` takes each wait alone.
    """
    harness, made, kept = both
    batch = cleanup_tasks.apply_checkpoint
    monkeypatch.setattr(
        cleanup_tasks,
        "apply_checkpoint",
        lambda request_id, claim: batch(request_id, claim, maximum=maximum),
    )
    status = queued(harness)
    assert run(status)
    for category, identifiers in made.items():
        model = MODELS.get(category, MinistryRequest)
        assert not model.objects.filter(pk__in=identifiers).exists(), category
    models = {
        **MODELS,
        CleanupCategory.MINISTRY: MinistryRequest,
        CleanupCategory.SUBMISSION: Submission,
        CleanupCategory.PROPOSAL: ProposedChange,
    }
    for category, identifiers in kept.items():
        assert models[category].objects.filter(pk__in=identifiers).count() == len(
            identifiers
        ), category
    with work_transaction():
        assert not any_testing_record_left(harness.campaign.pk)


# What a foreign key makes each record wait for, besides the waits the cleanup
# already had (a newer submission, a replaced change). The plan's confirmation
# and its entities' outcomes are missing: SQL refuses both for a Testing plan.
WAITS = {
    "census_additions": {"census_addition_resolution.addition_id"},
    "information_items": {
        "additional_information.replacement_id",
        "information_revision.item_id",
    },
    "ministry_requests": {
        "ministry_request.added_in_place_of_id",
        "ministry_revision.request_id",
        "ministry_roster_entry.request_id",
        "refresh_check.request_id",
    },
    "pledge_reviews": {"pledge_refresh_check.review_id"},
    "proposals": {
        "added_member_link.proposal_id",
        "census_addition.in_place_of_id",
        "proposal_resolution.proposal_id",
        "proposal_review.proposal_id",
        "publication_field.proposal_id",
        "refresh_check.proposal_id",
    },
    "publication_entities": {"publication_field.entity_id"},
    "publication_plans": {"publication_entity.plan_id"},
    "submissions": {
        "additional_information.submission_id",
        "limitation_review.submission_id",
        "ministry_request.submission_id",
        "pledge_open_check.submission_id",
        "pledge_review.submission_id",
        "proposed_change.submission_id",
        "submission_receipt.submission_id",
    },
}


def references(cursor, table, identifier):
    """Every (table, column) whose foreign key names this row of ``table``."""
    cursor.execute(
        "SELECT c.conrelid::regclass::text, a.attname FROM pg_constraint c "
        "JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=c.conkey[1] "
        "WHERE c.contype='f' AND c.confrelid=%s::regclass ORDER BY 1, 2",
        [table],
    )
    found = []
    for child, column in cursor.fetchall():
        cursor.execute(f"SELECT 1 FROM {child} WHERE {column}=%s LIMIT 1", [identifier])
        if cursor.fetchone():
            found.append((child, column))
    return found


def test_a_record_waits_for_each_record_made_from_it(both):
    """A batch never takes a record while one made from it is left.

    The fixture's records carry every kind at once, so one wait hides
    another, and the manifest's order hides some too. Here each reference is
    left alone in turn (rolled back): the record is not in the batch until
    that last one is gone.
    """
    harness, made, kept = both
    (item,) = made[CleanupCategory.INFORMATION_ITEM]
    with unguarded():
        # No fixture item has a replacement; any row naming the item will do.
        AdditionalInformationItem.objects.filter(
            pk__in=kept[CleanupCategory.INFORMATION_ITEM]
        ).update(disposition="superseded", replacement_id=item)
    request = queued(harness).request_id

    def batched(cursor, category, identifier):
        """Whether a batch that reads the whole manifest takes this record."""
        cursor.execute(
            "SELECT count(*) FROM stewardship_cleanup_batch_targets_v1(%s,1000) "
            "WHERE category=%s AND target_id=%s",
            [request, category, identifier],
        )
        return cursor.fetchone()[0] == 1

    waited = {}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT category,target_id,stewardship_cleanup_relation_v1(category) "
            "FROM stewardship_production_target "
            "WHERE request_id=%s AND category=ANY(%s)",
            [request, list(WAITS)],
        )
        for category, identifier, table in cursor.fetchall():
            found = references(cursor, table, identifier)
            for last in found:
                with transaction.atomic():
                    with unguarded():
                        # A submission's pin and receipt message name it
                        # without a foreign key.
                        for child, column in (
                            *(other for other in found if other != last),
                            ("stewardship_source_pin", "parent_id"),
                            ("stewardship_outbox_message", "semantic_key"),
                        ):
                            cursor.execute(
                                f"DELETE FROM {child} WHERE {column}=%s", [identifier]
                            )
                        assert not batched(cursor, category, identifier), last
                        cursor.execute(
                            f"DELETE FROM {last[0]} WHERE {last[1]}=%s", [identifier]
                        )
                        assert batched(cursor, category, identifier), last
                    transaction.set_rollback(True)
                waited.setdefault(category, set()).add(
                    f"{last[0].removeprefix('stewardship_')}.{last[1]}"
                )
    assert waited == WAITS


def test_only_the_cleanup_worker_deletes_a_review_record(both):
    """Outside the cleanup's own checkpoint, deleting a review record is
    refused with its guard's old words, Testing or live, even under the work
    lock; once inventoried, the protect guard refuses it as well."""
    harness, made, kept = both
    cases = (
        ("stewardship_pledge_review", made, CleanupCategory.PLEDGE_REVIEW, "Pledge"),
        (
            "stewardship_publication_plan",
            kept,
            CleanupCategory.PUBLICATION_PLAN,
            "plans",
        ),
        (
            "stewardship_census_addition",
            made,
            CleanupCategory.CENSUS_ADDITION,
            "Census additions are immutable",
        ),
    )
    for table, rows, category, refusal in cases:
        (identifier,) = rows[category]
        with (
            pytest.raises(IntegrityError, match=refusal),
            work_transaction(),
            connection.cursor() as cursor,
        ):
            cursor.execute(f"DELETE FROM {table} WHERE id=%s", [identifier])
    # Updates are still refused by the guard itself.
    (identifier,) = made[CleanupCategory.LIMITATION_REVIEW]
    with (
        pytest.raises(IntegrityError, match="Limitation reviews are immutable"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "UPDATE stewardship_limitation_review SET note='x' WHERE id=%s",
            [identifier],
        )
    # A review wizard run has no delete guard, but an inventoried one belongs
    # to its cleanup worker.
    queued(harness)
    (identifier,) = made[CleanupCategory.REVIEW_RUN]
    with pytest.raises(IntegrityError, match="belongs to its cleanup worker"):
        ReviewRun.objects.filter(pk=identifier).delete()


@pytest.mark.parametrize("kind", ["plan", "addition"])
def test_a_testing_record_made_after_cleanup_is_left_for_the_final_check(
    response_service, kind
):
    """The final check sees a Testing record the completed cleanup could not:
    an update plan, or a change the parish added, which names only its
    Family and is looked up without reading the other Families."""
    harness = response_service
    status = queued(harness)
    assert run(status)
    with work_transaction():
        assert not any_testing_record_left(harness.campaign.pk)
    with unguarded():
        if kind == "plan":
            PublicationPlan.objects.create(
                campaign=harness.campaign,
                source_snapshot=harness.snapshot,
                organization_id=1,
                testing=True,
                request_key=uuid4(),
                actor_id=uuid4(),
            )
        else:
            CensusAddition.objects.create(
                family=FamilyCampaign.objects.filter(campaign=harness.campaign)[0],
                entity_kind="member",
                entity_key="1",
                field="nickname",
                value="Pat",
                request_key=uuid4(),
                actor_id=uuid4(),
            )
    with work_transaction():
        assert any_testing_record_left(harness.campaign.pk)


def migration_parts():
    """0232's ACL capture and its closing self-check, as two statements."""
    text = (MIGRATIONS / "0232_testing_review_cleanup.sql").read_text(encoding="utf-8")
    acl = re.search(r"^SELECT set_config\(.*?, true\);", text, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    return acl, check


def old_function(name):
    """``name`` as 0215 (the file before 0232 that replaced it) installed it."""
    text = (MIGRATIONS / "0215_testing_credentials.sql").read_text(encoding="utf-8")
    start = text.index(f"CREATE OR REPLACE FUNCTION public.{name}(")
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    return text[start : text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1]


@pytest.mark.parametrize(
    "stale",
    [
        "relation",
        "inventory",
        "order",
        "guard",
        "retention",
        "protect",
    ],
)
def test_migration_0232_self_check_refuses_the_old_definitions(db, stale):
    """0232's DO block passes on the installed schema and refuses each part
    as it was before (0215's functions, a guard that still owns DELETE, a
    missing retention or protect trigger). Each runs in a rolled-back
    transaction, after the file's own ACL capture."""
    acl, check = migration_parts()
    statements = {
        "relation": [old_function("stewardship_cleanup_relation_v1")],
        "inventory": [old_function("stewardship_cleanup_inventory_v1")],
        "order": [old_function("stewardship_cleanup_batch_targets_v1")],
        "guard": [
            "DROP TRIGGER stewardship_pledge_review_guard ON stewardship_pledge_review",
            "CREATE TRIGGER stewardship_pledge_review_guard BEFORE INSERT OR UPDATE "
            "OR DELETE ON stewardship_pledge_review FOR EACH ROW EXECUTE FUNCTION "
            "stewardship_pledge_review_guard_v1()",
        ],
        "retention": [
            "DROP TRIGGER stewardship_publication_field_retention "
            "ON stewardship_publication_field"
        ],
        "protect": [
            "DROP TRIGGER production_cleanup_protect ON stewardship_review_run"
        ],
    }[stale]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(acl)
        cursor.execute(check)
        for statement in statements:
            cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match="Migration 0232"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
