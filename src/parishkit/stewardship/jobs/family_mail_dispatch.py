"""Commit-before-send Family outbox transactions and truthful outcome settlement."""

import logging
from copy import copy
from datetime import timedelta
from typing import NamedTuple
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.db.models import F, Func, IntegerField, Sum
from django.db.models.functions import Now

from parishkit.logging import log_extra
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
)
from parishkit.stewardship.campaigns.family_schedule_planning import (
    _planning_scope,
    plan_family,
)
from parishkit.stewardship.campaigns.family_send_stop import (
    SEND_STOPPED,
    occurrence_stopped,
)
from parishkit.stewardship.campaigns.models import RestoreDeliveryHold
from parishkit.stewardship.campaigns.restore_review import later_reminder_reached
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import (
    require_work_order,
    work_transaction,
)
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
    ProviderHealth,
)
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.storage import StorageInvariantError

from .admission import _scope, remembered_check
from .delivery_states import DeliveryAction
from .family_dispatch_grants import METADATA_FIELDS
from .family_mail_results import settle_with_stats
from .models import TaskRun, TaskRunEvent
from .outbox_models import OutboxEvent, OutboxMessage
from .outbox_storage import (
    change_message,
    hold_message,
    prepare_message,
    release_message_hold,
)
from .outbox_validation import DeliveryEvidence
from .ownership import database_now, lock_task_claim
from .phases import TaskPhase
from .storage import TaskStatus, _status

LOG = logging.getLogger(__name__)
TASK_TYPE = "outbox_delivery"
# Purposes with no schedule occurrence: they never write occurrence state or a
# fulfillment, whatever their provider outcome.
UNSCHEDULED_PURPOSES = frozenset(
    {
        "receipt",
        "family_test",
        "daily_digest",
        "weekly_digest",
        "admin_report",
        # Send a test to me (#2036): no occurrence, fulfillment or hold.
        "admin_report_test",
    }
)
# Report emails' purposes: their messages carry chart images, so each is
# sent on its own rather than by a batched helper.
REPORT_PURPOSES = frozenset({"admin_report", "admin_report_test"})
# Tests no planner, retry or Admin resolution would ever settle: a
# chosen-Family test and a report email test (#2036). Once its preparation
# budget is spent, a definitely unsent one is cancelled, never left pending.
TEST_PURPOSES = frozenset({"family_test", "admin_report_test"})
MAX_ATTEMPTS = 5
PROVIDER_SECONDS = 30
RETRY_BASE_SECONDS = 30
# Retry delays, by attempt, after every recipient was refused for now, by a
# 4xx or by a policy (#3747; see result_retry_seconds): MAX_ATTEMPTS then
# span about 17 hours.
RECIPIENT_RETRY_SECONDS = (900, 3600, 14400, 43200)
DAY = timedelta(hours=24)


# All Stewardship mail goes through the Google Workspace SMTP relay (#2541),
# which limits one sending user, per rolling 24 hours, to 10,000 messages and
# 10,000 unique recipients (Google Workspace Admin Help, "Route outgoing SMTP
# relay messages through Google"). Every recipient counts here even when
# repeated, so this count is never below Google's unique-recipient count;
# Stewardship counts RECIPIENTS and stops at 9,750. The 250 left under 10,000
# covers what this count cannot see: mail that never goes through the outbox
# (security alerts, the setup Test email and readiness samples, and smoke
# --send-to, all few), an address retry's extra SMTP tries, which
# Google counts as new messages although their recipients were counted once
# with the original message, and any try more than 24 hours after its message
# (see address_retry), the other mail consumer's one message in flight, and
# timing differences between this count's window and Google's. A message has
# at most 100 recipients, so the worst overshoots are bounded: RESERVED_SENDS
# of the limit is held back for receipts, digests and alerts, so bulk mail
# (invitations, reminders, Family tests) stops at 9,550, and two consumers
# that both pass that check can reach at most 9,550 + 100 = 9,650, still
# inside the 200 reserve; receipts and alerts may use the reserve and pass
# 9,750 by at most 100, to 9,850. Both are under 10,000. Frozen migration
# 0209 (0076's resume time) holds DAILY_SEND_LIMIT - RESERVED_SENDS in its
# body; tests keep the two equal.
DAILY_SEND_LIMIT = 9750
RESERVED_SENDS = 200
BULK_PURPOSES = frozenset({"initial", "reminder", "family_test"})
# How long a Gmail sending-limit refusal holds the refused message: the daily
# limit is re-probed hourly as the rolling day moves on; a rate limit clears
# within minutes. Only the mailbox-wide limits also pause all other sending; a
# rate limit answering one message's DATA ("message") holds that message only.
# A message refused at a limit for LIMIT_GIVE_UP while no mail
# was accepted in the last ACCEPTANCE_WINDOW keeps failing for some other
# reason, so it then fails visibly like any exhausted retry. Recent acceptances
# mean the queue is still draining past a real but partial limit, so the
# message keeps waiting, but never past LIMIT_GIVE_UP_ABSOLUTE.
LIMIT_RETRY_SECONDS = {"daily": 3600, "rate": 900, "message": 900}
MAILBOX_LIMITS = frozenset({"daily", "rate"})
LIMIT_GIVE_UP = timedelta(hours=48)
LIMIT_GIVE_UP_ABSOLUTE = timedelta(days=7)
ACCEPTANCE_WINDOW = timedelta(hours=24)
# How long a message found over this deployment's own daily limit waits
# before it is looked at again.
CAPPED_RETRY_SECONDS = 900


