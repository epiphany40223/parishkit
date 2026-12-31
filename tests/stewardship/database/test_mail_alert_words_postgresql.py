"""The mail alert's words, true of every cause (#3791, frozen 0264).

0264 replaces ``stewardship_ops_content_v2`` in place, copied whole from 0260
but for the words of ``mail_provider_unavailable``. SQL and Python render the
opened and the resolved notice alike, as both logins that send alerts. An alert
opened and queued before the upgrade is sent and resolved after it, and the
closing check refuses any other body, owner, grant or setting.
"""

import json
from dataclasses import asdict
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.domain import SystemMode
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.operational_content import (
    INSTRUCTIONS,
    RESOLVED_INSTRUCTIONS,
    IncidentKind,
    IncidentLevel,
    render_alert,
)
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalNotice,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_routing import notice_alert
from parishkit.stewardship.jobs.operational_storage import (
    record_observation,
    record_recovery,
)

from .earlier_guards import definition_before, words_before_0297
from .task_logins import task_login
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_hide_gone_members_postgresql import SCHEMA_FILES, definition
from .test_mail_health_postgresql import collect, mail_run, observe  # noqa: F401
from .test_operational_dispatch_postgresql import begin, claim, finish_submission
from .test_operational_fanout_postgresql import consume as fanout
from .test_operational_fanout_postgresql import schedule as schedule_fanout
from .test_operational_routing_postgresql import routing  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

KIND = IncidentKind.MAIL_PROVIDER_UNAVAILABLE
NAME = "stewardship_ops_content_v2"
SIGNATURE = f"public.{NAME}(uuid,text,uuid)"
MIGRATION = (SCHEMA_FILES / "migrations/0264_mail_alert_words.sql").read_text("utf-8")
NEW = definition(MIGRATION, NAME)
EARLIER = definition_before("0264", NAME)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
START = MIGRATION.index("SELECT set_config('stewardship.migration_0264_acl'")
ACL = MIGRATION[START : MIGRATION.index(";\n\n", START) + 1]
OLD_TITLE = "Email provider unavailable"
OLD_WORDS = words_before_0297()[0][IncidentKind.SCHEDULER_LAG]


def sql_content(notice, configuration):
    """What the database says this notice's alert must be."""
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {NAME}(%s,'testing',%s)", [notice.pk, configuration])
        return json.loads(cursor.fetchone()[0])


def words(store, notice):
    """The alert's content, the same from Python and SQL and as each login
    that renders alerts."""
    seen = []
    configuration = store.active().version_id
    for role in (ServiceRole.WORKER, ServiceRole.MAIL_DISPATCH):
        with task_login(role, exact=True), work_transaction():
            alert = notice_alert(notice.pk, SystemMode.TESTING, configuration)
            content = asdict(render_alert(alert))
            assert sql_content(notice, configuration) == content
            seen.append(content)
    assert seen[0] == seen[1]
    return seen[0]


def newest():
    """The mail incident's newest notice."""
    return OperationalNotice.objects.filter(incident__kind=KIND.value).latest(
        "created_at"
    )


def test_sql_and_python_say_the_same_when_it_opens_and_ends(routing):  # noqa: F811
    """The end never says "recovered": Family email may still be stopped."""
    store = routing[0]
    with work_transaction():
        record_observation(KIND, level=IncidentLevel.CRITICAL, policy=IncidentPolicy())
    content = words(store, newest())
    assert content["subject"] == "[TESTING] CRITICAL: Email sending failed"
    assert INSTRUCTIONS[KIND] in content["text"]
    with work_transaction():
        record_recovery(KIND)
    content = words(store, newest())
    assert content["subject"] == "[TESTING] RESOLVED: Email sending failed"
    assert RESOLVED_INSTRUCTIONS[KIND] in content["text"]


@pytest.fixture
def before_upgrade():
    """The function as the release before has it, and the step that upgrades, and
    goes on to today's words, which Python has."""

    def upgrade():
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(MIGRATION)
            cursor.execute(definition_before("9999", NAME))

    with connection.cursor() as cursor:
        cursor.execute(EARLIER)
    try:
        yield upgrade
    finally:
        with connection.cursor() as cursor:
            cursor.execute(definition_before("9999", NAME))


def test_an_alert_open_before_the_upgrade_is_sent_and_resolved_after_it(
    mail_run,  # noqa: F811
    collect,  # noqa: F811
    before_upgrade,
    monkeypatch,
):
    """It is queued with the old words, goes out with the new ones, and ends
    as before, with one resolved notice."""
    from parishkit.stewardship.jobs import operational_content

    harness, _, send = mail_run
    store = harness.service.store
    for _ in range(3):
        send(FamilyDeliveryResult(Status.UNAVAILABLE, 1))
    collect()
    with monkeypatch.context() as older:
        # The release before: its title and words, for the other alerts too that
        # this health pass opens (an overdue refresh).
        titles = {**operational_content.TITLES, KIND: OLD_TITLE}
        general = {**words_before_0297()[0], KIND: OLD_WORDS}
        older.setattr(operational_content, "TITLES", titles)
        older.setattr(operational_content, "INSTRUCTIONS", general)
        for identifier in schedule_fanout():
            assert fanout(identifier, store)
    outbox = (
        OperationalRecipient.objects.select_related("outbox__render")
        .get(cohort__notice__incident__kind=KIND.value)
        .outbox
    )
    assert outbox.render.subject == f"[TESTING] CRITICAL: {OLD_TITLE}"
    assert OLD_WORDS in outbox.render.text

    before_upgrade()

    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(outbox, store)
        begin(outbox, execution, store)
        finish_submission(
            outbox.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
        )
    outbox.refresh_from_db()
    assert outbox.state == "delivered"
    assert outbox.render.subject == "[TESTING] CRITICAL: Email sending failed"
    assert INSTRUCTIONS[KIND] in outbox.render.text
    # The accepted alert email itself proves that mail works again.
    observe()
    incident = OperationalIncident.objects.get(kind=KIND.value)
    assert incident.resolved_at is not None and incident.level == "CRITICAL"
    phases = OperationalNotice.objects.filter(incident=incident).order_by("created_at")
    assert list(phases.values_list("phase", flat=True)) == ["opened", "resolved"]
    assert RESOLVED_INSTRUCTIONS[KIND] in words(store, newest())["text"]


def installed(cursor):
    """Every definition of the function: its whole text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=%s",
        [NAME],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the 0260 body, the file installs what an empty database has, and
    keeps the owner and grants."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(NEW)
        ((fresh, owner, grants),) = installed(cursor)
        cursor.execute(EARLIER)
        assert installed(cursor) != [(fresh, owner, grants)]
        cursor.execute(MIGRATION)
        assert installed(cursor) == [(fresh, owner, grants)]
        assert "SECURITY DEFINER" not in fresh and " STABLE" in fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
REFUSED = {
    "0260 body": (EARLIER, "did not replace"),
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", "did not replace"),
    "volatile": (f"ALTER FUNCTION {SIGNATURE} VOLATILE", "did not replace"),
    "path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", "did not"),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO stewardship_other", "did not"),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO {OTHER}", "changed"),
    "revoke": (f"REVOKE EXECUTE ON FUNCTION {SIGNATURE} FROM PUBLIC", "changed"),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO {OTHER}", "changed"),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """It passes on the file's own body, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(NEW)
        cursor.execute(f"CREATE ROLE {OTHER}")
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0264 {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
