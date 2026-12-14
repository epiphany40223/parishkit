"""Family dispatch checks read once per bulk item until it writes (#3194).

Inside one bulk send item (jobs.admission.remembered_scopes) the dispatch
checks ``bound_dispatch`` and ``disposition`` reuse their first result
only while the item's transaction has written no row to the tables they
read (DISPATCH_TABLES) since. These tests make the writes a bulk item can
make, in the item's own transaction, and check that every later check
sees them.
"""

import re
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs import admission, family_mail_dispatch
from parishkit.stewardship.jobs.admission import remembered_scopes
from parishkit.stewardship.jobs.family_mail_dispatch import (
    DISPATCH_TABLES,
    FamilyDeliveryHeld,
    _bound_message,
    _scheduled_disposition,
    bound_dispatch,
    disposition,
)
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status

from .auth_builders import unguarded
from .campaign_builders import campaign_clock, complete_empty_catchup
from .response_builders import activate_response_service
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import (  # noqa: F401
    allocate,
    family_mail,
    handler,
)
from .test_restore_review_delivery_postgresql import held_reminder, prepared

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(params=["production", "testing"])
def invitation(request, family_mail):  # noqa: F811
    """One prepared invitation at its due time, in Production or Testing."""
    harness = family_mail
    if request.param == "production":
        harness = activate_response_service(harness)
        complete_empty_catchup(harness.campaign, uuid4())
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        yield prepare(harness)


@pytest.fixture
def reads(monkeypatch):
    """Count the real reads behind each remembered dispatch check."""
    counts = {"disposition": 0, "message": 0}

    def counted(name, original):
        def read(*args):
            counts[name] += 1
            return original(*args)

        return read

    monkeypatch.setattr(
        family_mail_dispatch,
        "_scheduled_disposition",
        counted("disposition", _scheduled_disposition),
    )
    monkeypatch.setattr(
        family_mail_dispatch, "_bound_message", counted("message", _bound_message)
    )
    return counts


def _task_status(message):
    """The message's Task as it is stored now."""
    return _status(TaskRun.objects.get(pk=message.task_id))


def _write(sql, values):
    """Make one row write in the caller's transaction, past the SQL guards."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(sql, values)


def test_checks_are_read_again_after_the_items_own_write(invitation, reads):
    """Reused while the item writes nothing; a write is seen by the next check.

    The writes are those a bulk item makes itself: a Task transition (its
    claim or progress), the occurrence planning skips or coalesces, and its
    own message.
    """
    message = invitation
    with work_transaction(), remembered_scopes():
        status = _task_status(message)
        row = bound_dispatch(status)
        assert disposition(row) is None
        again = bound_dispatch(status)
        assert disposition(again, check_recipient=True) is None
        # One read each; every caller still gets its own copy of the row.
        assert reads == {"disposition": 1, "message": 1}
        assert again is not row and again.pk == row.pk

        # A Task transition: the Task binding is checked on every call, so a
        # status it made stale is refused at once, while the message binding
        # and the disposition, which read no Task row, stay remembered.
        _write(
            "UPDATE stewardship_task_run SET version=version+1 WHERE id=%s",
            [message.task_id],
        )
        with pytest.raises(PermissionError, match="Task binding differs"):
            bound_dispatch(status)
        status = _task_status(message)
        assert disposition(bound_dispatch(status)) is None
        assert reads == {"disposition": 1, "message": 1}

        # Planning skips the occurrence (as when it coalesces it into
        # another): the next disposition reads again and sees it.
        _write(
            "UPDATE stewardship_schedule_occurrence SET state='skipped',"
            " version=version+1 WHERE id=%s",
            [message.semantic_key],
        )
        assert disposition(bound_dispatch(status)) == "scope_replaced"
        assert reads == {"disposition": 2, "message": 2}

        # The item's own message write: bound_dispatch reads it again.
        _write(
            "UPDATE stewardship_outbox_message SET pause_version=7 WHERE id=%s",
            [message.pk],
        )
        assert bound_dispatch(status).pause_version == 7
        assert reads["message"] == 3


def test_a_refused_check_is_read_again(invitation, reads):
    """A held message's refusal is never reused: each call reads and refuses."""
    message = invitation
    with work_transaction(), remembered_scopes():
        row = bound_dispatch(_task_status(message))
        _write(
            "UPDATE stewardship_outbox_message"
            " SET not_before=clock_timestamp() + interval '1 hour' WHERE id=%s",
            [message.pk],
        )
        row.refresh_from_db()
        for count in (1, 2):
            with pytest.raises(FamilyDeliveryHeld, match="retry is not due"):
                disposition(row)
            assert reads["disposition"] == count


