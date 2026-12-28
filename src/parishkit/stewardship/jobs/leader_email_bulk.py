"""Ministry leader email batches (#2417): many leader emails per lock turn.

Until #2417 mail dispatch sent each Ministry leader email alone, the way it
sends an Administrator notice: a claim, an effect, a submission, a deadline
read, an outcome and a completion, each its own transaction on the
work-order lock, and a new private helper (so a new sign-in token and SMTP
connection) for every message. Production sent about 15 a minute.

This drain sends them the way the bulk Family send does
(jobs/family_mail_bulk.py), and reuses its batch machinery and limits: one
lock transaction claims several leader emails and commits each one's
"submitting" state, every check the per-task path makes included; the
consumer then sends them one after another over one long-lived weekly helper
(one token, one SMTP connection), outside any transaction; and it records
every outcome and settles every Task before it begins the next batch.

Each email keeps its own Task, claim, fence, lease and outbox rows, written
by the same functions (jobs/operational_dispatch.py) as on the per-task
path, so either path can finish or recover what the other started. Anything
a batch cannot take (a refused or held claim, a cancellation, any error)
rolls back to its savepoint, untouched, and the per-task path handles it
when it is next hinted. Background-processing specification, "Leader email
batches".
"""

import logging
from time import monotonic
from uuid import uuid4

from django.db import connection

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.configuration_models import AppliedIntegration
from parishkit.stewardship.accounts.key_files import file_fingerprint, read_private
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
    ProviderHealth,
    elapsed_ms,
)
from parishkit.stewardship.sender_name import configured_sender_name

from . import family_mail_bulk as bulk
from .connection_reuse import release
from .family_mail_delivery_tasks import _with_stats
from .family_mail_dispatch import (
    LIMIT_RETRY_SECONDS,
    MAILBOX_LIMITS,
    result_retry_seconds,
)
from .models import TaskRun
from .operational_dispatch import (
    begin_submission,
    bound_operational,
    finish_submission,
)
from .outbox_models import OutboxMessage
from .ownership import database_now, lock_task_claim
from .phases import TaskPhase
from .storage import _status

LOG = logging.getLogger(__name__)
TASK_TYPE = "outbox_delivery"


