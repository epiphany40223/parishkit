"""Fenced source staging and atomic publication of one coherent normalized corpus.

These are internal worker services, not HTTP endpoints. Admission and source-
promotion effects are explicit callbacks so setup, campaign gates and Family/
policy reconciliation participate in the same caller-owned transactions. No
provider call or mutable cache is part of publication.
"""

import hashlib
import json
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass

from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.storage import StorageInvariantError

from .canonical import InvalidSourcePayload, canonical_payload
from .leases import _now, verify_source
from .ministry_catalog import CURSOR_KEY, record_changes
from .snapshot_models import SourceCurrent, SourceSnapshot
from .version_models import ENTITY_MODELS, UNATTRIBUTED_KINDS, UNATTRIBUTED_REASONS

# Per-statement bound for source promotion, which runs under the global
# work-order lock. Generous next to the seconds real promotions take.
PROMOTION_STATEMENT_SECONDS = 120
# Bounds for refreshing the staged corpus's statistics (``analyze_staging``),
# outside the work-order lock. ANALYZE waits only for another VACUUM or
# ANALYZE of the same table (PostgreSQL cancels an autovacuum that blocks
# it after deadlock_timeout) and takes tens of milliseconds at 1,100
# Families, so either limit means something else is wrong.
ANALYZE_LOCK_SECONDS = 5
ANALYZE_STATEMENT_SECONDS = 30

RELATIONSHIPS = {
    "member": {"family_key": "family"},
    "roster": {"member_key": "member", "ministry_key": "ministry"},
    "pledge": {"family_key": "family", "fund_key": "fund"},
    "contribution": {"family_key": "family", "fund_key": "fund"},
    # Giving no current Family holds (#2922) names only its fund.
    "unattributed": {"fund_key": "fund"},
}
# The payload fields each kind also stores as columns, which the SQL payload
# guard checks against the payload: its relationships, unless named here.
COLUMNS = {
    "contact": ("owner_kind", "owner_key"),
    "address": ("owner_kind", "owner_key"),
    "unattributed": ("fund_key", "kind", "reason"),
}
# The closed values a column may hold, where one is closed.
CLOSED_VALUES = {
    "owner_kind": {"family", "member"},
    "kind": set(UNATTRIBUTED_KINDS),
    "reason": set(UNATTRIBUTED_REASONS),
}


def _admit(admit, action, snapshot):
    """Require an explicit positive owning-workflow decision, including on retries."""
    if admit(action, snapshot) is not True:
        raise PermissionError("Source workflow admission was denied.")


def _current():
    """Do not manufacture the current pointer after missing schema/bootstrap state."""
    try:
        return SourceCurrent.objects.select_for_update().get(singleton=True)
    except SourceCurrent.DoesNotExist:
        raise StorageInvariantError(
            "Source current pointer is not initialized."
        ) from None


def begin_snapshot(claim, *, organization_id, admit):
    """Bind a staging manifest to the exact current base and live source owner."""
    if type(organization_id) is not int or not 1 <= organization_id < 2**63:
        raise InvalidSourcePayload("A positive source organization is required.")
    if claim.phase not in {"full", "delta"}:
        raise InvalidSourcePayload(
            "Only refresh ownership can stage a source snapshot."
        )
    with transaction.atomic():
        verify_source(claim)
        current = _current()
        if current.organization_id not in (None, organization_id):
            raise InvalidSourcePayload(
                "Source organization differs from current truth."
            )
        if claim.phase == "delta" and current.snapshot_id is None:
            raise InvalidSourcePayload(
                "Delta staging requires a complete current corpus."
            )
        _admit(admit, "stage", None)
        return SourceSnapshot.objects.create(
            organization_id=organization_id,
            kind=claim.phase,
            task_id=claim.task_id,
            source_fence=claim.fence,
            base_id=current.snapshot_id,
            started_at=_now(),
            actor_id=claim.worker_id,
        )


def _staging(snapshot_id, claim, admit):
    """Lock staged ownership after the common task/source fence lock order."""
    verify_source(claim)
    snapshot = SourceSnapshot.objects.select_for_update().get(pk=snapshot_id)
    if snapshot.task_id != claim.task_id or snapshot.source_fence != claim.fence:
        raise StorageInvariantError("Snapshot belongs to another source owner.")
    if snapshot.state != "staging":
        raise InvalidSourcePayload("Snapshot is no longer accepting staged entities.")
    _admit(admit, "stage", snapshot)
    return snapshot


