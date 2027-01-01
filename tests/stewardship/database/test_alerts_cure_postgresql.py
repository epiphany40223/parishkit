"""The alerts that said least lead to the cure (#4257, frozen 0299), and none is held up
by the change of words.

As for 0297 (test_alert_words_postgresql.py, whose helpers these tests use): real alerts
are sent across the change, and the outbox takes the words of today, of the release
before 0299 and of the one before 0297, and no others. That SQL and Python say the same
for every kind is the two fan-out tests'.
"""

from contextlib import contextmanager
from dataclasses import asdict
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.domain import SystemMode
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
)
from parishkit.stewardship.jobs import operational_content, security_content
from parishkit.stewardship.jobs.operational_content import IncidentKind, render_alert
from parishkit.stewardship.jobs.operational_dispatch import finish_submission
from parishkit.stewardship.jobs.operational_models import (
    OperationalNotice,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.operational_routing import notice_alert
from parishkit.stewardship.jobs.security_content import render_security_alert
from parishkit.stewardship.jobs.security_owner import SECURITY
from parishkit.stewardship.jobs.security_routing import event_alert

from . import test_security_dispatch_postgresql as security_dispatch
from .earlier_guards import definition_before, words_before_0297, words_before_0299
from .task_logins import task_login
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
from .test_security_dispatch_postgresql import allocated
from .test_security_fanout_postgresql import granted, replaced_key
from .test_send_alerts_postgresql import pass_time

pytestmark = pytest.mark.django_db(transaction=True)

NOTICES = "stewardship_security_content_v2"
NOTICE_MATCHES = "stewardship_security_render_matches_v1"
NAMES = (CONTENT, MATCHES, NOTICES, NOTICE_MATCHES)
FROZEN = (SCHEMA_FILES / "migrations/0299_alerts_cure.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0299_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
BEFORE = words_before_0299()
OLDEST = (BEFORE[0], *words_before_0297())
# All of these send a message when they end.
KINDS = (
    IncidentKind.SCHEDULER_LAG,
    IncidentKind.FAMILY_ABUSE,
    IncidentKind.WEB_UNHEALTHY,
    IncidentKind.LIMITER_UNAVAILABLE,
    IncidentKind.LIMITER_STATE_LOST,
    IncidentKind.ADMIN_ABUSE,
)


@pytest.fixture
def before_upgrade():
    """The four functions as the release before has them; the step upgrades, and goes
    on to today's words, which Python has."""
    newest = [definition_before("9999", name) for name in NAMES]
    execute(*(definition_before("0299", name) for name in NAMES))
    try:
        yield lambda: execute(FROZEN, *newest)
    finally:
        execute(*newest)


@pytest.fixture
def older_code(monkeypatch):
    """A context in which Python has the words of an earlier release."""

    @contextmanager
    def older(words=BEFORE):
        with monkeypatch.context() as patch:
            for name, value in zip(WORDS, words, strict=True):
                patch.setattr(operational_content, name, value)
            yield

    return older


@contextmanager
def older_notices(monkeypatch):
    """Python with the security notices' words of the release before."""
    with monkeypatch.context() as patch:
        for name in ("INSTRUCTION", "KEY_INSTRUCTION"):
            words = getattr(security_content, name)
            older = words.replace(
                "on Home in the Admin portal", "on the Admin dashboard"
            )
            assert older != words
            patch.setattr(security_content, name, older)
        yield


def test_alerts_from_before_the_upgrade_are_sent_and_end_after_it(
    routing,  # noqa: F811
    before_upgrade,
    older_code,
):
    """Sent before; queued; recorded: each goes out once, and ends in the new words."""
    store = routing[0]
    with older_code():
        fail(*KINDS[:2])
        opened = send(store)
        assert opened.items() >= expected("opened", KINDS[:2], BEFORE[1]).items()
        fail(*KINDS[2:4])
        queue(store)
        waiting = OperationalRecipient.objects.filter(outbox__state="pending")
        texts = {row.outbox.render.text for row in waiting}
        assert len(texts) == 2 and not any("your IT person" in text for text in texts)
        fail(*KINDS[4:])

    before_upgrade()

    assert send(store) == expected("opened", KINDS[2:])
    assert send(store) == {}
    end(*KINDS)
    assert send(store) == expected("resolved", KINDS)


def test_a_new_title_and_a_security_notice_cross_the_upgrade(
    routing,  # noqa: F811
    before_upgrade,
    older_code,
    monkeypatch,
):
    """Queued with the old words, sent with the new ones."""
    store = routing[0]
    kind = IncidentKind.STORAGE_INTEGRITY  # The fixture's own alert.
    alerts = OperationalRecipient.objects.filter(
        cohort__notice__incident__kind=kind.value
    )
    with older_code(), older_notices(monkeypatch):
        queue(store)
        notices = allocated(routing)
    subjects = {row.outbox.render.subject for row in alerts}
    assert subjects == {f"[TESTING] CRITICAL: {BEFORE[0][kind]}"}
    assert len(notices) == 2
    for notice in notices:
        assert "on the Admin dashboard" in notice.outbox.render.text

    before_upgrade()

    assert send(store) == expected("opened", (kind,))
    subjects = {row.outbox.render.subject for row in alerts.all()}
    assert subjects == {"[TESTING] CRITICAL: Report figures did not verify"}
    for notice in notices:
        message = notice.outbox
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = security_dispatch.claim(message, store)
            security_dispatch.begin(message, execution, store)
            finish_submission(
                message.pk,
                execution.claim,
                FamilyDeliveryResult(FamilyDeliveryStatus.ACCEPTED, 1),
                SECURITY,
            )
        message.refresh_from_db()
        assert message.state == "delivered"
        assert "on Home in the Admin portal" in message.render.text


def test_the_outbox_takes_three_releases_words_and_no_others(
    routing,  # noqa: F811
    older_code,
):
    """For every kind, as it opens, comes again and ends."""
    configuration = routing[0].active().version_id
    changed = set()
    for kind in IncidentKind:
        fail(kind)
        pass_time(minutes=16)
        fail(kind)
        end(kind)
        for notice in OperationalNotice.objects.filter(incident__kind=kind.value):
            with work_transaction():
                alert = notice_alert(notice.pk, SystemMode.TESTING, configuration)
            new = asdict(render_alert(alert))
            assert takes(notice, new, configuration), (kind, notice.phase)
            for words in (BEFORE, OLDEST):
                with older_code(words):
                    old = asdict(render_alert(alert))
                assert takes(notice, old, configuration), (kind, notice.phase)
                if new == old:
                    continue
                if words is BEFORE:
                    changed.add((kind, notice.phase))
                for mixed in (
                    new | {"html": old["html"]},
                    old | {"html": new["html"]},
                    old | {"text": old["text"] + " private"},
                    old | {"subject": "private"},
                ):
                    assert not takes(notice, mixed, configuration)
    phases = {(kind, phase) for kind in KINDS for phase in ("opened", "repeated")}
    phases |= {(kind, "resolved") for kind in KINDS}
    phases -= {(IncidentKind.WEB_UNHEALTHY, "resolved")}
    # Changed since, by 0305 (#4433), 0306 (#4457), 0309 (#4488) and 0310 (#4493).
    phases |= {(IncidentKind.MAIL_PROVIDER_UNAVAILABLE, "resolved")}
    phases |= {
        (kind, phase)
        for kind in (
            IncidentKind.SEND_EMAILS_FAILED,
            IncidentKind.SOURCE_REFRESH_FAILED,
            IncidentKind.PRODUCTION_CLEANUP_FAILED,
            IncidentKind.MAIL_PREPARATION_FAILED,
            IncidentKind.TASK_FAILED,
        )
        for phase in ("opened", "repeated")
    }
    storage = {phase for kind, phase in changed if kind == "storage_integrity"}
    assert changed == phases | {
        (IncidentKind.STORAGE_INTEGRITY, phase) for phase in storage
    }
    assert {"opened", "repeated"} <= storage


def test_the_outbox_takes_a_security_notice_in_both_releases_words(
    routing,  # noqa: F811
    monkeypatch,
):
    """The page is Home now; the release before called it the Admin dashboard."""
    configuration = routing[0].active().version_id
    for event in (granted(routing), replaced_key(routing)[0]):
        with work_transaction():
            alert = event_alert(event.pk, SystemMode.TESTING, configuration)
        new = asdict(render_security_alert(alert))
        with older_notices(monkeypatch):
            old = asdict(render_security_alert(alert))

        def answer(content, event=event):
            """The outbox's own answer for one content of this notice."""
            return takes(event, content, configuration, matches=NOTICE_MATCHES)

        assert answer(new) and answer(old)
        assert "on Home" in new["text"] and "dashboard" in old["text"]
        assert not answer(new | {"html": old["html"]})
        assert not answer(old | {"html": new["html"]})
        assert not answer(old | {"text": old["text"] + " private"})


def installed(cursor):
    """The four functions, whole, with their owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname = ANY(%s) ORDER BY proname",
        [list(NAMES)],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the functions before it, the whole file installs what an empty database's
    migrations did."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for name in NAMES:
            cursor.execute(definition_before("0299~", name))
        fresh = installed(cursor)
        for name in NAMES:
            cursor.execute(definition_before("0299", name))
        older = {row[0] for row in installed(cursor)}
        assert len(older) == 4 and not older & {row[0] for row in fresh}
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
SIGNATURE = f"public.{NOTICE_MATCHES}(jsonb,uuid,uuid,text,text)"
WRITTEN, CHANGED = "not installed as written", "changed a replaced"
REFUSED = {
    **{name: (definition_before("0299", name), WRITTEN) for name in NAMES},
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
            pytest.raises(DatabaseError, match=f"Migration 0299.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