def leader_bulk(handler, *, leader, store, credential_path, circuit, session, settings):
    """Build a mail consumer's leader email drain, or None.

    ``handler`` is the leader owner's MAIL handler and ``leader`` its
    compiled owner (jobs/leader_email_owner.py); ``circuit`` is that
    handler's own provider circuit, so a batch pauses and stops with the
    per-task path. ``session`` is a weekly helper session
    (family_delivery_process.weekly_session) and ``settings`` the bulk send's
    BulkSettings (its batch size B). Without either there is nothing to
    batch over, and every leader email takes the per-task path, as before.
    """
    if session is None or settings is None:
        return None
    from parishkit.stewardship.runtime_background import mail_authority

    from .operational_mail_tasks import _channels_configured

    size = bulk._Size(settings.send_batch)

    def begin_item(run_id, position, context, current):
        """Claim one email's Task and commit its "submitting" state.

        The claim's admission is the registered handler's (the per-task
        path's, with the runtime's authority checks), and the submission is
        the per-task path's own, nested in the batch transaction. Anything
        it would cancel is rolled back and left to the per-task path.
        """
        claim, correlation_id = bulk._claim(
            run_id, current, uuid4(), bulk.SEND_LEASE_SECONDS
        )
        bulk._transition(
            claim,
            correlation_id,
            current,
            "progress",
            progress=(0, 0),
            phase=TaskPhase.PREPARING,
        )
        message = bound_operational(_status(lock_task_claim(claim)), leader)
        if message.state not in {"pending", "retry_wait"}:
            raise bulk._Skip
        begun = monotonic()
        try:
            prepared = begin_submission(
                message.pk,
                claim,
                store=store,
                configuration_id=context["configuration_id"],
                owner=leader,
                nested=True,
                provider_seconds=min(
                    bulk.MAX_DEADLINE_SECONDS,
                    bulk.FIRST_DEADLINE_SECONDS + bulk.DEADLINE_STEP_SECONDS * position,
                ),
            )
        finally:
            context["work"].append(monotonic() - begun)
        if prepared is None:
            # A revoked recipient: the per-task path records the cancellation.
            raise bulk._Skip
        mail, deadline, attempt = prepared
        return bulk._Sending(
            claim, correlation_id, message.pk, mail, deadline, attempt, 1
        )

    def begin(exclude, candidate, current, first):
        """One lock transaction: up to B emails committed as "submitting"."""
        batch = size.limit()
        ids = bulk._candidates(
            TASK_TYPE, batch * 2, exclude, purposes=(leader.purpose,), first=first
        )
        if not ids:
            return None, ()
        context = {"work": []}
        with work_transaction():
            # The lock is held from here: the reads before the first item
            # count against the hold budget and in its timing line.
            locked = monotonic()
            try:
                runtime = mail_authority(store)
            except ConfigError:
                # The per-task path holds every email until recovery.
                return None, ()
            configuration_id = runtime.active_configuration_id
            if not _channels_configured(runtime):
                return None, ()
            workspace = AppliedIntegration.objects.get(
                configuration_id=configuration_id, kind="google_workspace"
            )
            if file_fingerprint(candidate) != workspace.credential_fingerprint:
                # Mid key switch (or a mismatch): the per-task path holds or
                # fails each email as it always has.
                return None, ()
            context.update(
                configuration_id=configuration_id,
                sender_name=configured_sender_name(configuration_id),
                workspace=workspace,
            )
            items, tried, pace = bulk._run_batch(
                ids,
                lambda run_id, position: begin_item(run_id, position, context, current),
                limit=batch,
                started=locked,
            )
            # The clock the provider deadlines were written on, read just
            # before commit, paired with this process's monotonic clock.
            context["db_now"], context["mono"] = database_now(), monotonic()
        context["items"] = items
        bulk._timing(
            "commit", pace, items=len(items), tried=len(tried), work=context["work"]
        )
        return context, tried

    def send_all(context, candidate, pulse):
        """Send each committed email in turn, outside any transaction.

        Until launched an email is definitely unsent, a hold (see
        finish_item). Past the launch cutoff, short of its deadline, while
        the circuit blocks or holds for a mailbox limit, or when the
        per-task path's checks would no longer send it, it is not launched.
        """
        base = context["workspace"].settings
        claimed = context["mono"]
        cut, short = [], []
        for item in context["items"]:
            bulk._beat(pulse)
            started = monotonic()
            remaining = (item.deadline - context["db_now"]).total_seconds() - (
                started - claimed
            )
            item.result, item.held = bulk._unsent(item), "stopped"
            item.stats = {"transport": "batched"}
            if started - claimed >= bulk.SEND_CUTOFF_SECONDS:
                item.held = "cutoff"
                cut.append(item)
                continue
            if remaining < bulk.MIN_LAUNCH_SECONDS:
                item.held = "deadline"
                short.append(started - claimed)
                continue
            if circuit.blocks_new_send():
                item.held = "circuit"
                continue
            wait = circuit.limit_remaining()
            if wait:
                # Google refused an email at a mailbox limit: offering it
                # more would only be refused too. Wait the limit out.
                item.held = "limit"
                item.retry_seconds = max(60, int(wait))
                continue
            reason = held_now(item.message_id, context["configuration_id"], leader)
            if reason is not None:
                item.held = reason
                continue
            item.held = None
            settings_ = base | {
                "sender": item.mail.sender,
                "reply_to": item.mail.reply_to,
                "sender_name": context["sender_name"],
            }
            # From here on the email may reach Google: until the helper
            # answers, its outcome is unknown, never "unsent".
            item.result = _unknown()
            calling = monotonic()
            try:
                item.result = leader.submit(
                    candidate,
                    settings_,
                    item.mail,
                    seconds=min(30, remaining),
                    check=bulk._lease_check(claimed, item.claim.run_id),
                    session=session,
                )
            except Exception:
                item.result = _unknown()
            finally:
                item.stats.update(submit_ms=elapsed_ms(calling), **session.take_stats())
            if circuit.observe(item.result.health):
                # As the per-task path: never feed a failed email back into
                # the critical-email producer.
                LOG.error(
                    "%s email provider unavailable; further attempts are held.",
                    leader.label,
                )
            if item.result.limit in MAILBOX_LIMITS:
                # As the bulk Family send: hold this consumer's leader drain
                # (this batch and later ones) until the limit has passed.
                wait_seconds = LIMIT_RETRY_SECONDS[item.result.limit]
                if circuit.hold(wait_seconds):
                    # Report a new hold once, not once per refused email.
                    LOG.warning(
                        "Ministry leader emails held: Google's %s sending "
                        "limit; no more are sent for %d seconds.",
                        item.result.limit,
                        wait_seconds,
                    )
        size.sent(context["items"], monotonic() - claimed)
        held = [item for item in context["items"] if item.held]
        if held:
            bulk.DEBUG.debug(
                "leader email batch: %d emails released unsent: %s",
                len(held),
                ", ".join(sorted({item.held for item in held})),
            )
        if cut:
            bulk._record_timeout(
                "lease",
                cut[0].claim.run_id,
                bulk.SEND_CUTOFF_SECONDS,
                monotonic() - claimed,
                len(cut),
            )
        if short:
            bulk._record_timeout(
                "mail_helper",
                context["items"][0].claim.run_id,
                bulk.MIN_LAUNCH_SECONDS,
                max(short),
                len(short),
                helper="weekly_delivery_worker",
            )

    def finish_item(item, current):
        """Record one outcome and settle its Task, as the per-task path does.

        An email held before launch is recorded as definitely unsent with
        ``hold=True``: it spends none of its attempt budget, and its Task
        waits in the RECONCILING phase, as after a limit or outage, which
        the attempt counts leave out. Its next hint starts a leader drain
        again, which batches it if it can still be sent; one whose
        recipient or Testing recipient changed is left by the batch, and the
        per-task path then cancels it. One whose deployment mode changed is
        recorded failed here instead (finish_submission), since SQL admits
        no retry of it.
        """
        result = _with_stats(item.result, item.stats or {})
        held = item.held is not None
        outcome = finish_submission(
            item.message_id, item.claim, result, leader, hold=held
        )
        if outcome.state.value == "retry_wait":
            if (
                held
                or result.limit is not None
                or result.health is ProviderHealth.UNAVAILABLE
            ):
                bulk._transition(
                    item.claim,
                    item.correlation_id,
                    current,
                    "progress",
                    progress=(0, 0),
                    phase=TaskPhase.RECONCILING,
                )
            bulk._transition(
                item.claim,
                item.correlation_id,
                current,
                "retryable_failure",
                retry_seconds=item.retry_seconds
                if held
                else result_retry_seconds(result, item.attempt),
            )
        else:
            bulk._transition(
                item.claim,
                item.correlation_id,
                current,
                "complete"
                if outcome.state.value == "delivered"
                else "permanent_failure",
            )

    def hinted(run_id):
        """Whether a hint is for a leader email (the only drain trigger)."""
        message = (
            TaskRun.objects.filter(pk=run_id, task_type=TASK_TYPE)
            .values_list("domain_request_id", flat=True)
            .first()
        )
        return (
            message is not None
            and OutboxMessage.objects.filter(
                pk=message, purpose=leader.purpose
            ).exists()
        )

    def run(run_id, *, stop=None, owner=None, pulse=None, waiting=None):
        """Drain due leader emails in batches, then return to the hint path.

        ``owner`` is the registered MAIL handler, whose admission (with the
        runtime's authority checks) every claim uses. ``waiting`` sends the
        other due emails before each batch, as in the bulk Family send; the
        invitations and reminders are left to their own drain.
        """
        if connection.in_atomic_block:
            raise RuntimeError("Leader email batches must own their transactions.")
        current = owner or handler
        first = [run_id]

        def step(exclude):
            """One batch: submitting commit, sends, outcome commit."""
            if circuit.blocks_new_send() or circuit.limit_remaining():
                # A limit ends the drain (idle_seconds=0) until it passes.
                return 0, ()
            candidate = read_private(credential_path)
            # Settle retired helpers before anything commits "submitting":
            # failing to reap one is fatal, and must not strand sent mail.
            session.reap()
            context, tried = begin(
                exclude, candidate, current, first.pop() if first else None
            )
            if context is None or not context["items"]:
                return 0, tried
            items = context["items"]
            try:
                send_all(context, candidate, pulse)
            finally:
                # Whatever happened, record what is known: unlaunched
                # emails are unsent.
                for item in items:
                    if item.result is None:
                        item.result, item.held = bulk._unsent(item), "stopped"
                bulk.record_outcomes(
                    items,
                    lambda item: finish_item(item, current),
                    label="Ministry leader email",
                )
            return len(items), tried

        try:
            if not hinted(run_id):
                return 0
            # No idle wait: every email of a request is prepared at once.
            if waiting is not None:
                drained = (*bulk.BULK_PURPOSES, leader.purpose)
                step = waiting.beside(step, drained, stop=stop, pulse=pulse)
            return bulk._drain(step, stop, pulse, idle_seconds=0)
        finally:
            release()

    return run


