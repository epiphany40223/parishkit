"""Connection-pinned, deployment-wide installer serialization across commits."""

from contextlib import contextmanager
from threading import get_ident, local

from django.db import connection

from parishkit.stewardship.campaigns.work_locks import WORK_ORDER_LOCK
from parishkit.stewardship.storage import StorageInvariantError

INSTALLER_LOCK = (736212, 1)
_scope = local()


class ConfigurationBusy(RuntimeError):
    """Another installer owns the deployment; its caller may retry later."""


class InstallerLock:
    """Detect a reconnect/thread change rather than continuing without the lock."""

    def __init__(self, raw):
        self.raw = raw
        self.thread = get_ident()

    def check(self):
        """Every file/DB boundary requires the same live PostgreSQL connection."""
        if (
            get_ident() != self.thread
            or connection.connection is not self.raw
            or self.raw.closed
            or getattr(_scope, "lock", None) is not self
        ):
            raise StorageInvariantError("The configuration installer lock was lost.")


@contextmanager
def installation_lock():
    """Acquire without unbounded waiting; always release the exact owning session.

    Session advisory locks require a direct PostgreSQL connection, never a
    transaction-pooling proxy. No outer transaction may contain the workflow:
    each prepare/checkpoint/activation must really commit before file selection.
    """
    if (
        connection.vendor != "postgresql"
        or connection.in_atomic_block
        or not connection.get_autocommit()
        or getattr(_scope, "lock", None)
    ):
        raise StorageInvariantError("Installation requires its own PostgreSQL session.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", INSTALLER_LOCK)
        if not cursor.fetchone()[0]:
            raise ConfigurationBusy("Configuration installation is already running.")
    raw = connection.connection
    guard = InstallerLock(raw)
    _scope.lock = guard
    body_failed = False
    try:
        yield guard
    except BaseException:
        body_failed = True
        raise
    finally:
        _scope.lock = None
        try:
            _release(raw, INSTALLER_LOCK)
        except BaseException:
            # Preserve the body's classifiable failure even if cleanup also fails.
            if not body_failed:
                raise


@contextmanager
def work_order_held():
    """Hold the work order for the installer's session, across its transactions.

    From the last check before the YAML switch until the activation has ended
    nothing may begin that the activation would refuse, such as the next batch
    of a send (#4091). The activation takes the same lock again for its own
    transaction, which PostgreSQL allows one session.

    The installer takes this after its own lock and holds no row lock while it
    waits, so the order of ``campaigns.work_locks`` is kept. Every Submit and
    form opening waits meanwhile; a sign-in waits only while the file is ahead
    or the activation runs. So only the check, the switch (with its two fsyncs)
    and the activation belong inside. PostgreSQL lets the lock go when the
    session ends, so a killed installer never keeps it.
    """
    if connection.in_atomic_block or getattr(_scope, "lock", None) is None:
        raise StorageInvariantError("The work order is held only by an installer.")
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_lock(%s, %s)", WORK_ORDER_LOCK)
    raw = connection.connection
    body_failed = False
    try:
        yield
    except BaseException:
        body_failed = True
        raise
    finally:
        try:
            _release(raw, WORK_ORDER_LOCK)
        except BaseException:
            # As above: the body's own failure says more.
            if not body_failed:
                raise


def _release(raw, lock):
    """Unlock the original session, discarding a failed handle without reconnecting."""
    if raw.closed:
        if connection.connection is raw:
            connection.close()
        return
    try:
        with raw.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", lock)
            if not cursor.fetchone()[0]:
                raise StorageInvariantError(
                    "The configuration installer lock was lost."
                )
    except BaseException:
        if connection.connection is raw:
            connection.close()
        else:
            raw.close()
        raise