class FamilyDeliveryHeld(PermissionError):
    """Temporary admission loss is not a failed provider or rendering attempt."""


def retry_delay(attempt):
    """Use one bounded schedule for the provider journal and its Task hint."""
    return min(600, RETRY_BASE_SECONDS * 2 ** (attempt - 1))


def result_retry_seconds(result, attempt, *, counted=None):
    """A sending-limit refusal waits for the limit; other retries back off.

    ``counted`` is given only by Family mail (see ``family_retry_seconds``):
    the attempts that count against the budget. With it, a message whose
    every recipient was refused with a per-address temporary code (such as
    ``450 4.2.1``, the receiving side throttling) or by a policy that says
    nothing about the address (``5.7.1``, #3747) backs off on
    RECIPIENT_RETRY_SECONDS instead (#382): the ordinary schedule spends all
    MAX_ATTEMPTS in about 8 minutes, too soon for the receiving mailbox to
    recover, which mattered most for one-address Families. Administrator
    alerts never pass it, so they keep the ordinary schedule.
    """
    if result.limit is not None:
        return LIMIT_RETRY_SECONDS[result.limit]
    if counted is not None and recipient_throttled(result):
        step = min(max(counted, 1), len(RECIPIENT_RETRY_SECONDS))
        return RECIPIENT_RETRY_SECONDS[step - 1]
    return retry_delay(attempt)


def family_retry_seconds(message_id, attempt, result):
    """``result_retry_seconds`` for a Family message, with its throttle schedule.

    The throttle step is indexed by the attempts that count against the
    budget (``attempt`` less the spared ones, see ``limit_history``), so a
    message that first waited out limits, or that somebody sent again after
    it failed (#3750), still starts at 15 minutes.
    """
    counted = None
    if recipient_throttled(result):
        counted = attempt - limit_history(_Message(message_id)).spared
    return result_retry_seconds(result, attempt, counted=counted)


class _Message(NamedTuple):
    """The one field limit_history reads, for callers holding only an id."""

    pk: object


def recipient_throttled(result):
    """Whether a Family result refuses every one of its recipients for now."""
    return (
        isinstance(result, FamilyDeliveryResult)
        and result.status is FamilyDeliveryStatus.TRANSIENT
        and result.recipient_count > 0
        and len(set(result.transient)) == result.recipient_count
    )


def policy_refused_test(message, result):
    """Whether a test email went to no address, and a policy is a reason (#3747).

    Whoever sends a test is waiting to see just that, so it fails at once,
    as after any other permanent refusal, instead of showing Still sending
    for about 17 hours.
    """
    return (
        message.purpose in TEST_PURPOSES
        and result.by_policy
        and len(result.permanent) + len(result.transient) == result.recipient_count
    )


def sends_in_last_day():
    """Recipients this deployment handed to Gmail in the last 24 hours.

    Accepted and uncertain submissions both count: an uncertain one may well
    have been sent. Definitive refusals are not counted, as Gmail does not.
    """
    total = OutboxEvent.objects.filter(
        previous_state="submitting",
        submitted_at__isnull=False,
        reason__in=("smtp_accepted", "smtp_delivery_unknown", "recovery_unknown"),
        created_at__gte=Now() - DAY,
    ).aggregate(
        total=Sum(
            Func(
                F("render__routed_recipients"),
                function="jsonb_array_length",
                output_field=IntegerField(),
            )
        )
    )["total"]
    return total or 0


def daily_sends():
    """``sends_in_last_day`` for a login that may not read the outbox (the web).

    The same count, through the SECURITY DEFINER function of
    ``schema/migrations/0012_daily_send_count.sql``, which returns one number
    and never a recipient. A test keeps the two counts equal.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.stewardship_family_daily_sends_v1()")
        return cursor.fetchone()[0]


def daily_resume():
    """When ``daily_sends`` falls below the Family limit, or None if it is below.

    Read for the web through the SECURITY DEFINER function of
    ``schema/migrations/0076_daily_send_resume.sql`` (its limit replaced by
    ``0209_relay_daily_resume.sql``), which walks the same
    counted submissions oldest first and returns the instant the first one
    whose leaving the 24-hour window brings the count under
    ``DAILY_SEND_LIMIT - RESERVED_SENDS`` (fixed in its body; a test keeps the
    two equal) leaves it. It returns one instant and never a recipient.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.stewardship_family_daily_resume_v1()")
        return cursor.fetchone()[0]


def over_daily_limit(purpose, sent, recipients=1):
    """Whether ``recipients`` more of ``purpose`` would pass the daily limit."""
    limit = DAILY_SEND_LIMIT - (RESERVED_SENDS if purpose in BULK_PURPOSES else 0)
    return sent + recipients > limit


# Stored evidence is sorted compact JSON, so health is its first member (see
# mail_health.health_filter).
SHARED_FAULT = '{"health":"unavailable",'


def shared_fault(reason, evidence):
    """Whether a stored outcome was a definitely unsent shared outage.

    Only a retryable (unavailable or transient) result counts: an uncertain
    one with unavailable health is never retried, so it is never spared.
    """
    return reason in {"smtp_unavailable", "smtp_transient"} and (
        evidence or ""
    ).startswith(SHARED_FAULT)


