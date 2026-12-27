"""Saving the update settings: the file and its audit event together (#3214, frozen
0284).

``update_policy``'s own tests cover the file at every step; these cover it beside
the database, under the web login: who may save, what is recorded, and a commit
that fails. The last ones compare the audit check in SQL with Python's, and run the
migration's DO block on wrong states.
"""

import dataclasses
import json
import logging
import threading
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, connections, transaction
from django.test import RequestFactory

from parishkit.stewardship import update_policy
from parishkit.stewardship.accounts import update_settings
from parishkit.stewardship.accounts.admin_caller import AdminCaller
from parishkit.stewardship.accounts.admin_session_store import (
    SessionStore as AdminSessionStore,
)
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.audit.schemas import ContextKind, sanitize
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.storage import StaleRecordError

from .auth_builders import signed_in
from .automation_builders import as_staff, command, paired
from .earlier_guards import definition_before
from .task_logins import task_login

pytestmark = pytest.mark.django_db(transaction=True)

NAME = "stewardship_context_action_v1"
FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0284_update_settings_audit.sql"
).read_text(encoding="utf-8")
START = FROZEN.index("SELECT set_config('stewardship.migration_0284_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
CHECK = FROZEN[FROZEN.index("DO $check$") :]

FIRST = update_policy.Settings(
    check=True,
    install=True,
    cadence="daily",
    start="02:00",
    end="05:00",
    time_zone="America/New_York",
    deferral_days=2,
    campaign_hold=False,
)
SECOND = dataclasses.replace(FIRST, cadence="weekly", weekday="sunday", install=False)


@pytest.fixture
def place(tmp_path, monkeypatch):
    """The update settings' directory, empty."""
    path = tmp_path / "policy"
    path.mkdir(mode=0o755)
    monkeypatch.setattr(update_policy, "DIRECTORY", path)
    return path


@pytest.fixture
def admin(auth_service, google):
    """A signed-in Administrator's web request, as an ``AdminCaller``."""
    browser, _ = signed_in()

    def caller():
        """A new request of the same browser."""
        request = RequestFactory().post("/admin/system/updates/")
        request.session = AdminSessionStore(browser.cookies["pk_admin"].value)
        return AdminCaller.from_request(request)

    return caller


def save(caller, service, settings, reviewed=None):
    """One save under the web login, of the file as it is now."""
    reviewed = update_policy.read().mark if reviewed is None else reviewed
    with task_login(ServiceRole.WEB, reconnect=True):
        return update_settings.save(
            caller, service, reviewed=reviewed, settings=settings
        )


def records():
    """What was recorded, oldest first."""
    rows = AuditContext.objects.filter(event__event_type="update_settings_changed")
    return [row.context for row in rows.order_by("created_at")]


def names(place):
    """What is in the directory."""
    return [each.name for each in place.iterdir()]


def test_a_save_writes_the_file_and_one_event(place, admin, auth_service):
    assert save(admin(), auth_service, FIRST) is True
    assert save(admin(), auth_service, SECOND) is True
    assert update_policy.read().settings == SECOND
    first, second = update_policy.line(FIRST), update_policy.line(SECOND)
    assert records() == [
        {"outcome": "changed", "update_settings": first},
        {
            "outcome": "changed",
            "update_settings": second,
            "previous_update_settings": first,
        },
    ]
    event = AuditEvent.objects.filter(event_type="update_settings_changed").last()
    assert event.actor_id is not None and event.subject_id is None
    # The same Apply again, with what was reviewed before the first one.
    assert save(admin(), auth_service, SECOND, reviewed="missing") is False
    assert len(records()) == 2 and names(place) == [update_policy.NAME]


def test_a_file_that_is_not_the_reviewed_one_is_kept(place, admin, auth_service):
    save(admin(), auth_service, FIRST)
    with pytest.raises(StaleRecordError):
        save(admin(), auth_service, SECOND, reviewed="missing")
    assert update_policy.read().settings == FIRST and len(records()) == 1


def test_a_damaged_file_is_replaced_and_no_earlier_settings_are_claimed(
    place, admin, auth_service
):
    (place / update_policy.NAME).write_bytes(b"{")
    assert save(admin(), auth_service, FIRST) is True
    assert [set(record) for record in records()] == [{"outcome", "update_settings"}]


def test_saving_the_same_settings_puts_an_old_time_zone_name_right(
    place, admin, auth_service
):
    """A server without the old names calls such a file damaged."""
    old = dataclasses.replace(FIRST, time_zone="US/Eastern")
    (place / update_policy.NAME).write_text(json.dumps(old.fields()))
    assert update_policy.read().settings == old
    assert save(admin(), auth_service, old) is True
    assert update_policy.read().settings == FIRST
    line = update_policy.line(FIRST)
    said = {"update_settings": line, "previous_update_settings": line}
    assert records() == [{"outcome": "changed", **said}]
    assert save(admin(), auth_service, old) is False
    assert len(records()) == 1


def test_what_the_server_or_the_form_refuses_records_nothing(
    place, admin, auth_service, caplog
):
    wrong = dataclasses.replace(FIRST, time_zone="America/Nowhere")
    with pytest.raises(update_policy.InvalidSettings):
        save(admin(), auth_service, wrong)
    # A directory in the way of the new file, as a disk that refuses it.
    (place / update_policy.NEW).mkdir()
    with pytest.raises(update_policy.CannotSave):
        save(admin(), auth_service, FIRST)
    assert [r.levelno for r in caplog.records if r.levelno >= logging.ERROR] == [
        logging.ERROR
    ]
    assert records() == [] and update_policy.read().state == update_policy.MISSING


def test_only_an_administrator_may_save(place, admin, auth_service, monkeypatch):
    with monkeypatch.context() as patched:
        as_staff(patched)
        with pytest.raises(PermissionError):
            save(admin(), auth_service, FIRST)
    request = RequestFactory().post("/admin/system/updates/")
    request.session = AdminSessionStore()
    with pytest.raises(PermissionError):
        save(AdminCaller.from_request(request), auth_service, FIRST)
    assert names(place) == [] and records() == []


def test_access_lost_while_waiting_for_the_lock_is_seen(
    place, admin, auth_service, monkeypatch
):
    """The Administrator is asked for again inside the transaction."""
    real = update_policy._lock

    def lock(fd):
        """The lock, and by then only Staff."""
        real(fd)
        as_staff(monkeypatch)

    monkeypatch.setattr(update_policy, "_lock", lock)
    with pytest.raises(PermissionError):
        save(admin(), auth_service, FIRST)
    assert names(place) == [] and records() == []


def test_the_command_line_saves_with_a_full_session_only(place, auth_service, google):
    _, secret, _ = paired(auth_service)
    assert save(command(auth_service, secret), auth_service, FIRST) is True
    _, secret, _ = paired(auth_service, scope="read-only")
    with pytest.raises(PermissionError):
        save(command(auth_service, secret), auth_service, SECOND)
    assert update_policy.read().settings == FIRST and len(records()) == 1


@pytest.fixture
def failing_commit():
    """The database refuses the commit of an audit event, not its insert."""
    with connection.cursor() as cursor:
        cursor.execute(
            "CREATE FUNCTION test_refuse_commit() RETURNS trigger LANGUAGE plpgsql "
            "AS $$ BEGIN RAISE EXCEPTION 'no commit'; END $$"
        )
        cursor.execute(
            "CREATE CONSTRAINT TRIGGER test_refuse_commit AFTER INSERT ON "
            "stewardship_audit_event DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
            "WHEN (NEW.event_type='update_settings_changed') "
            "EXECUTE FUNCTION test_refuse_commit()"
        )
    yield
    with connection.cursor() as cursor:
        cursor.execute("DROP TRIGGER test_refuse_commit ON stewardship_audit_event")
        cursor.execute("DROP FUNCTION test_refuse_commit()")


@pytest.mark.parametrize("old", [None, b"{", FIRST])
def test_a_commit_that_fails_puts_the_old_file_back(
    place, admin, auth_service, failing_commit, caplog, old
):
    if old is FIRST:
        old = json.dumps(FIRST.fields()).encode()
    file = place / update_policy.NAME
    if old is not None:
        file.write_bytes(old)
    seen = []
    real = update_policy.Edit.replace

    def replace(edit, settings):
        """The real one; the new file is there before the commit."""
        real(edit, settings)
        seen.append(update_policy.read().settings)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(update_policy.Edit, "replace", replace)
        with pytest.raises(DatabaseError, match="no commit"):
            save(admin(), auth_service, SECOND)
    assert seen == [SECOND]
    assert (file.read_bytes() if file.exists() else None) == old
    assert names(place) == ([] if old is None else [update_policy.NAME])
    assert records() == []
    assert [r.levelno for r in caplog.records if r.levelno >= logging.ERROR] == [
        logging.ERROR
    ]


def test_of_two_saves_at_once_one_is_recorded(place, admin, auth_service):
    """Two web processes, each with the same reviewed file."""
    answers, ready = [], threading.Barrier(2)
    callers = [(admin(), FIRST), (admin(), SECOND)]

    def web(caller, settings):
        """One process's Apply."""
        try:
            ready.wait(10)
            update_settings.save(
                caller, auth_service, reviewed="missing", settings=settings
            )
            answers.append(settings)
        except StaleRecordError:
            answers.append(None)
        finally:
            connections.close_all()

    threads = [threading.Thread(target=web, args=each) for each in callers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    won = [settings for settings in answers if settings is not None]
    assert len(answers) == 2 and len(won) == 1
    assert update_policy.read().settings == won[0]
    line = update_policy.line(won[0])
    assert records() == [{"outcome": "changed", "update_settings": line}]


def admitted(kind, context):
    """What the audit check in SQL answers."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_safe_context_v1(%s, %s::jsonb)",
            [kind, json.dumps(context)],
        )
        return cursor.fetchone()[0]


GOOD = update_policy.line(FIRST)
WORDS = GOOD.split(" ")


@pytest.mark.parametrize("key", ["update_settings", "previous_update_settings"])
def test_sql_and_python_hold_the_line_to_one_pattern(key):
    values = [GOOD, update_policy.line(SECOND)]
    # Each part changed, left out, twice, or the line with more around it.
    for at, word in enumerate(WORDS):
        name = word.split("=")[0]
        for part in ("", name, f"{name}=", f"{name}=?", f"{name}=@", word * 2):
            values.append(" ".join([*WORDS[:at], part, *WORDS[at + 1 :]]))
        values.append(" ".join([*WORDS[:at], *WORDS[at + 1 :]]))
    for old, new in (
        ("daily day=none", "hourly day=none"),
        ("daily day=none", "daily day=sunday"),
        ("daily day=none", "weekly day=none"),
        ("daily day=none", "weekly day=friday"),
        ("wait=2", "wait=30"),
        ("wait=2", "wait=31"),
        ("wait=2", "wait=02"),
        ("wait=2", "wait=\u0662"),
        ("05:00", "24:00"),
        ("05:00", "23:59"),
        ("America/New_York", "Etc/GMT+5"),
        ("America/New_York", "somebody@example.org"),
        ("America/New_York", "a/b/c/d"),
        ("America/New_York", "x" * 33),
    ):
        assert old in GOOD
        values.append(GOOD.replace(old, new))
    values += [GOOD + "\n", GOOD + " ", "\n" + GOOD, GOOD.upper(), "", 1, None, [GOOD]]
    answers = set()
    for value in values:
        try:
            sanitize(ContextKind.ACTION, {key: value})
            python = True
        except ValueError:
            python = False
        assert admitted("action", {key: value}) is python, value
        assert admitted("task", {key: value}) is False
        answers.add(python)
    assert answers == {True, False}
    # Only Python knows which time zones there are.
    unknown = GOOD.replace("New_York", "Nowhere")
    assert admitted("action", {key: unknown})
    with pytest.raises(ValueError, match="approved type"):
        sanitize(ContextKind.ACTION, {key: unknown})


def test_the_migration_replaces_the_check_and_refuses_another_one():
    """The file installs what a new site has, on the function before it; its DO
    block refuses that older one, looser ones, other rights and other grants."""
    ours, before = definition_before("0284~", NAME), definition_before("0284", NAME)
    assert f"'^{update_policy.LINE}$'" in ours
    signature = f"public.{NAME}(jsonb)"

    def body(cursor):
        """The installed function, whole."""
        cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [signature])
        return cursor.fetchone()[0]

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(ours)
        fresh = body(cursor)
        cursor.execute(before)
        assert body(cursor) != fresh
        cursor.execute(FROZEN)
        assert body(cursor) == fresh
        transaction.set_rollback(True)
    for change, message in (
        (before, "not installed as written"),
        (ours.replace("hold=(on|off)$", "hold="), "not installed as written"),
        (f"ALTER FUNCTION {signature} SECURITY DEFINER", "not installed as written"),
        (f"ALTER FUNCTION {signature} VOLATILE", "not installed as written"),
        (f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC", "grants"),
    ):
        with (
            pytest.raises(DatabaseError, match=f"Migration 0284.*{message}"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(ours)
            cursor.execute(ACL)
            cursor.execute(change)
            cursor.execute(CHECK)
