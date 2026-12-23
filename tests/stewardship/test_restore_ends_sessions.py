"""How a restore ends restored sign-ins, without a database (#3727).

The database behaviour is proven in
``database/test_restore_ends_sessions_postgresql.py``.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from parishkit.stewardship.accounts import authentication, sessions
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_database import offline_columns, offline_grants

RESTORED = datetime(2054, 10, 5, 12, 0, 0, 500000, tzinfo=UTC)


@pytest.mark.parametrize(
    ("initiated", "dead"),
    [
        (int((RESTORED - timedelta(minutes=5)).timestamp()), True),
        (int(RESTORED.timestamp()) - 1, True),
        # Whole seconds: one started in the restore's own second is new.
        (int(RESTORED.timestamp()), False),
        (int(RESTORED.timestamp()) + 60, False),
        (None, True),
        (True, True),
    ],
)
def test_a_pending_sign_in_from_before_the_restore_is_dead(
    monkeypatch, initiated, dead
):
    """Its start decides it; one with no usable start is refused."""
    monkeypatch.setattr(authentication, "last_restore_at", lambda: RESTORED)
    data = {"initiated_at": initiated}
    assert authentication._started_before_restore(data) is dead


def test_a_site_never_restored_refuses_no_sign_in(monkeypatch):
    """With no restore the check decides nothing."""
    monkeypatch.setattr(authentication, "last_restore_at", lambda: None)
    assert authentication._started_before_restore({}) is False


def test_a_site_never_restored_reads_no_transition():
    """The runtime row alone answers; no query runs (none is allowed here)."""
    assert sessions.last_restore_at(SimpleNamespace(restore_id=None)) is None


class Cursor:
    """Records statements and answers the update's RETURNING."""

    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, statement, parameters):
        self.calls.append((statement, parameters))

    def fetchall(self):
        return self.rows


def fake_connection(monkeypatch, rows, *, atomic=True):
    """Stand in for the connection; returns the cursor that records."""
    cursor = Cursor(rows)
    monkeypatch.setattr(
        sessions,
        "connection",
        SimpleNamespace(in_atomic_block=atomic, cursor=lambda: cursor),
    )
    return cursor


def test_each_ended_admin_session_has_one_audit_event(monkeypatch):
    """Sessions and their people stay paired; no session, no event."""
    pairs = [(UUID(int=1), UUID(int=11)), (UUID(int=2), UUID(int=12))]
    cursor = fake_connection(monkeypatch, pairs)
    sessions.end_restored_admin_sessions(correlation_id=UUID(int=9))
    _, (statement, parameters) = cursor.calls
    assert "'admin_revoked'" in statement
    assert parameters == [
        UUID(int=9),
        [UUID(int=1), UUID(int=2)],
        [UUID(int=11), UUID(int=12)],
    ]
    cursor = fake_connection(monkeypatch, [])
    sessions.end_restored_admin_sessions(correlation_id=UUID(int=9))
    assert len(cursor.calls) == 1


def test_ending_restored_sessions_needs_the_review_transaction(monkeypatch):
    """Outside it, the endings could commit without the review."""
    cursor = fake_connection(monkeypatch, [], atomic=False)
    with pytest.raises(RuntimeError, match="review transaction"):
        sessions.end_restored_admin_sessions(correlation_id=UUID(int=9))
    assert cursor.calls == []


def test_the_recovery_login_may_end_admin_sessions_but_no_family_session():
    """The grants it already holds suffice, so the change needs no migration."""
    columns = offline_columns(ServiceRole.ADMIN_RECOVERY)
    portal = columns["stewardship_portal_session"]
    assert portal["UPDATE"] >= {"revoked_at", "version", "actor_id", "correlation_id"}
    assert portal["SELECT"] >= {
        "id",
        "principal_id",
        "revoked_at",
        "last_activity_at",
        "version",
    }
    tables = offline_grants(ServiceRole.ADMIN_RECOVERY)
    assert "INSERT" in tables["stewardship_audit_event"]
    assert "stewardship_family_session" not in set(tables) | set(columns)
