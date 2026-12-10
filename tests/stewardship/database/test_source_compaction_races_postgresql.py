"""Fault injection and true cross-connection late source-pin/compaction races."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from django.db import connections, transaction

from parishkit.stewardship.source import compaction
from parishkit.stewardship.source.canonical import InvalidSourcePayload
from parishkit.stewardship.source.pins import pin_snapshot, release_snapshot_pin
from parishkit.stewardship.source.snapshot_models import (
    SourceCompactionBatch,
    SourceSnapshot,
)
from parishkit.stewardship.source.snapshots import reconstruct_snapshot
from parishkit.stewardship.source.version_models import ENTITY_MODELS, SourceFamily

from .lock_observer import backend_pid, wait_for_lock
from .test_source_compaction_postgresql import cleanup, permit
from .test_source_compaction_postgresql import history as source_history_fixture

history = source_history_fixture

pytestmark = pytest.mark.django_db(transaction=True)


def test_failed_deletion_chunk_is_never_readable_and_the_next_run_finishes(
    history, monkeypatch
):
    """Marking commits first, so a failed chunk leaves an unreadable corpus.

    Deletion runs in short chunks after the marking transaction commits. A
    failure rolls back only its chunk; the manifest is already compacted, so
    no reader sees a partial corpus, and the next run reclaims the leftovers.
    """
    original = compaction._reclaim_memberships

    def fail(*args, **kwargs):
        """Inject failure after actual SQL deletion, before the chunk commits."""
        with transaction.atomic():
            original(*args, **kwargs)
            raise RuntimeError("synthetic interruption")

    with monkeypatch.context() as context:
        context.setattr(compaction, "_reclaim_memberships", fail)
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            cleanup()
    assert SourceSnapshot.objects.get(pk=history[0].pk).compacted_at is not None
    with pytest.raises(InvalidSourcePayload, match="unavailable"):
        reconstruct_snapshot(history[0].pk)
    assert SourceFamily.objects.count() == 3
    # The marking and its evidence commit together (#269): the compacted
    # snapshot is audited even though no chunk committed.
    (marked,) = SourceCompactionBatch.objects.all()
    assert (marked.snapshot_count, marked.membership_count) == (1, 0)
    again = cleanup()
    # One membership row per collection of the synthetic corpus.
    assert (again.snapshot_count, again.membership_count, again.payload_count) == (
        0,
        len(ENTITY_MODELS),
        1,
    )
    assert SourceFamily.objects.count() == 2


def test_new_pin_winning_the_row_lock_prevents_cleanup(history):
    """An uncommitted pin wins even when cleanup's first query cannot see it."""
    entered, finish = Event(), Event()
    parent_id = uuid4()

    def pinning():
        """Hold the parent's transaction open while compaction attempts selection."""
        try:
            with transaction.atomic():
                pin = pin_snapshot(
                    history[0].pk,
                    parent_kind="report",
                    parent_id=parent_id,
                    admit=permit,
                )
                entered.set()
                assert finish.wait(10)
                return pin.pk
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(pinning)
        try:
            assert entered.wait(10)
            assert cleanup().snapshot_count == 0
        finally:
            finish.set()
        pin_id = future.result()
    assert cleanup().snapshot_count == 0
    release_snapshot_pin(
        pin_id, parent_kind="report", parent_id=parent_id, admit=permit
    )
    assert cleanup().snapshot_count == 1


def test_compaction_winning_the_row_lock_rejects_later_pin(history, monkeypatch):
    """A selector cannot protect deleted input after waiting for a committed batch."""
    deleted, finish, pin_started = Event(), Event(), Event()
    pin_backend = []
    original = compaction._mark_compacted

    def pause(*args):
        """Expose the interval after marking but before the marking commits."""
        result = original(*args)
        deleted.set()
        assert finish.wait(10)
        return result

    def cleaning():
        """Keep each background thread's database connection independent."""
        try:
            return cleanup()
        finally:
            connections.close_all()

    def pinning():
        """Try to lock the exact compacting snapshot, never another generation."""
        try:
            pin_backend.append(backend_pid())
            pin_started.set()
            return pin_snapshot(
                history[0].pk, parent_kind="report", parent_id=uuid4(), admit=permit
            )
        finally:
            connections.close_all()

    monkeypatch.setattr(compaction, "_mark_compacted", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        cleaning_future = pool.submit(cleaning)
        try:
            assert deleted.wait(10)
            pin_future = pool.submit(pinning)
            assert pin_started.wait(10)
            wait_for_lock(pin_backend[0])
        finally:
            finish.set()
        assert cleaning_future.result().snapshot_count == 1
        with pytest.raises(InvalidSourcePayload, match="reconstructable"):
            pin_future.result()


def test_chunks_committed_before_a_failure_are_still_counted(history, monkeypatch):
    """#269: a drain that fails part-way records exactly the chunks that committed."""
    original = compaction._reclaim_memberships
    calls = []

    def second_fails(*args, **kwargs):
        """Commit one small chunk, then fail the next one."""
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("synthetic interruption")
        return original(4)

    with monkeypatch.context() as context:
        context.setattr(compaction, "_reclaim_memberships", second_fails)
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            cleanup()
    counts = sorted(
        SourceCompactionBatch.objects.values_list("snapshot_count", "membership_count")
    )
    assert counts == [(0, 4), (1, 0)]
    again = cleanup()
    # The rest of the one membership row per collection.
    assert (again.snapshot_count, again.membership_count) == (
        0,
        len(ENTITY_MODELS) - 4,
    )
