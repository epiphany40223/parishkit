"""Isolated Administrator-routed MAIL execution with bounded retries and no recursion.

One execution serves every compiled alert owner; the owner supplies the
purpose, recipient rule, current content and private helper.
"""

import logging
from functools import partial
from pathlib import Path

from django.db import connection, connections

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.configuration_models import AppliedIntegration
from parishkit.stewardship.accounts.integration_selection import switching
from parishkit.stewardship.accounts.key_files import file_fingerprint, read_private
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
    ProviderHealth,
)
from parishkit.stewardship.operational_delivery_process import (  # noqa: F401
    submit_operational_mail,
)
from parishkit.stewardship.provider_checks import ProviderCheckDrainFailure
from parishkit.stewardship.runtime_background import mail_authority
from parishkit.stewardship.sender_name import configured_sender_name
from parishkit.stewardship.storage import StorageInvariantError

from .dispatch import Handler, RecoveryPlan
from .family_mail_delivery_tasks import (
    DeliveryCircuit,
    _defer_held,
    mark_hold,
    preparation_attempts,
)
from .family_mail_dispatch import (
    MAX_ATTEMPTS,
    FamilyDeliveryHeld,
    result_retry_seconds,
    retry_delay,
)
from .operational_dispatch import (
    begin_submission,
    bound_operational,
    cancel_reason,
    cancel_unsent,
    cohort_state,
    finish_submission,
    recover_submission,
)
from .operational_owner import OPERATIONAL
from .outcome_storage import store_outcome
from .ownership import database_now, lock_task_claim
from .phases import TaskPhase
from .queues import WorkQueue
from .storage import _status

LOG = logging.getLogger(__name__)


def recovery_plan(status, owner=OPERATIONAL):
    """Only definitive unsent work may retry; abandoned submissions stay uncertain."""
    message = bound_operational(status, owner)
    if status.state != "abandoned":
        raise PermissionError(f"{owner.label} recovery requires abandonment.")
    if message.state == "submitting":
        if message.provider_deadline > database_now():
            return None
        recover_submission(status, owner)
        return RecoveryPlan("recovery_fail")
    action = {
        "delivered": "recovery_complete",
        "cancelled": "recovery_cancel",
        "delivery_unknown": "recovery_fail",
        "permanent_failure": "recovery_fail",
        "pending": "recovery_retry",
        "retry_wait": "recovery_retry",
    }[message.state]
    if action == "recovery_retry" and preparation_attempts(status) >= MAX_ATTEMPTS:
        action = "recovery_fail"
    return (
        RecoveryPlan(action, 30) if action == "recovery_retry" else RecoveryPlan(action)
    )


def admit_task(action, status, *, store, circuit, owner=OPERATIONAL):
    """Preserve drainage even after configuration changes or recipient revocation."""
    message = bound_operational(status, owner)
    if action in {"heartbeat", "progress", "lease_expired"}:
        return True
    if action == "recovery_hint" and status.state == "running":
        return True
    if action.startswith("recovery_"):
        if message.state == "submitting":
            return (
                action == "recovery_hint"
                and message.provider_deadline <= database_now()
            )
        plan = recovery_plan(status, owner)
        return plan is not None and (action == "recovery_hint" or action == plan.action)
    if action == "complete":
        return message.state == "delivered"
    if action == "safe_cancel":
        return message.state == "cancelled"
    if action == "permanent_failure":
        return message.state in {"permanent_failure", "delivery_unknown"} or (
            message.state in {"pending", "retry_wait"}
            and preparation_attempts(status) >= MAX_ATTEMPTS
        )
    if action == "retryable_failure":
        return message.state in {"pending", "retry_wait"}
    if message.state not in {"pending", "retry_wait"}:
        return action == "effect" or (
            message.state != "submitting" and action in {"hint", "claim"}
        )
    if action not in {"hint", "claim", "effect"}:
        return False
    # A held message (a Ministry leader email while mail is paused, in
    # either mode, #531) is not claimed: each claim would only find the hold again and
    # retry in 30 seconds, writing Task events for as long as the pause lasts.
    # The scheduler's due scan offers it again after Resume. A claim taken
    # before the pause still meets the hold at its effect (current_mail).
    if action != "effect" and owner.held is not None and owner.held(message):
        return False
    complete, failed = cohort_state(message, owner)
    if not complete:
        return failed
    if circuit.blocks_new_send():
        return False
    # Of several waiting alerts of one incident the newest goes first (#4434).
    # The scheduler never claims, so only the mail process asks, which may read
    # the addresses; until then a hint is refused here, writing nothing.
    if action == "claim" and owner.gives_way is not None and owner.gives_way(message):
        return False
    try:
        runtime = mail_authority(store)
    except ConfigError:
        if action == "effect":
            raise FamilyDeliveryHeld(
                f"{owner.label} configuration requires recovery."
            ) from None
        return False
    return action == "effect" or _channels_configured(runtime)