def limit_history(message):
    """Count a message's earlier spared outcomes and when its limit run began.

    Two provider outcomes are not the message's fault and are spared from its
    attempt budget: a shared outage (stored with unavailable health) and a
    sending-limit refusal. The stored evidence itself never names a limit
    (only the optional send statistics may, for the send report, and they
    are never trusted for a decision), so a limit refusal is recognized
    instead as a healthy submission outcome whose Task then deferred in the
    RECONCILING phase (see family_mail_delivery_tasks._settle), matched by
    the attempt's (run, fence). The RECONCILING progress event commits with
    the outcome, so it is matched as well as the retry transition: after a
    crash between the two, the transition never happens and recovery retries
    the Task under a later fence (#382 L3). Only these holds write that
    phase after a submission in the same fence; admission holds write it
    before any. When somebody sends a failed message again
    (``retry_failed``), every attempt before that is spared too, whatever its
    outcome, so the message gets its full budget again (#3750);
    ``message.attempt`` and the history keep the whole count. An uncertain
    message's duplicate-risk resend (``authorize_resend``) restarts nothing.

    Return a ``LimitHistory``: ``spared``, how many attempts so far are left
    out of the budget; ``started``, the time of the first limit refusal in the current
    unbroken run of them; ``first``, the time of the message's first provider
    outcome since it was last retried by staff; and ``held``, the time of its
    first spared (limit or outage) outcome since then. Any other provider
    outcome, or a staff retry of a failed delivery, ends a limit run.
    """
    events = list(
        OutboxEvent.objects.filter(message_id=message.pk)
        .order_by("version")
        .values_list(
            "action",
            "previous_state",
            "run_id",
            "task_fence",
            "created_at",
            "reason",
            "evidence_note",
        )
    )
    runs = {event[2] for event in events if event[2] is not None}
    limited = set(
        TaskRunEvent.objects.filter(
            run_id__in=runs,
            action__in=("progress", "retryable_failure"),
            phase=TaskPhase.RECONCILING,
        ).values_list("run_id", "fence")
    )
    return limit_run(
        [(*event[:5], shared_fault(*event[5:])) for event in events],
        limited,
    )


class LimitHistory(NamedTuple):
    """What ``limit_history`` found; see there."""

    spared: int
    started: object
    first: object
    held: object


def limit_run(events, limited):
    """The pure walk behind ``limit_history`` (see there), kept separately testable.

    ``events`` are ``(action, previous_state, run, fence, created, shared)`` in
    version order, ``shared`` marking a shared-outage result; ``limited`` is
    the set of ``(run, fence)`` pairs whose Task deferred as a hold.
    """
    attempts = spared = 0
    started = first = held = None
    for action, previous, run, fence, created, shared in events:
        if action == DeliveryAction.RETRY_FAILED.value:
            # A staff retry starts the message's attempt budget (#3750) and
            # its give-up clocks afresh.
            spared = attempts
            started = first = held = None
        elif previous == "submitting":
            # Each attempt leaves "submitting" exactly once.
            attempts += 1
            first = first or created
            if shared:
                # Outage deferrals are holds too, but never limit refusals.
                spared += 1
                started = None
                held = held or created
            elif (run, fence) in limited:
                spared += 1
                started = started or created
                held = held or created
            else:
                started = None
    return LimitHistory(spared, started, first, held)


def accepted_since(instant):
    """Whether any message was accepted by the provider since ``instant``."""
    return OutboxEvent.objects.filter(
        previous_state="submitting", reason="smtp_accepted", created_at__gte=instant
    ).exists()


def failure_identity(message_id):
    """The message id and Family DUID (None for staff mail) a failure log names.

    Neither is personal data, so an operator can find the failed message
    without the log ever carrying an address or a name.
    """
    family = (
        OutboxMessage.objects.filter(pk=message_id)
        .values_list("family_id", flat=True)
        .first()
    )
    duid = (
        FamilyCampaign.objects.filter(pk=family)
        .values_list("family_duid", flat=True)
        .first()
        if family
        else None
    )
    return {"message": message_id, "family_duid": duid}


def budget_spent(message, result):
    """Whether this non-acceptance ends the message's automatic retries.

    The budget is MAX_ATTEMPTS since the message was allocated or, if it
    failed, since somebody last sent it again (#3750). A further attempt only
    ever follows a definite non-acceptance, so no budget can send twice.

    Limit refusals and shared outages are not the message's fault: they are
    left out of the attempt budget. Instead a message refused at a limit
    continuously for LIMIT_GIVE_UP fails visibly, unless other mail was
    accepted recently, and in any case LIMIT_GIVE_UP_ABSOLUTE after the
    start of its limit run or after its first limit or outage outcome since
    any staff retry, whichever is earlier (an outage restarts the run, #382);
    a message kept unsent by outages fails LIMIT_GIVE_UP_ABSOLUTE after its
    first provider outcome since any staff retry. (The delivery circuit, not
    this budget, keeps a long outage from probing with every queued message.)
    """
    spared, started, first, held = limit_history(message)
    now = database_now()
    if result.limit is None and result.health is ProviderHealth.UNAVAILABLE:
        if first is None or now - first <= LIMIT_GIVE_UP_ABSOLUTE:
            return False
        _log_give_up(message, now - first, "the mail provider was unavailable")
        return True
    if result.limit is None:
        return message.attempt - spared >= MAX_ATTEMPTS
    if started is None:
        return False
    if held is not None and now - held > LIMIT_GIVE_UP_ABSOLUTE:
        # An outage between limit refusals restarts the limit run, so the
        # run alone could keep a message waiting about twice the absolute
        # cap (#382); the cap also counts from the first limit or outage
        # outcome. (Not from any outcome: an old ordinary failure must not
        # fail the message at its first limit hold.)
        _log_give_up(message, now - held, "Google refused it at a sending limit")
        return True
    waited = now - started
    if waited <= LIMIT_GIVE_UP or (
        waited <= LIMIT_GIVE_UP_ABSOLUTE
        # While other mail is still being accepted, the limit is real but
        # partial (for example Google's cap is lower than ours): the queue is
        # draining, so this message keeps waiting its turn. Scoped like the
        # daily count, to the whole sending mailbox, and to recent acceptances
        # only, so one early acceptance cannot keep the message waiting.
        and accepted_since(max(started, now - ACCEPTANCE_WINDOW))
    ):
        return False
    _log_give_up(message, waited, "Google refused it at a sending limit")
    return True


