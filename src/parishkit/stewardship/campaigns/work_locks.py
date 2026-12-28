"""Common short-transaction order for lifecycle, task and source admission.

For campaign-scoped work the existing lifecycle advisory lock precedes
retry-root/task and domain rows. Unrelated tasks retain independent root locks.
This prevents a task callback waiting for Campaign while an archive/configuration
transition waits for that same task. File installers retain their separate
session lock before joining this order. The one-time setup completion worker
also pins installer serialization, without writing files, before entering its
short atomic SQL activation. No worker holds this transaction during provider I/O.
"""

from contextlib import contextmanager
from time import monotonic
from uuid import UUID

from django.db import OperationalError, connection, transaction

from parishkit.stewardship.storage import StorageInvariantError

WORK_ORDER_LOCK = (736220, 1)
LOCK_NOT_AVAILABLE = "55P03"


class WorkOrderBusy(Exception):
    """The work-order lock was not granted within the caller's own limit.

    ``limit`` and ``elapsed`` are seconds. The transaction that asked is
    aborted and must be left: it can only roll back.
    """

    def __init__(self, limit, elapsed):
        super().__init__("The work order stayed busy for the whole limit.")
        self.limit = limit
        self.elapsed = elapsed


def lock_work_order(*, wait_seconds=None):
    """Join lifecycle serialization before taking any task/domain write locks.

    It waits as long as it takes, for every caller but a Family's own request,
    which passes ``wait_seconds`` (``family_waits``, #3753).
    """
    if connection.vendor != "postgresql" or not connection.in_atomic_block:
        raise StorageInvariantError("Work admission requires a PostgreSQL transaction.")
    with connection.cursor() as cursor:
        if wait_seconds is None:
            cursor.execute("SELECT pg_advisory_xact_lock(%s,%s)", WORK_ORDER_LOCK)
        else:
            _lock_within(cursor, wait_seconds)


def _lock_within(cursor, seconds):
    """Take the lock within ``seconds`` or raise ``WorkOrderBusy``.

    The limit is this one statement's. It is set for this transaction only,
    and the earlier value is back before the caller's next statement, so it
    can end neither later work here nor the connection's next transaction.
    """
    cursor.execute("SELECT current_setting('lock_timeout')")
    (earlier,) = cursor.fetchone()
    # At least 1 ms: PostgreSQL reads 0 as no limit.
    limit = f"{max(1, round(seconds * 1000))}ms"
    cursor.execute("SELECT set_config('lock_timeout',%s,true)", [limit])
    started = monotonic()
    try:
        cursor.execute("SELECT pg_advisory_xact_lock(%s,%s)", WORK_ORDER_LOCK)
    except OperationalError as error:
        if getattr(error.__cause__, "sqlstate", None) != LOCK_NOT_AVAILABLE:
            raise
        raise WorkOrderBusy(seconds, monotonic() - started) from error
    cursor.execute("SELECT set_config('lock_timeout',%s,true)", [earlier])


def require_work_order():
    """Fail closed if a caller skipped the owning scope before taking task locks."""
    if connection.vendor != "postgresql" or not connection.in_atomic_block:
        raise StorageInvariantError("Work admission requires an ordered transaction.")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() "
            "AND locktype='advisory' AND classid=%s AND objid=%s AND objsubid=2 "
            "AND mode='ExclusiveLock' AND granted)",
            WORK_ORDER_LOCK,
        )
        if cursor.fetchone() != (True,):
            raise StorageInvariantError(
                "Work admission requires its owning lock order."
            )


def lock_campaign_exports(campaign_id):
    """Exclude one campaign's export admission from this transition (#147).

    Export admission no longer joins the global work order: it takes only a
    per-campaign lock. A transition that changes what export admission reads
    for a campaign (its lifecycle, a purge work gate, the go-live gate) takes
    the same lock here, after the global lock and before any row lock, so it
    waits for exports already admitted there and later admissions see it.
    The SQL helper joins the global order itself when a caller has not.
    """
    if not isinstance(campaign_id, UUID):
        raise TypeError("Campaign identities must be UUIDs.")
    if connection.vendor != "postgresql" or not connection.in_atomic_block:
        raise StorageInvariantError("Work admission requires a PostgreSQL transaction.")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_export_campaign_lock_v1(%s,true)", [campaign_id]
        )


def lock_current_campaign_exports():
    """Order a configuration activation with the current campaign's exports.

    An activation can change the current campaign's end date or reopen it
    (a lifecycle transition), so it takes that campaign's export lock right
    after the global lock and before any row lock (#147). The current-campaign
    pointer changes only under the global lock the caller already holds.
    """
    if connection.vendor != "postgresql" or not connection.in_atomic_block:
        raise StorageInvariantError("Work admission requires a PostgreSQL transaction.")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_export_campaign_lock_v1(current_campaign_id,true) "
            "FROM stewardship_system_configuration "
            "WHERE current_campaign_id IS NOT NULL"
        )


@contextmanager
def export_transaction(campaign_id):
    """Admit one campaign's export without waiting on the global work order.

    Queueing an export used to take the global lock, so it waited behind every
    source promotion, installer and task transition (#147). It needs only to
    be ordered against transitions of its own campaign: the per-campaign lock
    comes first, before any row lock, and the SQL admission guards take it too.
    Inside a transaction that already holds the global lock, which already
    excludes every transition, the SQL helper takes nothing more.
    """
    if not isinstance(campaign_id, UUID):
        raise TypeError("Campaign identities must be UUIDs.")
    if connection.vendor != "postgresql":
        raise StorageInvariantError("Export admission requires PostgreSQL.")
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT stewardship_export_campaign_lock_v1(%s,false)", [campaign_id]
            )
        yield


def refuse_lost_transaction():
    """Raise if the current transaction can only be rolled back (#4097).

    A best-effort step catches its own error in a savepoint and lets its owner
    go on. If the connection ended there, nothing of the whole transaction can
    be stored, but Django ends such a block without any error, and the caller
    would report a success. Call it last in a transaction with such a step.
    It doesn't see a raw cursor's error caught without a savepoint.
    """
    if connection.needs_rollback:
        raise transaction.TransactionManagementError(
            "The transaction was lost in a step whose error was caught."
        )


@contextmanager
def work_transaction(*, wait_seconds=None):
    """Compose one ordered short transaction, including inside an existing owner.

    ``wait_seconds`` is ``lock_work_order``'s. A block that ends well although
    its transaction is lost raises (``refuse_lost_transaction``).
    """
    with transaction.atomic():
        lock_work_order(wait_seconds=wait_seconds)
        yield
        refuse_lost_transaction()


@contextmanager
def read_transaction():
    """Observe one consistent snapshot without joining the writers' lock order.

    The work-order lock orders writers so they cannot deadlock; a pure read
    takes no row locks and needs only a coherent view of rows that writers
    commit atomically (an activated configuration with its projections, a
    promoted source snapshot with its pointer). REPEATABLE READ gives every
    statement in the block the same snapshot, so a read can never pair a newly
    committed configuration with an older projection, and READ ONLY makes any
    accidental write fail closed instead of escaping the writers' order. Admin
    page views use this so a long writer (a source promotion, an installer)
    never blocks them. Helpers that assert require_work_order() still refuse
    here: such a view needs work_transaction().

    Inside an existing transaction the snapshot and isolation already belong
    to its owner, so the block only nests; it never adds or drops that owner's
    lock.
    """
    if connection.vendor != "postgresql":
        raise StorageInvariantError("Snapshot reads require PostgreSQL.")
    if connection.in_atomic_block:
        with transaction.atomic():
            yield
        return
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield
