"""Failed read cleanup is atomic and cannot become a new-work gate bypass."""

import json
from dataclasses import replace
from uuid import uuid4

import pytest
from django.db import transaction

from parishkit.parishsoft import ParishSoftAPIError
from parishkit.parishsoft_pagination import (
    IncompleteSourceCollection,
    SourceLoadBudgetExceeded,
)
from parishkit.parishsoft_transport import (
    InvalidSourceResponse,
    SourceTransportDrainFailure,
    SourceTransportTimeout,
)
from parishkit.stewardship.accounts.cryptography import CryptographicError
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.observability import Event, SafeJsonFormatter
from parishkit.stewardship.source.attempts import begin_refresh_attempt
from parishkit.stewardship.source.canonical import (
    InvalidSourcePayload,
    InvalidSourceRecord,
    SourceReferenceSkew,
)
from parishkit.stewardship.source.failures import settle_failed_read
from parishkit.stewardship.source.leases import (
    SourceLeaseUnavailable,
    reserve_source_request,
)
from parishkit.stewardship.source.models import (
    SourceCurrent,
    SourceMutationLease,
    SourceSnapshot,
)
from parishkit.stewardship.source.snapshots import promote_snapshot
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.system_health import SourceFault, _facts

from ..log_samples import sample as log_sample
from .campaign_builders import add_draft
from .source_builders import command, configured, permit
from .task_logins import task_login
from .test_source_attempts_postgresql import setup, stage
from .test_source_fallback_postgresql import unseeded
from .test_source_requests_postgresql import claim

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def source_singletons():
    """Disposable flush recreates only idle source migration seeds."""
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)


@pytest.mark.parametrize("ready", [False, True])
def test_rejection_release_failure_and_private_free_log_commit_together(
    tmp_path, ready
):
    """A definitive invalid load cannot leave candidate truth or active ownership."""
    credential, execution, lease, *_ = setup(tmp_path)
    attempt = begin_refresh_attempt(execution, lease, credential)
    if ready:
        stage(attempt, execution, lease)
    with execution.effect():
        deadline = reserve_source_request(lease, timeout_seconds=30, safety_seconds=15)
    # As the worker, so the log writer's allow-list is exercised (#389 L2).
    with task_login(ServiceRole.WORKER):
        result = settle_failed_read(
            execution, InvalidSourcePayload("PRIVATE-CENSUS"), source_claim=lease
        )
    assert result.state == "failed" and execution.control.finished.is_set()
    assert SourceSnapshot.objects.get(pk=attempt.snapshot_id).state == "rejected"
    saved = SourceMutationLease.objects.get()
    assert saved.owner_id is None and saved.external_deadline == deadline
    assert SourceCurrent.objects.get().snapshot_id is None
    log = OperationalLog.objects.get(event="source_refresh_invalid")
    assert log.level == "CRITICAL" and log.context["task_id"] == str(result.run_id)
    assert log.correlation_id == execution.correlation_id
    assert "PRIVATE" not in str(OperationalLog.objects.values().get())


def test_a_refused_gift_is_named_in_the_workers_log_and_the_failure_settles(
    tmp_path, caplog
):
    """#4166: the durable entry's SQL check has no place for the record of an
    invalid load, so the entry is as before and the worker's log names it."""
    credential, execution, lease, *_ = setup(tmp_path)
    begin_refresh_attempt(execution, lease, credential)
    error = InvalidSourceRecord(
        "PRIVATE", record=("contribution", 48213, 9, "2026-08-01")
    )
    with (
        caplog.at_level("INFO", logger="parishkit.stewardship"),
        task_login(ServiceRole.WORKER),
    ):
        result = settle_failed_read(execution, error, source_claim=lease)
    assert result.state == "failed"
    log = OperationalLog.objects.get(event="source_refresh_invalid")
    assert log.context["failure"] == "invalid_payload"
    assert not {"record_kind", "record"} & set(log.context)
    named = [
        json.loads(SafeJsonFormatter().format(record))["extra"]
        for record in caplog.records
        if record.name == "parishkit.stewardship"
    ]
    assert [
        line["source_refused_record"]
        for line in named
        if "source_refused_record" in line
    ] == [
        {
            "record_kind": "contribution",
            "record": 48213,
            "fund": 9,
            "date": "2026-08-01",
        }
    ]


