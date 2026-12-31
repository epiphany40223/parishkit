"""Atomically reject a failed read and settle only its exact live Task claim.

Cleanup may finish after ordinary source admission closes, but it can only
reject this claim's unpromoted observation, release its lease and record a
verified failure/wait. It cannot load, stage, promote or use a new credential.
"""

import logging
from dataclasses import dataclass, field
from uuid import UUID

import requests
from django.db import connection

from parishkit.parishsoft import ParishSoftAPIError
from parishkit.parishsoft_pagination import (
    IncompleteSourceCollection,
    ShiftedSourceScan,
    SourceLoadBudgetExceeded,
)
from parishkit.parishsoft_source import SourceOrganizationMismatch
from parishkit.parishsoft_transport import (
    InvalidSourceResponse,
    SourceTransportError,
    SourceTransportTimeout,
)
from parishkit.retry import RetryError, TransientRetryError
from parishkit.stewardship.accounts.authority import AuthorityChanging
from parishkit.stewardship.accounts.cryptography import CryptographicError
from parishkit.stewardship.audit.schemas import ContextKind, Outcome
from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.dispatch import Execution
from parishkit.stewardship.jobs.ownership import lock_task_claim
from parishkit.stewardship.jobs.storage import _status, change_run
from parishkit.stewardship.observability import (
    Event,
    correlation,
    debug_logging_enabled,
    emit,
)
from parishkit.stewardship.storage import StorageInvariantError

from .attempts import _bindings
from .canonical import (
    GivingOwnersDisagree,
    InvalidSourcePayload,
    InvalidSourceRecord,
    SourceReferenceSkew,
)
from .drop_acceptance import AcceptanceLapsed
from .drop_counts import record_drop_counts
from .drop_examples import record_drop_examples
from .errors import (
    SourceAuthorityChanging,
    SourceCredentialChanged,
    SourceScopeChanged,
)
from .leases import SourceLeaseUnavailable, release_source, verify_source
from .loading import DestructiveSourceChange, ShortContactList
from .models import SourceMutationLease
from .outcomes import (
    MAX_AUTOMATIC_ATTEMPTS,
    _request,
    completed_snapshot,
    counted_attempt,
    failure_action,
    fallback_state,
    retry_delay,
)
from .refresh_models import SourceRefreshAttempt
from .rejection import reject_snapshot


@dataclass(frozen=True)
class ReadFailure:
    """Closed classification contains neither exception text nor provider payloads."""

    retry: bool
    contention: bool
    event: Event
    # What failed, a closed word (audit.schemas.FAILURES), and for a
    # ParishSoft error answer its HTTP status, so System logs can say which
    # call failed and why (#633).
    failure: str
    status: int | None = None
    # For a destructive change: the closed measure name and its before/after
    # counts, logged so the operator can see what dropped (see loading.py).
    loss: tuple | None = None
    # For a destructive change: every count the load was checked on
    # (loading.CountCheck), recorded with the refusal (ADM-13).
    checks: tuple = ()
    # For a refresh refused because the Administrator's one-time acceptance
    # it was loaded under had lapsed before promotion (#530): that
    # acceptance's UUID, logged as the reason.
    lapsed: UUID | None = None
    # For a contact list refused as cut short (#387 M4): its counts, in
    # loading.CONTACT_COVERAGE_FIELDS order, logged so the operator can tell
    # a short read from a real ParishSoft change.
    coverage: tuple | None = None
    # For a destructive change: the refused load's counted keys
    # (drop_examples.counted_keys), from which a few example Families are
    # recorded with the refusal (ADM-13 PR 5c). Parish identifiers, so never
    # logged; excluded from the dataclass's repr for the same reason.
    counted: dict = field(default_factory=dict, repr=False)
    # For a shifted read (#2911): which consistency check failed and on
    # which collection, as (check, collection), closed words
    # (parishsoft_pagination.SHIFT_CHECKS, SOURCE_COLLECTIONS) or None when
    # the error did not name one. Logged with the failure.
    shift: tuple | None = None
    # For a dangling reference (#2911): the record to look up in ParishSoft,
    # as (kind, numeric source ID) (canonical.RECORD_KINDS), or None. Only
    # a closed word and a number, never a name; logged with the failure.
    record: tuple | None = None
    # For a gift or pledge refused as invalid data (#4166): that record, as
    # (kind, ID, fund ID, date or None) (canonical.valid_refused_record).
    # Apart from ``record``: the durable entry's SQL check admits a record
    # only for a dangling reference, so this one goes to the worker's log
    # alone (``emit_refused_giving``).
    refused: tuple | None = None
    # For a load refused because too many gifts and pledges name a Member of
    # another Family (#4166): how many of how many. Worker's log alone too.
    disagreement: tuple | None = None


