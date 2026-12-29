"""Real attempt/HTTP/staging pipeline, with only the provider exchange replaced."""

import json
from datetime import UTC, date, datetime

import pytest
from django.db import connection, connections

from parishkit import parishsoft_transport
from parishkit.stewardship.jobs.lifetime import maintain_execution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.source import loading, refreshing
from parishkit.stewardship.source.attempts import begin_refresh_attempt
from parishkit.stewardship.source.canonical import InvalidSourcePayload
from parishkit.stewardship.source.credentials import SourceCredential
from parishkit.stewardship.source.cursors import refresh_cursor
from parishkit.stewardship.source.leases import acquire_source, release_source
from parishkit.stewardship.source.loading import CONTACT_COVERAGE_KEY
from parishkit.stewardship.source.models import (
    SourceCurrent,
    SourceMutationLease,
    SourceSnapshot,
)
from parishkit.stewardship.source.refresh_models import SourceRefreshAttempt
from parishkit.stewardship.source.refreshing import _inputs, load_and_stage_attempt
from parishkit.stewardship.source.snapshots import (
    finish_snapshot,
    promote_snapshot,
    stage_entities,
)
from parishkit.stewardship.storage import StorageInvariantError

from ..source_samples import minister, with_contact_list, with_roster
from .campaign_builders import add_draft
from .source_builders import command, fake_provider, pages, permit
from .test_source_attempts_postgresql import setup
from .test_source_requests_postgresql import claim as claim_request

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def source_singletons():
    """Recreate only the disposable database's idle migration seeds."""
    SourceMutationLease.objects.get_or_create(singleton=True)
    SourceCurrent.objects.get_or_create(singleton=True)


def run(credential, execution, lease):
    """Use real independent renewal for the whole observation and staging attempt."""
    with maintain_execution(execution), execution.maintain_source(lease):
        return load_and_stage_attempt(execution, lease, credential)


def test_full_pipeline_stages_one_bound_manifest_without_claiming_success(
    tmp_path, monkeypatch
):
    """A validated load is ready, not current and not a succeeded TaskRun."""
    credential, execution, lease, *_ = setup(tmp_path)
    remaining, calls = fake_provider(monkeypatch, pages())
    result = run(credential, execution, lease)
    attempt = SourceRefreshAttempt.objects.get()
    assert not remaining and len(calls) == len(pages())
    assert result.pk == attempt.snapshot_id and result.state == "ready"
    assert result.cursor["watermark"] == result.started_at.isoformat()
    assert result.cursor["full_snapshot_id"] == str(result.pk)
    assert result.counts["family"] == result.counts["member"] == 1
    assert result.counts["fund"] == 1
    # The manifest keeps the derived counts later refreshes compare with (#320).
    assert result.cursor["load"]["derived_counts"]["portal_eligible_families"] == 1
    assert SourceCurrent.objects.get().snapshot_id is None
    task = TaskRun.objects.get(pk=execution.claim.run_id)
    assert task.state == "running" and task.phase == "validating"
    assert task.progress_current == task.progress_total == sum(result.counts.values())


def test_a_shifted_member_search_is_read_again_within_the_refresh(
    tmp_path, monkeypatch, caplog
):
    """#2910: the refresh stages the clean re-read and records the re-read.

    The first Member scan declares two Members but returns one; the re-read
    goes through the same transport preflight as every other request.
    """
    from parishkit import parishsoft_source

    monkeypatch.setattr(parishsoft_source, "_pause", lambda seconds: None)
    credential, execution, lease, *_ = setup(tmp_path)
    values = pages()
    values[4:4] = [[{**values[4][0], "recordCount": 2}], []]
    remaining, calls = fake_provider(monkeypatch, values)
    with caplog.at_level("WARNING", logger="parishkit.stewardship"):
        result = run(credential, execution, lease)
    assert not remaining and len(calls) == len(values)
    assert result.state == "ready" and result.counts["member"] == 1
    assert result.cursor["load"][loading.SHIFT_REREADS_KEY] == {"members": 1}
    (record,) = [
        record
        for record in caplog.records
        if getattr(record, "extra", {}).get("source_reread")
    ]
    assert record.extra["source_reread"] == ("count_mismatch", "members", 1, 3)
    assert record.extra["task_id"] == execution.claim.run_id


def workgroup(total):
    """One Family WorkGroup list row, declaring ``total`` WorkGroups."""
    return {
        "workgroupDUID": 7,
        "workgroupID": 7,
        "workgroupName": "Not the Reminder WorkGroup",
        "recordCount": total,
        "rowNum": 1,
    }