def test_scope_change_can_only_reject_and_release_old_read(tmp_path):
    """Closed new-work admission does not prevent narrowly scoped historical cleanup."""
    credential, execution, lease, store, version, actor = setup(tmp_path)
    attempt = begin_refresh_attempt(execution, lease, credential)
    add_draft(store, version, actor)
    with pytest.raises(PermissionError) as error, execution.effect():
        pytest.fail("Old window must not have new-work admission")
    result = settle_failed_read(execution, error.value, source_claim=lease)
    assert result.state == "retry_wait"
    assert SourceSnapshot.objects.get(pk=attempt.snapshot_id).state == "rejected"
    assert SourceMutationLease.objects.get().owner_id is None
    assert SourceCurrent.objects.get().snapshot_id is None


def test_provider_transience_does_not_persist_response_text(tmp_path):
    """The Task retry records a safe category, never endpoint/body diagnostics."""
    credential, execution, lease, *_ = setup(tmp_path)
    begin_refresh_attempt(execution, lease, credential)
    with task_login(ServiceRole.WORKER):
        result = settle_failed_read(
            execution, ParishSoftAPIError(503, "PRIVATE", "PRIVATE"), source_claim=lease
        )
    assert result.state == "retry_wait"
    log = OperationalLog.objects.get(event="source_provider_failed")
    assert log.level == "WARNING" and "PRIVATE" not in str(log.context)


@pytest.mark.parametrize(
    "error,failure",
    [
        (SourceReferenceSkew("PRIVATE-CENSUS"), "shifted_scan"),
        (SourceLoadBudgetExceeded("PRIVATE"), "provider_timeout"),
        (SourceTransportTimeout("PRIVATE"), "provider_timeout"),
    ],
)
def test_skew_and_a_slow_provider_retry_instead_of_failing(tmp_path, error, failure):
    """A record added between two collections' reads, or a load that ran out
    of time, is retried as a provider failure, never a CRITICAL invalid-data
    failure (#387)."""
    credential, execution, lease, *_ = setup(tmp_path)
    attempt = begin_refresh_attempt(execution, lease, credential)
    result = settle_failed_read(execution, error, source_claim=lease)
    assert result.state == "retry_wait"
    assert SourceSnapshot.objects.get(pk=attempt.snapshot_id).state == "rejected"
    assert SourceMutationLease.objects.get().owner_id is None
    log = OperationalLog.objects.get(event="source_provider_failed")
    assert log.level == "WARNING" and log.context["failure"] == failure
    assert not OperationalLog.objects.filter(event="source_refresh_invalid").exists()
    assert "PRIVATE" not in str(log.context)


@pytest.mark.parametrize("wrapped", [False, True])
def test_a_load_stopped_at_its_time_bound_writes_the_timeout_entry(tmp_path, wrapped):
    """What stopped, its limit and the time the load ran, at WARNING with the
    task, admitted by the SQL allow-list (#834); also when the retry layer
    wrapped the error."""
    from parishkit.retry import RetryError

    credential, execution, lease, *_ = setup(tmp_path)
    begin_refresh_attempt(execution, lease, credential)
    error = SourceLoadBudgetExceeded("PRIVATE", limit_seconds=900, elapsed_seconds=903)
    if wrapped:
        error = RetryError("PRIVATE", error)
    settle_failed_read(execution, error, source_claim=lease)
    entry = OperationalLog.objects.get(event="task_timed_out")
    assert entry.level == "WARNING" and entry.schema == "timeout"
    assert entry.context["what"] == "source_load_budget"
    assert entry.context["task_id"] == str(execution.claim.run_id)
    assert (entry.context["limit_seconds"], entry.context["elapsed_seconds"]) == (
        900,
        903,
    )
    assert entry.correlation_id == execution.correlation_id


def test_other_load_bounds_write_no_timeout_entry(tmp_path):
    """A request-count or byte bound is not a time limit."""
    from parishkit.parishsoft_pagination import IncompleteSourceCollection

    credential, execution, lease, *_ = setup(tmp_path)
    begin_refresh_attempt(execution, lease, credential)
    settle_failed_read(
        execution, IncompleteSourceCollection("PRIVATE"), source_claim=lease
    )
    assert not OperationalLog.objects.filter(event="task_timed_out").exists()