def _log_give_up(message, waited, why):
    """Log, once the failure commits, that a message waited too long and failed.

    A claim that turns out stale (and rolls back) then raises no false alarm.
    The task id is the part the production log formatter keeps; the rest
    shows with debug logging.
    """
    identity = failure_identity(message.pk)
    transaction.on_commit(
        lambda: LOG.critical(
            "Mail message %s (Family DUID %s) has failed after %d hours in "
            "which %s; review the mail provider and retry it.",
            identity["message"],
            identity["family_duid"],
            waited // timedelta(hours=1),
            why,
            extra=log_extra({"task_id": message.task_id}),
        )
    )


def bound_dispatch(status):
    """Queue identity is valid only against the exact stored root and live view."""
    require_work_order()
    if (
        not isinstance(status, TaskStatus)
        or status.task_type != TASK_TYPE
        or not TaskRun.objects.filter(
            pk=status.run_id,
            root_id=status.root_id,
            task_type=TASK_TYPE,
            domain_request_id=status.domain_request_id,
            state=status.state,
            version=status.version,
            fence=status.fence,
            worker_id=status.worker_id,
        ).exists()
    ):
        raise PermissionError("Family dispatch Task binding differs.")
    # The Task binding above changes with the item's own transitions, so it
    # is checked on every call. A scheduled email's message and occurrence
    # binding is read once per bulk item until the item writes what it
    # reads (#3194), and each caller gets its own copy of the row, as from
    # a fresh read. Other purposes are never remembered.
    try:
        row = remembered_check(
            ("bound_dispatch", status.domain_request_id, status.root_id),
            lambda: _bound_message(status),
            DISPATCH_TABLES,
        )
    except _Unscheduled as other:
        return _bound_unscheduled(other.row)
    return copy(row)


class _Unscheduled(Exception):
    """A bound message that is not scheduled Family mail (not remembered)."""

    def __init__(self, row):
        """Carry the message row to the caller."""
        super().__init__(row.purpose)
        self.row = row


def _bound_message(status):
    """The scheduled email bound to a verified Task status, and its occurrence.

    It reads only DISPATCH_TABLES, which a test pins. Any other purpose
    raises _Unscheduled, which remembered_check never remembers.
    """
    row = OutboxMessage.objects.only(*METADATA_FIELDS).get(
        pk=status.domain_request_id,
        task_id=status.root_id,
        purpose__in=(
            "initial",
            "reminder",
            "receipt",
            "family_test",
            "admin_report",
            "admin_report_test",
        ),
    )
    if row.purpose not in {"initial", "reminder"}:
        raise _Unscheduled(row)
    if not ScheduleOccurrence.objects.filter(
        pk=row.semantic_key,
        outbox_id=row.pk,
        definition__campaign_id=row.campaign_id,
        definition__kind=row.purpose,
        mode=row.mode,
        target=f"family:{row.family_id}",
    ).exists():
        raise PermissionError("Family dispatch occurrence binding differs.")
    return row


def _bound_unscheduled(row):
    """Bind a report, report test, receipt or Family test message."""
    # A report email (#1786); the digests' messages are all settled.
    if row.purpose == "admin_report":
        from .report_dispatch import bound_report

        bound_report(row)
    # Send a test to me (#2036).
    elif row.purpose == "admin_report_test":
        from .report_test_dispatch import bound_test_message

        bound_test_message(row)
    elif row.purpose == "receipt":
        from .receipt_dispatch import bound_receipt

        bound_receipt(row)
    else:
        from .family_test_dispatch import bound_family_test

        bound_family_test(row)
    return row


def disposition(message, *, check_recipient=False):
    """Terminal invalidation cancels unsent work; temporary gates leave it queued."""
    require_work_order()
    if message.purpose == "admin_report":
        from .report_dispatch import report_disposition

        return report_disposition(message, check_recipient=check_recipient)
    if message.purpose == "admin_report_test":
        from .report_test_dispatch import test_disposition

        return test_disposition(message, check_recipient=check_recipient)
    if message.purpose == "receipt":
        from .receipt_dispatch import receipt_disposition

        return receipt_disposition(message)
    if message.purpose == "family_test":
        from .family_test_dispatch import family_test_disposition

        return family_test_disposition(message)
    # Read once per bulk item until the item writes what it reads (#3194);
    # the key holds every message field the check reads.
    return remembered_check(
        ("disposition", *(getattr(message, name) for name in DISPOSITION_FIELDS)),
        lambda: _scheduled_disposition(message),
        DISPATCH_TABLES,
    )


