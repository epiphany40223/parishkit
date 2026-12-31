"""Frozen 0306: the failed refresh's alert names Go live (#4457), none is held up by the
change of words, and the file installs its functions and refuses any others.

As for 0305 (test_resolved_words_postgresql.py): real alerts are sent across the change,
and the outbox takes the words of today and of the release before, and no others. What
the guard of pauses and resumes does after the clock was set back (#4453) is tested with
the pages' own commands, in test_testing_pause_postgresql.py and
test_resume_sender_check_postgresql.py.
"""

from contextlib import contextmanager
from dataclasses import asdict
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.domain import SystemMode
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs import operational_content
from parishkit.stewardship.jobs.operational_content import IncidentKind, render_alert
from parishkit.stewardship.jobs.operational_models import (
    OperationalNotice,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.operational_routing import notice_alert

from .earlier_guards import CONTROL_TIME, control_time_before_0306, definition_before
from .earlier_guards import words_before_0306 as words_before
from .test_alert_words_postgresql import (
    CONTENT,
    MATCHES,
    WORDS,
    end,
    execute,
    expected,
    fail,
    queue,
    send,
    takes,
)
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_routing_postgresql import routing  # noqa: F401
from .test_send_alerts_postgresql import pass_time

pytestmark = pytest.mark.django_db(transaction=True)

NAMES = (CONTENT, MATCHES)
FROZEN = (SCHEMA_FILES / "migrations/0306_clock_and_alert.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0306_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
BEFORE = words_before()
REFRESH, STALE = IncidentKind.SOURCE_REFRESH_FAILED, IncidentKind.SOURCE_STALE
OLDER = {CONTROL_TIME: control_time_before_0306()} | {
    name: definition_before("0306", name) for name in NAMES
}


@pytest.fixture
def before_upgrade():
    """The alerts' functions as the release before has them; the step upgrades, and
    goes on to today's words, which Python has."""
    newest = [definition_before("9999", name) for name in OLDER]
    execute(*OLDER.values())
    try:
        yield lambda: execute(FROZEN, *newest)
    finally:
        execute(*newest)


@pytest.fixture
def older_code(monkeypatch):
    """A context in which Python has the words of the release before."""

    @contextmanager
    def older():
        with monkeypatch.context() as patch:
            for name, words in zip(WORDS, BEFORE, strict=True):
                patch.setattr(operational_content, name, words)
            yield

    return older


def test_alerts_queued_or_recorded_before_the_upgrade_are_sent_after_it(
    routing,  # noqa: F811
    before_upgrade,
    older_code,
):
    """One queued, and the next one recorded only: each goes out once, in the new
    words. One that was sent before ends as ever."""
    store = routing[0]
    with older_code():
        send(store)  # The fixture's own.
        fail(REFRESH)
        queue(store)
        rows = OperationalRecipient.objects.filter(outbox__state="pending")
        texts = {row.outbox.render.text.split("\n\n")[1] for row in rows}
        assert texts == {BEFORE[1][REFRESH]}

    before_upgrade()

    assert send(store) == expected("opened", (REFRESH,))
    assert send(store) == {}
    end(REFRESH)
    assert send(store) == expected("resolved", (REFRESH,))


def test_a_recorded_alert_and_a_repeat_have_the_new_words(
    routing,  # noqa: F811
    before_upgrade,
    older_code,
):
    """The next repeat of one that was sent with the old words has the new ones."""
    store = routing[0]
    with older_code():
        send(store)
        fail(REFRESH)
        assert send(store) == expected("opened", (REFRESH,), BEFORE[1])
        pass_time(hours=25)
        fail(REFRESH)

    before_upgrade()

    assert send(store) == expected(
        "repeated", (REFRESH,), operational_content.INSTRUCTIONS
    )


def test_the_outbox_takes_both_releases_words_and_no_others(
    routing,  # noqa: F811
    older_code,
):
    """Only the one text has older words, only whole and only as it opens; another
    alert never takes them."""
    configuration = routing[0].active().version_id
    changed = set()
    for kind in (REFRESH, STALE):
        fail(kind)
        end(kind)
        for notice in OperationalNotice.objects.filter(incident__kind=kind.value):
            with work_transaction():
                alert = notice_alert(notice.pk, SystemMode.TESTING, configuration)
            new = asdict(render_alert(alert))
            with older_code():
                old = asdict(render_alert(alert))
            assert takes(notice, new, configuration)
            assert takes(notice, old, configuration)
            if new == old:
                said = new["text"].split("\n\n")[1]
                for words in (BEFORE[1][REFRESH], f"{said} If you are going live"):
                    wrong = {
                        key: text.replace(said, words) for key, text in new.items()
                    }
                    assert not takes(notice, wrong, configuration)
                continue
            changed.add((kind, notice.phase))
            for mixed in (
                new | {"html": old["html"]},
                old | {"html": new["html"]},
                old | {"text": old["text"] + " private"},
                old | {"subject": "private"},
            ):
                assert not takes(notice, mixed, configuration)
    assert changed == {(REFRESH, "opened")}


def installed(cursor):
    """The three functions, whole, with their owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname = ANY(%s) ORDER BY proname",
        [list(OLDER)],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the functions before it, the whole file installs what an empty database's
    migrations did."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for name in OLDER:
            cursor.execute(definition_before("0306~", name))
        fresh = installed(cursor)
        for statement in OLDER.values():
            cursor.execute(statement)
        older = {row[0] for row in installed(cursor)}
        assert len(older) == 3 and not older & {row[0] for row in fresh}
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
GUARD = f"public.{CONTROL_TIME}()"
TABLE = "public.stewardship_campaign_control"
WRITTEN, CHANGED = "not installed as written", "changed a replaced"
REFUSED = {
    **{name: (statement, WRITTEN) for name, statement in OLDER.items()},
    "definer": (f"ALTER FUNCTION {GUARD} SECURITY DEFINER", WRITTEN),
    "path": (f"ALTER FUNCTION {GUARD} SET search_path TO public", WRITTEN),
    "gone": (f"ALTER FUNCTION {GUARD} RENAME TO other", WRITTEN),
    "grant": (f"GRANT EXECUTE ON FUNCTION {GUARD} TO {OTHER}", CHANGED),
    "owner": (f"ALTER FUNCTION {GUARD} OWNER TO {OTHER}", "another owner"),
    "off": (f"ALTER TABLE {TABLE} DISABLE TRIGGER {CONTROL_TIME}", "not attached"),
    "dropped": (f"DROP TRIGGER {CONTROL_TIME} ON {TABLE}", "not attached"),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """It passes on the file's own functions, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {OTHER}")
        cursor.execute(FROZEN)
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0306.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
