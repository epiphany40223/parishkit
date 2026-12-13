"""Closed Testing inventory selectors; selection alone never authorizes deletion.

Only the Production-cleanup owner may persist these identities alongside its
gate and request. Each later batch must repeat ownership checks against the
recorded selection. No caller supplies table names, filters or retention modes.
"""

import hashlib
from collections import Counter
from types import MappingProxyType
from uuid import UUID

from django.db.models import Q

from parishkit.stewardship.jobs.outbox_models import (
    OutboxEvent,
    OutboxMessage,
    OutboxRender,
)
from parishkit.stewardship.reports.digest_models import (
    DailyDigestReady,
    DailyDigestRecipient,
    DailyDigestSnapshot,
)
from parishkit.stewardship.reports.export_models import (
    DirectoryExportSnapshot,
    ExportRequest,
    FinancialExportSnapshot,
    InformationExportSnapshot,
    TimelineExportSnapshot,
)
from parishkit.stewardship.reports.models import CampaignFactPin
from parishkit.stewardship.reports.pledge_models import (
    PledgeOpenCheck,
    PledgeRefreshCheck,
    PledgeReview,
)
from parishkit.stewardship.reports.report_email_models import (
    ReportEmailPreparation,
    ReportEmailRecipient,
    ReportEmailSnapshot,
    ReportEmailTest,
)
from parishkit.stewardship.reports.review_run_models import ReviewRun
from parishkit.stewardship.reports.weekly_models import (
    WeeklyDigestRecipient,
    WeeklyDigestSnapshot,
)
from parishkit.stewardship.responses.models import (
    AddedMemberLink,
    AdditionalInformationItem,
    AdditionalInformationRevision,
    CensusAddition,
    CensusAdditionResolution,
    FamilyFormBaseline,
    LimitationReview,
    ProposalResolution,
    ProposalReview,
    ProposedChange,
    Submission,
    SubmissionReceiptOccurrence,
)
from parishkit.stewardship.responses.publication_models import (
    PublicationEntity,
    PublicationField,
    PublicationPlan,
)
from parishkit.stewardship.source.models import SourceSnapshotPin
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryRosterEntry,
    MinistryWorkflowRevision,
    RefreshCheck,
)

from .cleanup_types import CleanupCategory as CleanupCategory
from .cleanup_types import CleanupTarget as CleanupTarget
from .credential_models import FamilyCampaign, FamilySession, RehearsalEpoch
from .engagement_models import FamilyEngagement
from .production_models import ProductionCleanupTarget
from .production_storage import CleanupInventory
from .schedule_models import (
    OccurrenceTransition,
    ScheduleFulfillment,
    ScheduleOccurrence,
    ScheduleRecoveryReplacement,
)
from .work_locks import require_work_order


def summarize_targets(targets):
    """Fingerprint an exact canonically ordered selection without retaining IDs.

    The caller streams each category then primary key in ascending order.
    Reject duplicates and disorder rather than sorting a potentially large
    manifest in memory. Counts and the digest are evidence, not admission proof.
    """
    digest = hashlib.sha256(b"stewardship-production-cleanup-inventory-v1\x00")
    counts = Counter()
    previous = None
    for target in targets:
        if not isinstance(target, CleanupTarget):
            raise ValueError("Cleanup inventory requires typed targets.")
        key = (target.category.value, target.identifier.int)
        if previous is not None and key <= previous:
            raise ValueError(
                "Cleanup inventory must be unique and canonically ordered."
            )
        digest.update(target.category.value.encode("ascii") + b"\x00")
        digest.update(target.identifier.bytes)
        counts[target.category.value] += 1
        previous = key
    return CleanupInventory(digest.hexdigest(), dict(counts))


