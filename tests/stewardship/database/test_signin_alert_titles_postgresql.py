"""Three operational alert titles say sign-in, not login (#3455, frozen 0255).

0255 replaces ``stewardship_ops_content_v2`` in place, copied whole from its
newest earlier definition (0251) with only three titles changed, so the SQL
twin renders them as ``jobs/operational_content.py`` does (the fan-out test
compares the two for every kind). These tests check that only the titles
change, that the whole file upgrades the real 0251 body to what a fresh
install has, that its closing check refuses any other body, owner, grant or
setting, and that an alert queued before the upgrade is sent after it.
"""

from types import MappingProxyType
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.accounts.key_files import write_private
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
)
from parishkit.stewardship.jobs import operational_content
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.operational_content import IncidentKind, IncidentLevel
from parishkit.stewardship.jobs.operational_models import OperationalRecipient
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_storage import record_observation
from parishkit.stewardship.jobs.outbox_dispatch import delivery_handler
from parishkit.stewardship.jobs.outbox_models import OutboxRender
from parishkit.stewardship.jobs.queues import WorkQueue

from .earlier_guards import (
    definition_before,
    words_before_0297,
    words_before_0299,
)
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES, definition
from .test_operational_fanout_postgresql import consume, schedule
from .test_operational_routing_postgresql import routing as routing_fixture

routing = routing_fixture
pytestmark = pytest.mark.django_db(transaction=True)

NAME = "stewardship_ops_content_v2"
SIGNATURE = f"public.{NAME}(uuid,text,uuid)"
MIGRATION = (SCHEMA_FILES / "migrations/0255_signin_alert_titles.sql").read_text(
    encoding="utf-8"
)
NEW = definition(MIGRATION, NAME)
EARLIER = definition_before("0255", NAME)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
ACL = MIGRATION[
    MIGRATION.index("SELECT set_config('stewardship.migration_0255_acl'") : (
        MIGRATION.index(", true);", MIGRATION.index("migration_0255_acl"))
        + len(", true);")
    )
]
# Each kind's title before and after.
TITLES = {
    IncidentKind.ADMIN_ABUSE: (
        "Sustained administration login abuse",
        "Sustained Admin sign-in abuse",
    ),
    IncidentKind.LIMITER_UNAVAILABLE: (
        "Login rate limiter unavailable",
        "Sign-in rate limiter unavailable",
    ),
    IncidentKind.LIMITER_STATE_LOST: (
        "Login rate limiter state was lost",
        "Sign-in rate limiter state was lost",
    ),
}
BODY = "\\(sign-in alert titles\\) did not replace"
KEPT = f"changed {NAME}'s grants, owner or settings"


def installed(cursor):
    """Every definition of the function: its whole text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=%s",
        [NAME],
    )
    return cursor.fetchall()


def test_only_the_three_titles_change():
    """The frozen body is the newest earlier one, but for the three titles."""
    expected = EARLIER
    for before, after in TITLES.values():
        assert expected.count(f"'{before}'") == 1
        expected = expected.replace(f"'{before}'", f"'{after}'")
    assert expected == NEW
    assert {kind: operational_content.TITLES[kind] for kind in TITLES} == {
        kind: after for kind, (_, after) in TITLES.items()
    }


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the 0251 body, the whole file installs exactly what 0255 installed
    in an empty database (a later file may have replaced it since)."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(NEW)
        fresh = installed(cursor)
        assert len(fresh) == 1 and NEW.split("$$")[1] in fresh[0][0]
        cursor.execute(EARLIER)
        assert installed(cursor) != fresh
        cursor.execute(MIGRATION)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


REFUSED = {
    "0251 body": (EARLIER, BODY),
    **{
        f"old {kind.value}": (NEW.replace(after, before), BODY)
        for kind, (before, after) in TITLES.items()
    },
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", BODY),
    "volatile": (f"ALTER FUNCTION {SIGNATURE} VOLATILE", BODY),
    "search path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", BODY),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO stewardship_other", BODY),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO other_3455", KEPT),
    "revoke": (f"REVOKE EXECUTE ON FUNCTION {SIGNATURE} FROM PUBLIC", KEPT),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO other_3455", KEPT),
    "parallel": (f"ALTER FUNCTION {SIGNATURE} PARALLEL SAFE", KEPT),
    "second definition": (
        f"CREATE FUNCTION public.{NAME}(uuid) RETURNS int LANGUAGE sql AS 'SELECT 1'",
        KEPT,
    ),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """The check passes on 0255's own body, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(NEW)
        cursor.execute("CREATE ROLE other_3455")
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0255 {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)