# Every table _bound_message and _scheduled_disposition read, in any
# branch, scheduled Family mail only (the report, receipt and test purposes
# are never remembered: a bulk item sends only invitations and reminders).
# A write to any of them in a bulk item makes both checks read again
# (admission.remembered_check, #3194). A test pins that this list is
# exactly what the checks read, branch by branch; a check that starts to
# read another table must add it here.
DISPATCH_TABLES = (
    "stewardship_activation_catchup",
    "stewardship_campaign",
    "stewardship_campaign_configuration",
    "stewardship_campaign_credentials",
    "stewardship_campaign_work_gate",
    "stewardship_family_send_stop",
    "stewardship_outbox_message",
    "stewardship_rehearsal_epoch",
    "stewardship_restore_delivery_hold",
    "stewardship_schedule_definition",
    "stewardship_schedule_fulfillment",
    "stewardship_schedule_occurrence",
    "stewardship_source_current",
    "stewardship_system_configuration",
)

# The message fields _scheduled_disposition reads (its remembered key).
DISPOSITION_FIELDS = (
    "pk",
    "purpose",
    "campaign_id",
    "mode",
    "credential_namespace",
    "rehearsal_epoch_id",
    "semantic_key",
    "family_id",
    "not_before",
)


def _scheduled_disposition(message):
    """disposition() of a scheduled Family email (an invitation or reminder).

    It reads only DISPATCH_TABLES, which a test pins.
    """
    runtime = SystemConfiguration.objects.get()
    population = CampaignCredentialState.objects.filter(
        campaign_id=message.campaign_id
    ).first()
    occurrence = ScheduleOccurrence.objects.select_related("definition").get(
        pk=message.semantic_key
    )
    if (
        # Testing mail queued before #205: its credential no longer exists.
        message.credential_namespace == "rehearsal"
        or runtime.current_campaign_id != message.campaign_id
        or runtime.mode != message.mode
        or occurrence.revision_id != occurrence.definition.current_revision_id
        or occurrence.state in {"skipped", "coalesced"}
        or (
            message.mode == "testing"
            and (
                population is None
                or population.rehearsal_epoch_id != message.rehearsal_epoch_id
            )
        )
    ):
        return "scope_replaced"
    # Admission only: share the runtime and credential rows with Family
    # logins rather than make each login wait for this transaction (#147).
    scope = _scope(message.campaign_id, share=True)
    if (
        message.mode == "production"
        and occurrence.production_cycle != scope.campaign.production_cycle
    ):
        return "scope_replaced"
    # An Administrator stopped this send (#531): its unsent email is
    # cancelled, including one a bulk batch held before launch and a resend
    # authorized after the stop. An email already handed over keeps its
    # outcome; this runs only before a submission.
    if occurrence_stopped(occurrence, message.mode):
        return SEND_STOPPED
    if (
        scope.instant >= scope.campaign.active_configuration.ends_at
        or scope.campaign.state in {"closed", "archived"}
    ):
        return "campaign_closed"
    try:
        _planning_scope(message.campaign_id, share=True)
    except PermissionError:
        raise FamilyDeliveryHeld("Family delivery awaits current scope.") from None
    if scope.campaign.delivery_paused:  # Testing too (#531)
        return "delivery_paused"
    if population is None or population.population_dirty:
        raise FamilyDeliveryHeld("Family delivery awaits source reconciliation.")
    if not SourceCurrent.objects.filter(
        snapshot_id=population.source_snapshot_id,
        generation=population.source_generation,
    ).exists():
        raise FamilyDeliveryHeld("Family delivery awaits source reconciliation.")
    if (
        OutboxMessage.objects.filter(
            family_id=message.family_id,
            campaign_id=message.campaign_id,
            mode=message.mode,
            state__in=("submitting", "delivery_unknown"),
        )
        .exclude(pk=message.pk)
        .exists()
    ):
        raise FamilyDeliveryHeld(
            "Family delivery awaits an unresolved provider outcome."
        )
    if (
        message.purpose == "reminder"
        and RestoreDeliveryHold.objects.filter(
            definition__campaign_id=message.campaign_id,
            definition__kind="initial",
            mode=message.mode,
            target=occurrence.target,
            slot="once",
            state="unreviewed",
        ).exists()
    ):
        raise FamilyDeliveryHeld("Family delivery awaits initial recovery review.")
    # A restore hold on this message's own email (#537): the SQL dispatch
    # guard refuses it, so check first rather than fail and retry. Assumed
    # sent: the email went out before, so this unsent copy is cancelled.
    # Not yet decided: wait for the Administrator's decision.
    own_holds = set(
        RestoreDeliveryHold.objects.filter(
            definition_id=occurrence.definition_id,
            mode=message.mode,
            target=occurrence.target,
            slot=occurrence.slot,
            state__in=("unreviewed", "assumed_delivered"),
        ).values_list("state", flat=True)
    )
    if "assumed_delivered" in own_holds:
        return "restore_assumed_sent"
    if own_holds:
        raise FamilyDeliveryHeld("Family delivery awaits restore review.")
    # A held reminder sent again (#757) never goes out once a later reminder
    # reached the Family: it would arrive out of order, and the SQL dispatch
    # check refuses it, so cancel it rather than fail and retry. (A later
    # reminder still on its way already waits above, as an unresolved
    # provider outcome.)
    if (
        message.purpose == "reminder"
        and RestoreDeliveryHold.objects.filter(
            definition_id=occurrence.definition_id,
            mode=message.mode,
            target=occurrence.target,
            slot=occurrence.slot,
            state="resend_authorized",
        ).exists()
        and later_reminder_reached(
            occurrence.definition, message.mode, occurrence.target, occurrence.due_at
        )
    ):
        return "restore_superseded"
    if message.not_before > database_now():
        raise FamilyDeliveryHeld("Family delivery retry is not due.")
    return None