def _channels_configured(runtime):
    """Missing configuration holds unsent work without consuming provider attempts."""
    return (
        AppliedIntegration.objects.filter(
            configuration_id=runtime.active_configuration_id,
            kind__in=("email", "google_workspace"),
        ).count()
        == 2
    )


def delivery_handler(
    store,
    *,
    credential_path=None,
    scheduler=False,
    owner=OPERATIONAL,
    session=None,
    bulk=None,
):
    """Only MAIL owns a mounted credential; schedulers receive metadata callbacks.

    For the Ministry leader email owner, ``session`` (a weekly helper
    session) and ``bulk`` (the bulk send's BulkSettings) attach its batched
    drain (#2417, jobs/leader_email_bulk.py), which shares this handler's
    circuit. Other owners, schedulers and a call without both keep only the
    per-task path.
    """
    if type(scheduler) is not bool or (
        not scheduler and not isinstance(credential_path, Path)
    ):
        raise TypeError(f"{owner.label} mail requires its compiled service profile.")
    # Alerts must recover without a human restarting an otherwise healthy,
    # heartbeating process. Only new sends consult this finite cooldown.
    circuit = DeliveryCircuit(recovery_seconds=300)

    def unavailable(execution):
        """No scheduler callback can be used to open a private provider pipe."""
        raise PermissionError(f"Schedulers cannot submit {owner.label.lower()} mail.")

    handler = Handler(
        WorkQueue.MAIL,
        partial(admit_task, store=store, circuit=circuit, owner=owner),
        unavailable
        if scheduler
        else partial(
            _execute,
            store=store,
            credential_path=credential_path,
            circuit=circuit,
            owner=owner,
        ),
        recover=partial(recovery_plan, owner=owner),
        scope=work_transaction,
    )
    if scheduler or owner.purpose != "leader_email":
        return handler
    from .family_mail_bulk import with_bulk
    from .leader_email_bulk import leader_bulk

    return with_bulk(
        handler,
        leader_bulk(
            handler,
            leader=owner,
            store=store,
            credential_path=credential_path,
            circuit=circuit,
            session=session,
            settings=bulk,
        ),
    )


def _check(execution):
    """Drain one already-started attempt while retaining no idle database socket."""
    try:
        execution.check_inflight()
    finally:
        connections.close_all()


