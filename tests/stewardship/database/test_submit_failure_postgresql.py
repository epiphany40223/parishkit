"""A Family's submit the database refuses is recorded and opens an incident (#3317).

Real HTTP submits under the restricted web login, a real refusal raised by a
trigger at the response's INSERT, and the real operational collector under the
worker login. The trigger's message carries private text, so these tests also
show that the text goes nowhere.
"""

import json
import logging
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from parishkit.stewardship.audit.critical_events import WINDOW
from parishkit.stewardship.audit.models import (
    CriticalEventAcknowledgement,
    OperationalLog,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import operational_collection
from parishkit.stewardship.jobs.delivery_metadata import alert_counts
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalNotice,
)
from parishkit.stewardship.observability import Event, SafeJsonFormatter
from parishkit.stewardship.responses import submit_failures
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.system_health import (
    CURRENT_SUBMIT_FAILURES,
    _facts,
    submit_failure_params,
)

from .earlier_guards import put_back_0248
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    login,
    post,
)
from .role_grants import web_login
from .task_logins import task_login
from .test_operational_collection_postgresql import consume, schedule

pytestmark = pytest.mark.django_db(transaction=True)
MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0248_family_submit_failure.sql").read_text(encoding="utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
ACL = FROZEN[FROZEN.index("SELECT set_config(") : FROZEN.index("-- The full event")]
PRIVATE = "Private Person, 12 Sample Street"


@contextmanager
def refusing():
    """The database refuses every response, with private text in its message."""
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE FUNCTION test_refuse_submit() RETURNS trigger LANGUAGE plpgsql "
            f"AS $$ BEGIN RAISE EXCEPTION '{PRIVATE}' USING ERRCODE='23514'; END $$"
        )
        cursor.execute(
            "CREATE TRIGGER test_refuse_submit BEFORE INSERT ON stewardship_submission "
            "FOR EACH ROW EXECUTE FUNCTION test_refuse_submit()"
        )
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("DROP FUNCTION test_refuse_submit() CASCADE")


def submit(harness, form, **changes):
    """Post the form's own answers as the page does."""
    body = {"baseline": form["baseline"], "answers": answers_for(form), **changes}
    harness.client.raise_request_exception = False
    return post(harness.client, "/family/submit", body)


def failed(harness, form, times=1):
    """Submit ``times`` while the database refuses; each answer is the same 500."""
    with refusing(), web_login():
        for _ in range(times):
            response = submit(harness, form)
            assert response.status_code == 500
            assert PRIVATE.encode() not in response.content
    assert not Submission.objects.exists()


def entries():
    """The durable entries, oldest first."""
    return list(
        OperationalLog.objects.filter(event="family_submit_failed").order_by(
            "created_at"
        )
    )


def lines(caplog, event=Event.FAMILY_SUBMIT_FAILED):
    """The process log's lines of one event, as the server writes them."""
    written = [SafeJsonFormatter().format(record) for record in caplog.records]
    assert not any(PRIVATE in line for line in written)
    return [line for line in map(json.loads, written) if line["message"] == event.value]


def current():
    """System health's facts about failed submits, read as the web login."""
    with web_login():
        return _facts().submit_failures


def collect(monkeypatch):
    """One pass of the operational collector, whatever the minute."""
    key = uuid4()
    monkeypatch.setattr(operational_collection, "_minute_key", lambda now: key)
    (identifier,) = schedule()
    consume(identifier)


def banner():
    """The critical-problems banner's counts and ended events."""
    counts, _, _, ended = alert_counts(timezone.now() - WINDOW, limit=10)
    return counts, ended


@pytest.mark.parametrize(
    "service, mode",
    [("response_service", "testing"), ("live_response_service", "production")],
)
def test_a_refused_submit_is_one_entry_and_one_incident_until_the_family_submits(
    request, monkeypatch, caplog, service, mode
):
    """Each try has its line; the Family has one entry, problem and incident,
    and all three end once its submit is accepted."""
    harness = request.getfixturevalue(service)
    form = load_form(harness)
    with caplog.at_level(logging.INFO):
        failed(harness, form, times=3)
    facts = {
        "route": "family:submit",
        "sqlstate": "23514",
        "mode": mode,
        "family_duid": 1,
    }
    found = lines(caplog)
    assert len(found) == 3
    for line in found:
        assert line["level"] == "ERROR"
        assert line["extra"]["submit"] == facts
        assert line["extra"]["failure_kind"] == "database_write_refused"
        assert line["extra"]["error_class"] == "django.db.utils.IntegrityError"
    (entry,) = entries()
    assert (entry.level, entry.schema) == ("CRITICAL", "family_submit")
    assert entry.actor_id is None
    assert entry.context == facts | {
        "failure_kind": "database_write_refused",
        "error_class": "django.db.utils.IntegrityError",
    }
    problem = current()
    assert (problem.count, problem.family_duid, problem.mode) == (1, 1, mode)
    assert problem.family_id and problem.since == entry.created_at
    assert banner()[0] == {"family_submit_failed": 1}
    collect(monkeypatch)
    incident = OperationalIncident.objects.get(kind="family_submit_failed")
    assert (incident.level, incident.occurrences) == ("CRITICAL", 1)
    assert incident.resolved_at is None
    # Still failing: another pass changes and sends nothing.
    collect(monkeypatch)
    incident.refresh_from_db()
    assert incident.occurrences == 1 and incident.resolved_at is None
    with web_login():
        assert submit(harness, form).status_code == 200
    assert current().count == 0
    collect(monkeypatch)
    incident.refresh_from_db()
    assert incident.resolved_at is not None
    assert list(
        OperationalNotice.objects.filter(incident=incident)
        .order_by("incident_version")
        .values_list("phase", flat=True)
    ) == ["opened", "resolved"]
    assert set(banner()[1]) == {"family_submit_failed"}