def inventory_queries(campaign_id):
    """Select only one campaign's immutable Testing-owned records under work order.

    Include earlier invalidated epochs as well as the current one. Production
    Family identity, anonymous code reservations and permanent safe audit events
    never enter this catalog. Source corpora remain protected by their other
    owners after pins are removed.

    Every record a review, follow-up or ParishSoft update could make from a
    Testing answer is selected through that answer (#3151): its submission,
    proposal or Ministry request is a Testing one. Three have no such link.
    A parish-added census change is Testing while its Family has no live
    submission (SQL admits a live one only beside a live submission); a
    ParishSoft update plan carries its own Testing flag; a review wizard run
    belongs to the campaign, which is a Testing draft whenever this runs.
    An export is a Testing one by the rehearsal in its parameters
    (``reports/testing_files.py``).
    stewardship_cleanup_inventory_v1 (schema/production.sql) is the same
    selection in SQL, and the manifest guard compares the two exactly.
    """
    require_work_order()
    if not isinstance(campaign_id, UUID):
        raise ValueError("Cleanup inventory requires a canonical campaign identity.")
    epochs = RehearsalEpoch.objects.filter(campaign_id=campaign_id).values("pk")
    responses = Submission.objects.filter(
        campaign_id=campaign_id, mode="test", rehearsal_epoch_id__in=epochs
    )
    baselines = FamilyFormBaseline.objects.filter(
        family__campaign_id=campaign_id, mode="test", rehearsal_epoch_id__in=epochs
    )
    sessions = FamilySession.objects.filter(
        family__campaign_id=campaign_id,
        mode="testing",
        rehearsal_epoch_id__in=epochs,
    )
    messages = OutboxMessage.objects.filter(
        campaign_id=campaign_id, mode="testing", routing="testing_override"
    )
    occurrences = ScheduleOccurrence.objects.filter(
        definition__campaign_id=campaign_id,
        mode="testing",
        routing="testing_override",
    )
    snapshots = DailyDigestSnapshot.objects.filter(
        campaign_id=campaign_id,
        preparation__mode="testing",
        preparation__rehearsal_epoch_id__in=epochs,
    )
    ready = DailyDigestReady.objects.filter(snapshot_id__in=snapshots.values("pk"))
    weekly = WeeklyDigestSnapshot.objects.filter(
        campaign_id=campaign_id,
        preparation__mode="testing",
        preparation__rehearsal_epoch_id__in=epochs,
    )
    reports = ReportEmailPreparation.objects.filter(
        campaign_id=campaign_id, mode="testing", rehearsal_epoch_id__in=epochs
    )
    report_snapshots = ReportEmailSnapshot.objects.filter(
        preparation_id__in=reports.values("pk")
    )
    proposals = ProposedChange.objects.filter(submission_id__in=responses.values("pk"))
    ministry = MinistryRequest.objects.filter(submission_id__in=responses.values("pk"))
    pledges = PledgeReview.objects.filter(submission_id__in=responses.values("pk"))
    items = AdditionalInformationItem.objects.filter(
        submission_id__in=responses.values("pk")
    )
    additions = CensusAddition.objects.filter(family__campaign_id=campaign_id).exclude(
        family_id__in=Submission.objects.filter(mode="live").values("family_id")
    )
    plans = PublicationPlan.objects.filter(campaign_id=campaign_id, testing=True)
    entities = PublicationEntity.objects.filter(plan_id__in=plans.values("pk"))
    queries = {
        CleanupCategory.BASELINE: baselines,
        CleanupCategory.SESSION_DATA: sessions.filter(session__isnull=False),
        CleanupCategory.SESSION: sessions,
        CleanupCategory.MINISTRY: ministry,
        CleanupCategory.OCCURRENCE: occurrences,
        CleanupCategory.RECOVERY_REPLACEMENT: (
            ScheduleRecoveryReplacement.objects.filter(
                previous_id__in=occurrences.values("pk"),
                replacement_id__in=occurrences.values("pk"),
            )
        ),
        CleanupCategory.OCCURRENCE_EVENT: OccurrenceTransition.objects.filter(
            occurrence_id__in=occurrences.values("pk")
        ),
        CleanupCategory.OUTBOX_EVENT: OutboxEvent.objects.filter(
            message_id__in=messages.values("pk")
        ),
        CleanupCategory.OUTBOX: messages,
        CleanupCategory.OUTBOX_RENDER: OutboxRender.objects.filter(
            message_id__in=messages.values("pk")
        ),
        CleanupCategory.PROPOSAL: proposals,
        CleanupCategory.FULFILLMENT: ScheduleFulfillment.objects.filter(
            definition__campaign_id=campaign_id,
            mode="testing",
            occurrence_id__in=occurrences.values("pk"),
        ),
        CleanupCategory.PIN: SourceSnapshotPin.objects.filter(
            Q(parent_kind="submission", parent_id__in=responses.values("pk"))
            | Q(parent_kind="form_baseline", parent_id__in=baselines.values("pk"))
            | Q(parent_kind="digest", parent_id__in=snapshots.values("pk"))
            | Q(parent_kind="digest", parent_id__in=reports.values("pk"))
        ),
        CleanupCategory.RECEIPT: SubmissionReceiptOccurrence.objects.filter(
            submission_id__in=responses.values("pk")
        ),
        CleanupCategory.SUBMISSION: responses,
        CleanupCategory.PRIOR_INVENTORY: ProductionCleanupTarget.objects.filter(
            request__campaign_id=campaign_id, request__state="cancelled"
        ),
        CleanupCategory.DIGEST_RECIPIENT: DailyDigestRecipient.objects.filter(
            ready_id__in=ready.values("pk")
        ),
        CleanupCategory.DIGEST_READY: ready,
        CleanupCategory.DIGEST_SNAPSHOT: snapshots,
        CleanupCategory.DIGEST_FACT_PIN: CampaignFactPin.objects.filter(
            parent_kind="digest", parent_id__in=snapshots.values("pk")
        ),
        CleanupCategory.WEEKLY_SNAPSHOT: weekly,
        CleanupCategory.WEEKLY_RECIPIENT: WeeklyDigestRecipient.objects.filter(
            snapshot_id__in=weekly.values("pk")
        ),
        CleanupCategory.REPORT_SNAPSHOT: report_snapshots,
        CleanupCategory.REPORT_RECIPIENT: ReportEmailRecipient.objects.filter(
            snapshot_id__in=report_snapshots.values("pk")
        ),
        CleanupCategory.REPORT_FACT_PIN: CampaignFactPin.objects.filter(
            parent_kind="digest", parent_id__in=reports.values("pk")
        ),
        CleanupCategory.ENGAGEMENT: FamilyEngagement.objects.filter(
            family__campaign_id=campaign_id, mode="test", rehearsal_epoch_id__in=epochs
        ),
        CleanupCategory.PROPOSAL_REVIEW: ProposalReview.objects.filter(
            proposal_id__in=proposals.values("pk")
        ),
        CleanupCategory.PROPOSAL_RESOLUTION: ProposalResolution.objects.filter(
            proposal_id__in=proposals.values("pk")
        ),
        CleanupCategory.ADDED_MEMBER_LINK: AddedMemberLink.objects.filter(
            proposal_id__in=proposals.values("pk")
        ),
        CleanupCategory.REFRESH_CHECK: RefreshCheck.objects.filter(
            Q(proposal_id__in=proposals.values("pk"))
            | Q(request_id__in=ministry.values("pk"))
        ),
        CleanupCategory.CENSUS_ADDITION: additions,
        CleanupCategory.CENSUS_ADDITION_RESOLUTION: (
            CensusAdditionResolution.objects.filter(
                addition_id__in=additions.values("pk")
            )
        ),
        CleanupCategory.MINISTRY_REVISION: MinistryWorkflowRevision.objects.filter(
            request_id__in=ministry.values("pk")
        ),
        CleanupCategory.MINISTRY_ROSTER: MinistryRosterEntry.objects.filter(
            request_id__in=ministry.values("pk")
        ),
        CleanupCategory.PLEDGE_REVIEW: pledges,
        CleanupCategory.PLEDGE_REFRESH_CHECK: PledgeRefreshCheck.objects.filter(
            review_id__in=pledges.values("pk")
        ),
        CleanupCategory.PLEDGE_OPEN_CHECK: PledgeOpenCheck.objects.filter(
            submission_id__in=responses.values("pk")
        ),
        CleanupCategory.LIMITATION_REVIEW: LimitationReview.objects.filter(
            submission_id__in=responses.values("pk")
        ),
        CleanupCategory.INFORMATION_ITEM: items,
        CleanupCategory.INFORMATION_REVISION: (
            AdditionalInformationRevision.objects.filter(item_id__in=items.values("pk"))
        ),
        CleanupCategory.PUBLICATION_PLAN: plans,
        CleanupCategory.PUBLICATION_ENTITY: entities,
        CleanupCategory.PUBLICATION_FIELD: PublicationField.objects.filter(
            entity_id__in=entities.values("pk")
        ),
        CleanupCategory.REVIEW_RUN: ReviewRun.objects.filter(campaign_id=campaign_id),
        CleanupCategory.REPORT_TEST: ReportEmailTest.objects.filter(
            campaign_id=campaign_id, mode="testing"
        ),
        CleanupCategory.REPORT_EXPORT: ExportRequest.objects.filter(
            campaign_id=campaign_id, parameters__mode="testing"
        ),
    }
    return MappingProxyType(queries)


