"""Transactional debounce/claim bookkeeping, separate from calculation scheduling.

Domain events call request_rebuild inside their own transaction so their visible
change and requested calculation commit together. Report emails call
begin_fact_set directly and never consume interactive pending revisions.
"""

from dataclasses import replace
from datetime import timedelta

from django.db import IntegrityError, transaction

from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.ownership import database_now, lock_task_claim
from parishkit.stewardship.source.snapshot_models import SourceSnapshot

from .fact_fields import REQUEST_UPDATE_FIELDS
from .facts import (
    FactUnavailable,
    _admit,
    _publish_pointer,
    begin_fact_set,
    fact_inputs,
    require_fact_transaction,
)
from .inputs import FactInputs
from .models import CampaignDailyFactSet, CampaignFactRebuildDemand
from .recovery import recover_fact_set

# Consumers with exact inputs of their own (report emails, and the digests
# before them), whose building generation an ordinary claim may take over
# once none of their runs holds a live lease (#3064). The database's fact
# runtime binding (frozen migrations 0230 and 0271) admits the same owners and rule.
EXACT_OWNERS = frozenset({"daily_digest_prepare", "report_email_prepare"})
# SQLSTATE check_violation, which the fact guards raise when they refuse.
_CHECK_VIOLATION = "23514"


class TakeoverRefused(FactUnavailable):
    """The database refused a takeover claim_rebuild decided on (#3064).

    Python and the fact runtime binding apply the same lease rule, so this
    means they disagree: drift, or new code running before migration 0230.
    The claim step gives its claim back cleanly, as for any unclaimable
    window, and the give-back's WARNING names this class.
    """


def leased(root_id):
    """Whether a run of task root ``root_id`` holds a live lease right now.

    The database's clock decides, as the fact guards' own liveness check
    does, so a worker's clock skew cannot misjudge an expired lease.
    """
    return TaskRun.objects.filter(
        root_id=root_id, state="running", lease_expires_at__gt=database_now()
    ).exists()


def requested_inputs(demand):
    """The latest pending tuple is independent of the currently claimed build."""
    return FactInputs(
        demand.campaign_id,
        demand.population_scope,
        demand.requested_source_id,
        demand.requested_submission_watermark,
        demand.requested_timezone_configuration_id,
        demand.requested_through_date,
        review_watermark=demand.requested_review_watermark,
    )


def request_rebuild(inputs, *, admit, keep_review_watermark=False, through_today=False):
    """Atomically hint current inputs; repeated identical hints do not delay work.

    ``keep_review_watermark`` keeps the demand's requested pledge review
    watermark instead of ``inputs.review_watermark`` (#2202): a Family's
    response hints its new submission watermark without reading pledge
    reviews, and the scheduler's reconciliation records a newer review
    watermark on its next pass.

    ``through_today`` says that ``inputs.through_date`` is the local date as the
    caller has just read it. A later stored one in the same configuration then
    means that the server's clock was set back since (#4106), and it stays.
    """
    require_fact_transaction()
    if not isinstance(inputs, FactInputs):
        raise ValueError("A frozen fact input tuple is required.")
    _admit(admit, "request", inputs)
    campaign = Campaign.objects.select_for_update().get(pk=inputs.campaign_id)
    if campaign.active_configuration_id != inputs.timezone_configuration_id:
        raise FactUnavailable("Interactive demand requires current campaign inputs.")
    source = SourceSnapshot.objects.only("id", "generation").get(
        pk=inputs.source_id, state="promoted"
    )
    row = (
        CampaignFactRebuildDemand.objects.select_for_update()
        .filter(
            campaign_id=inputs.campaign_id, population_scope=inputs.population_scope
        )
        .first()
    )
    if keep_review_watermark:
        inputs = replace(
            inputs,
            review_watermark=0 if row is None else row.requested_review_watermark,
        )
    if (
        through_today
        and row is not None
        and inputs.timezone_configuration_id == row.requested_timezone_configuration_id
    ):
        inputs = replace(
            inputs, through_date=max(inputs.through_date, row.requested_through_date)
        )
    if row is not None:
        if requested_inputs(row) == inputs:
            return row
        if (
            source.generation < row.requested_source_generation
            or inputs.submission_watermark < row.requested_submission_watermark
            or inputs.review_watermark < row.requested_review_watermark
            or (
                inputs.timezone_configuration_id
                == row.requested_timezone_configuration_id
                and inputs.through_date < row.requested_through_date
            )
        ):
            raise FactUnavailable("Interactive fact demand cannot regress.")
    now = database_now()
    if row is None:
        row = CampaignFactRebuildDemand(
            campaign_id=inputs.campaign_id,
            population_scope=inputs.population_scope,
            pending_first_at=now,
        )
    else:
        # The window never moves back, even with the server's clock (#4106).
        now = max(now, row.pending_last_at or now)
        row.version += 1
        row.pending_revision += 1
        row.pending_first_at = row.pending_first_at or now
    row.requested_source = source
    row.requested_source_generation = source.generation
    row.requested_submission_watermark = inputs.submission_watermark
    row.requested_review_watermark = inputs.review_watermark
    row.requested_timezone_configuration_id = inputs.timezone_configuration_id
    row.requested_through_date = inputs.through_date
    row.pending_last_at = now
    row.pending_due_at = min(
        now + timedelta(seconds=5), row.pending_first_at + timedelta(seconds=30)
    )
    # Event producers cannot write background claim ownership, even unchanged.
    row.save(update_fields=None if row._state.adding else REQUEST_UPDATE_FIELDS)
    return row