def test_skew_that_persists_through_every_retry_ends_permanent(tmp_path, monkeypatch):
    """A reference that stays dangling on the last allowed attempt fails the
    refresh for good, still logged as the provider failure it was retried
    as (``shifted_scan``), at CRITICAL, never as invalid data (#387)."""
    from parishkit.stewardship.source import outcomes

    # This claim's first attempt is the last one allowed.
    monkeypatch.setattr(outcomes, "MAX_AUTOMATIC_ATTEMPTS", 1)
    credential, execution, lease, *_ = setup(tmp_path)
    attempt = begin_refresh_attempt(execution, lease, credential)
    result = settle_failed_read(
        execution, SourceReferenceSkew("PRIVATE-CENSUS"), source_claim=lease
    )
    assert result.state == "failed" and execution.control.finished.is_set()
    assert SourceSnapshot.objects.get(pk=attempt.snapshot_id).state == "rejected"
    log = OperationalLog.objects.get(event="source_provider_failed")
    assert log.level == "CRITICAL" and log.context["failure"] == "shifted_scan"
    assert not OperationalLog.objects.filter(event="source_refresh_invalid").exists()
    assert "PRIVATE" not in str(log.context)


def test_missing_preclaim_credential_fails_without_manufacturing_an_attempt(tmp_path):
    """Credential intake failures have no synthetic provider request or manifest."""
    configured(tmp_path)
    execution = claim(command())
    result = settle_failed_read(execution, CryptographicError("PRIVATE-PATH"))
    assert result.state == "failed" and not SourceSnapshot.objects.exists()
    assert (
        OperationalLog.objects.get(event="source_credential_failed").level == "CRITICAL"
    )


@pytest.mark.parametrize(
    "error,event,detail",
    [
        (ParishSoftAPIError(401, "P", "P"), "source_provider_failed", "key_refused"),
        (ParishSoftAPIError(403, "P", "P"), "source_provider_failed", "key_refused"),
        (ParishSoftAPIError(404, "P", "P"), "source_provider_failed", None),
        (InvalidSourcePayload("P"), "source_refresh_invalid", "invalid_data"),
        (IncompleteSourceCollection("P"), "source_refresh_invalid", None),
        (InvalidSourceResponse("P"), "source_refresh_invalid", None),
    ],
    ids=["401", "403", "404", "record", "incomplete", "response"],
)
def test_system_health_reads_what_parishsoft_answered_until_a_newer_failure(
    tmp_path, error, event, detail
):
    """#3765, #4438: the web login reads that ParishSoft refused the key, or
    sent a record the site can't use, from the worker's own entry, dated after
    the attempt that failed; any newer failure of another kind means that is
    no longer what is wrong."""
    credential, execution, lease, *_ = setup(tmp_path)
    attempt = begin_refresh_attempt(execution, lease, credential)
    with task_login(ServiceRole.WORKER):
        settle_failed_read(execution, error, source_claim=lease)

    def read():
        """The fact, as Home and System health read it."""
        with task_login(ServiceRole.WEB, exact=True):
            return _facts().source_fault

    entry = OperationalLog.objects.get(event=event)
    fault = SourceFault(detail, entry.created_at) if detail else None
    assert read() == fault
    # The collector's own failed checks are no refresh, so they hide nothing.
    for word in ("source_configuration", "source_health_check"):
        check = log_sample(Event.SOURCE_INVALID)
        check["context"] = check["context"] | {"failure": word}
        with transaction.atomic():
            operational(Event.SOURCE_INVALID, level="CRITICAL", **check)
        assert read() == fault
    started = SourceSnapshot.objects.get(pk=attempt.snapshot_id).started_at
    assert entry.created_at >= started
    newer = Event.SOURCE_PROVIDER_FAILED
    with transaction.atomic():
        operational(newer, level="WARNING", **log_sample(newer))
    assert read() is None


def test_claim_contention_waits_without_claiming_failure_of_provider_data(tmp_path):
    """A worker without source ownership may safely wait and retain its Task."""
    configured(tmp_path)
    execution = claim(command())
    result = settle_failed_read(execution, SourceLeaseUnavailable("PRIVATE"))
    assert result.state == "retry_wait" and not SourceSnapshot.objects.exists()
    assert OperationalLog.objects.get(event="source_refresh_held").level == "INFO"