def cancel_unsent(identifier, claim, *, reason):
    """A live Family dispatcher may cancel only its own unsent Family group."""
    require_work_order()
    owner = bound_dispatch(_status(lock_task_claim(claim)))
    row = OutboxMessage.objects.get(pk=identifier)
    if owner.purpose in REPORT_PURPOSES and row.pk != owner.pk:
        raise PermissionError("Report cancellation cannot affect another recipient.")
    # A chosen-Family test is not part of the Family's scheduled mail group.
    if "family_test" in {owner.purpose, row.purpose} and row.pk != owner.pk:
        raise PermissionError(
            "Family test cancellation cannot affect another delivery."
        )
    if (row.family_id, row.campaign_id, row.mode) != (
        owner.family_id,
        owner.campaign_id,
        owner.mode,
    ):
        raise PermissionError("Family cancellation scope differs.")

    def admit(action, identity, status, proposal):
        lock_task_claim(claim)
        return action is DeliveryAction.CANCEL_UNSENT and status.message_id == row.pk

    return change_message(
        message_id=row.pk,
        action=DeliveryAction.CANCEL_UNSENT,
        command_id=uuid4(),
        expected_version=row.version,
        actor_id=claim.worker_id,
        correlation_id=claim.run_id,
        evidence=DeliveryEvidence(reason=reason),
        admit=admit,
    )


def _occurrence_change(row, claim, **values):
    """Occurrence history shares the atomic outbox boundary and exact claim."""
    updated = ScheduleOccurrence.objects.filter(pk=row.pk, version=row.version).update(
        **values,
        actor_id=claim.worker_id,
        correlation_id=claim.run_id,
        version=row.version + 1,
    )
    if updated != 1:
        raise StorageInvariantError("Family delivery lost its occurrence version.")
    row.refresh_from_db()


# Planner settings for the submission's guarded writes; see
# plan_submission_guards.
SUBMISSION_PLANNER = (("join_collapse_limit", "1"), ("from_collapse_limit", "1"))


def plan_submission_guards():
    """Make planning the Family live-scope guard cheap for this transaction.

    The render INSERT, the "prepared" UPDATE and the "submit" UPDATE each
    fire stewardship_family_dispatch_write_v1, which calls
    stewardship_family_dispatch_live_v1 (schema/family_dispatch.sql). That
    guard joins nine tables and nine EXISTS/NOT EXISTS checks; PostgreSQL
    spends almost all of its time choosing a join order: at launch scale
    (1,100 Families) a call executes in about 0.3 ms but plans in 200-300
    ms. A SQL function's plan is cached only per session, and the mail
    worker opens a fresh connection for every message, so each message paid
    that planning three times: about 0.7 s locally and most of the 2.4 s
    request_ms seen on the validation host (#343 statistics).

    The guard is written in its natural lookup order (the message by
    primary key, then each row it references), so planning it in the
    written order loses nothing: at launch scale the plan executes in the
    same 0.3 ms with the same buffer reads, and the three calls drop to
    about 25 ms. force_generic_plan would save about 10 ms more; it is
    left out to keep this change to the join order alone.

    The same settings also plan the receipt, digest and Family-test guards
    that this transaction's writes fire; each starts from the message by
    primary key too, so the written order costs them nothing.

    The settings are transaction-local (set_config's third argument), so
    they end at this submission's commit or rollback. Function plans built
    under them stay cached for the rest of the database session, and a mail
    consumer keeps that session for later messages (jobs/connection_reuse,
    #365), so later messages reuse those plans. That is the point of keeping
    it, and it is harmless: the settings change how the guards are planned,
    never what they decide, and the plans follow each guard's written
    lookup order, which loses nothing (above).
    """
    with connection.cursor() as cursor:
        for name, value in SUBMISSION_PLANNER:
            cursor.execute("SELECT set_config(%s, %s, true)", [name, value])


