"""Family dispatch checks remembered per bulk item until it writes (#3194).

remembered_check reuses a check's result inside one bulk item only while
the item's transaction has written no row since the check read it. These
tests replace the write count (admission._writes, a PostgreSQL read) with a
counter, so the rule itself is pinned without a database; the PostgreSQL
tests check the real count and the real checks.
"""

import pytest

from parishkit.stewardship.jobs import admission
from parishkit.stewardship.jobs.admission import remembered_check, remembered_scopes


class Writes:
    """A stand-in write count: rows written so far to each table."""

    def __init__(self):
        self.rows = {}
        self.asked = []
        # False: PostgreSQL is not counting (track_counts off), so None.
        self.counting = True

    def __call__(self, tables):
        self.asked.append(tuple(tables))
        if not self.counting:
            return None
        return sum(self.rows.get(table, 0) for table in tables)

    def write(self, table):
        """Write one row to ``table``."""
        self.rows[table] = self.rows.get(table, 0) + 1


TABLES = ("read_a", "read_b")


@pytest.fixture
def writes(monkeypatch):
    """Count writes without a database."""
    counter = Writes()
    monkeypatch.setattr(admission, "_writes", counter)
    return counter


def reader(values):
    """A check that returns the next value on each read, counting reads."""
    reads = []

    def read():
        reads.append(1)
        value = values[len(reads) - 1]
        if isinstance(value, Exception):
            raise value
        return value

    return read, reads


def test_outside_a_bulk_item_every_call_reads(writes):
    """The per-task path (no remembered_scopes) reads every time, as before."""
    read, reads = reader(["a", "b"])
    assert remembered_check("key", read, TABLES) == "a"
    assert remembered_check("key", read, TABLES) == "b"
    assert len(reads) == 2
    # Without an item there is nothing to compare, so no write count is read.
    assert writes.asked == []


def test_a_result_is_reused_until_the_item_writes_what_it_reads(writes):
    """No write to its tables since the read: reused. Such a write: read again."""
    read, reads = reader(["first", "second", "third"])
    with remembered_scopes():
        assert remembered_check("key", read, TABLES) == "first"
        assert remembered_check("key", read, TABLES) == "first"
        assert len(reads) == 1
        # A write to a table the check does not read (a Task row, say).
        writes.write("task_run")
        assert remembered_check("key", read, TABLES) == "first"
        assert len(reads) == 1
        writes.write("read_b")
        assert remembered_check("key", read, TABLES) == "second"
        assert remembered_check("key", read, TABLES) == "second"
        writes.write("read_a")
        assert remembered_check("key", read, TABLES) == "third"
    assert len(reads) == 3
    assert set(writes.asked) == {TABLES}


def test_a_refusal_is_never_remembered(writes):
    """A check that raises reads (and raises) again on the next call."""
    read, reads = reader([PermissionError("held"), PermissionError("held"), "ok"])
    with remembered_scopes():
        for _ in range(2):
            with pytest.raises(PermissionError):
                remembered_check("key", read, TABLES)
        assert remembered_check("key", read, TABLES) == "ok"
        assert remembered_check("key", read, TABLES) == "ok"
    assert len(reads) == 3


def test_without_a_write_count_nothing_is_reused(writes):
    """track_counts off (no count): every call reads, and an earlier result
    is dropped, since writes made meanwhile would not show (fails closed)."""
    read, reads = reader(["a", "b", "c", "d"])
    with remembered_scopes():
        assert remembered_check("key", read, TABLES) == "a"
        writes.counting = False
        assert remembered_check("key", read, TABLES) == "b"
        assert remembered_check("key", read, TABLES) == "c"
        # Counting again, at the same count as when "a" was read: still read.
        writes.counting = True
        assert remembered_check("key", read, TABLES) == "d"
    assert len(reads) == 4


def test_each_key_and_each_item_is_read_on_its_own(writes):
    """Different keys never share a result, nor do two items."""
    read, reads = reader(["a", "b", "c"])
    with remembered_scopes():
        assert remembered_check(("check", 1), read, TABLES) == "a"
        assert remembered_check(("check", 2), read, TABLES) == "b"
    with remembered_scopes():
        assert remembered_check(("check", 1), read, TABLES) == "c"
    assert len(reads) == 3