def test_the_per_task_path_reads_every_time(invitation, reads):
    """Outside a bulk item nothing is remembered, as before #3194."""
    message = invitation
    with work_transaction():
        status = _task_status(message)
        for _ in range(2):
            assert disposition(bound_dispatch(status)) is None
    assert reads == {"disposition": 2, "message": 2}


def test_without_write_counts_nothing_is_reused(invitation, reads):
    """track_counts off: PostgreSQL counts no writes, so the checks cannot
    tell whether the item wrote, and read every time (fail closed)."""
    message = invitation
    with work_transaction(), remembered_scopes():
        # A superuser-only setting; the test login is the superuser.
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL track_counts = off")
        assert admission._writes(DISPATCH_TABLES) is None
        status = _task_status(message)
        for count in (1, 2):
            assert disposition(bound_dispatch(status)) is None
            assert reads == {"disposition": count, "message": count}


def _tables_read(message):
    """The tables the remembered checks read for ``message``, in one item."""
    with work_transaction():
        status = _task_status(message)
        with CaptureQueriesContext(connection) as queries:
            row = _bound_message(status)
            assert _scheduled_disposition(row) is None
    read = set()
    for query in queries.captured_queries:
        # Table names, not the SQL functions some queries call.
        read |= set(re.findall(r"\b(stewardship_[a-z0-9_]+)\b(?!\s*\()", query["sql"]))
    return read


# The tables the remembered checks read in each case below, which between
# them take every branch that reads a table: Production reads the
# activation catch-up, Testing its rehearsal epoch, and a reminder sent
# again after a restore (#757) the later reminders' fulfillments.
_READ_BY_ALL = {
    "stewardship_campaign",
    "stewardship_campaign_configuration",
    "stewardship_campaign_credentials",
    "stewardship_campaign_work_gate",
    "stewardship_family_send_stop",
    "stewardship_outbox_message",
    "stewardship_restore_delivery_hold",
    "stewardship_schedule_definition",
    "stewardship_schedule_occurrence",
    "stewardship_source_current",
    "stewardship_system_configuration",
}
TABLES_READ = {
    "production": _READ_BY_ALL | {"stewardship_activation_catchup"},
    "testing": _READ_BY_ALL | {"stewardship_rehearsal_epoch"},
    "resent_reminder": _READ_BY_ALL
    | {"stewardship_activation_catchup", "stewardship_schedule_fulfillment"},
}


def test_the_listed_tables_are_those_the_checks_read():
    """DISPATCH_TABLES is exactly what the cases below read, between them.

    A table the checks read but the list left out would not make them read
    again; a table listed but never read shows that a branch lost its test
    case or the list went stale.
    """
    assert set().union(*TABLES_READ.values()) == set(DISPATCH_TABLES)


def test_an_invitation_reads_its_tables(invitation, request):
    """A prepared invitation's checks read exactly the tables pinned above."""
    mode = request.node.callspec.params["invitation"]
    assert _tables_read(invitation) == TABLES_READ[mode]


def test_a_resent_reminder_reads_its_tables(family_mail):  # noqa: F811
    """A reminder sent again after a restore reads exactly the tables pinned
    above, the later reminders' fulfillments among them."""
    harness, _, _, first, _ = held_reminder(
        family_mail, decide_first="resend_authorized"
    )
    with campaign_clock(first.current_revision.due_at + timedelta(hours=1)):
        read = _tables_read(prepared(harness))
    assert read == TABLES_READ["resent_reminder"]


def test_the_write_count_sees_each_write_to_the_tables(invitation):
    """The count rises with each row write to the listed tables only, not
    with a row lock; a table that does not exist fails rather than counts
    nothing."""
    message = invitation
    with work_transaction():
        count = admission._writes(DISPATCH_TABLES)
        ScheduleOccurrence.objects.select_for_update().get(pk=message.semantic_key)
        _write(
            "UPDATE stewardship_task_run SET version=version+1 WHERE id=%s",
            [message.task_id],
        )
        assert admission._writes(DISPATCH_TABLES) == count
        _write(
            "UPDATE stewardship_schedule_occurrence SET version=version+1 WHERE id=%s",
            [message.semantic_key],
        )
        assert admission._writes(DISPATCH_TABLES) == count + 1
        with pytest.raises(DatabaseError), transaction.atomic():
            admission._writes(("stewardship_no_such_table",))