def test_a_shifted_workgroup_list_is_recorded_in_the_refresh_evidence(
    tmp_path, monkeypatch
):
    """#2910: a re-read in the WorkGroup read, after the load, is recorded too.

    The WorkGroup list is read after ``load_full_source`` built its
    evidence, so only the refresh's own merge can record this re-read.
    """
    from dataclasses import replace

    from parishkit import parishsoft_source

    monkeypatch.setattr(parishsoft_source, "_pause", lambda seconds: None)
    real_inputs = refreshing._inputs
    monkeypatch.setattr(
        refreshing,
        "_inputs",
        lambda *args: replace(real_inputs(*args), workgroup_name="Reminders"),
    )
    credential, execution, lease, *_ = setup(tmp_path)
    # The first list declares two WorkGroups but returns one; the re-read is
    # clean. No name matches, so no membership is read.
    values = [*pages(), [workgroup(2)], [], [workgroup(1)], []]
    remaining, calls = fake_provider(monkeypatch, values)
    result = run(credential, execution, lease)
    assert not remaining and len(calls) == len(values)
    assert result.state == "ready"
    assert result.cursor["load"][loading.SHIFT_REREADS_KEY] == {"family_workgroups": 1}


def with_extra_funds(monkeypatch, extra):
    """Pad the real full load with synthetic Funds so staging needs many batches."""
    from dataclasses import replace

    real = refreshing.load_full_source

    def padded(client, **options):
        """The real validated load, plus ``extra`` copies of its first Fund."""
        loaded = real(client, **options)
        funds = dict(loaded.corpus["fund"])
        payload = next(iter(funds.values()))
        funds.update({f"synthetic-{index}": payload for index in range(extra)})
        corpus = loaded.corpus | {"fund": funds}
        counts = loaded.counts | {"fund": len(funds)}
        return replace(loaded, corpus=corpus, counts=counts)

    monkeypatch.setattr(refreshing, "load_full_source", padded)


def spy_staging(monkeypatch):
    """Record each staged batch's size and every staging progress report."""
    from parishkit.stewardship.jobs.dispatch import Execution

    batches, reports = [], []
    real_stage, real_progress = refreshing.stage_entities, Execution.progress

    def stage(snapshot_id, claim, *, kind, entities, admit):
        batches.append(len(entities))
        return real_stage(snapshot_id, claim, kind=kind, entities=entities, admit=admit)

    def progress(execution, current, total, *, phase=None):
        reports.append((current, phase))
        return real_progress(execution, current, total, phase=phase)

    monkeypatch.setattr(refreshing, "stage_entities", stage)
    monkeypatch.setattr(Execution, "progress", progress)
    return batches, reports


def staging_clock(monkeypatch, step):
    """Replace the staging progress clock with one that moves ``step`` seconds
    each time it is read, so the time floor is deterministic (#895)."""
    now = [0.0]

    def monotonic():
        now[0] += step
        return now[0]

    monkeypatch.setattr(refreshing, "monotonic", monotonic)


def test_staging_writes_small_batches(tmp_path, monkeypatch):
    """Each staging step writes at most STAGING_BATCH_ROWS (#394).

    Steps no longer take the work-order lock (#147, see
    test_source_step_lock_postgresql); small batches keep them short.

    When staging is slow enough that PROGRESS_SECONDS always passes, progress
    is reported every PROGRESS_ROWS rows, not per batch, and every row is
    staged exactly once.
    """
    assert refreshing.STAGING_BATCH_ROWS <= 125 and refreshing.PROGRESS_ROWS == 500
    assert refreshing.PROGRESS_SECONDS == 2.0
    staging_clock(monkeypatch, refreshing.PROGRESS_SECONDS)
    credential, execution, lease, *_ = setup(tmp_path)
    fake_provider(monkeypatch, pages())
    with_extra_funds(monkeypatch, 1100)
    batches, reports = spy_staging(monkeypatch)
    result = run(credential, execution, lease)
    total = sum(result.counts.values())
    assert result.state == "ready" and result.counts["fund"] == 1101
    assert max(batches) == refreshing.STAGING_BATCH_ROWS and sum(batches) == total
    assert len(batches) > total // refreshing.STAGING_BATCH_ROWS
    staging = [current for current, phase in reports if phase == "staging"]
    # One report at the start, then one per 500 staged rows, then validating.
    assert staging[0] == 0 and len(staging) == 1 + total // 500
    assert all(b - a >= 500 for a, b in zip(staging, staging[1:], strict=False))
    assert reports[-1] == (total, "validating")


def test_fast_staging_reports_progress_only_at_its_ends(tmp_path, monkeypatch):
    """Staging that outruns PROGRESS_SECONDS makes no report in between (#895).

    Each report is a task transition under the work-order lock, so a fast
    full refresh used to queue mail and Family forms about 20 times while it
    staged. With the clock frozen, only the first staging report and the
    validating report (with the final count) remain, and every row is still
    staged exactly once.
    """
    staging_clock(monkeypatch, 0.0)
    credential, execution, lease, *_ = setup(tmp_path)
    fake_provider(monkeypatch, pages())
    with_extra_funds(monkeypatch, 1100)
    batches, reports = spy_staging(monkeypatch)
    result = run(credential, execution, lease)
    total = sum(result.counts.values())
    assert result.state == "ready" and sum(batches) == total
    assert len(batches) > total // refreshing.STAGING_BATCH_ROWS
    assert [current for current, phase in reports if phase == "staging"] == [0]
    assert reports[-1] == (total, "validating")
    task = TaskRun.objects.get(pk=execution.claim.run_id)
    assert task.progress_current == task.progress_total == total