def claim_rebuild(campaign_id, population_scope, claim, *, admit):
    """Freeze due inputs and consume only that window; one interactive build runs."""
    with transaction.atomic():
        lock_task_claim(claim)
        Campaign.objects.select_for_update().get(pk=campaign_id)
        row = CampaignFactRebuildDemand.objects.select_for_update().get(
            campaign_id=campaign_id,
            population_scope=population_scope,
        )
        inputs = requested_inputs(row)
        _admit(admit, "claim", inputs)
        if row.claimed_generation_id is not None or row.pending_due_at is None:
            return None
        if row.pending_due_at > database_now():
            return None
        record = begin_fact_set(inputs, claim, admit=admit)
        if record.state != "ready":
            owner = TaskRun.objects.get(pk=record.task_id)
            if owner.task_type in EXACT_OWNERS and not leased(owner.root_id):
                # An exact consumer holding no live lease (ended, waiting
                # out a retry, queued again, or crashed) must not strand
                # the shared calculation (#3064). This ordinary owner
                # freezes its own due window below; it never revives the
                # former request, which waits while this root is
                # nonterminal and then reuses the ready generation. Its
                # stale process can write no more rows: each chunk
                # rechecks the live fence. No owner row lock is needed:
                # every claim of these owners takes the work-order lock
                # this step holds, and the SQL guards recheck liveness.
                try:
                    record = recover_fact_set(record.pk, claim, admit=admit)
                except IntegrityError as error:
                    # A guard refusal rolls the whole claim step back; the
                    # caller then gives the claim back instead of sitting
                    # out its lease. Any other error propagates as before.
                    if getattr(error.__cause__, "sqlstate", None) != _CHECK_VIOLATION:
                        raise
                    raise TakeoverRefused(
                        "The database refused the fact generation takeover."
                    ) from error
        if record.state != "ready" and (
            record.state != "building"
            or record.task_id != claim.run_id
            or record.task_fence != claim.fence
            or record.worker_id != claim.worker_id
        ):
            return None
        row.claimed_generation = record
        row.claimed_task_id = claim.run_id
        row.claimed_task_fence = claim.fence
        row.claimed_worker_id = claim.worker_id
        row.claimed_revision = row.pending_revision
        row.pending_first_at = row.pending_last_at = row.pending_due_at = None
        row.version += 1
        row.save()
        lock_task_claim(claim)
        return row


def complete_rebuild(demand_id, claim, *, revision, admit, interactive=False):
    """Release only this claimed generation; never clear newer pending events."""
    if type(revision) is not int or revision < 1:
        raise ValueError("An exact positive demand revision is required.")
    if type(interactive) is not bool:
        raise ValueError("Interactive completion must be an explicit boolean.")
    with transaction.atomic():
        lock_task_claim(claim)
        campaign_id = CampaignFactRebuildDemand.objects.values_list(
            "campaign_id", flat=True
        ).get(pk=demand_id)
        Campaign.objects.select_for_update().get(pk=campaign_id)
        row = CampaignFactRebuildDemand.objects.select_for_update().get(pk=demand_id)
        if (
            row.claimed_revision != revision
            or row.claimed_task_id != claim.run_id
            or row.claimed_task_fence != claim.fence
            or row.claimed_worker_id != claim.worker_id
        ):
            raise FactUnavailable("Rebuild completion no longer owns this revision.")
        record = CampaignDailyFactSet.objects.select_for_update().get(
            pk=row.claimed_generation_id
        )
        _admit(admit, "complete", fact_inputs(record))
        if record.state != "ready":
            raise FactUnavailable("Rebuild completion requires ready facts.")
        # Exact generations may have been built for a non-interactive consumer.
        # Reuse still needs the same non-regressing pointer selection as a build.
        if interactive:
            _publish_pointer(record)
        row.claimed_generation = row.claimed_task = None
        row.claimed_task_fence = row.claimed_worker_id = None
        row.version += 1
        row.save()
        lock_task_claim(claim)
        return row
