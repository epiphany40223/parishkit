"""Actual competing connections exercise Family admission and source ordering."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from queue import Queue
from time import monotonic, sleep

import pytest
from django.db import connection, connections

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.responses.baselines import (
    FamilyAdmissionDenied,
    end_baseline,
    issue_baseline,
)
from parishkit.stewardship.responses.models import (
    ProposedChange,
    Submission,
    SubmissionReceiptOccurrence,
)
from parishkit.stewardship.source import compaction, snapshots
from parishkit.stewardship.source.compaction import compact_source
from parishkit.stewardship.source.leases import acquire_source, release_source
from parishkit.stewardship.source.models import SourceSnapshotPin

from .lock_observer import wait_for_lock
from .response_builders import post, response_source
from .source_builders import permit, prepare, promote, running_source_task
from .test_response_submission_postgresql import form_and_answers, submit

pytestmark = pytest.mark.django_db(transaction=True)


def wait_for_work_lock(pid):
    """Require a real blocked SQL contender, not a sleep-based ordering guess."""
    deadline = monotonic() + 5
    while monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE pid=%s "
                "AND locktype='advisory' AND classid=736220 AND objid=1 "
                "AND objsubid=2 AND NOT granted)",
                [pid],
            )
            if cursor.fetchone()[0]:
                return
        sleep(0.01)
    pytest.fail("Contender did not reach the common work lock")


def contender(ready, action):
    """Own a distinct connection and always close it before fixture teardown."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_backend_pid()")
            ready.put(cursor.fetchone()[0])
        return action()
    finally:
        connections.close_all()


@pytest.mark.parametrize("first_owner", ["promotion", "submission"])
@pytest.mark.parametrize("relevant", [False, True])
def test_source_promotion_and_submit_serialize(
    live_response_service, first_owner, relevant
):
    """Either winner yields one coherent response, checked against its own form."""
    harness = live_response_service
    form, answers = form_and_answers(harness)
    answers["members"]["3"]["first_name"] = "Family edit"
    data = response_source()
    if relevant:
        data.members[3]["firstName"] = "Source edit"
    else:
        data.families[2]["lastName"] = "Unrelated Family edit"
    snapshot, claim = prepare(data)
    ready = Queue()

    def promote_now():
        """Use the real source owner and all its transactional domain effects."""
        return promote(snapshot, claim, harness.campaign, harness.rings)

    def submit_now():
        """Use the original admitted browser baseline, not a rebuilt shortcut."""
        return submit(harness, form, answers)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with work_transaction():
            future = pool.submit(
                contender,
                ready,
                submit_now if first_owner == "promotion" else promote_now,
            )
            wait_for_work_lock(ready.get(timeout=5))
            result = promote_now() if first_owner == "promotion" else submit_now()
            assert not future.done()
        later = future.result(timeout=10)
    result = later if first_owner == "promotion" else result
    response = result.submission
    assert response is not None and result.refreshed is None
    assert (
        Submission.objects.count() == SubmissionReceiptOccurrence.objects.count() == 1
    )
    # A relevant promotion first makes the open form out of date: its Submit is
    # put onto a fresh form of the new snapshot and accepted (#3371), and the
    # Family's change is judged against the value ParishSoft has now.
    rebased = first_owner == "promotion" and relevant
    assert response.reviewed_source_id == (
        snapshot.pk if rebased else form.baseline.source_id
    )
    assert response.validation_source_id == (
        snapshot.pk if first_owner == "promotion" else form.baseline.source_id
    )
    proposal = ProposedChange.objects.get(submission=response)
    assert proposal.submitted_value == "Family edit"
    assert proposal.execution == (
        "conflict" if relevant and first_owner == "submission" else "pending"
    )
    for source_id in {
        response.reviewed_source_id,
        response.validation_source_id,
        proposal.current_source_id,
    }:
        assert SourceSnapshotPin.objects.filter(
            parent_kind="submission", parent_id=response.pk, snapshot_id=source_id
        ).exists()


def test_simultaneous_duplicate_submit_has_one_atomic_winner(live_response_service):
    """Two simultaneous retries cannot create two responses or two receipts."""
    harness = live_response_service
    form, answers = form_and_answers(harness)
    ready = Queue()

    def submit_once():
        """A lost/revoked session is an expected loser, not a second acceptance."""
        try:
            return "accepted" if submit(harness, form, answers).submission else "stale"
        except FamilyAdmissionDenied:
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        with work_transaction():
            futures = [pool.submit(contender, ready, submit_once) for _ in range(2)]
            for _ in futures:
                wait_for_work_lock(ready.get(timeout=5))
        outcomes = [future.result(timeout=10) for future in futures]
    assert sorted(outcomes) == ["accepted", "denied"]
    assert (
        Submission.objects.count() == SubmissionReceiptOccurrence.objects.count() == 1
    )