def test_interrupted_staging_keeps_only_whole_committed_batches(tmp_path, monkeypatch):
    """A failure mid-staging leaves whole earlier batches, each row once (#394).

    Each small batch still commits atomically with its own fence check. The
    snapshot stays "staging": a retry is a new claim with a new attempt, and
    the next successful owner retires this one without reusing it (see
    test_successful_new_owner_retires_but_never_reuses_old_staging).
    """
    from parishkit.stewardship.source.snapshots import snapshot_manifest

    credential, execution, lease, *_ = setup(tmp_path)
    fake_provider(monkeypatch, pages())
    with_extra_funds(monkeypatch, 400)
    batches, _ = spy_staging(monkeypatch)
    real, funds = refreshing.stage_entities, []

    def fail_second_fund_batch(snapshot_id, claim, *, kind, **options):
        """Stage the first Fund batch, then fail inside the second one."""
        if kind == "fund":
            funds.append(1)
            if len(funds) == 2:
                real(snapshot_id, claim, kind=kind, **options)
                raise RuntimeError("synthetic interruption")
        return real(snapshot_id, claim, kind=kind, **options)

    monkeypatch.setattr(refreshing, "stage_entities", fail_second_fund_batch)
    with pytest.raises(RuntimeError, match="synthetic interruption"):
        run(credential, execution, lease)
    snapshot = SourceSnapshot.objects.get()
    staged = snapshot_manifest(snapshot.pk)
    # The failed batch rolled back with its effect; the rows before it stayed.
    assert len(staged["fund"]) == refreshing.STAGING_BATCH_ROWS
    assert sum(len(rows) for rows in staged.values()) == sum(batches[:-1])
    assert snapshot.state == "staging" and not snapshot.counts
    assert TaskRun.objects.get(pk=execution.claim.run_id).state == "running"


@pytest.mark.parametrize("value,logged", [(None, None), ("25", None), ("100", 100)])
def test_every_refresh_under_a_loss_limit_override_logs_a_warning(
    tmp_path, monkeypatch, caplog, value, logged
):
    """#320: a forgotten override shows in normal logs on every refresh."""
    import logging

    from parishkit.stewardship.observability import Event
    from parishkit.stewardship.source.loading import DROP_OVERRIDE_VARIABLE

    monkeypatch.delenv(DROP_OVERRIDE_VARIABLE, raising=False)
    if value is not None:
        monkeypatch.setenv(DROP_OVERRIDE_VARIABLE, value)
    credential, execution, lease, *_ = setup(tmp_path)
    fake_provider(monkeypatch, pages())
    with caplog.at_level(logging.INFO, logger="parishkit.stewardship"):
        result = run(credential, execution, lease)
    assert result.state == "ready"
    assert result.cursor["load"]["maximum_drop_percent"] == int(value or 25)
    warnings = [
        record.extra["source_max_drop_percent"]
        for record in caplog.records
        if record.msg is Event.TASK_STARTED and record.levelno == logging.WARNING
    ]
    assert warnings == ([] if logged is None else [logged])


def test_bad_provider_data_does_not_stage_any_entities(tmp_path, monkeypatch):
    """Normalization must finish before any source collection is staged."""
    credential, execution, lease, *_ = setup(tmp_path)
    fake_provider(monkeypatch, pages(member_change={"birthdate": "INVALID-PRIVATE"}))
    with pytest.raises(InvalidSourcePayload):
        run(credential, execution, lease)
    snapshot = SourceSnapshot.objects.get()
    assert snapshot.state == "staging" and not snapshot.counts
    assert SourceCurrent.objects.get().snapshot_id is None
    assert TaskRun.objects.get(pk=execution.claim.run_id).state == "running"


def test_wrong_loaded_key_cannot_start_observation(tmp_path, monkeypatch):
    """A key mismatch stops before manifest creation or any helper subprocess."""
    _, execution, lease, *_ = setup(tmp_path)
    _, calls = fake_provider(monkeypatch, [])
    with pytest.raises(PermissionError):
        run(SourceCredential(b"WRONG-SYNTHETIC"), execution, lease)
    assert not calls and not SourceSnapshot.objects.exists()


def test_observation_requires_maintained_task_and_source(tmp_path):
    """Durable lease possession alone does not authorize a lengthy provider scan."""
    credential, execution, lease, *_ = setup(tmp_path)
    with pytest.raises(StorageInvariantError, match="maintained"):
        load_and_stage_attempt(execution, lease, credential)
    assert not SourceSnapshot.objects.exists()


def test_campaign_changed_between_reads_cannot_stage_old_request(tmp_path, monkeypatch):
    """A later page repeats current-scope admission rather than trusting startup."""
    credential, execution, lease, store, version, actor = setup(tmp_path)
    calls = []

    def exchange(payload, **kwargs):
        """Simulate an independent configuration commit during a provider wait."""
        assert connection.connection is None
        calls.append(1)
        add_draft(store, version, actor)
        connections.close_all()
        return b'200\n[{"organizationID":12345}]'

    monkeypatch.setattr(parishsoft_transport, "_exchange", exchange)
    with pytest.raises(PermissionError):
        run(credential, execution, lease)
    assert len(calls) == 1
    snapshot = SourceSnapshot.objects.get()
    assert snapshot.state == "staging" and not snapshot.counts
    assert SourceCurrent.objects.get().snapshot_id is None