def classify_read_failure(error, *, has_source_claim):
    """Classify known read errors only; uncertain drainage/lost ownership propagate."""
    if debug_logging_enabled():
        # The operational event records only the category; say which check failed.
        logging.getLogger("parishkit.stewardship.debug").debug(
            "source read failure", exc_info=(type(error), error, error.__traceback__)
        )
    seen = set()
    while isinstance(error, RetryError):
        if id(error) in seen:
            return None
        seen.add(id(error))
        error = error.last_exception
    if isinstance(error, SourceOrganizationMismatch):
        return ReadFailure(
            False, False, Event.SOURCE_TENANT_MISMATCH, "organization_mismatch"
        )
    if isinstance(error, DestructiveSourceChange):
        return ReadFailure(
            False,
            False,
            Event.SOURCE_DESTRUCTIVE_CHANGE,
            "destructive_change",
            loss=error.loss,
            checks=error.checks,
            lapsed=error.acceptance if isinstance(error, AcceptanceLapsed) else None,
            counted=error.counted,
        )
    if isinstance(error, ShiftedSourceScan):
        # The provider's paging moved mid-scan (validated 2026-09-28: the same
        # full load failed once and passed on five immediate re-runs). Retry
        # the whole read within the bounded provider-failure allowance.
        return ReadFailure(
            True,
            False,
            Event.SOURCE_PROVIDER_FAILED,
            "shifted_scan",
            coverage=error.coverage if isinstance(error, ShortContactList) else None,
            shift=(error.check, error.collection)
            if error.check is not None or error.collection is not None
            else None,
            record=error.record if isinstance(error, SourceReferenceSkew) else None,
        )
    if isinstance(error, SourceLoadBudgetExceeded):
        # ParishSoft answered too slowly for the load to finish in its time
        # (#387): a provider timeout, retried within the same allowance,
        # not invalid data.
        return ReadFailure(
            True, False, Event.SOURCE_PROVIDER_FAILED, "provider_timeout"
        )
    for kind, failure in (
        (InvalidSourcePayload, "invalid_payload"),
        (IncompleteSourceCollection, "incomplete_collection"),
        (InvalidSourceResponse, "invalid_response"),
    ):
        if isinstance(error, kind):
            return ReadFailure(
                False,
                False,
                Event.SOURCE_INVALID,
                failure,
                refused=error.record
                if isinstance(error, InvalidSourceRecord)
                else None,
                disagreement=error.disagreement
                if isinstance(error, GivingOwnersDisagree)
                else None,
            )
    if isinstance(error, SourceLeaseUnavailable):
        return ReadFailure(True, True, Event.SOURCE_HELD, "lease_unavailable")
    if isinstance(error, (AuthorityChanging, SourceAuthorityChanging)):
        # A configuration change that did not finish activating while this
        # read waited for it (#429). It is held like a scope change, but as
        # contention: an unfinished change is the installer's to complete,
        # and it must not use up the bounded provider-failure allowance.
        return ReadFailure(True, True, Event.SOURCE_HELD, "configuration_activating")
    if isinstance(error, SourceScopeChanged):
        return ReadFailure(True, False, Event.SOURCE_HELD, "scope_changed")
    if isinstance(error, (CryptographicError, SourceCredentialChanged)):
        # Pre-claim credential intake cannot succeed without an operator repair.
        # A post-load key-inventory rotation may instead require a bounded retry.
        return ReadFailure(
            has_source_claim,
            False,
            Event.SOURCE_CREDENTIAL_FAILED,
            "credential_changed"
            if isinstance(error, SourceCredentialChanged)
            else "credential_unreadable",
        )
    if isinstance(error, ParishSoftAPIError):
        status = error.status_code
        return ReadFailure(
            status in {429, 500, 502, 503, 504},
            False,
            Event.SOURCE_PROVIDER_FAILED,
            "provider_status",
            # Only a real HTTP status is recorded; the log refuses others.
            status=status if type(status) is int and 100 <= status <= 599 else None,
        )
    # A request cut off at its own limit is a connection error to the retry
    # layer, but ParishSoft may only have been slow (#4440).
    if isinstance(error, (requests.Timeout, TimeoutError, SourceTransportTimeout)):
        return ReadFailure(
            True, False, Event.SOURCE_PROVIDER_FAILED, "provider_timeout"
        )
    if isinstance(
        error,
        (
            SourceTransportError,
            requests.ConnectionError,
            requests.Timeout,
            TransientRetryError,
            TimeoutError,
            ConnectionError,
        ),
    ):
        return ReadFailure(
            True, False, Event.SOURCE_PROVIDER_FAILED, "provider_unreachable"
        )
    return None