# The cursor of a delta snapshot retired without reading ParishSoft (#1147).
RETIRED_CURSOR = {"schema": "source-retired-v1"}


def mark_retired(snapshot_id, claim, *, admit):
    """Mark a delta's empty staging as retired before it is rejected (#1147).

    Quick updates were removed, so a delta request left from before is
    rejected without reading ParishSoft. Its cursor (which a real read sets
    only when it finishes) becomes ``RETIRED_CURSOR``, so the data-age facts
    (``data_age.FACTS_SQL``) can tell this rejection from a failed read: the
    cursor is a column every login that reads those facts may already see,
    and the snapshot guard lets the live owner change a staging snapshot.
    """
    with transaction.atomic():
        snapshot = _staging(snapshot_id, claim, admit)
        if snapshot.kind != "delta" or snapshot.cursor:
            raise InvalidSourcePayload("Only an unread delta may be retired.")
        snapshot.cursor = dict(RETIRED_CURSOR)
        snapshot.version += 1
        snapshot.save()
        return snapshot


def stage_entities(snapshot_id, claim, *, kind, entities, admit):
    """Write a bounded idempotent batch, reusing immutable identity/digest versions.

    Input maps stable string source keys to already-normalized entity payloads.
    A retry with identical content is harmless; changed content under the same
    snapshot identity is rejected. The loader must explicitly start a new
    snapshot after such an inconsistent provider read, not overwrite staging.
    """
    if kind not in ENTITY_MODELS or type(entities) is not dict or len(entities) > 500:
        raise InvalidSourcePayload(
            "Source staging requires a bounded known collection."
        )
    model, membership = ENTITY_MODELS[kind]
    normalized = {}
    for key, payload in entities.items():
        if (
            type(key) is not str
            or not 1 <= len(key) <= 200
            or any(ord(c) < 32 for c in key)
        ):
            raise InvalidSourcePayload("Source entity identity is invalid.")
        canonical, digest = canonical_payload(payload)
        fields = COLUMNS.get(kind, tuple(RELATIONSHIPS.get(kind, {})))
        relations = {field: payload.get(field) for field in fields}
        if any(
            type(value) is not str or not 1 <= len(value) <= 200
            for value in relations.values()
        ):
            raise InvalidSourcePayload("Source relationship identity is invalid.")
        for field, value in relations.items():
            # A contact or address owner kind, or an unattributed record's
            # kind or reason, outside its closed vocabulary.
            if field in CLOSED_VALUES and value not in CLOSED_VALUES[field]:
                raise InvalidSourcePayload(f"Source {kind} {field} is invalid.")
        normalized[key] = (canonical, digest, relations)
    with transaction.atomic():
        snapshot = _staging(snapshot_id, claim, admit)
        model.objects.bulk_create(
            [
                model(
                    organization_id=snapshot.organization_id,
                    source_key=key,
                    canonical=text,
                    digest=digest,
                    **relations,
                )
                for key, (text, digest, relations) in normalized.items()
            ],
            ignore_conflicts=True,
            batch_size=250,
        )
        versions = {
            (row.source_key, row.digest): row
            for row in model.objects.filter(
                organization_id=snapshot.organization_id,
                source_key__in=normalized,
                digest__in=[item[1] for item in normalized.values()],
            )
        }
        existing = dict(
            membership.objects.filter(
                snapshot=snapshot, source_key__in=normalized
            ).values_list("source_key", "payload_id")
        )
        pending = []
        for key, (text, digest, _) in normalized.items():
            row = versions[(key, digest)]
            if row.canonical != text or (key in existing and existing[key] != row.pk):
                raise InvalidSourcePayload("Snapshot entity content is inconsistent.")
            if key not in existing:
                pending.append(
                    membership(snapshot=snapshot, source_key=key, payload=row)
                )
        membership.objects.bulk_create(pending, batch_size=250)
        return len(pending)


def snapshot_manifest(snapshot_id):
    """Return stable per-kind identity/digest metadata, never source field values."""
    return {
        kind: dict(
            membership.objects.filter(snapshot_id=snapshot_id).values_list(
                "source_key", "payload__digest"
            )
        )
        for kind, (_, membership) in ENTITY_MODELS.items()
    }