def test_a_settled_testing_failure_stays_settled_after_go_live(
    response_service, monkeypatch
):
    """Go-live removes the test response that settled it; it is not current
    again, so nobody is told that a response was lost on launch day."""
    form = load_form(response_service)
    failed(response_service, form)
    collect(monkeypatch)
    with web_login():
        assert submit(response_service, form).status_code == 200
    collect(monkeypatch)
    assert OperationalIncident.objects.get(kind="family_submit_failed").resolved_at
    activate_response_service(response_service)
    assert not Submission.objects.exists()
    assert current().count == 0


def test_an_acknowledgement_ends_it_and_a_later_failure_is_new(
    response_service, monkeypatch
):
    """An Administrator can end it; the Family failing again is said again."""
    form = load_form(response_service)
    failed(response_service, form)
    collect(monkeypatch)
    CriticalEventAcknowledgement.objects.create(log_id=entries()[0].pk)
    assert current().count == 0
    collect(monkeypatch)
    incident = OperationalIncident.objects.get(kind="family_submit_failed")
    assert incident.resolved_at is not None
    failed(response_service, form, times=2)
    assert len(entries()) == 2 and current().count == 1
    collect(monkeypatch)
    assert OperationalIncident.objects.filter(kind="family_submit_failed").count() == 2


READ = f"SELECT * FROM {CURRENT_SUBMIT_FAILURES}"