def failure_context(decision, result, *, attempt, action):
    """The ``failure`` context a settled source read failure records (#633).

    ``result`` is the task's new status after ``action`` (``change_run``);
    ``attempt`` is the attempt that failed, as the allowance counts it
    (``outcomes.counted_attempt``) for a provider failure. A retry says when
    it runs again and how many automatic attempts a provider failure gets; a
    held read (contention) waits without using them. Closed words, numbers and ids
    only: no provider text.
    """
    retry = action == "retryable_failure"
    context = {
        "failure": decision.failure,
        "task_id": result.run_id,
        "version": result.version,
        "attempt": attempt,
        "outcome": Outcome.RETRY
        if retry
        else Outcome.FAILED
        if action == "permanent_failure"
        else Outcome.CANCELLED,
    }
    if retry:
        context["retry_seconds"] = retry_delay(attempt)
        if not decision.contention:
            context["attempt_limit"] = MAX_AUTOMATIC_ATTEMPTS
    if decision.status is not None:
        context["status"] = decision.status
    if decision.shift is not None:
        # Which check found the shifted read, and on which collection
        # (#2911), so System logs says more than "shifted_scan".
        check, collection = decision.shift
        if check is not None:
            context["shift"] = check
        if collection is not None:
            context["collection"] = collection
    if decision.record is not None:
        # The record a dangling reference names (#2911), so an operator
        # can look it up in ParishSoft and correct it.
        context["record_kind"], context["record"] = decision.record
    return context


def emit_shift(decision, task_id):
    """Name a shifted read's check and collection in the process log (#2911).

    The durable entry holds them too; this WARNING line lets an operator
    reading the worker's log see which check fired without System logs,
    and for a dangling reference the record it names (kind and numeric
    ID). A contact list refused as cut short (``ShortContactList``) is a
    shifted read too, and its line also carries the refusal's counts
    (``source_contact_coverage``): without them an operator cannot tell a
    short read from a real change that persists and needs the drop-limit
    override (runbook: shifted_scan). One line per refusal, so the counts
    are never split from, or hidden behind, the shift. Closed words and
    numbers only; nothing for any other failure.
    """
    if decision.shift is None and decision.coverage is None:
        return
    emit(
        decision.event,
        level=logging.WARNING,
        task_id=task_id,
        source_shift=None
        if decision.shift is None
        else decision.shift + (decision.record or ()),
        source_contact_coverage=decision.coverage,
    )


def emit_refused_giving(decision, task_id):
    """Say in the process log which giving an invalid load was refused for (#4166).

    One gift or pledge, by its kind, ParishSoft record id, fund ID and date,
    so an operator can have it corrected; or how many of how many name a
    Member of another Family. The durable entry says only that a record was
    refused. Nothing for any other failure.
    """
    if decision.refused is not None or decision.disagreement is not None:
        emit(
            decision.event,
            level=logging.CRITICAL,
            task_id=task_id,
            source_refused_record=decision.refused,
            source_giving_disagreement=decision.disagreement,
        )


# The reviewed timeout word for a full load stopped at its own time bound
# (#834; audit.schemas.TIMEOUT_KINDS and stewardship_safe_context_v1).
LOAD_BUDGET = "source_load_budget"