def manifest_changes(before, after):
    """Count, per kind, the identities added, changed or removed since ``before``.

    Both arguments are ``snapshot_manifest`` results (identity -> digest).
    Payload versions are deduplicated by digest, so an identity whose digest
    is the same in both manifests carries exactly the same record; anything
    else is a record ParishSoft changed since the previous promoted snapshot.
    """
    return {
        kind: sum(
            1
            for key in before.get(kind, {}).keys() | items.keys()
            if before.get(kind, {}).get(key) != items.get(key)
        )
        for kind, items in after.items()
    }


def _changes(snapshot, manifest):
    """Changed-record counts against the base snapshot, or None on any failure.

    The counts are display-only (#242), so they must never fail a refresh:
    any error, including a database error (confined to a savepoint so the
    caller's transaction stays usable), omits them and logs a classified
    WARNING with no exception text. The task page then says only how many
    records were checked.
    """
    try:
        with transaction.atomic():
            base = snapshot_manifest(snapshot.base_id) if snapshot.base_id else {}
            return manifest_changes(base, manifest)
    except Exception as error:
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            task_id=snapshot.task_id,
            shaping="source_changes",
        )
        return None


def _validate_relationships(snapshot_id, manifest):
    """Resolve every edge inside this snapshot, not mutable current data."""
    for kind, relations in RELATIONSHIPS.items():
        membership = ENTITY_MODELS[kind][1]
        rows = membership.objects.filter(snapshot_id=snapshot_id).values_list(
            *("payload__" + field for field in relations)
        )
        for row in rows.iterator(chunk_size=500):
            if any(
                key not in manifest[parent]
                for key, parent in zip(row, relations.values(), strict=True)
            ):
                raise InvalidSourcePayload(
                    "Source snapshot contains an unresolved relationship."
                )
    for kind in ("contact", "address"):
        rows = (
            ENTITY_MODELS[kind][1]
            .objects.filter(snapshot_id=snapshot_id)
            .values_list("payload__owner_kind", "payload__owner_key")
        )
        if any(
            key not in manifest[parent] for parent, key in rows.iterator(chunk_size=500)
        ):
            raise InvalidSourcePayload(
                "Source snapshot contains an unresolved contact owner."
            )


@dataclass(frozen=True)
class SnapshotEvidence:
    """What ``validate_snapshot`` derived from one staged corpus, for completion.

    ``cursor`` is JSON text, so the evidence cannot be changed between
    validation and completion through a shared dict.
    """

    counts: dict
    content_digest: str
    cursor: str


def analyze_staging(snapshot_id, claim, *, admit, task_id=None):
    """Refresh the membership tables' planner statistics for a staged corpus.

    A source refresh calls this in a source step after its last staging
    batch, outside the global work-order lock (#895, change 8). Without it
    the snapshot guard re-derives the corpus evidence under that lock, in the
    ready transition, with statistics that predate every staged row: about
    1 s at 1,100 Families instead of about 0.1 s. Validation reads the same
    rows, so it runs after this too.

    The worker may not ANALYZE these tables itself; the definer
    ``stewardship_source_snapshot_analyze_v1`` does, as the schema owner,
    and only for a snapshot that is still staging with its live fenced owner.
    The snapshot is locked here first, in the usual order, as staging does.

    It is only an optimization: the completion trigger still analyzes the
    tables after the ready transition. So if another session's VACUUM or
    ANALYZE keeps it waiting past ``ANALYZE_LOCK_SECONDS``, or it runs past
    ``ANALYZE_STATEMENT_SECONDS``, the savepoint rolls back, the timeout log
    records what stopped it, its limit and the time it took, and this
    returns False so the refresh goes on as it did before. Any other error
    propagates. Returns True once the statistics are refreshed.
    """
    from parishkit.stewardship.audit.timeouts import record_timeout
    from parishkit.stewardship.jobs.broker import sql_timeout_kind

    _staging(snapshot_id, claim, admit)
    started = time.monotonic()
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL lock_timeout = '{ANALYZE_LOCK_SECONDS}s'")
            cursor.execute(
                f"SET LOCAL statement_timeout = '{ANALYZE_STATEMENT_SECONDS}s'"
            )
            cursor.execute(
                "SELECT public.stewardship_source_snapshot_analyze_v1(%s)",
                [snapshot_id],
            )
            return cursor.fetchone()[0] is True
    except DatabaseError as error:
        kind = sql_timeout_kind(error)
        if kind not in {"lock_timeout", "statement_timeout"}:
            raise
        record_timeout(
            Event.TASK_TIMED_OUT,
            what=kind,
            level="WARNING",
            task_id=task_id,
            limit_seconds=(
                ANALYZE_LOCK_SECONDS
                if kind == "lock_timeout"
                else ANALYZE_STATEMENT_SECONDS
            ),
            elapsed_seconds=time.monotonic() - started,
        )
        return False


