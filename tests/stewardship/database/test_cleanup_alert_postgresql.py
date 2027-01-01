"""Frozen 0309: the alert about a failed deletion of the Testing data says what to do
(#4488), none is held up by the change of words, and the file installs its functions and
refuses any others.

As for 0305 (test_resolved_words_postgresql.py): real alerts are sent across the change,
and the outbox takes the words of today and of the release before, and no others. That
SQL and Python say the same for every kind is the fan-out test's, and that the outbox
takes the still older words is 0299's tests'.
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

from .earlier_guards import definition_before, words_before_0309
from .test_alert_words_postgresql import (
    CONTENT,
    MATCHES,
    WORDS,
    end,
    execute,
    expected,
    fail,
    installed,
    queue,
    send,
    takes,
)
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_routing_postgresql import routing  # noqa: F401
from .test_send_alerts_postgresql import pass_time

pytestmark = pytest.mark.django_db(transaction=True)

NAMES = (CONTENT, MATCHES)
FROZEN = (SCHEMA_FILES / "migrations/0309_cleanup_alert.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0309_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
CLEANUP = IncidentKind.PRODUCTION_CLEANUP_FAILED
GENERAL = {
    CLEANUP: "Administrator attention is required. Open Go live for details.",
}


@pytest.fixture
def before_upgrade():
    """Both functions as the release before has them; the step upgrades, and goes on
    to today's words, which Python has."""
    newest = [definition_before("9999", name) for name in NAMES]
    execute(*(definition_before("0309", name) for name in NAMES))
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
            for name, words in zip(WORDS, words_before_0309(), strict=True):
                patch.setattr(operational_content, name, words)
            yield

    return older


def test_an_alert_queued_before_the_upgrade_is_sent_after_it(
    routing,  # noqa: F811
    before_upgrade,
    older_code,
):
    """It goes out once, in the new words, and ends as ever."""
    store = routing[0]
    with older_code():
        send(store)  # The fixture's own.
        fail(CLEANUP)
        queue(store)
        rows = OperationalRecipient.objects.filter(outbox__state="pending")
        texts = {row.outbox.render.text.split("\n\n")[1] for row in rows}
        assert texts == {GENERAL[CLEANUP]}

    before_upgrade()

    assert send(store) == expected("opened", (CLEANUP,))
    assert send(store) == {}
    end(CLEANUP)
    assert send(store) == expected("resolved", (CLEANUP,))


def test_a_recorded_alert_and_a_repeat_have_the_new_words(
    routing,  # noqa: F811
    before_upgrade,
    older_code,
):
    """The next failure after one that was sent with the old words has the new ones."""
    store = routing[0]
    with older_code():
        send(store)
        fail(CLEANUP)
        assert send(store) == expected("opened", (CLEANUP,), GENERAL)
        pass_time(hours=25)
        fail(CLEANUP)

    before_upgrade()

    assert send(store) == expected(
        "repeated", (CLEANUP,), operational_content.INSTRUCTIONS
    )


def test_the_outbox_takes_both_releases_words_and_no_others(
    routing,  # noqa: F811
    older_code,
):
    """Older words are taken only whole and only as the alert opens, and no other
    kind of alert takes these."""
    configuration = routing[0].active().version_id
    changed = set()
    for kind in IncidentKind:
        fail(kind)
        end(kind)
        for notice in OperationalNotice.objects.filter(incident__kind=kind.value):
            with work_transaction():
                alert = notice_alert(notice.pk, SystemMode.TESTING, configuration)
            new = asdict(render_alert(alert))
            with older_code():
                old = asdict(render_alert(alert))
            assert takes(notice, new, configuration), (kind, notice.phase)
            assert takes(notice, old, configuration), (kind, notice.phase)
            if new == old:
                said = new["text"].split("\n\n")[1]
                for words in (
                    GENERAL[CLEANUP],
                    operational_content.INSTRUCTIONS[CLEANUP],
                ):
                    wrong = {
                        key: text.replace(said, words) for key, text in new.items()
                    }
                    assert not takes(notice, wrong, configuration), kind
                continue
            changed.add((kind, notice.phase))
            for mixed in (
                new | {"html": old["html"]},
                old | {"html": new["html"]},
                old | {"text": old["text"] + " private"},
                old | {"subject": "private"},
            ):
                assert not takes(notice, mixed, configuration)
    # The other three have changed since, by 0310 (#4493).
    assert changed == {
        (CLEANUP, "opened"),
        (IncidentKind.MAIL_PREPARATION_FAILED, "opened"),
        (IncidentKind.SEND_EMAILS_FAILED, "opened"),
        (IncidentKind.TASK_FAILED, "opened"),
    }


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the functions before it, the whole file installs what an empty database's
    migrations did."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for name in NAMES:
            cursor.execute(definition_before("0309~", name))
        fresh = installed(cursor)
        for name in NAMES:
            cursor.execute(definition_before("0309", name))
        older = {row[0] for row in installed(cursor)}
        assert len(older) == 2 and not older & {row[0] for row in fresh}
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
SIGNATURE = f"public.{MATCHES}(jsonb,uuid,uuid,text,text)"
WRITTEN, CHANGED = "not installed as written", "changed a replaced"
REFUSED = {
    **{name: (definition_before("0309", name), WRITTEN) for name in NAMES},
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", WRITTEN),
    "path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", WRITTEN),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO other", WRITTEN),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO {OTHER}", CHANGED),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO {OTHER}", "another owner"),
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
            pytest.raises(DatabaseError, match=f"Migration 0309.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