def seed_full(credential, execution, lease, *, load=None):
    """Seed complete real converter output without consuming an HTTP safety window.

    ``load(as_of)``, when given, returns the ``SourceLoad`` to seed instead of
    the converter fixture, so its corpus and evidence are promoted as a real
    full refresh's would be.
    """
    from dataclasses import replace

    from parishkit.stewardship.source.corpus import normalize_core

    from ..source_samples import source

    attempt = begin_refresh_attempt(execution, lease, credential)
    snapshot = attempt.snapshot
    # Use the same admitted parish-day observation as the real full loader.
    # UTC's calendar date can already be tomorrow in an evening parish test.
    as_of = _inputs(attempt.pk, execution, lease).as_of
    data = replace(source(), organization_id=12345)
    for family in data.families.values():
        family["registeredOrganizationID"] = 12345
    corpus = normalize_core(data, as_of=as_of)
    evidence = {
        "giving_as_of_date": as_of.isoformat(),
        "anonymous_pledges": 0,
        "anonymous_contributions": 0,
    }
    if load is not None:
        loaded = load(as_of)
        corpus, evidence = loaded.corpus, loaded.evidence
    with execution.effect():
        for kind, rows in corpus.items():
            stage_entities(snapshot.pk, lease, kind=kind, entities=rows, admit=permit)
        cursor = refresh_cursor(
            snapshot_id=snapshot.pk,
            started_at=snapshot.started_at,
            window_digest=attempt.request.window_digest,
            evidence=evidence,
        )
        snapshot = finish_snapshot(
            snapshot.pk,
            lease,
            expected_counts={k: len(v) for k, v in corpus.items()},
            cursor=cursor,
            admit=permit,
        )
        promote_snapshot(snapshot.pk, lease, admit=permit, reconcile=permit)
        release_source(lease)
    execution.transition("complete")
    return snapshot


@pytest.mark.parametrize(
    "instant,expected",
    [
        (datetime(2026, 1, 1, 2, tzinfo=UTC), date(2025, 12, 31)),
        (datetime(2026, 7, 1, 2, tzinfo=UTC), date(2026, 6, 30)),
    ],
)
def test_refresh_observation_day_uses_parish_timezone(
    tmp_path, monkeypatch, instant, expected
):
    """Exercise winter/summer UTC-midnight boundaries without changing DB clocks."""
    from parishkit.stewardship.source import refreshing

    credential, execution, lease, *_ = setup(tmp_path)
    attempt = begin_refresh_attempt(execution, lease, credential)
    verify = refreshing.verify_refresh_attempt

    def observed_at(*args, **kwargs):
        """Keep real admission, replacing only its returned observation timestamp."""
        checked = verify(*args, **kwargs)
        checked.snapshot.started_at = instant
        return checked

    monkeypatch.setattr(refreshing, "verify_refresh_attempt", observed_at)
    assert _inputs(attempt.pk, execution, lease).as_of == expected


def next_delta():
    """Acquire a new concrete delta claim after the seed full observation ended."""
    execution = claim_request(command(cause="delta", actor_id=None))
    with execution.effect():
        lease = acquire_source(
            task_id=execution.claim.run_id,
            task_fence=execution.claim.fence,
            worker_id=execution.claim.worker_id,
            phase="delta",
        )
    return execution, lease


def test_refresh_compares_eligibility_with_the_current_snapshot(tmp_path):
    """#320: a refresh compares eligibility with the current snapshot.

    The seeded snapshot predates recorded derived counts, so they are counted
    from its rows; the last full snapshot (the same one) has none to add.
    """
    from parishkit.stewardship.source.loading import derived_counts
    from parishkit.stewardship.source.snapshots import reconstruct_snapshot

    credential, execution, lease, *_ = setup(tmp_path)
    first = seed_full(credential, execution, lease)
    execution = claim_request(command())
    with execution.effect():
        lease = acquire_source(
            task_id=execution.claim.run_id,
            task_fence=execution.claim.fence,
            worker_id=execution.claim.worker_id,
            phase="full",
        )
    attempt = begin_refresh_attempt(execution, lease, credential)
    inputs = _inputs(attempt.pk, execution, lease)
    expected = derived_counts(reconstruct_snapshot(first.pk))
    assert inputs.previous_derived_counts == expected
    assert expected["portal_eligible_families"] > 0
    assert expected["valid_email_contacts"] > 0