def test_two_sessions_submitting_together_both_win_in_commit_order(
    live_response_service,
):
    """Two adults press Submit at the same moment (#3371): both are accepted,
    with no error, and the one that commits last is the current response.

    Both forms are opened before either Submit, and both Submits wait at the
    common work lock until it is released, so they really run together.
    """
    from dataclasses import replace

    from .response_builders import login

    first = live_response_service
    client, response = login(first.code)
    second = replace(first, client=client, request=response.wsgi_request)
    sent, own = {}, {"first": "nickname", "second": "maiden_name"}
    for name, harness in (("first", first), ("second", second)):
        form, answers = form_and_answers(harness)
        answers["members"]["3"]["first_name"] = f"{name} adult"
        # Each also changes a record the other leaves alone.
        answers["members"]["3"][own[name]] = f"{name} own"
        sent[name] = (harness, form, answers)
    ready = Queue()

    def submit_as(name):
        """Submit one session's own form, as its browser would."""
        return submit(*sent[name])

    with ThreadPoolExecutor(max_workers=2) as pool:
        with work_transaction():
            futures = {
                name: pool.submit(contender, ready, lambda name=name: submit_as(name))
                for name in sent
            }
            for _ in futures:
                wait_for_work_lock(ready.get(timeout=5))
        results = {name: future.result(timeout=20) for name, future in futures.items()}
    rows = {name: result.submission for name, result in results.items()}
    assert all(row is not None for row in rows.values())
    assert all(result.refreshed is None for result in results.values())
    earlier, later = sorted(rows.values(), key=lambda row: row.family_version)
    assert (earlier.family_version, later.family_version) == (1, 2)
    assert later.prior_submission_id == earlier.pk
    winner = next(name for name, row in rows.items() if row.pk == later.pk)
    assert later.answers["members"]["3"]["first_name"] == f"{winner} adult"
    assert (
        Submission.objects.count() == SubmissionReceiptOccurrence.objects.count() == 2
    )
    # The earlier proposal is superseded by the later one for the same field.
    assert {
        (row.submission_id, row.execution)
        for row in ProposedChange.objects.filter(field="first_name")
    } == {(earlier.pk, "superseded"), (later.pk, "pending")}
    # Each adult's own record is kept, with one row: none lost, none doubled.
    for name, field in own.items():
        assert later.answers["members"]["3"][field] == f"{name} own"
        change = ProposedChange.objects.get(field=field)
        assert (change.submission_id, change.submitted_value, change.execution) == (
            rows[name].pk,
            f"{name} own",
            "pending",
        )


