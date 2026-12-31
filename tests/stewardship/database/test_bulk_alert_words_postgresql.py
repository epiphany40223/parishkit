"""The failed-send alert names trying many emails again at once (#3938, frozen 0275).

0275 replaces ``stewardship_ops_content_v2`` in place, copied whole from 0266
but for one sentence of ``send_emails_failed``. An alert open and sent before
the upgrade keeps its words and is not sent again for the new ones, and the
closing check refuses any other body, owner, grant or setting. That SQL and
Python say the same for every kind is the fan-out test's.
"""

from contextlib import contextmanager
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import delivery_bulk, operational_content
from parishkit.stewardship.jobs.operational_content import INSTRUCTIONS, IncidentKind
from parishkit.stewardship.jobs.operational_models import OperationalRecipient

from .earlier_guards import definition_before, words_before_0305
from .task_logins import task_login
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import dispatch_worker  # noqa: F401
from .test_hide_gone_members_postgresql import SCHEMA_FILES, definition
from .test_mail_alert_words_postgresql import installed
from .test_mail_health_postgresql import mail_run  # noqa: F401
from .test_operational_dispatch_postgresql import begin, claim, finish_submission
from .test_operational_fanout_postgresql import consume as fanout
from .test_operational_fanout_postgresql import schedule as schedule_fanout
from .test_send_alerts_postgresql import OPENED, REPEATED, look, pass_time
from .test_stuck_mail_postgresql import end_run

pytestmark = pytest.mark.django_db(transaction=True)

KIND = IncidentKind.SEND_EMAILS_FAILED
NAME = "stewardship_ops_content_v2"
SIGNATURE = f"public.{NAME}(uuid,text,uuid)"
MIGRATION = (SCHEMA_FILES / "migrations/0275_bulk_alert_words.sql").read_text("utf-8")
NEW = definition(MIGRATION, NAME)
EARLIER = definition_before("0275", NAME)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
START = MIGRATION.index("SELECT set_config('stewardship.migration_0275_acl'")
ACL = MIGRATION[START : MIGRATION.index(";\n\n", START) + 1]
ADDED = (
    " Once the cause is fixed, you can try many again at once: on Sent mail, choose "
    "Failed (before it was sent) under Delivery, select the emails and choose Try "
    "again now."
)
OLDER = words_before_0305()[1][KIND].replace(ADDED, "")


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


@pytest.fixture
def older_words(monkeypatch):
    """A context in which Python has the words of the release before."""

    @contextmanager
    def older():
        with monkeypatch.context() as patch:
            words = {**INSTRUCTIONS, KIND: OLDER}
            patch.setattr(operational_content, "INSTRUCTIONS", words)
            yield

    return older


def queue_alerts(store):
    """Make the email of each alert that waits for one."""
    for identifier in schedule_fanout():
        assert fanout(identifier, store)


def send_alerts(store):
    """Make and send each alert's email; the emails' texts, by outbox id."""
    queue_alerts(store)
    rows = OperationalRecipient.objects.select_related("outbox__render").filter(
        cohort__notice__incident__kind=KIND.value
    )
    for outbox in [row.outbox for row in rows if row.outbox.state == "pending"]:
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(outbox, store)
            begin(outbox, execution, store)
            finish_submission(
                outbox.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
            )
    return {row.outbox_id: row.outbox.render.text for row in rows.all()}


def test_an_open_alert_is_not_sent_again_for_its_new_words(
    mail_run,  # noqa: F811
    before_upgrade,
    older_words,
):
    """It keeps the words it was sent with. The next day's repeat, due anyway,
    has the new ones. What they advise is offered, in Testing too."""
    harness, message, _ = mail_run
    store = harness.service.store
    end_run(message.pk)
    assert look() == [OPENED]
    with older_words():
        ((first, text),) = send_alerts(store).items()
    assert OLDER in text and INSTRUCTIONS[KIND] != OLDER

    before_upgrade()

    assert look() == look() == [OPENED]
    assert schedule_fanout() == ()
    assert send_alerts(store) == {first: text}
    message.refresh_from_db()
    assert message.mode == "testing"
    found = delivery_bulk.candidates("retry_unsent")
    assert [item["id"] for item in found] == [message.pk]

    pass_time(hours=25)
    assert look() == look() == [OPENED, REPEATED]
    texts = send_alerts(store)
    assert len(texts) == 2 and texts.pop(first) == text
    assert INSTRUCTIONS[KIND] in texts.popitem()[1]


def test_an_alert_queued_before_the_upgrade_goes_out_once_with_the_new_words(
    mail_run,  # noqa: F811
    before_upgrade,
    older_words,
):
    """Sending renders it again, so its old words don't hold it up."""
    harness, message, _ = mail_run
    store = harness.service.store
    end_run(message.pk)
    assert look() == [OPENED]
    with older_words():
        queue_alerts(store)
    queued = OperationalRecipient.objects.get().outbox
    assert queued.state == "pending" and OLDER in queued.render.text

    before_upgrade()

    ((sent, text),) = send_alerts(store).items()
    assert sent == queued.pk and INSTRUCTIONS[KIND] in text
    queued.refresh_from_db()
    assert queued.state == "delivered"


def test_an_upgraded_site_ends_as_a_fresh_install():
    """Only the one sentence is new; the owner and grants are kept."""
    assert NEW.replace(ADDED, "").split("AS $$")[1] == EARLIER.split("AS $$")[1]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(NEW)
        fresh = installed(cursor)
        cursor.execute(EARLIER)
        assert installed(cursor) != fresh
        cursor.execute(MIGRATION)
        assert installed(cursor) == fresh and len(fresh) == 1
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
REFUSED = {
    "0266 body": (EARLIER, "did not replace"),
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
            pytest.raises(DatabaseError, match=f"Migration 0275 {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