def test_log_failure_rolls_back_rejection_release_and_task_outcome(
    tmp_path, monkeypatch
):
    """Mark control finished only after the whole failure transaction commits."""
    from parishkit.stewardship.source import failures

    credential, execution, lease, *_ = setup(tmp_path)
    attempt = begin_refresh_attempt(execution, lease, credential)

    def fail(*args, **kwargs):
        """Inject a durable diagnostic failure after other SQL effects were prepared."""
        raise RuntimeError("Synthetic log unavailable")

    monkeypatch.setattr(failures, "operational", fail)
    with pytest.raises(RuntimeError, match="log unavailable"):
        settle_failed_read(
            execution, InvalidSourcePayload("PRIVATE"), source_claim=lease
        )
    assert SourceSnapshot.objects.get(pk=attempt.snapshot_id).state == "staging"
    assert SourceMutationLease.objects.get().owner_id == execution.claim.run_id
    assert TaskRun.objects.get(pk=execution.claim.run_id).state == "running"
    assert not execution.control.finished.is_set()


def test_completed_observation_cannot_be_marked_failed(tmp_path):
    """A crash after successful promotion belongs to verified completion recovery."""
    credential, execution, lease, *_ = setup(tmp_path)
    attempt = begin_refresh_attempt(execution, lease, credential)
    stage(attempt, execution, lease)
    with execution.effect():
        promote_snapshot(attempt.snapshot_id, lease, admit=permit, reconcile=permit)
    with pytest.raises(StorageInvariantError, match="another outcome owner"):
        settle_failed_read(
            execution, InvalidSourcePayload("PRIVATE"), source_claim=lease
        )
    assert SourceSnapshot.objects.get(pk=attempt.snapshot_id).state == "promoted"


def test_fallback_work_has_its_own_outcome_owner(tmp_path):
    """A pending full dependency cannot be replaced by failure classification."""
    from parishkit.stewardship.source.fallback import request_full_fallback

    execution = unseeded(tmp_path)
    request_full_fallback(execution)
    with pytest.raises(StorageInvariantError, match="another outcome owner"):
        settle_failed_read(execution, InvalidSourcePayload("PRIVATE"))
    assert TaskRun.objects.get(pk=execution.claim.run_id).state == "running"


def test_cannot_omit_or_mix_an_owned_source_claim(tmp_path):
    """Failure settlement cannot forget ownership or borrow another worker identity."""
    _, execution, lease, *_ = setup(tmp_path)
    with pytest.raises(StorageInvariantError, match="retain its source claim"):
        settle_failed_read(execution, InvalidSourcePayload("PRIVATE"))
    with pytest.raises(ValueError, match="exact"):
        settle_failed_read(
            execution,
            InvalidSourcePayload("PRIVATE"),
            source_claim=replace(lease, worker_id=uuid4()),
        )


def test_unknown_drain_propagates_without_any_task_outcome(tmp_path):
    """The consumer must still stop when helper drainage could not be confirmed."""
    _, execution, lease, *_ = setup(tmp_path)
    with pytest.raises(SourceTransportDrainFailure):
        settle_failed_read(
            execution, SourceTransportDrainFailure("PRIVATE"), source_claim=lease
        )
    assert TaskRun.objects.get(pk=execution.claim.run_id).state == "running"
    assert SourceMutationLease.objects.get().owner_id == execution.claim.run_id


def test_failure_settlement_must_own_its_commit_boundary(tmp_path):
    """Do not mark the execution finished while an outer transaction could roll back."""
    _, execution, lease, *_ = setup(tmp_path)
    with (
        pytest.raises(StorageInvariantError, match="settlement transaction"),
        transaction.atomic(),
    ):
        settle_failed_read(
            execution, InvalidSourcePayload("PRIVATE"), source_claim=lease
        )
    assert not execution.control.finished.is_set()