@pytest.fixture
def upgrade(monkeypatch):
    """Put the release before 0255 back, in SQL and Python, and give the step
    that upgrades both. Python's words are the current ones again afterwards, as
    the schema is."""

    def run():
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(MIGRATION)
        monkeypatch.setattr(operational_content, "TITLES", current)

    # Neither body has 0299's title of another kind.
    current = words_before_0299()[0]
    with connection.cursor() as cursor:
        cursor.execute(EARLIER)
    # Neither body has 0297's words, so Python has the older ones throughout.
    monkeypatch.setattr(operational_content, "INSTRUCTIONS", words_before_0297()[0])
    monkeypatch.setattr(
        operational_content,
        "TITLES",
        MappingProxyType(
            {**current, **{kind: before for kind, (before, _) in TITLES.items()}}
        ),
    )
    try:
        yield run
    finally:
        run()
        with connection.cursor() as cursor:
            cursor.execute(definition_before("9999", NAME))


def sql_accepts(render, message):
    """The dispatch check's own answer for one stored render."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_ops_dispatch_render_v1(to_jsonb(r), %s) "
            "FROM stewardship_outbox_render r WHERE r.id=%s",
            [message.pk, render.pk],
        )
        return cursor.fetchone()[0]


def test_an_alert_queued_before_the_upgrade_is_sent_after_it(
    routing, upgrade, monkeypatch, tmp_path
):
    """Dispatch renders an unsent alert again, so it goes out with the new title.

    Each alert has two recipients: one message never tried, and one whose
    first attempt failed for the moment, before the upgrade. Their stored
    renders have the old title, which SQL refuses afterwards; none is sent.
    """
    store = routing[0]
    with work_transaction():
        for kind in TITLES:
            record_observation(
                kind, level=IncidentLevel.CRITICAL, policy=IncidentPolicy()
            )
    for identifier in schedule():
        assert consume(identifier, store)
    queued = [
        (
            titles,
            list(
                OperationalRecipient.objects.select_related("outbox__render")
                .filter(cohort__notice__incident__kind=kind.value)
                .order_by("address")
            ),
        )
        for kind, titles in TITLES.items()
    ]
    assert [len(recipients) for _, recipients in queued] == [2, 2, 2]

    path = tmp_path / "workspace"
    write_private(path, b"synthetic-workspace")
    outcomes, sent = [], []

    def submit(candidate, settings, mail, *, seconds, check):
        """Replace only SMTP, keeping the subject it would have sent."""
        check()
        sent.append(str(mail.message()["Subject"]))
        return FamilyDeliveryResult(outcomes.pop(0), 1)

    jobs = "parishkit.stewardship.jobs"
    monkeypatch.setattr(
        f"{jobs}.operational_mail_tasks.submit_operational_mail", submit
    )
    for module in ("family_mail_dispatch", "operational_mail_tasks"):
        monkeypatch.setattr(f"{jobs}.{module}.retry_delay", lambda attempt: 1)

    def deliver(message, outcome):
        """One real mail consumer runs the message's task once it is due."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_sleep(GREATEST(0, extract(epoch FROM greatest("
                "t.not_before, m.not_before)-clock_timestamp()))+0.05) "
                "FROM stewardship_outbox_message m JOIN stewardship_task_run t "
                "ON t.id=m.task_id WHERE m.id=%s",
                [message.pk],
            )
        outcomes.append(outcome)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
            assert execute_hint(
                message.task_id,
                queue=WorkQueue.MAIL,
                worker_id=uuid4(),
                handlers={
                    "outbox_delivery": delivery_handler(store, credential_path=path)
                },
            )
        assert not outcomes
        message.refresh_from_db()

    for (before, _), (_, tried) in queued:
        deliver(tried.outbox, FamilyDeliveryStatus.TRANSIENT)
        assert tried.outbox.state == "retry_wait"
        assert sent.pop() == f"[TESTING] CRITICAL: {before}"
    stored = {}
    for (before, _), recipients in queued:
        for message in (recipient.outbox for recipient in recipients):
            stored[message.pk] = message.render
            assert message.render.subject == f"[TESTING] CRITICAL: {before}"
            assert sql_accepts(message.render, message)

    upgrade()

    for (_, after), recipients in queued:
        for message in (recipient.outbox for recipient in recipients):
            old = stored[message.pk]
            assert not sql_accepts(old, message)
            deliver(message, FamilyDeliveryStatus.ACCEPTED)
            assert message.state == "delivered"
            assert sent.pop() == f"[TESTING] CRITICAL: {after}"
            assert message.render.subject == f"[TESTING] CRITICAL: {after}"
            assert after in message.render.text and after in message.render.html
            assert sql_accepts(message.render, message)
            # The old render stays as the record of what was queued.
            assert OutboxRender.objects.get(pk=old.pk).subject == old.subject
    assert not sent
