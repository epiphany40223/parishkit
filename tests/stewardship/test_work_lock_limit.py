"""Only a lock that was not granted in time becomes ``WorkOrderBusy`` (#3753)."""

import psycopg.errors
import pytest
from django.db import OperationalError

from parishkit.stewardship.campaigns.work_locks import (
    WORK_ORDER_LOCK,
    WorkOrderBusy,
    _lock_within,
)


class Cursor:
    """Records each statement; the lock's own raises ``cause``, if given."""

    def __init__(self, cause=None):
        self.cause, self.values = cause, []

    def execute(self, sql, params=None):
        self.values.append(params)
        if "advisory" in sql and self.cause:
            raise OperationalError("synthetic") from self.cause("synthetic")

    def fetchone(self):
        return ("7s",)


def test_the_limit_is_set_for_the_lock_alone_and_put_back():
    cursor = Cursor()
    _lock_within(cursor, 25)
    assert cursor.values == [None, ["25000ms"], WORK_ORDER_LOCK, ["7s"]]


def test_a_tiny_limit_is_never_sent_as_no_limit():
    """PostgreSQL reads 0 as "wait for ever"."""
    cursor = Cursor()
    _lock_within(cursor, 0.0001)
    assert cursor.values[1] == ["1ms"]


def test_a_lock_not_granted_in_time_is_busy():
    with pytest.raises(WorkOrderBusy):
        _lock_within(Cursor(psycopg.errors.LockNotAvailable), 25)


@pytest.mark.parametrize(
    "cause", ["DeadlockDetected", "QueryCanceled", "AdminShutdown", "ConnectionFailure"]
)
def test_any_other_fault_stays_a_fault(cause):
    """It must still be recorded as a failed Submit, not pass for a busy site."""
    with pytest.raises(OperationalError):
        _lock_within(Cursor(getattr(psycopg.errors, cause)), 25)