def validate_snapshot(snapshot_id, claim, *, expected_counts, cursor, admit):
    """Validate a complete staged corpus and derive its completion evidence.

    This only reads: the manifest and its counts, every relationship, the
    content digest, and the display-only change counts against the base. A
    source refresh runs it in a source step, outside the global work-order
    lock (#895), and then freezes the result with ``complete_snapshot``
    under that lock. Nothing read here can change unseen in between: only
    the snapshot's live fenced owner (the caller) can add membership, the
    membership guard refuses updates, and the snapshot guard recomputes the
    counts, digest and relationships from the membership when the state
    becomes ``ready`` and refuses any difference.
    """
    if type(expected_counts) is not dict or set(expected_counts) != set(ENTITY_MODELS):
        raise InvalidSourcePayload(
            "Every source collection requires a completeness count."
        )
    if any(type(value) is not int or value < 0 for value in expected_counts.values()):
        raise InvalidSourcePayload("Source counts must be nonnegative integers.")
    cursor_text, _ = canonical_payload(cursor)
    with transaction.atomic():
        snapshot = _staging(snapshot_id, claim, admit)
        manifest = snapshot_manifest(snapshot_id)
        counts = {kind: len(items) for kind, items in manifest.items()}
        if counts != expected_counts:
            raise InvalidSourcePayload(
                "Source staging counts differ from completeness evidence."
            )
        _validate_relationships(snapshot_id, manifest)
        text = json.dumps(
            manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        )
        # Every refresh stages a complete corpus, so its counts are records
        # checked. The Admin task page also says how many changed (#242):
        # compare with the base, which promotion requires to still be the
        # current snapshot. The cursor carries it because the web role can
        # already read that column (and not validation), so no grant or
        # schema change is needed. A first load compares with nothing and
        # counts every record as changed.
        value = json.loads(cursor_text)
        changes = _changes(snapshot, manifest)
        if changes is not None:
            value["changes"] = changes
        # Ministries added, removed or renamed since the base, for the Admin
        # home page's notice (#342); display-only in the same way.
        ministries = record_changes(snapshot)
        if ministries is not None:
            value[CURSOR_KEY] = ministries
        return SnapshotEvidence(
            counts=counts,
            content_digest=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            # Plain JSON, not canonical_payload: the display-only additions
            # were never held to the source payload bounds.
            cursor=json.dumps(value, sort_keys=True, ensure_ascii=False),
        )


def complete_snapshot(snapshot_id, claim, evidence, *, admit):
    """Freeze evidence from ``validate_snapshot``: the snapshot becomes ``ready``.

    The write is one row. The snapshot guard still recomputes the corpus
    evidence from the membership in this transaction and refuses a ready
    snapshot whose counts or digest differ, so evidence that went stale
    after validation can never be frozen.
    """
    if not isinstance(evidence, SnapshotEvidence):
        raise TypeError("Source completion requires validated snapshot evidence.")
    with transaction.atomic():
        snapshot = _staging(snapshot_id, claim, admit)
        snapshot.content_digest = evidence.content_digest
        snapshot.counts = dict(evidence.counts)
        snapshot.validation = {"schema": "source-corpus-v1", "complete": True}
        snapshot.cursor = json.loads(evidence.cursor)
        snapshot.completed_at = _now()
        snapshot.state = "ready"
        snapshot.version += 1
        snapshot.save()
        return snapshot


def finish_snapshot(snapshot_id, claim, *, expected_counts, cursor, admit):
    """Validate a complete corpus and freeze its evidence in one transaction.

    The one-step form for callers outside a source refresh (setup loading),
    which do not split validation from completion.
    """
    with transaction.atomic():
        evidence = validate_snapshot(
            snapshot_id,
            claim,
            expected_counts=expected_counts,
            cursor=cursor,
            admit=admit,
        )
        return complete_snapshot(snapshot_id, claim, evidence, admit=admit)