def test_refresh_inputs_compare_with_the_full_refresh_trend(tmp_path, monkeypatch):
    """#387: both baselines come from the trend of recent full refreshes.

    An older full in the trend with larger counts raises both the record and
    the derived baseline; the newest full's own kinds are kept.
    """
    from types import SimpleNamespace

    from parishkit.stewardship.source.loading import derived_counts
    from parishkit.stewardship.source.snapshots import reconstruct_snapshot

    credential, execution, lease, *_ = setup(tmp_path)
    first = seed_full(credential, execution, lease)
    recorded = derived_counts(reconstruct_snapshot(first.pk))
    older = SimpleNamespace(
        counts={kind: value + 50 for kind, value in first.counts.items()},
        cursor={"load": {"derived_counts": {k: v + 7 for k, v in recorded.items()}}},
    )
    seen = []

    def trend(full, since):
        """The real newest full, plus a larger older one from the same week."""
        seen.append((full.pk, since))
        return [full, older]

    monkeypatch.setattr(refreshing, "_trend", trend)
    execution = claim_request(command(cause="manual"))
    with execution.effect():
        lease = acquire_source(
            task_id=execution.claim.run_id,
            task_fence=execution.claim.fence,
            worker_id=execution.claim.worker_id,
            phase="full",
        )
    attempt = begin_refresh_attempt(execution, lease, credential)
    inputs = _inputs(attempt.pk, execution, lease)
    ((full_id, since),) = seen
    assert full_id == first.pk
    assert attempt.snapshot.started_at - since == refreshing.timedelta(
        days=refreshing.TREND_DAYS
    )
    assert inputs.previous_full_counts == older.counts
    assert inputs.previous_derived_counts == older.cursor["load"]["derived_counts"]


def next_full():
    """Acquire a new manual full claim after the seed full observation ended."""
    execution = claim_request(command(cause="manual"))
    with execution.effect():
        lease = acquire_source(
            task_id=execution.claim.run_id,
            task_fence=execution.claim.fence,
            worker_id=execution.claim.worker_id,
            phase="full",
        )
    return execution, lease


def listed_full(tmp_path):
    """An offline full load of ``pages()`` whose contact list has its Member.

    Seeding it (rather than running it through the faked transport) leaves no
    HTTP safety window, so a second full refresh can start at once.
    """
    from test_parishsoft import Session
    from test_parishsoft_source import response

    from parishkit.parishsoft import ParishSoftConfig
    from parishkit.parishsoft_source import CoherentParishSoftClient
    from parishkit.stewardship.source.loading import load_full_source
    from parishkit.stewardship.source.windows import RefreshWindow

    values = pages()
    member_id = values[4][0]["memberDUID"]
    values = with_contact_list(values, {"memberDUID": member_id, "emailAddress": None})

    def load(as_of):
        """The real full loader over a synthetic Session; no network."""
        client = CoherentParishSoftClient(
            ParishSoftConfig(api_key="SYNTHETIC", cache_dir=tmp_path / "unused"),
            organization_id=12345,
            session=Session([response(value) for value in values]),
        )
        return load_full_source(client, window=RefreshWindow(None, ()), as_of=as_of)

    return load


def test_a_first_full_load_records_contact_coverage_without_refusing(
    tmp_path, monkeypatch
):
    """#387 M4: with no recorded baseline the coverage is only recorded.

    Even with no margin at all, the contact list leaving out the only Member
    is recorded in the manifest, and the load is ready as before.
    """
    monkeypatch.setattr(loading, "CONTACT_MISSING_MARGIN", 0)
    credential, execution, lease, *_ = setup(tmp_path)
    fake_provider(monkeypatch, pages())
    result = run(credential, execution, lease)
    assert result.state == "ready"
    assert result.cursor["load"][CONTACT_COVERAGE_KEY] == {
        "members": 1,
        "contact_infos": 0,
        "missing": 1,
    }


def test_a_jump_in_members_left_off_the_contact_list_is_retried(tmp_path, monkeypatch):
    """#387 M4: a rise past the margin is a retryable shifted scan.

    The promoted full recorded nobody left out; the next full's contact list
    leaves out its one Member. With the margin lowered to fit a one-Member
    fixture, that is a cut-short list: retryable, nothing staged, and the
    previous snapshot stays current.
    """
    from parishkit.parishsoft_pagination import ShiftedSourceScan
    from parishkit.stewardship.source.failures import classify_read_failure

    credential, execution, lease, *_ = setup(tmp_path)
    first = seed_full(credential, execution, lease, load=listed_full(tmp_path))
    assert first.cursor["load"][CONTACT_COVERAGE_KEY]["missing"] == 0
    monkeypatch.setattr(loading, "CONTACT_MISSING_MARGIN", 0)
    execution, lease = next_full()
    fake_provider(monkeypatch, pages())
    with pytest.raises(ShiftedSourceScan) as raised:
        run(credential, execution, lease)
    failure = classify_read_failure(raised.value, has_source_claim=True)
    assert failure.retry and failure.failure == "shifted_scan"
    # Members, contact infos, missing, baseline missing, allowance: what the
    # process log reports so the operator can judge the refusal.
    assert failure.coverage == (1, 0, 1, 0, 0)
    refused = SourceSnapshot.objects.exclude(pk=first.pk).get()
    assert refused.state == "staging" and not refused.counts
    assert SourceCurrent.objects.get().snapshot_id == first.pk