def load_budget_error(error):
    """The SourceLoadBudgetExceeded behind ``error`` (directly, through
    RetryError's last attempt, or as a cause), or None."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, SourceLoadBudgetExceeded):
            return error
        error = (
            error.last_exception
            if isinstance(error, RetryError)
            else error.__cause__ or error.__context__
        )
    return None


def record_load_budget(error, task_id):
    """Write the timeout entry for a load stopped at its time bound (#834).

    What stopped (``source_load_budget``), its limit and how long the load
    ran, as the client measured them, at WARNING with the task: the same
    shape as every other self-imposed limit (#287). Called before the
    settlement, so a settlement that fails still leaves the entry; does
    nothing for any other failure. Recording never raises.
    """
    from parishkit.stewardship.audit.timeouts import record_timeout

    stopped = load_budget_error(error)
    if stopped is None:
        return
    record_timeout(
        Event.TASK_TIMED_OUT,
        what=LOAD_BUDGET,
        level="WARNING",
        task_id=task_id,
        limit_seconds=stopped.limit_seconds,
        elapsed_seconds=stopped.elapsed_seconds,
    )


def settle_failed_read(execution, error, *, source_claim=None):
    """Commit rejection, release, Task disposition and safe diagnostic as one unit.

    Known failure classification originates in the compiled worker's caught
    exception, not a broker/browser flag. A fallback dependency, promoted
    observation, lost fence or unconfirmed drain can never use this path.
    Unknown exceptions propagate without manufacturing a terminal outcome.
    """
    if not isinstance(execution, Execution) or not isinstance(error, BaseException):
        raise TypeError("Source failure requires its execution and actual exception.")
    decision = classify_read_failure(error, has_source_claim=source_claim is not None)
    if decision is None:
        raise error
    if connection.in_atomic_block:
        raise StorageInvariantError(
            "Source failure must own its settlement transaction."
        )
    if source_claim is not None:
        _bindings(execution, source_claim)
    with execution.control.lock, correlation(execution.correlation_id):
        record_load_budget(error, execution.claim.run_id)
        execution.control.check(allow_drain=True)
        with work_transaction():
            row = lock_task_claim(execution.claim)
            status = _status(row)
            _request(status)
            if (
                completed_snapshot(status) is not None
                or fallback_state(status) is not None
            ):
                raise StorageInvariantError(
                    "Completed/dependent work has another outcome owner."
                )
            attempt = (
                SourceRefreshAttempt.objects.select_related("snapshot")
                .filter(
                    task=row,
                    task_fence=execution.claim.fence,
                )
                .first()
            )
            if source_claim is not None:
                verify_source(source_claim)
                if attempt is not None:

                    def admit_rejection(action, snapshot):
                        """Permit only this historical claim's rejection."""
                        _request(status)
                        return action == "reject" and snapshot.pk == attempt.snapshot_id

                    reject_snapshot(
                        attempt.snapshot_id, source_claim, admit=admit_rejection
                    )
                release_source(source_claim)
            else:
                lease = SourceMutationLease.objects.select_for_update().get(
                    singleton=True
                )
                if attempt is not None or (
                    lease.owner_id == row.pk
                    and lease.task_fence == execution.claim.fence
                ):
                    raise StorageInvariantError(
                        "Source failure must retain its source claim."
                    )
            # A hold keeps the raw claim count for its back-off; a provider
            # failure counts only claims that reached ParishSoft (#386, L1).
            counted = (
                status.attempt
                if decision.contention
                else counted_attempt(status, execution.claim.fence)
            )
            action = failure_action(
                counted, retry=decision.retry, contention=decision.contention
            )
            retry = action == "retryable_failure"

            def admit_failure(candidate_action, candidate):
                """Verify this classified claim and its rejected/no-effect state."""
                _request(candidate)
                return (
                    candidate_action == action
                    and candidate == status
                    and completed_snapshot(candidate) is None
                    and fallback_state(candidate) is None
                    and not SourceRefreshAttempt.objects.filter(
                        task_id=candidate.run_id,
                        task_fence=candidate.fence,
                    )
                    .exclude(snapshot__state="rejected")
                    .exists()
                )

            result = change_run(
                run_id=row.pk,
                expected_version=row.version,
                action=action,
                actor_id=execution.claim.worker_id,
                correlation_id=execution.correlation_id,
                fence=execution.claim.fence,
                admit=admit_failure,
                **(
                    {"retry_seconds": retry_delay(counted)}
                    if action == "retryable_failure"
                    else {}
                ),
            )
            operational(
                decision.event,
                level=("INFO" if decision.event is Event.SOURCE_HELD else "WARNING")
                if retry
                else "CRITICAL",
                schema=ContextKind.FAILURE,
                context=failure_context(
                    decision, result, attempt=counted, action=action
                ),
            )
            if decision.checks and attempt is not None:
                # Every count the refused load was checked on, with the
                # refusal itself, so the System health page and a later
                # acceptance read them from this record, not the log.
                record_drop_counts(
                    attempt.pk, decision.checks, actor_id=execution.claim.worker_id
                )
                # A few example Families for the Administrator to check in
                # ParishSoft (ADM-13 PR 5c). Best effort: a failure here is
                # logged without them and never undoes the refusal.
                record_drop_examples(
                    attempt.pk,
                    decision.checks,
                    decision.counted,
                    task_id=execution.claim.run_id,
                )
        if decision.loss is not None:
            # The durable event above has no place for this detail, so the
            # process log names the count that fell and its before and after
            # values (counts only, never parish data). It is not debug output.
            emit(
                decision.event,
                level=logging.CRITICAL,
                task_id=result.run_id,
                source_loss=decision.loss,
            )
        if decision.lapsed is not None:
            # The durable event says only "destructive_change"; name the
            # lapsed acceptance as the reason, so the operator can tell it
            # from a new drop (an identifier only, never parish data).
            emit(
                decision.event,
                level=logging.CRITICAL,
                task_id=result.run_id,
                source_acceptance_lapsed=decision.lapsed,
            )
        # Likewise a shifted read's check and collection, and a contact list
        # refused as cut short's counts, on one line (emit_shift).
        emit_shift(decision, result.run_id)
        # And the giving an invalid load was refused for (#4166).
        emit_refused_giving(decision, result.run_id)
        execution.control.finished.set()
        return result