def test_a_shifted_read_logs_its_check_and_collection_and_the_page_reads_them(
    tmp_path, monkeypatch
):
    """The worker's durable entry holds the check and collection (#2911),
    admitted by SQL's allow-list, and the pages' notice reads the attempt
    that comes next and its time from it, not from the task's attempt: a
    claim held for the source lease first raises the task's attempt to 2,
    while the entry counts the read as attempt 1, so the next is 2, not 3."""
    from parishkit.parishsoft_pagination import ShiftedSourceScan
    from parishkit.stewardship.source import failures
    from parishkit.stewardship.source.failure_notice import changed_notice
    from parishkit.stewardship.source.outcomes import MAX_AUTOMATIC_ATTEMPTS
    from parishkit.stewardship.web.presentation import instant

    from .test_source_attempt_budget_postgresql import (
        acquire,
        first_claim,
        hold,
        reclaim,
    )

    # One-second retries, so the held claim's retry is due at once.
    monkeypatch.setattr(failures, "retry_delay", lambda attempt: 1)
    credential, receipt, execution = first_claim(tmp_path)
    hold(execution)
    execution = reclaim(receipt)
    lease = acquire(execution)
    begin_refresh_attempt(execution, lease, credential)
    error = ShiftedSourceScan(
        "PRIVATE", check="total_changed", collection="contributions"
    )
    with task_login(ServiceRole.WORKER):
        result = settle_failed_read(execution, error, source_claim=lease)
    assert result.state == "retry_wait"
    log = OperationalLog.objects.get(event="source_provider_failed")
    assert (log.context["shift"], log.context["collection"]) == (
        "total_changed",
        "contributions",
    )
    run = TaskRun.objects.values(
        "id", "state", "action", "updated_at", "not_before", "attempt"
    ).get(pk=execution.claim.run_id)
    # The held claim counts on the task, not in the entry.
    assert (run["attempt"], log.context["attempt"]) == (2, 1)
    notice = changed_notice(run)
    assert notice.retrying
    assert (notice.attempt, notice.limit) == (2, MAX_AUTOMATIC_ATTEMPTS)
    assert notice.at == instant(run["not_before"])


def test_a_shifted_read_that_runs_out_of_attempts_says_how_many_failed(
    tmp_path, monkeypatch
):
    """The failed run's notice says every attempt failed; another failure's
    run has none (#2911)."""
    from parishkit.parishsoft_pagination import ShiftedSourceScan
    from parishkit.stewardship.source import outcomes
    from parishkit.stewardship.source.failure_notice import changed_notice

    monkeypatch.setattr(outcomes, "MAX_AUTOMATIC_ATTEMPTS", 1)
    credential, execution, lease, *_ = setup(tmp_path)
    begin_refresh_attempt(execution, lease, credential)
    settle_failed_read(
        execution,
        ShiftedSourceScan("PRIVATE", check="repeated_identity", collection="members"),
        source_claim=lease,
    )
    fields = ("id", "state", "action", "updated_at", "not_before")
    run = TaskRun.objects.values(*fields).get(pk=execution.claim.run_id)
    assert run["state"] == "failed"
    notice = changed_notice(run)
    assert not notice.retrying and notice.attempts == 1
    # The same run read as if it were waiting, or recovered, borrows nothing.
    assert changed_notice(run | {"action": "recovery_fail"}) is None
    assert changed_notice(run | {"state": "retry_wait"}) is None


def test_a_dangling_reference_logs_its_record_and_the_page_names_its_cause(
    tmp_path, monkeypatch
):
    """A gift naming a Family ParishSoft's lists lack (#2911): the durable
    entry holds the record's kind and numeric ID, admitted by SQL's
    allow-list, and the page's notice gives the dangling reference's words,
    not "data changed"; retry behaviour is unchanged."""
    from parishkit.stewardship.source import outcomes
    from parishkit.stewardship.source.canonical import SourceReferenceSkew
    from parishkit.stewardship.source.failure_notice import changed_notice

    monkeypatch.setattr(outcomes, "MAX_AUTOMATIC_ATTEMPTS", 1)
    credential, execution, lease, *_ = setup(tmp_path)
    begin_refresh_attempt(execution, lease, credential)
    error = SourceReferenceSkew(
        "PRIVATE", collection="contributions", record=("contribution", 48213)
    )
    with task_login(ServiceRole.WORKER):
        settle_failed_read(execution, error, source_claim=lease)
    log = OperationalLog.objects.get(event="source_provider_failed")
    assert {
        key: log.context[key]
        for key in ("failure", "shift", "collection", "record_kind", "record")
    } == {
        "failure": "shifted_scan",
        "shift": "dangling_reference",
        "collection": "contributions",
        "record_kind": "contribution",
        "record": 48213,
    }
    fields = ("id", "state", "action", "updated_at", "not_before")
    run = TaskRun.objects.values(*fields).get(pk=execution.claim.run_id)
    assert run["state"] == "failed"
    notice = changed_notice(run)
    assert notice.reference and not notice.retrying and notice.attempts == 1
    assert "points to a Family, Member or Ministry" in str(notice.cause)