def promote_snapshot(snapshot_id, claim, *, admit, reconcile):
    """Advance source truth and all owning-domain effects in exactly one transaction.

    Reconciliation must return exactly True after applying the real Phase 2
    Family/policy effects. Failure rolls back the pointer and every derived
    change, leaving the validated staging corpus available for a safe retry.
    """
    with transaction.atomic():
        # Promotion holds the global work-order lock, so one pathological
        # statement would stall the scheduler, installers and every other
        # owner behind it. Normal statements here take seconds; bound each one
        # so a bad plan fails this attempt (which retries) instead.
        with connection.cursor() as cursor:
            cursor.execute(
                f"SET LOCAL statement_timeout = '{PROMOTION_STATEMENT_SECONDS}s'"
            )
        verify_source(claim)
        current = _current()
        snapshot = SourceSnapshot.objects.select_for_update().get(pk=snapshot_id)
        if snapshot.task_id != claim.task_id or snapshot.source_fence != claim.fence:
            raise StorageInvariantError("Snapshot belongs to another source owner.")
        _admit(admit, "promote", snapshot)
        if snapshot.state != "ready" or snapshot.base_id != current.snapshot_id:
            raise InvalidSourcePayload(
                "Source promotion requires a ready current-base snapshot."
            )
        from parishkit.stewardship.campaigns.leader_changes import (
            leader_pointers,
            record_leader_changes,
        )

        # The pointers Ministry leadership derives from, read before the
        # source pointer moves, for the count-only audit below (#1034).
        leaders = leader_pointers()
        snapshot.generation = current.generation + 1
        snapshot.promoted_at = _now()
        snapshot.state = "promoted"
        snapshot.version += 1
        snapshot.save()
        current.snapshot = snapshot
        current.organization_id = snapshot.organization_id
        current.generation = snapshot.generation
        current.version += 1
        current.save()
        if reconcile(snapshot) is not True:
            raise StorageInvariantError("Source reconciliation did not complete.")
        # Operational generation metadata does not pin the entire source corpus.
        # Content-dependent audit parents acquire a separate explicit input pin.
        record_action(
            Action.SOURCE_PROMOTED,
            actor_kind=ActorKind.SYSTEM,
            actor_id=claim.worker_id,
            subject_id=claim.task_id,
            context={
                "before_version": snapshot.generation - 1,
                "after_version": snapshot.generation,
                "count": sum(snapshot.counts.values()),
                "source_fingerprint": snapshot.content_digest,
                "outcome": Outcome.SUCCEEDED,
            },
        )
        # One count-only event when the new snapshot changes who leads which
        # Ministry; best-effort, so it never fails the promotion (#1034).
        record_leader_changes(
            leaders,
            actor_id=claim.worker_id,
            subject_id=claim.task_id,
            promoted_snapshot=snapshot.pk,
        )
        # Long derived work cannot publish after its owner silently expires.
        verify_source(claim)
        return snapshot


@contextmanager
def read_snapshot(snapshot_id=None, *, metadata_only=False):
    """Keep a shared row lock through every lazy corpus query and serialization.

    Concurrent readers share this lock. Compaction and new protection references
    use the same snapshot row. A selector losing a race to compaction receives
    an explicit unavailable result, never a partial or substituted pinned corpus.
    Metadata-only consumers retain identical locking without fetching source
    validation/cursor details they neither use nor have permission to read.
    """
    with transaction.atomic():
        if snapshot_id is None:
            snapshot_id = SourceCurrent.objects.get(singleton=True).snapshot_id
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id FROM stewardship_source_snapshot WHERE id=%s "
                "AND state='promoted' AND compacted_at IS NULL FOR SHARE",
                (snapshot_id,),
            )
            if cursor.fetchone() is None:
                raise InvalidSourcePayload(
                    "The requested source corpus is unavailable."
                )
        snapshots = SourceSnapshot.objects
        if metadata_only:
            snapshots = snapshots.only("id", "state", "compacted_at")
        yield snapshots.get(pk=snapshot_id)


def reconstruct_snapshot(snapshot_id=None, kinds=None):
    """Materialize one corpus while its snapshot is protected from cleanup.

    ``kinds`` limits it to those collections (all of them by default).
    """
    with read_snapshot(snapshot_id) as snapshot:
        return {
            kind: {
                row.source_key: row.payload.payload
                for row in membership.objects.filter(snapshot=snapshot)
                .select_related("payload")
                .iterator(chunk_size=500)
            }
            for kind, (_, membership) in ENTITY_MODELS.items()
            if kinds is None or kind in kinds
        }