def test_ordinary_contact_list_variation_promotes_and_becomes_the_baseline(
    tmp_path, monkeypatch
):
    """#387 M4: a rise within the margin promotes and records its own count."""
    credential, execution, lease, *_ = setup(tmp_path)
    first = seed_full(credential, execution, lease, load=listed_full(tmp_path))
    execution, lease = next_full()
    seen = []
    real_inputs = refreshing._inputs

    def inputs(*args):
        """The real inputs, kept so the test sees the baseline passed on."""
        seen.append(real_inputs(*args))
        return seen[-1]

    monkeypatch.setattr(refreshing, "_inputs", inputs)
    fake_provider(monkeypatch, pages())
    result = run(credential, execution, lease)
    assert seen[0].previous_contact_missing == 0
    assert result.state == "ready"
    assert result.cursor["load"][CONTACT_COVERAGE_KEY] == {
        "members": 1,
        "contact_infos": 0,
        "missing": 1,
    }
    with execution.effect():
        promote_snapshot(result.pk, lease, admit=permit, reconcile=permit)
    assert SourceCurrent.objects.get().snapshot_id == result.pk != first.pk
    current = SourceSnapshot.objects.get(pk=result.pk)
    assert loading.recorded_contact_missing(current.cursor) == 1


def test_a_doubled_membership_is_staged_once_and_the_refresh_promotes(
    tmp_path, monkeypatch, caplog
):
    """#4157: ParishSoft holds one membership twice, once ended and once open.
    The open one is staged, SQL's own count of the stored rows agrees with
    the manifest, the refresh promotes, the worker logs one WARNING without
    a name, and System health's reader names the Member and the Ministry.
    Before, every attempt failed and no Family's data came in."""
    import logging

    from parishkit.stewardship.observability import SafeJsonFormatter
    from parishkit.stewardship.source.loading import (
        DOUBLED_MEMBERSHIPS_KEY,
        snapshot_doubled_memberships,
    )
    from parishkit.stewardship.source.snapshots import reconstruct_snapshot

    credential, execution, lease, *_ = setup(tmp_path)
    ended = minister(endDate="2026-03-01T00:00:00")
    remaining, _ = fake_provider(monkeypatch, with_roster(pages(), ended, minister()))
    with caplog.at_level(logging.WARNING, logger="parishkit.stewardship"):
        result = run(credential, execution, lease)
    assert not remaining and result.state == "ready"
    assert result.counts["roster"] == 1
    assert result.cursor["load"][DOUBLED_MEMBERSHIPS_KEY] == {
        "count": 1,
        "records": [{"member": 1, "ministry": 4, "ministry_name": "Choir"}],
    }
    logged = [
        json.loads(SafeJsonFormatter().format(record))["extra"]
        for record in caplog.records
        if record.name == "parishkit.stewardship"
    ]
    assert [line.get("source_doubled_memberships") for line in logged] == [
        {"count": 1, "records": [{"member": 1, "ministry": 4}]}
    ]
    assert snapshot_doubled_memberships() is None
    with execution.effect():
        promote_snapshot(result.pk, lease, admit=permit, reconcile=permit)
    assert snapshot_doubled_memberships() == {
        "count": 1,
        "limit": 20,
        "records": [{"member": 1, "ministry": "Choir"}],
    }
    (stored,) = reconstruct_snapshot(result.pk, kinds=("roster",))["roster"].values()
    assert stored["endDate"] is None


def test_an_odd_gift_and_pledge_are_staged_and_the_refresh_promotes(
    tmp_path, monkeypatch, caplog
):
    """#4166: a gift names Family 1 and a Member who is in Family 2 now, and a
    pledge has fractions of a cent. Both are staged under the Family they
    name, the pledge to the cent, SQL admits and promotes the snapshot, and
    the worker's one WARNING names them by number. Before, every refresh
    failed as invalid data."""
    import logging
    from uuid import uuid4

    from parishsoft_samples import page

    from parishkit.stewardship.observability import SafeJsonFormatter
    from parishkit.stewardship.source.loading import ADJUSTED_GIVING_KEY
    from parishkit.stewardship.source.snapshots import reconstruct_snapshot
    from parishkit.stewardship.source.windows import GivingPeriod, RefreshWindow

    from ..source_samples import contribution, pledge, with_moved_member

    credential, execution, lease, *_ = setup(tmp_path)
    remaining, _ = fake_provider(monkeypatch, with_moved_member(pages()))
    real = loading.load_giving

    def with_giving(client, *, corpus, window, as_of):
        """The real giving read, over one period holding the load's date."""
        start = as_of.replace(month=1, day=1)
        selected = RefreshWindow(
            window.campaign_id or uuid4(),
            (GivingPeriod(start, start.replace(month=12, day=31), (9,)),) * 2,
        )
        uneven = pledge(
            4711,
            organizationID=12345,
            currentPledgeAmount=999.996,
            pledgeStartDate=start.isoformat(),
        )
        moved = contribution(
            4712,
            organizationId=12345,
            memberId=1,
            contributionDate=as_of.isoformat(),
        )
        remaining.extend([page([uneven]), page([moved])])
        return real(client, corpus=corpus, window=selected, as_of=as_of)

    monkeypatch.setattr(loading, "load_giving", with_giving)
    with caplog.at_level(logging.WARNING, logger="parishkit.stewardship"):
        result = run(credential, execution, lease)
    assert not remaining and result.state == "ready"
    adjusted = {
        "member_elsewhere_contribution": {"count": 1, "records": [4712]},
        "rounded_pledge": {"count": 1, "records": [4711]},
    }
    assert result.cursor["load"][ADJUSTED_GIVING_KEY] == adjusted
    logged = [
        json.loads(SafeJsonFormatter().format(record))["extra"]
        for record in caplog.records
        if record.name == "parishkit.stewardship"
    ]
    assert [line.get("source_adjusted_giving") for line in logged] == [adjusted]
    with execution.effect():
        promote_snapshot(result.pk, lease, admit=permit, reconcile=permit)
    stored = reconstruct_snapshot(result.pk, kinds=("pledge", "contribution"))
    kept = {
        kind: [(row["family_key"], row["amount"]) for row in rows.values()]
        for kind, rows in stored.items()
    }
    assert kept == {
        "pledge": [("1", "1000.00")],
        "contribution": [("1", "100.25")],
    }


