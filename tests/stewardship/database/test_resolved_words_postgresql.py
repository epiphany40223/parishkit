"""Two alerts say where the emails that failed are (#4433, frozen 0305), and none is
held up by the change of words.

As for 0297 (test_alert_words_postgresql.py, whose helpers these tests use): real alerts
are sent across the change, and the outbox takes the words of today and of the release
before, and no others. That SQL and Python say the same for every kind is the fan-out
test's, and that the outbox takes the still older words is 0299's tests'.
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

from .earlier_guards import definition_before, words_before_0305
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
FROZEN = (SCHEMA_FILES / "migrations/0305_resolved_words.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0305_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
BEFORE = words_before_0305()
MAIL, FAILED = (
    IncidentKind.MAIL_PROVIDER_UNAVAILABLE,
    IncidentKind.SEND_EMAILS_FAILED,
)


@pytest.fixture
def before_upgrade():
    """Both functions as the release before has them; the step upgrades, and goes on
    to today's words, which Python has."""
    newest = [definition_before("9999", name) for name in NAMES]
    execute(*(definition_before("0305", name) for name in NAMES))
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


def waiting():
    """What each email that waits says, as it was queued."""
    rows = OperationalRecipient.objects.filter(outbox__state="pending")
    return {row.outbox.render.text.split("\n\n")[1] for row in rows}


def test_alerts_queued_or_recorded_before_the_upgrade_are_sent_after_it(
    routing,  # noqa: F811
    before_upgrade,
    older_code,
):
    """The end of the mail alert and a failed send: each goes out once, in the new
    words, and so does the next repeat of one that was sent before. An alert that
    ended before it was sent is told by its end alone (#4434)."""
    store = routing[0]
    with older_code():
        send(store)  # The fixture's own.
        fail(MAIL, FAILED)
        assert send(store) == expected("opened", (MAIL, FAILED), BEFORE[1])
        pass_time(hours=25)
        fail(FAILED)
        end(MAIL)
        queue(store)
        assert waiting() == {BEFORE[1][FAILED], BEFORE[2][MAIL]}
        # Recorded, and not queued yet.
        fail(MAIL)
        end(MAIL)

    before_upgrade()

    assert send(store) == (
        expected("repeated", (FAILED,), operational_content.INSTRUCTIONS)
        | expected("resolved", (MAIL,))
    )
    assert send(store) == {}
    pass_time(hours=49)
    fail(FAILED)
    assert send(store) == expected(
        "repeated", (FAILED,), operational_content.INSTRUCTIONS
    )
    end(FAILED)
    assert send(store) == expected("resolved", (FAILED,))


def test_the_outbox_takes_both_releases_words_and_no_others(
    routing,  # noqa: F811
    older_code,
):
    """Only the two texts have older words, and only whole and in their own phase."""
    configuration = routing[0].active().version_id
    changed = set()
    for kind in (MAIL, FAILED):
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
            said = new["text"].split("\n\n")[1]
            for words in (BEFORE[1][FAILED], BEFORE[2][MAIL]):
                if words not in old["text"]:
                    wrong = {
                        key: text.replace(said, words) for key, text in new.items()
                    }
                    assert not takes(notice, wrong, configuration)
            if new == old:
                continue
            changed.add((kind, notice.phase))
            for mixed in (
                new | {"html": old["html"]},
                old | {"html": new["html"]},
                old | {"text": old["text"] + " private"},
                old | {"subject": "private"},
            ):
                assert not takes(notice, mixed, configuration)
    assert changed == {(MAIL, "resolved"), (FAILED, "opened")}


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the functions before it, the whole file installs what an empty database's
    migrations did."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for name in NAMES:
            cursor.execute(definition_before("0305~", name))
        fresh = installed(cursor)
        for name in NAMES:
            cursor.execute(definition_before("0305", name))
        older = {row[0] for row in installed(cursor)}
        assert len(older) == 2 and not older & {row[0] for row in fresh}
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
SIGNATURE = f"public.{MATCHES}(jsonb,uuid,uuid,text,text)"
WRITTEN, CHANGED = "not installed as written", "changed a replaced"
REFUSED = {
    **{name: (definition_before("0305", name), WRITTEN) for name in NAMES},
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
            pytest.raises(DatabaseError, match=f"Migration 0305.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