def test_two_sessions_joining_ministries_together(response_service):
    """The same moment with a Ministry each (#3371): the later commit's choices
    count as a whole, and each choice has one request."""
    from parishkit.stewardship.workflows.models import MinistryRequest

    from .test_ministry_submit_postgresql import MEMBER, Home, joins
    from .test_stale_submit_postgresql import PANTRY, USHERS, Device

    home = Home(response_service)
    joined = {"first": PANTRY, "second": USHERS}
    devices = {name: Device.open(home.harness) for name in joined}
    for name, device in devices.items():
        joins(MEMBER, joined[name])(device.answers)
    ready = Queue()

    def press(device):
        """Submit over HTTP, without web_login(): only one can be open at a time."""
        body = {"baseline": device.form["baseline"], "answers": device.answers}
        return post(device.harness.client, "/family/submit", body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        with work_transaction():
            futures = {
                name: pool.submit(contender, ready, partial(press, device))
                for name, device in devices.items()
            }
            for _ in futures:
                wait_for_work_lock(ready.get(timeout=5))
        replies = {name: future.result(timeout=20) for name, future in futures.items()}
    assert {reply.status_code for reply in replies.values()} == {200}
    later = Submission.objects.get(family_version=2)
    (last,) = later.answers["ministries"]["members"][MEMBER]["join"]
    (first,) = set(joined.values()) - {last}
    assert home.states(MEMBER) == sorted([(first, "cancelled"), (last, "new")])
    assert MinistryRequest.objects.count() == 2


@pytest.mark.parametrize("first_owner", ["promotion", "baseline"])
def test_baseline_creation_races_real_promotion(live_response_service, first_owner):
    """Issuance pins whichever complete source wins the shared admission order."""
    harness = live_response_service
    data = response_source()
    data.members[3]["firstName"] = "New source name"
    snapshot, claim = prepare(data)
    ready = Queue()

    def begin_now():
        """Issue and materialize the real Family-scoped pinned form inputs."""
        return issue_baseline(harness.request, harness.service)

    def promote_now():
        """Promote a complete source generation and its derived Family effects."""
        return promote(snapshot, claim, harness.campaign, harness.rings)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with work_transaction():
            future = pool.submit(
                contender,
                ready,
                begin_now if first_owner == "promotion" else promote_now,
            )
            wait_for_work_lock(ready.get(timeout=5))
            result = promote_now() if first_owner == "promotion" else begin_now()
        later = future.result(timeout=10)
    form = later if first_owner == "promotion" else result
    expected_source = snapshot.pk if first_owner == "promotion" else harness.snapshot.pk
    expected_name = "New source name" if first_owner == "promotion" else "Member"
    assert form.baseline.source_id == expected_source
    assert (
        next(
            field
            for field in form.inputs.fields
            if field.entity == "member" and field.field == "first_name"
        ).source.value
        == expected_name
    )
    assert SourceSnapshotPin.objects.filter(
        parent_kind="form_baseline",
        parent_id=form.baseline.pk,
        snapshot_id=expected_source,
    ).exists()


# Advisory key the gated LIVE_REFERENCES subquery waits on (test-only).
COMPACTION_GATE = 736299


def final_form_compaction(request, monkeypatch):
    """Build a compactable form baseline whose expiring pin has lapsed.

    The baseline's snapshot is old and superseded, and a later snapshot is
    that day's retention anchor. The fixture's credential rows still name it,
    so the live-reference rule is cleared. The compactor's clock is then
    moved past the baseline pin's expiry: that pin is still committed and
    still lets the Family submit or cancel, but no longer protects the
    snapshot, so it cannot mask the race. The only protection left is the
    pin change itself.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        old_time = (cursor.fetchone()[0] - timedelta(days=100)).replace(
            hour=10, minute=0, second=0
        )
    with monkeypatch.context() as patch:
        patch.setattr(snapshots, "_now", lambda: old_time)
        harness = request.getfixturevalue("live_response_service")
    form, answers = form_and_answers(harness)
    with monkeypatch.context() as patch:
        patch.setattr(snapshots, "_now", lambda: old_time + timedelta(hours=1))
        anchor, claim = prepare(response_source())
        promote(anchor, claim, harness.campaign, harness.rings)
    current, claim = prepare(response_source())
    promote(current, claim, harness.campaign, harness.rings)
    monkeypatch.setattr(
        compaction,
        "LIVE_REFERENCES",
        "SELECT id FROM (SELECT NULL::uuid AS id) AS live WHERE id IS NOT NULL",
    )
    lapsed = form.baseline.expires_at + timedelta(minutes=1)
    monkeypatch.setattr(compaction, "_now", lambda: lapsed)
    return harness, form, answers


def compact_now():
    """Run the actual bounded compactor with its own live source ownership."""
    claim = acquire_source(**running_source_task(), phase="compaction")
    try:
        return compact_source(claim, admit=permit)
    finally:
        release_source(claim)


def finish_form(harness, form, answers, finish):
    """End the Family's form the real way: Submit or cancellation."""
    if finish == "submit":
        assert submit(harness, form, answers).submission is not None
    else:
        end_baseline(form.baseline, state="cancelled")


@pytest.mark.parametrize("finish", ["submit", "cancel"])
def test_compaction_skips_a_snapshot_whose_final_pin_change_is_open(
    request, monkeypatch, finish
):
    """A Family's uncommitted final pin change wins; compaction neither waits nor marks.

    Submit and cancellation change the form pin through the pin guard, which
    locks the snapshot row. With the baseline pin lapsed, the compactor's
    first query selects that snapshot, so only its SKIP LOCKED keeps it from
    waiting behind the Family (#387) or marking through the change.
    """
    harness, form, answers = final_form_compaction(request, monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with work_transaction():
            finish_form(harness, form, answers, finish)
            during = pool.submit(contender, Queue(), compact_now).result(timeout=5)
        assert during.snapshot_count == 0
        after = pool.submit(contender, Queue(), compact_now).result(timeout=10)
    assert after.snapshot_count == (0 if finish == "submit" else 1)
    harness.snapshot.refresh_from_db()
    assert (harness.snapshot.compacted_at is None) == (finish == "submit")


def test_compaction_rechecks_a_pin_committed_after_its_selection(request, monkeypatch):
    """A permanent Submit pin committed mid-selection keeps the snapshot.

    The compactor's candidate query is paused (on an advisory gate in its
    live-reference subquery) after its statement snapshot is taken but
    before it locks any row. Submit then commits its permanent pin. The
    query, still seeing the old pins, selects and locks the snapshot; only
    the recheck after locking keeps it. Without the recheck the snapshot
    guard refuses the mark (23514) and the whole batch fails.
    """
    harness, form, answers = final_form_compaction(request, monkeypatch)
    monkeypatch.setattr(
        compaction,
        "LIVE_REFERENCES",
        "SELECT id FROM (SELECT NULL::uuid AS id, "
        f"pg_advisory_lock_shared({COMPACTION_GATE}) AS gate OFFSET 0) AS live "
        "WHERE id IS NOT NULL",
    )
    ready = Queue()
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s)", [COMPACTION_GATE])
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(contender, ready, compact_now)
            wait_for_lock(ready.get(timeout=5))
            assert submit(harness, form, answers).submission is not None
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [COMPACTION_GATE])
            result = future.result(timeout=10)
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock_all()")
    assert result.snapshot_count == 0
    harness.snapshot.refresh_from_db()
    assert harness.snapshot.compacted_at is None
    assert SourceSnapshotPin.objects.filter(
        snapshot_id=harness.snapshot.pk, parent_kind="submission"
    ).exists()