def _execute(execution, *, store, credential_path, circuit, owner):
    """Pin credentials, commit the attempt, submit privately, and retain certainty."""
    if connection.in_atomic_block or not execution.control.active:
        raise StorageInvariantError(
            f"{owner.label} mail requires maintained ownership."
        )
    execution.progress(0, 0, phase=TaskPhase.PREPARING)
    submitted = launched = False
    try:
        with execution.effect():
            message = bound_operational(
                _status(lock_task_claim(execution.claim)), owner
            )
            if message.state in {"pending", "retry_wait"}:
                reason = cancel_reason(message, owner)
                if reason is not None:
                    cancel_unsent(message, execution.claim, reason=reason, owner=owner)
                    message.refresh_from_db()
            terminal = {
                "delivered": "complete",
                "cancelled": "safe_cancel",
                "permanent_failure": "permanent_failure",
                "delivery_unknown": "permanent_failure",
            }.get(message.state)
            if terminal is None:
                runtime = mail_authority(store)
                if not _channels_configured(runtime):
                    raise FamilyDeliveryHeld(
                        f"{owner.label} mail channel is not configured."
                    )
                configuration_id = runtime.active_configuration_id
                workspace = AppliedIntegration.objects.get(
                    configuration_id=configuration_id, kind="google_workspace"
                )
                # Display only: the From name is not part of any admission check.
                sender_name = configured_sender_name(configuration_id)
        if terminal is not None:
            execution.transition(terminal)
            return
        candidate = read_private(credential_path)
        if file_fingerprint(candidate) != workspace.credential_fingerprint:
            # Mid-switch to a new key: hold without spending an attempt.
            if switching("google_workspace", file_fingerprint(candidate)):
                raise FamilyDeliveryHeld("Workspace key change is switching.")
            raise PermissionError("Installed Workspace credential differs.")
        execution.check()
        wait = circuit.limit_remaining()
        if wait and owner.purpose == "leader_email":
            # Google refused a leader email at a mailbox limit (here or in the
            # batched drain, which shares this circuit): offering it more
            # would only be refused too. As the Family consumer, defer after
            # the claim (a refused claim would be retried and logged on every
            # scan) and spend no attempt. Other mail classes are unchanged.
            _defer_held(execution, seconds=max(60, int(wait)))
            return
        prepared = begin_submission(
            message.pk,
            execution.claim,
            store=store,
            configuration_id=configuration_id,
            owner=owner,
        )
        if prepared is None:
            execution.transition("safe_cancel")
            return
        mail, deadline, attempt = prepared
        submitted = True
        settings = workspace.settings | {
            "sender": mail.sender,
            "reply_to": mail.reply_to,
            "sender_name": sender_name,
        }
        with work_transaction():
            remaining = (deadline - database_now()).total_seconds()
        connections.close_all()
        result = FamilyDeliveryResult(
            FamilyDeliveryStatus.TRANSIENT, 1, health=ProviderHealth.UNOBSERVED
        )
        if remaining > 0:
            launched = True
            result = owner.submit(
                candidate,
                settings,
                mail,
                seconds=min(30, remaining),
                check=lambda: _check(execution),
            )
    except ProviderCheckDrainFailure:
        raise
    except FamilyDeliveryHeld:
        execution.progress(0, 0, phase=TaskPhase.RECONCILING)
        execution.transition("retryable_failure", retry_seconds=30)
        return
    except Exception:
        if not submitted:
            with work_transaction():
                attempt = preparation_attempts(
                    _status(lock_task_claim(execution.claim))
                )
            if attempt >= MAX_ATTEMPTS:
                LOG.error("%s mail preparation exhausted bounded retries.", owner.label)
                execution.transition("permanent_failure")
            else:
                execution.transition(
                    "retryable_failure", retry_seconds=retry_delay(attempt)
                )
            return
        result = FamilyDeliveryResult(
            FamilyDeliveryStatus.UNKNOWN
            if launched
            else FamilyDeliveryStatus.TRANSIENT,
            1,
            health=ProviderHealth.UNAVAILABLE
            if launched
            else ProviderHealth.UNOBSERVED,
        )

    def settle():
        """Record the outcome and, for a hold, its RECONCILING phase, at once.

        Under the control lock and SQL fence rather than the process-local
        flags, as family_mail_delivery_tasks._settle explains (#382 L3).
        """
        with execution.control.lock, work_transaction():
            outcome = finish_submission(message.pk, execution.claim, result, owner)
            if outcome.state.value == "retry_wait" and (
                result.limit is not None or result.health is ProviderHealth.UNAVAILABLE
            ):
                mark_hold(execution)
        return outcome

    outcome = store_outcome(settle)
    if circuit.observe(result.health):
        # Never feed a failed alert email back into the critical-email producer.
        LOG.error(
            "%s email provider unavailable; further attempts are held.", owner.label
        )
    if outcome.state.value == "retry_wait":
        # A Gmail sending-limit or shared-outage deferral is an admission hold,
        # not a spent preparation attempt (see preparation_attempts); its phase
        # was written with the outcome above.
        execution.transition(
            "retryable_failure", retry_seconds=result_retry_seconds(result, attempt)
        )
    else:
        execution.transition(
            "complete" if outcome.state.value == "delivered" else "permanent_failure"
        )