def test_gifts_of_a_commitment_period_that_begins_today_are_not_read(
    tmp_path, monkeypatch
):
    """#4211: the commitment period begins on the day of the refresh, as on
    January 1. The worker's real refreshes, admitted for the campaign's own
    window and promoted, ask for gifts of the comparison period only.

    The first snapshot is given what a release before #4211 stored as well: a
    Family's gift and an anonymous one of the commitment period. The next
    refresh leaves both out and is promoted all the same: no check calls that
    a loss, its window is the same, go live accepts it, and every figure of
    the comparison period stays as it was.
    """
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from parishsoft_samples import page

    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
    from parishkit.stewardship.campaigns.configuration import financial_period_end
    from parishkit.stewardship.campaigns.work_locks import work_transaction
    from parishkit.stewardship.jobs.admission import require_source_refresh
    from parishkit.stewardship.reports.unattributed_giving import (
        read_unattributed_giving,
    )
    from parishkit.stewardship.responses.source_inputs import load_financial_inputs
    from parishkit.stewardship.source.readiness import source_readiness
    from parishkit.stewardship.source.requests import _window

    from ..campaign_factory import campaign, financial
    from ..configuration_factory import PARISH_TIMEZONE
    from ..source_samples import contribution, pledge
    from .refresh_harness import Refreshes

    today = datetime.now(ZoneInfo(PARISH_TIMEZONE)).date()
    # A year and a day back, so that the period ends before today in any year.
    before = today - timedelta(days=366)
    last = financial_period_end(before)
    row = campaign(
        modules=["financial"],
        financial=financial(
            start=today.isoformat(),
            end=financial_period_end(today).isoformat(),
            comparison_start=before.isoformat(),
            comparison_end=last.isoformat(),
            fund_duids=[9],
            comparison_fund_duids=[9],
        ),
    )
    ours = {"organizationId": 12345, "contributionDate": last.isoformat()}
    giving = [
        page(
            [
                pledge(1, organizationID=12345, pledgeStartDate=before.isoformat()),
                pledge(2, organizationID=12345, pledgeStartDate=today.isoformat()),
            ]
        ),
        page(
            [
                contribution(1, memberId=1, **ours),
                contribution(2, familyId=None, memberId=None, **ours),
            ]
        ),
    ]
    real = loading.load_giving

    def as_before(client, **options):
        """The real read, and a copy of each gift dated in the new period."""
        result = real(client, **options)
        new = {"effective_date": today.isoformat(), "amount": "40.00"}
        result.contributions["3"] = result.contributions["1"] | new
        result.unattributed["contribution:4"] = (
            result.unattributed["contribution:2"] | new
        )
        return result

    with monkeypatch.context() as patched:
        patched.setattr(loading, "load_giving", as_before)
        refreshes = Refreshes(tmp_path, monkeypatch, row=row, giving=giving)
    first = refreshes.full
    second = refreshes.again()
    # One question for gifts, and it was the comparison period's: the answer's
    # gifts are dated in it, and a load refuses a gift outside its question.
    assert sum("/contributiondetail/" in url for url in refreshes.calls) == 1
    assert second.state == "promoted" and second.pk != first.pk
    assert SourceCurrent.objects.get().snapshot_id == second.pk
    assert [
        (snapshot.counts["contribution"], snapshot.counts["unattributed"])
        for snapshot in (first, second)
    ] == [(2, 2), (1, 1)]
    assert first.counts["pledge"] == second.counts["pledge"] == 2
    assert first.cursor["window_digest"] == second.cursor["window_digest"]

    with work_transaction():
        campaign_id = SystemConfiguration.objects.get().current_campaign_id
        scope = require_source_refresh(campaign_id=campaign_id)
        assert source_readiness(scope).ready
        values = scope.campaign.active_configuration.values
        comparison = _window(scope).comparison
    shown = [
        (
            load_financial_inputs(
                snapshot.pk, 1, configuration=values, campaign_id=campaign_id
            ),
            read_unattributed_giving(
                comparison, through=today, snapshot_id=snapshot.pk
            ).contribution,
        )
        for snapshot in (first, second)
    ]
    for inputs, line in shown:
        assert inputs.pledge.canonical == "1200.00"
        assert inputs.contributions.canonical == "100.25"
        assert line.overall.total.canonical == "100.25"
    assert shown[0][0].comparison() == shown[1][0].comparison()
    assert shown[0][1] == shown[1][1]