def begin_submission(
    identifier,
    claim,
    *,
    private,
    public_origin,
    metadata_only=False,
    configuration_id=None,
    nested=False,
    provider_seconds=None,
):
    """Resolve private content only under final admission, then commit before IO.

    A None return means cancellation, coalescing or a pause, not acceptance.
    Rerendering is restricted to definitely unsent states; uncertain payloads
    remain immutable until explicit reconciliation.

    ``nested`` lets the bulk send (#430, jobs/family_mail_bulk.py) run this
    inside its own lock transaction, which commits several submissions at
    once before any is sent; ``provider_seconds`` is then this message's
    deadline, later for messages further back in the batch.
    """
    if connection.in_atomic_block and not nested:
        raise StorageInvariantError("Family submission must commit independently.")
    from .family_mail_dispatch_content import current_content

    with work_transaction():
        task = lock_task_claim(claim)
        message = bound_dispatch(_status(task))
        if message.pk != identifier or message.state not in {"pending", "retry_wait"}:
            raise PermissionError("Family delivery is not unsent.")
        row = (
            None
            if message.purpose in UNSCHEDULED_PURPOSES
            else ScheduleOccurrence.objects.select_related(
                "definition", "revision"
            ).get(pk=message.semantic_key)
        )
        reason = disposition(message, check_recipient=True)
        if reason == "delivery_paused":
            scope = _scope(message.campaign_id, share=True)
            if (
                message.pause_hold_id is None
                or message.pause_version != scope.campaign.pause_version
            ):
                hold_message(
                    message_id=message.pk,
                    expected_version=message.version,
                    command_id=uuid4(),
                    actor_id=claim.worker_id,
                    correlation_id=claim.run_id,
                    pause_version=scope.campaign.pause_version,
                    admit=lambda action, identity, status: (
                        lock_task_claim(claim) is not None
                        and action == "hold"
                        and status.message_id == message.pk
                        and disposition(message) == "delivery_paused"
                    ),
                )
            return None
        if reason:
            cancel_unsent(message.pk, claim, reason=reason)
            if row is not None and row.state == "pending":
                _occurrence_change(row, claim, state="skipped", reason=reason)
            return None
        # The no-send caller has not loaded Workspace credentials. A resumed
        # scope must not promote that caller into a submitting provider attempt.
        if metadata_only:
            return None
        if (
            configuration_id is not None
            and not SystemConfiguration.objects.filter(
                active_configuration_id=configuration_id
            ).exists()
        ):
            raise FamilyDeliveryHeld("Family delivery configuration changed.")
        # The submission writes only its message, occurrence and Task rows,
        # never the runtime or credential rows, so admission shares them.
        if row is None:
            scope = _scope(message.campaign_id, share=True)
        else:
            decision = plan_family(
                claim, family_id=message.family_id, worker_id=claim.worker_id
            )
            if decision.held:
                raise FamilyDeliveryHeld("Family delivery recovery is held.")
            if decision.selected != row.pk:
                return None
            scope, _ = _planning_scope(message.campaign_id, share=True)
        if message.pause_hold_id is not None:
            release_message_hold(
                message_id=message.pk,
                expected_version=message.version,
                command_id=uuid4(),
                actor_id=claim.worker_id,
                correlation_id=claim.run_id,
                admit=lambda action, identity, status: (
                    lock_task_claim(claim) is not None
                    and action == "release_hold"
                    and status.message_id == message.pk
                    and disposition(message) is None
                ),
            )
            message.refresh_from_db()
        if message.purpose == "admin_report":
            from .report_dispatch import current_report_content

            render, sealed, mail = current_report_content(message, scope)
        elif message.purpose == "admin_report_test":
            from .report_test_dispatch import current_test_content

            render, sealed, mail = current_test_content(message, scope)
        elif message.purpose == "receipt":
            from .receipt_dispatch import current_receipt_content

            render, sealed, mail = current_receipt_content(
                message, scope, public_origin=public_origin
            )
        else:
            # Scheduled mail renders the occurrence revision's template; a test
            # renders the template record its Admin ticket named.
            if row is None:
                from .family_test_dispatch import family_test_template

                template = family_test_template(message)
            else:
                template = UUID(row.revision.values["template_version"])
            render, sealed, mail = current_content(
                message,
                template,
                scope,
                claim=claim,
                private=private,
                public_origin=public_origin,
            )

        def admit(action, identity, status, proposal=None):
            lock_task_claim(claim)
            return (
                action in {"prepared", DeliveryAction.SUBMIT}
                and status.message_id == message.pk
                and disposition(message, check_recipient=True) is None
            )

        # Only the guarded writes below need it; see plan_submission_guards.
        plan_submission_guards()
        prepared = prepare_message(
            message_id=message.pk,
            expected_version=message.version,
            command_id=uuid4(),
            actor_id=claim.worker_id,
            correlation_id=claim.run_id,
            render=render,
            sealed=sealed,
            admit=admit,
        )
        if row is not None:
            _occurrence_change(
                row,
                claim,
                state="running",
                task_id=claim.run_id,
                worker_id=claim.worker_id,
                fence=claim.fence,
                attempts=row.attempts + 1,
                heartbeat_at=database_now(),
                lease_expires_at=task.lease_expires_at,
                reason="provider_submission",
            )
        status = change_message(
            message_id=message.pk,
            action=DeliveryAction.SUBMIT,
            command_id=uuid4(),
            expected_version=prepared.version,
            actor_id=claim.worker_id,
            correlation_id=claim.run_id,
            run_id=claim.run_id,
            task_fence=claim.fence,
            provider_seconds=PROVIDER_SECONDS
            if provider_seconds is None
            else provider_seconds,
            admit=admit,
        )
        message.refresh_from_db()
        return mail, message.provider_deadline, render.configuration_id, status.attempt


# The outbox action recorded for each provider observation. It never maps to
# RETRY_IDEMPOTENT: that action is reserved for a future provider with
# contractual idempotency (#2371; a test pins this).
OUTCOME_ACTIONS = {
    FamilyDeliveryStatus.ACCEPTED: DeliveryAction.ACCEPT,
    FamilyDeliveryStatus.UNKNOWN: DeliveryAction.MARK_UNKNOWN,
    FamilyDeliveryStatus.PERMANENT: DeliveryAction.FAIL_UNACCEPTED,
    FamilyDeliveryStatus.SYSTEMIC: DeliveryAction.FAIL_UNACCEPTED,
    FamilyDeliveryStatus.TRANSIENT: DeliveryAction.RETRY_UNACCEPTED,
    FamilyDeliveryStatus.UNAVAILABLE: DeliveryAction.RETRY_UNACCEPTED,
}