# The Testing answers and every record made from one (#3151): what Confirm
# Production checks again. The rest of the inventory (sessions, mail,
# occurrences, the digests report emails replaced) is Testing work the
# go-live gate stops and the cleanup's completion guard already found gone;
# final readiness reads no Family or occurrence
# (test_confirmation_readiness_postgresql).
ANSWER_CATEGORIES = frozenset(
    {
        CleanupCategory.SUBMISSION,
        CleanupCategory.PROPOSAL,
        CleanupCategory.MINISTRY,
        CleanupCategory.RECEIPT,
        CleanupCategory.PROPOSAL_REVIEW,
        CleanupCategory.PROPOSAL_RESOLUTION,
        CleanupCategory.ADDED_MEMBER_LINK,
        CleanupCategory.REFRESH_CHECK,
        CleanupCategory.CENSUS_ADDITION,
        CleanupCategory.CENSUS_ADDITION_RESOLUTION,
        CleanupCategory.MINISTRY_REVISION,
        CleanupCategory.MINISTRY_ROSTER,
        CleanupCategory.PLEDGE_REVIEW,
        CleanupCategory.PLEDGE_REFRESH_CHECK,
        CleanupCategory.PLEDGE_OPEN_CHECK,
        CleanupCategory.LIMITATION_REVIEW,
        CleanupCategory.INFORMATION_ITEM,
        CleanupCategory.INFORMATION_REVISION,
        CleanupCategory.PUBLICATION_PLAN,
        CleanupCategory.PUBLICATION_ENTITY,
        CleanupCategory.PUBLICATION_FIELD,
        CleanupCategory.REVIEW_RUN,
        # A report email's figures (slice 4): a send's only copy is its
        # snapshot, a test's the email it kept.
        CleanupCategory.REPORT_SNAPSHOT,
        CleanupCategory.REPORT_RECIPIENT,
        CleanupCategory.REPORT_TEST,
        # An export's attempts, receipts and capture go with its request.
        CleanupCategory.REPORT_EXPORT,
    }
)
# The captures an export's request names, rather than the other way round, so
# the final check asks for them too (``any_testing_record_left``).
EXPORT_CAPTURES = (
    InformationExportSnapshot,
    DirectoryExportSnapshot,
    FinancialExportSnapshot,
    TimelineExportSnapshot,
)