def refused(sql, parameters=None):
    """Run one statement the login must be refused; return its SQLSTATE."""
    with (
        pytest.raises(DatabaseError) as caught,
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(sql, parameters)
    return caught.value.__cause__.sqlstate


def test_the_worker_reads_which_failures_are_current_and_never_the_context(
    response_service,
):
    """Both logins that need the rule get each failure's Family, mode and
    time from it; the worker reads nothing else of the entry, the
    acknowledgement or the response's time."""
    failed(response_service, load_form(response_service))
    expected = [(1, "testing", entries()[0].created_at)]
    for login_as in (web_login, lambda: task_login(ServiceRole.WORKER)):
        with login_as(), connection.cursor() as cursor:
            cursor.execute(READ, submit_failure_params())
            assert [column.name for column in cursor.description] == [
                "family_duid",
                "mode",
                "created_at",
            ]
            assert cursor.fetchall() == expected
    with task_login(ServiceRole.WORKER):
        for table, column in (
            ("stewardship_operational_log", "context"),
            ("stewardship_critical_event_ack", "log_id"),
            ("stewardship_submission", "created_at"),
        ):
            assert refused(f"SELECT {column} FROM {table} LIMIT 1") == "42501"


def test_no_other_login_reads_the_current_failures():
    """EXECUTE is never PUBLIC's, and the body refuses any other session."""
    with task_login(ServiceRole.SCHEDULER):
        assert refused(READ, submit_failure_params()) == "42501"
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute(
                "GRANT EXECUTE ON FUNCTION "
                "public.stewardship_current_submit_failures_v1(integer) "
                "TO pk_stewardship_scheduler"
            )
            cursor.execute("SET SESSION AUTHORIZATION pk_stewardship_scheduler")
        with (
            pytest.raises(DatabaseError, match="Only the web and worker logins"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(READ, submit_failure_params())


def test_ordinary_refusals_record_nothing(response_service, caplog):
    """A stale form, a validation error, a malformed body and an ended session."""
    form = load_form(response_service)
    with web_login(), caplog.at_level(logging.INFO):
        for changes, status in (
            ({"baseline": str(uuid4())}, 409),
            ({"answers": {}}, 422),
            ({"extra": 1}, 422),
        ):
            assert submit(response_service, form, **changes).status_code == status
        response_service.client, _ = login(response_service.code)
        response_service.client.cookies.pop("pk_family_session", None)
        for name in list(response_service.client.cookies):
            if name != "pk_family_csrf":
                del response_service.client.cookies[name]
        assert submit(response_service, form).status_code == 403
    assert not lines(caplog) and not entries()


def test_a_fault_in_recording_changes_nothing_for_the_family(
    response_service, monkeypatch, caplog
):
    """The same answer and the first error's line, then why no entry was kept."""
    form = load_form(response_service)

    def broken(*args, **kwargs):
        raise DatabaseError(PRIVATE)

    monkeypatch.setattr(submit_failures, "operational", broken)
    with caplog.at_level(logging.INFO):
        failed(response_service, form)
    first, second = lines(caplog)
    assert first["extra"]["submit"]["family_duid"] == 1
    assert (second["level"], second["extra"]["failure_kind"]) == (
        "WARNING",
        "database_unavailable",
    )
    assert not entries()


def test_a_lock_wait_past_its_limit_is_logged(response_service, caplog):
    """Another holder of the Family's lock stops the entry at one second."""
    form = load_form(response_service)
    holder = connection.copy()
    try:
        holder.set_autocommit(False)
        with holder.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(%s,%s)",
                [submit_failures.LOCK_NAMESPACE, 1],
            )
        with caplog.at_level(logging.INFO):
            failed(response_service, form)
    finally:
        holder.rollback()
        holder.close()
    assert len(lines(caplog)) == 1
    (timeout,) = lines(caplog, Event.TASK_TIMED_OUT)
    assert timeout["extra"]["timeout"] == "submit_log_write"
    assert timeout["extra"]["limit_seconds"] == submit_failures.LOCK_SECONDS
    assert timeout["extra"]["elapsed_seconds"] >= 1
    assert not entries()


@pytest.mark.parametrize(
    "change, safe",
    [
        ({}, True),
        ({"error_class": "a.B", "sqlstate": "23514"}, True),
        ({"route": "family:submit:ministry"}, True),
        ({"route": "family:submit:census"}, False),
        ({"family_duid": None}, False),
        ({"family_duid": "1"}, False),
        ({"mode": "live"}, False),
        ({"route": "/family/submit?x"}, False),
        ({"route": "family:form"}, False),
        ({"sqlstate": "2351"}, False),
        ({"error_class": "Private Person"}, False),
        ({"message": "text"}, False),
    ],
)
def test_sql_admits_only_the_closed_context(change, safe):
    """The database checks the entry's shape itself, as ``sanitize`` does."""
    context = {
        "route": "family:submit",
        "failure_kind": "unexpected_failure",
        "family_duid": 1,
        "mode": "testing",
    } | change
    context = {key: value for key, value in context.items() if value is not None}
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_safe_context_v1('family_submit', %s::jsonb)",
            [json.dumps(context)],
        )
        assert cursor.fetchone() == (safe,)


def statement(name, start, end):
    """One statement of an earlier frozen file, from ``start`` through ``end``."""
    text = (MIGRATIONS / name).read_text(encoding="utf-8")
    first = text.index(start)
    return text[first : text.index(end, first) + len(end)]


FUNCTION = "CREATE OR REPLACE FUNCTION public.stewardship_"
EARLIER = {
    "events": (
        "0213_backup_key_openssl.sql",
        "ALTER TABLE public.stewardship_operational_log DROP",
        "'backup_key_unusable'));",
    ),
    "kinds": (
        "0019_web_health.sql",
        "ALTER TABLE public.stewardship_ops_incident DROP",
        "('web_unhealthy'::varchar)::text]));",
    ),
    "context": (
        "0229_report_facts_failure.sql",
        FUNCTION + "safe_context_v1(",
        "$_$;",
    ),
    "writer": (
        "0213_backup_key_openssl.sql",
        FUNCTION + "operational_log_writer_v1(",
        "END;\n$$;",
    ),
    "binding": (
        "0019_web_health.sql",
        FUNCTION + "ops_log_receipt_binding_v1(",
        "END;\n$$;",
    ),
    "content": (
        "0202_family_signin_abuse_title.sql",
        FUNCTION + "ops_content_v2(",
        "END $$;",
    ),
}


def test_the_migration_check_passes_on_the_installed_schema():
    """The closing check, run again, raises nothing, but for what 0251 (#3307)
    changed since."""
    with transaction.atomic(), connection.cursor() as cursor:
        put_back_0248(cursor)
        cursor.execute(ACL)
        cursor.execute(CHECK)
        transaction.set_rollback(True)


@pytest.mark.parametrize("older", EARLIER)
def test_the_migration_check_refuses_each_earlier_definition(older):
    """Any one object left as it was before 0248 stops the migration."""
    with (
        pytest.raises(DatabaseError, match="Migration 0248"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("SET LOCAL check_function_bodies = false")
        put_back_0248(cursor)
        cursor.execute(ACL)
        cursor.execute(statement(*EARLIER[older]))
        cursor.execute(CHECK)


@pytest.mark.parametrize(
    "change",
    [
        "ALTER FUNCTION {} SECURITY INVOKER",
        "GRANT EXECUTE ON FUNCTION {} TO PUBLIC",
        "ALTER FUNCTION {} SET search_path TO public",
        "DROP FUNCTION {}",
    ],
)
def test_the_migration_check_refuses_a_current_failures_read_left_open(change):
    """The definer must be there, closed to PUBLIC, with its own search path."""
    with (
        pytest.raises(DatabaseError, match="current_submit_failures_v1 is not"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        put_back_0248(cursor)
        cursor.execute(ACL)
        cursor.execute(
            change.format("public.stewardship_current_submit_failures_v1(integer)")
        )
        cursor.execute(CHECK)