def test_a_gift_naming_an_unlisted_family_no_longer_fails_the_refresh(
    tmp_path, monkeypatch, caplog
):
    """#2921: with a key that reaches one organization, a contribution naming
    a Family ParishSoft does not list is left out of the staged giving, the
    refresh is ready and promotes, its evidence records the count and the
    record's description, the worker logs one WARNING, and System health's
    reader sees it. Before, every attempt failed as a shifted scan.

    The campaign fixture selects no giving funds, so the real ``load_giving``
    is handed a window with the fixture's fund for the load's own date; the
    fake provider answers its pledge and contribution pages.
    """
    import logging
    from uuid import uuid4

    from parishsoft_samples import page

    from parishkit.stewardship.observability import SafeJsonFormatter
    from parishkit.stewardship.source.loading import (
        UNLISTED_GIVING_KEY,
        snapshot_unlisted_giving,
    )
    from parishkit.stewardship.source.windows import GivingPeriod, RefreshWindow

    from ..source_samples import contribution

    credential, execution, lease, *_ = setup(tmp_path)
    remaining, _ = fake_provider(monkeypatch, pages())
    real = loading.load_giving

    def with_giving(client, *, corpus, window, as_of):
        """The real giving read, over one period holding the load's date."""
        start = as_of.replace(month=1, day=1)
        selected = RefreshWindow(
            window.campaign_id or uuid4(),
            (GivingPeriod(start, start.replace(month=12, day=31), (9,)),) * 2,
        )
        orphan = contribution(
            4711,
            organizationId=12345,
            familyId=999,
            memberId=None,
            contributionDate=as_of.isoformat(),
        )
        # An anonymous gift beside it (#2922): stored, like the orphan, as
        # giving no current Family holds.
        anonymous = contribution(
            4712,
            organizationId=12345,
            familyId=None,
            memberId=None,
            contributionAmount=20,
            contributionDate=as_of.isoformat(),
        )
        remaining.extend([page([]), page([orphan, anonymous])])
        return real(client, corpus=corpus, window=selected, as_of=as_of)

    monkeypatch.setattr(loading, "load_giving", with_giving)
    with caplog.at_level(logging.INFO, logger="parishkit.stewardship"):
        result = run(credential, execution, lease)
    assert not remaining and result.state == "ready"
    assert result.counts["contribution"] == 0
    # Both gifts are staged whole as giving no current Family holds (#2922).
    assert result.counts["unattributed"] == 2
    day = date.fromisoformat(result.cursor["load"]["as_of_date"])
    described = {
        "id": 4711,
        "date": day.isoformat(),
        "fund": 9,
        "fund_name": "Offertory",
        "family": 999,
        "member": None,
    }
    recorded = {
        "pledge": {"count": 0, "records": []},
        "contribution": {
            "count": 1,
            "records": [described | {"amount": "100.25"}],
        },
    }
    assert result.cursor["load"][UNLISTED_GIVING_KEY] == recorded
    warnings = [
        json.loads(SafeJsonFormatter().format(record))["extra"]
        for record in caplog.records
        if record.name == "parishkit.stewardship" and record.levelno == logging.WARNING
    ]
    # The log carries numbers and dates only: no fund name, no amount.
    del described["fund_name"]
    assert [line.get("source_unlisted_giving") for line in warnings] == [
        {
            "pledge": {"count": 0, "records": []},
            "contribution": {"count": 1, "records": [described]},
        }
    ]
    assert snapshot_unlisted_giving() is None
    with execution.effect():
        promote_snapshot(result.pk, lease, admit=permit, reconcile=permit)
    assert snapshot_unlisted_giving() == {
        "total": 1,
        "limit": 20,
        "pledge": {"count": 0, "records": []},
        "contribution": {
            "count": 1,
            "records": [
                {
                    "date": day,
                    "fund": "Offertory",
                    "family": 999,
                    "member": None,
                    "amount": "$100.25",
                }
            ],
        },
    }
    # The parish-wide line's read model totals both, with the breakdown.
    from parishkit.stewardship.reports.money import MoneyAmount
    from parishkit.stewardship.reports.unattributed_giving import (
        read_unattributed_giving,
    )

    start = day.replace(month=1, day=1)
    totals = read_unattributed_giving(
        GivingPeriod(start, start.replace(month=12, day=31), (9,))
    )
    assert totals.contribution.overall.total == MoneyAmount(12025)
    assert totals.contribution.overall.unlisted == MoneyAmount(10025)
    assert totals.contribution.overall.anonymous == MoneyAmount(2000)
    assert totals.pledge.overall.record_count == 0