def held_now(message_id, configuration_id, leader):
    """Why this leader email must not be launched now, or None (no lock).

    A pause, a restore, a role change, a new Testing recipient or a mode
    change commits under the work-order lock, so a batch committed before
    it may still hold "submitting" emails. There is no explicit mode check
    here: a mode change is caught through ``leader.recipient_current``,
    which no longer matches the email's routing. Each is checked here just
    before its send against what the per-task path's submission checks
    (``leader_email_owner._current_mail`` and ``_recipient_current``), and,
    if held, recorded as definitely unsent instead. The SQL guards refuse
    any new "submitting" write.
    """
    runtime = SystemConfiguration.objects.values(
        "active_configuration_id",
        "restore_review_required",
        "current_campaign__delivery_paused",
    ).get()
    message = OutboxMessage.objects.only("id", "mode").get(pk=message_id)
    if runtime["restore_review_required"]:
        return "restore"
    if runtime["active_configuration_id"] != configuration_id:
        return "configuration"
    if runtime["current_campaign__delivery_paused"]:  # Testing too (#531)
        return "paused"
    if not leader.recipient_current(message):
        return "recipient"
    return None


def _unknown():
    """An outcome that may have reached Google: never resent automatically."""
    return FamilyDeliveryResult(
        FamilyDeliveryStatus.UNKNOWN, 1, health=ProviderHealth.UNAVAILABLE
    )