def finish_submission(identifier, claim, result, *, hold=False):
    """Keep actual observations even if configuration/lifecycle changed in flight.

    ``hold`` is for a message the bulk send (#430) committed as submitting
    but released before launching it (a pause, outage hold, scope change or
    its deadline): it was definitely never sent, so like the single path's
    admission holds it does not spend the message's attempt budget. Changed
    mode, epoch or revision, or a Testing message held by a closed go-live
    gate, still fail it (definitively unsent, never unknown).
    """
    if not isinstance(result, FamilyDeliveryResult):
        raise TypeError("An explicit Family provider observation is required.")
    with work_transaction():
        message = bound_dispatch(_status(lock_task_claim(claim)))
        if (
            message.pk != identifier
            or (message.state, message.run_id, message.task_fence, message.worker_id)
            != ("submitting", claim.run_id, claim.fence, claim.worker_id)
            or result.recipient_count != len(message.render.routed_recipients)
        ):
            raise PermissionError("Family outcome does not own its submitted attempt.")
        action = OUTCOME_ACTIONS[result.status]
        row = (
            None
            if message.purpose in UNSCHEDULED_PURPOSES
            else ScheduleOccurrence.objects.get(pk=message.semantic_key)
        )
        # Record definitive non-acceptance even when the original scope no longer
        # permits another attempt. Never relabel it as uncertain or accepted.
        if action is DeliveryAction.RETRY_UNACCEPTED:
            runtime = SystemConfiguration.objects.get()
            population = CampaignCredentialState.objects.get(
                campaign_id=message.campaign_id
            )
            if (
                # A sending-limit refusal is not the message's fault, so it
                # does not spend the attempt budget.
                (not hold and budget_spent(message, result))
                or policy_refused_test(message, result)
                # Testing mail cannot wait out a closed go-live gate: SQL
                # admits no retry of it then (stewardship_outbox_state_v1),
                # and go-live retires its Testing work anyway. Asking for one
                # would leave a definitely unsent email as "not sure".
                or (message.routing == "testing_override" and population.go_live_gate)
                or runtime.mode != message.mode
                or (
                    message.mode == "testing"
                    # A report email test (#2036) is bound to no epoch: its
                    # scope is rechecked before each submission instead.
                    and message.purpose != "admin_report_test"
                    and population.rehearsal_epoch_id
                    != (
                        message.rehearsal_epoch_id
                        if row is not None
                        else _report_epoch(message)
                    )
                )
                or (
                    row is not None
                    and row.revision_id != row.definition.current_revision_id
                )
            ):
                action = DeliveryAction.FAIL_UNACCEPTED

        def admit(candidate, identity, status, proposal):
            lock_task_claim(claim)
            return candidate is action and status.message_id == message.pk

        # The acceptance below scrubs the message's sealed code-and-link
        # reference; a follow-up to addresses refused for now keeps a copy
        # (#806, jobs/address_retry.py).
        sealed = (message.sealed_substitutions, message.sealed_key_id)
        # Statistics a database refuses are dropped, never the outcome.
        result_status = settle_with_stats(
            lambda evidence: change_message(
                message_id=message.pk,
                action=action,
                command_id=uuid4(),
                expected_version=message.version,
                actor_id=claim.worker_id,
                correlation_id=claim.run_id,
                evidence=evidence,
                admit=admit,
                **(
                    {
                        "retry_seconds": family_retry_seconds(
                            message.pk, message.attempt, result
                        )
                    }
                    if action is DeliveryAction.RETRY_UNACCEPTED
                    else {}
                ),
            ),
            result,
            semantic_key=message.semantic_key,
        )
        target = {
            DeliveryAction.ACCEPT: "succeeded",
            DeliveryAction.MARK_UNKNOWN: "delivery_unknown",
            DeliveryAction.FAIL_UNACCEPTED: "failed",
            DeliveryAction.RETRY_UNACCEPTED: "pending",
        }[action]
        if row is not None:
            _occurrence_change(
                row,
                claim,
                state=target,
                lease_expires_at=None,
                reason="smtp_" + result.status.value,
            )
        if action is DeliveryAction.ACCEPT and row is not None:
            ScheduleFulfillment.objects.create(
                definition_id=row.definition_id,
                mode=row.mode,
                target=row.target,
                slot=row.slot,
                disposition="delivered",
                occurrence_id=row.pk,
                actor_id=claim.worker_id,
                correlation_id=claim.run_id,
            )
        if message.mode == "production" and message.family_id is not None:
            from .recipient_suppressions import record_refusal

            event = OutboxEvent.objects.get(
                message_id=message.pk, version=result_status.version
            )
            for index in result.permanent:
                record_refusal(
                    event_id=event.pk,
                    address=message.render.routed_recipients[index],
                    actor_id=claim.worker_id,
                    correlation_id=claim.run_id,
                )
            from .address_retry import follows_up, open_follow_up

            # Accepted, but some addresses refused only for now: send them
            # the same email later, and only them (#806). Never undoes the
            # acceptance: a follow-up that cannot be opened is only logged.
            if action is DeliveryAction.ACCEPT and follows_up(message, result):
                open_follow_up(
                    event_id=event.pk,
                    claim=claim,
                    sealed=sealed[0],
                    sealed_key=sealed[1],
                )
        return result_status


def _report_epoch(message):
    """Read only the immutable response namespace while settling an attempt."""
    if message.purpose == "admin_report":
        from .report_dispatch import bound_report

        return bound_report(message).rehearsal_epoch_id
    if message.purpose == "family_test":
        from .family_test_dispatch import bound_family_test

        return bound_family_test(message).rehearsal_epoch_id
    from .receipt_dispatch import bound_receipt

    return bound_receipt(message).rehearsal_epoch_id