def any_testing_record_left(campaign_id):
    """Whether a Testing answer or any record made from one still exists (#3151).

    Confirm Production asks this under the work lock, after cleanup completed
    (whose SQL guard already required the whole selection to be empty), so a
    record made from a Testing answer since then refuses the confirmation
    instead of surviving into Production. Existence only, category by
    category, over ``ANSWER_CATEGORIES``.
    """
    queries = inventory_queries(campaign_id)
    # A parish-added change names only its Family, and its selection joins
    # every Family; final readiness must read none (the load test), so this
    # reads a Family only for an addition that exists. Its resolutions cannot
    # outlive it.
    additions = {
        CleanupCategory.CENSUS_ADDITION,
        CleanupCategory.CENSUS_ADDITION_RESOLUTION,
    }
    return (
        _addition_left(campaign_id)
        or any(
            queries[category].exists()
            for category in sorted(ANSWER_CATEGORIES - additions)
        )
        or any(
            capture.objects.filter(
                campaign_id=campaign_id, parameters__mode="testing"
            ).exists()
            for capture in EXPORT_CAPTURES
        )
    )


def _addition_left(campaign_id):
    """Whether a parish-added change of a Family with no live response is left."""
    families = (
        CensusAddition.objects.exclude(
            family_id__in=Submission.objects.filter(mode="live").values("family_id")
        )
        .order_by()
        .values_list("family_id", flat=True)
        .distinct()
    )
    found = list(families)
    return (
        bool(found)
        and FamilyCampaign.objects.filter(
            pk__in=found, campaign_id=campaign_id
        ).exists()
    )


def iter_inventory(campaign_id):
    """Stream only UUID identities in deterministic category/primary-key order."""
    for category, query in sorted(inventory_queries(campaign_id).items()):
        for identifier in (
            query.order_by("pk").values_list("pk", flat=True).iterator(chunk_size=500)
        ):
            yield CleanupTarget(category, identifier)
