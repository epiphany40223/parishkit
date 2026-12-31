"""The server's own notice of a failed update, on the real database (#3590).

``update_notice.Telling`` runs on mail dispatch's real restricted login, with
the configured recipients and fake providers. What the command takes, says and
does about signals is in ``test_update_notice.py``; the portal's rules over
days are in ``test_update_health.py``.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, connections, transaction

from parishkit.stewardship import operational_delivery_process, update_notice
from parishkit.stewardship import update_status as status_file
from parishkit.stewardship.accounts.key_files import file_fingerprint, write_private
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    FamilyDeliveryStatus,
)
from parishkit.stewardship.jobs import operational_mail_tasks, update_health
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.mail_halt_models import MailHalt, MailHaltClear
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalNotice,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.outbox_dispatch import delivery_handler
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.update_facts import UpdateFacts
from parishkit.stewardship.jobs.update_notice_models import UpdateNotice
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.update_notice import Answer, Telling

from .campaign_builders import campaign_clock
from .task_logins import task_login
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_worker_postgresql import KEY, dispatch_worker  # noqa: F401
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_fanout_postgresql import consume, schedule
from .test_operational_routing_postgresql import configured_routing

pytestmark = pytest.mark.django_db(transaction=True)

RUN = "0123456789abcdef"
WORKSPACE, SLACK = b"synthetic-workspace", b"synthetic-slack"
ADMINS = ["admin@example.org", "second@example.org"]
ACCEPTED, REFUSED = FamilyDeliveryStatus.ACCEPTED, FamilyDeliveryStatus.PERMANENT
NO_SLACK = DeliveryOutcome.NOT_SENT
TOLD = Answer(0, "2 of 2 Administrators by email, and Slack")


def sql(statement, params=()):
    """Run one statement as the current login; return its first row."""
    with connection.cursor() as cursor:
        # None, not (): the frozen SQL holds percent signs of its own.
        cursor.execute(statement, params or None)
        return cursor.fetchone() if cursor.description else None


def commanded(store, folder, workspace=WORKSPACE):
    """The command over ``store``, with both credentials in ``folder``."""
    for name, value in (("workspace", workspace), ("slack", SLACK)):
        write_private(folder / name, value)
    configuration = SimpleNamespace(
        paths={"authority": store.root},
        secrets={"google_workspace": folder / "workspace"},
    )

    def run(identifier=RUN, *, slack=True, outcome="failed"):
        """Start it for one run; its answer."""
        facts = UpdateFacts(identifier, outcome, "1.61.0", "1.62.0", True, "It failed.")
        path = folder / "slack" if slack else None
        return Telling(configuration, facts, slack=path).run()

    return run


@pytest.fixture
def providers(monkeypatch):
    """Fake mail and Slack: what they were given, and how they answer."""
    state = SimpleNamespace(
        mails=[], slacks=[], mail=ACCEPTED, slack=DeliveryOutcome.ACCEPTED
    )

    def mail(candidate, settings, message, *, seconds, check):
        assert candidate in (WORKSPACE, KEY) and not connection.in_atomic_block
        assert settings["sender"] == message.sender
        state.mails.append(message)
        return FamilyDeliveryResult(state.mail, 1)

    def slack(candidate, message, *, seconds, check):
        assert candidate == SLACK
        state.slacks.append(message)
        return state.slack

    monkeypatch.setattr(operational_delivery_process, "submit_operational_mail", mail)
    monkeypatch.setattr(operational_delivery_process, "submit_operational_slack", slack)
    monkeypatch.setattr(update_notice.time, "sleep", lambda seconds: None)
    return state


@pytest.fixture
def command(tmp_path, tmp_path_factory, providers):
    """A configured Testing site with one unrelated open alert, and the
    command on mail dispatch's login."""
    store, *_ = configured_routing(tmp_path, slack_fingerprint=file_fingerprint(SLACK))
    folder = tmp_path_factory.mktemp("keys")
    run = commanded(store, folder)
    run.store, run.folder = store, folder
    return run


def dispatch():
    """Mail dispatch's login, on every connection."""
    return task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True)


def state(identifier=RUN):
    """What the run's row says."""
    return UpdateNotice.objects.get(pk=identifier).state


def age(minutes, identifier=RUN):
    """Move the row's times back, as if it was written that long ago."""
    sql(
        "UPDATE stewardship_update_notice SET created_at=created_at-%s,"
        "state_at=state_at-%s WHERE id=%s",
        [timedelta(minutes=minutes)] * 2 + [identifier],
    )


def sender(sender_state, *, until=None, started=2, reported=1):
    """Mail dispatch's report of its sender, as the schema owner writes it;
    the times are hours ago (``until``: hours ahead)."""
    sql(
        "INSERT INTO stewardship_service_status (id,service,process,target,"
        "started_at,reported_at,application_version,debug_logging,sender_state,"
        "sender_since,sender_until) VALUES (%s,'mail-dispatch','main',NULL,"
        "now()-%s,now()-%s,'1.0.0',false,%s,now()-%s,now()+%s::interval)",
        [uuid4()]
        + [timedelta(hours=started), timedelta(hours=reported), sender_state]
        + [timedelta(hours=reported), until and timedelta(hours=until)],
    )


# What the command does.


def test_every_administrator_is_told_once(command, providers):
    """A Testing site's own recipients, as for every operational alert; and a
    second start with the same run ID sends nothing."""
    with dispatch():
        assert command() == TOLD
        assert command().status == 4
    assert [mail.recipients for mail in providers.mails] == [(a,) for a in ADMINS]
    assert len({mail.semantic_key for mail in providers.mails}) == 2
    text = str(providers.mails[0].message())
    assert "[TESTING] CRITICAL: Stewardship is not working" in text
    assert providers.mails[0].alert.update.cause == "It failed."
    (slack,) = providers.slacks
    assert slack.channel_id == "C123" and slack.alert.update.cause is None
    row = UpdateNotice.objects.get()
    assert (row.pk, row.outcome, row.state) == (RUN, "failed", "sent")
    assert row.created_at <= row.state_at


def test_another_run_is_told_as_well(command, providers):
    """Each by its own run ID."""
    with dispatch():
        assert command() == command("f" * 16, outcome="refused") == TOLD
    assert len(providers.mails) == 4 and UpdateNotice.objects.count() == 2


def test_two_at_once_tell_once(command, providers):
    """The second waits for the first's row, and then finds it."""
    barrier = Barrier(2, timeout=30)

    def start(_):
        try:
            barrier.wait()
            return command().status
        finally:
            connections.close_all()

    with dispatch(), ThreadPoolExecutor(2) as pool:
        answers = sorted(pool.map(start, range(2)))
    assert answers == [0, 4]
    assert len(providers.mails) == 2 and len(providers.slacks) == 1


def test_an_undelivered_run_may_be_told_later(command, providers):
    """When nothing can have arrived, and only then."""
    providers.mail, providers.slack = REFUSED, NO_SLACK
    with dispatch():
        assert command().status == 3
    assert state() == "undelivered"
    providers.mail = ACCEPTED
    with dispatch():
        assert command(slack=False) == Answer(0, "2 of 2 Administrators by email")
    assert state() == "sent"


@pytest.mark.parametrize("left", ["unknown", "sending"])
def test_what_may_have_arrived_is_sent_again_only_later(command, providers, left):
    """The provider's answer was lost, or the command was killed outright. A
    killed one is taken for one that still sends until its lease has run out.
    Then the same run waits for its hour, and may be told for one day."""
    providers.mail, providers.slack = FamilyDeliveryStatus.UNKNOWN, NO_SLACK
    with dispatch():
        assert command().status == 5
    assert state() == "unknown"
    if left == "sending":
        sql("UPDATE stewardship_update_notice SET state='sending'")
        with dispatch():
            assert "telling them now" in command().detail
    age(50)
    sent = len(providers.mails)
    with dispatch():
        assert command().status == 5
    assert state() == left and len(providers.mails) == sent
    # Its hour is over. This try certainly sends nothing, but the first one's
    # message may still have arrived, so the run stays as it was and waits.
    age(15)
    providers.mail = REFUSED
    with dispatch():
        assert command().status == 5
        assert command().status == 5
    assert state() == "unknown" and len(providers.mails) == sent + 2
    age(65)
    providers.mail = ACCEPTED
    with dispatch():
        assert command().status == 0
        assert command().status == 4
    assert state() == "sent" and len(providers.mails) == sent + 4


def test_what_may_have_arrived_is_not_sent_again_after_a_day(command, providers):
    """By then the portal has told, or a person knows."""
    providers.mail, providers.slack = FamilyDeliveryStatus.UNKNOWN, NO_SLACK
    with dispatch():
        assert command().status == 5
    age(24 * 60 + 1)
    with dispatch():
        assert command().status == 5
    assert len(providers.mails) == 2 and state() == "unknown"


def test_a_credential_that_is_not_the_configured_one_is_not_used(command, providers):
    """Slack alone still tells; with neither there is nothing to send with."""
    write_private(command.folder / "workspace", b"another key")
    with dispatch():
        assert command("f" * 16, slack=False).status == 3
        assert command() == Answer(0, "0 of 2 Administrators by email, and Slack")
    assert providers.mails == [] and len(providers.slacks) == 1
    assert state("f" * 16) == "undelivered"


def test_a_held_halt_sends_nothing_until_it_is_cleared(command, providers):
    """Not even to Slack, however long ago mail dispatch stopped."""
    sender("halted", started=40, reported=30)
    halt = MailHalt.objects.create(
        id=uuid4(), began_at=datetime.now(UTC) - timedelta(hours=31), kind="before_data"
    )
    with dispatch():
        answer = command()
        assert answer.status == 3 and "halted" in answer.detail
    assert providers.mails == providers.slacks == [] and state() == "undelivered"
    MailHaltClear.objects.create(halt=halt, actor_id=uuid4(), session_id=uuid4())
    with dispatch():
        assert command() == TOLD


def test_a_halt_that_mail_dispatch_had_no_time_to_report_holds_too(command, providers):
    """Its report is written once a minute, and it was stopped before the next.
    A halt of an earlier start says nothing of a newer one."""
    sender("running", started=2, reported=0.1)
    began = datetime.now(UTC) - timedelta(minutes=3)
    MailHalt.objects.create(id=uuid4(), began_at=began, kind="before_data")
    with dispatch():
        assert "halted" in command().detail
    assert providers.mails == providers.slacks == []
    sender("running", started=0.01, reported=0)
    with dispatch():
        assert command() == TOLD


def test_a_database_the_image_does_not_know_is_not_told(command, providers):
    """Its own migration may be the one that failed. The hook then tries the
    other release's image."""
    owner, login = (
        "RESET SESSION AUTHORIZATION",
        "SET SESSION AUTHORIZATION pk_stewardship_mail_dispatch",
    )
    with dispatch():
        sql(owner)
        sql("ALTER TABLE stewardship_update_notice RENAME TO not_yet")
        try:
            sql(login)
            answer = command()
        finally:
            sql(owner)
            sql("ALTER TABLE not_yet RENAME TO stewardship_update_notice")
    assert answer.status == 3 and providers.mails == providers.slacks == []
    assert not UpdateNotice.objects.exists()


@pytest.mark.parametrize("held", ["outage_paused", "gmail_held"])
def test_an_open_circuit_sends_nothing_while_it_is_open(command, providers, held):
    """Until the time it named; and a newer start of mail dispatch counts, not
    one before it."""
    sender(held, until=1)
    with dispatch():
        answer = command()
        assert answer.status == 3 and "paused" in answer.detail
    assert providers.mails == providers.slacks == []
    sender("running", started=0.5, reported=0.1)
    with dispatch():
        assert command() == TOLD


def test_a_circuit_whose_time_has_passed_is_closed(command):
    """As mail dispatch itself would try again by then."""
    sender("outage_paused", until=-0.5)
    sender("daily_limit", started=1.5)
    with dispatch():
        assert command() == TOLD


def test_another_queued_alert_is_left_alone(command, providers):
    """Neither its email nor its task is claimed, changed or sent."""
    (identifier,) = schedule()
    assert consume(identifier, command.store)
    before = queued()
    assert [state for _, state, *_ in before[0]] == ["pending"] * 2
    with dispatch():
        assert command() == TOLD
    assert queued() == before
    assert all(mail.alert.update.run == RUN for mail in providers.mails)
    assert OperationalNotice.objects.count() == 1


def test_queued_family_mail_is_left_alone(
    dispatch_worker,  # noqa: F811
    tmp_path_factory,
    providers,
):
    """With a Family's message waiting in the outbox."""
    harness, _ = dispatch_worker
    # At its due time: the schedule queues nothing before it.
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
    run = commanded(harness.service.store, tmp_path_factory.mktemp("keys"), KEY)
    before = queued()
    assert str(message.pk) in {str(row[0]) for row in before[0]}
    with dispatch():
        assert run(slack=False).status == 0
    assert queued() == before
    assert {mail.alert.update.run for mail in providers.mails} == {RUN}


def queued():
    """Every queued message and task, with what a claim would change."""
    return (
        list(
            OutboxMessage.objects.order_by("pk").values_list(
                "pk", "state", "version", "attempt"
            )
        ),
        list(
            TaskRun.objects.order_by("pk").values_list(
                "pk", "state", "version", "attempt"
            )
        ),
    )


# What the portal does about the same run.


@pytest.fixture
def report(tmp_path_factory, monkeypatch):
    """The updater's report of an update that failed and left the site held."""
    path = tmp_path_factory.mktemp("status") / "update-status.json"
    monkeypatch.setattr(status_file, "FILE", path)
    monkeypatch.setattr(status_file, "VERSION", "1.61.0")
    time = datetime.now(UTC) - timedelta(seconds=5)
    time = time.strftime("%Y-%m-%dT%H:%M:%SZ")
    content = {
        "format": 1,
        "last_check": {"time": time, "result": "failed"},
        "last_update": {"time": time, "outcome": "failed"},
        "failed": {"release": "stewardship-v1.62.0", "time": time, "step": "x"},
        "held_for_person": True,
    }
    path.write_text(json.dumps(content))


def observe():
    """The worker's check; whether ``update_failed`` is open after it."""
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        update_health.observe_update_failure()
    return OperationalIncident.objects.filter(kind="update_failed").exists()


def test_a_run_told_gets_no_second_alert(report, command):
    """Until a day has passed and somebody must still act."""
    with dispatch():
        assert command() == TOLD
    assert not observe()
    sql("UPDATE stewardship_update_notice SET state_at=state_at-interval '25 hours'")
    assert observe()


def test_only_the_failed_runs_own_notice_counts(report, command):
    """Not one of an earlier run, and not one of a later run: the portal tells
    a failure that the server could not."""
    for identifier, state_, ago in (
        ("a" * 16, "sent", "2 hours"),
        (RUN, "undelivered", "2 seconds"),
        ("b" * 16, "sent", "0 seconds"),
    ):
        sql(
            "INSERT INTO stewardship_update_notice "
            "(id,outcome,state,created_at,state_at) VALUES "
            "(%s,'failed',%s,now()-%s::interval,now()-%s::interval)",
            [identifier, state_, ago, ago],
        )
    assert observe()


@pytest.mark.parametrize(
    ("change", "status"),
    [
        (None, 4),
        # One delivered before this run, or only to say that all is well
        # again, told nobody of it.
        ("ops_notice SET created_at=created_at-interval '1 hour'", 0),
        ("ops_notice SET phase='resolved'", 0),
        # Nor did one that RESOLVED alone replaced (#4434).
        (
            "outbox_message SET state='cancelled',reason='later_alert',"
            "finished_at=clock_timestamp()",
            0,
        ),
    ],
)
def test_a_run_not_told_gets_the_portals_alert(
    report, command, providers, monkeypatch, change, status
):
    """And the command then adds nothing once that alert was delivered."""
    providers.mail, providers.slack = REFUSED, NO_SLACK
    with dispatch():
        assert command().status == 3
    assert observe()
    for identifier in schedule():
        assert consume(identifier, command.store)
    monkeypatch.setattr(
        operational_mail_tasks,
        "submit_operational_mail",
        lambda *given, **limits: FamilyDeliveryResult(ACCEPTED, 1),
    )
    message = (
        OperationalRecipient.objects.filter(
            cohort__notice__incident__kind="update_failed"
        )
        .first()
        .outbox
    )
    handler = delivery_handler(
        command.store, credential_path=command.folder / "workspace"
    )
    with dispatch():
        assert execute_hint(
            message.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={"outbox_delivery": handler},
        )
    if change is not None:
        # Both are guarded: the guards are off for this one statement.
        with transaction.atomic():
            sql("SET LOCAL session_replication_role = replica")
            sql(f"UPDATE stewardship_{change}")
            sql("SET LOCAL session_replication_role = origin")
    sent, providers.mail = len(providers.mails), ACCEPTED
    with dispatch():
        answer = command()
    assert answer.status == status
    if status == 4:
        assert "the site itself" in answer.detail
        assert len(providers.mails) == sent and state() == "undelivered"
    else:
        assert len(providers.mails) == sent + 2 and state() == "sent"


def test_a_run_being_told_waits_for_its_end(report, command):
    """The worker that came back meanwhile raises nothing for five minutes."""
    with dispatch():
        assert command() == TOLD
    sql("UPDATE stewardship_update_notice SET state='sending'")
    assert not observe()
    sql("UPDATE stewardship_update_notice SET state_at=state_at-interval '6 minutes'")
    assert observe()


# The rights.


def refused(statement, params=(), message=""):
    """The current login may not run ``statement``."""
    with pytest.raises(DatabaseError, match=message), transaction.atomic():
        sql(statement, params)


@pytest.mark.parametrize(
    "table",
    [
        "stewardship_ops_incident",
        "stewardship_ops_notice",
        "stewardship_ops_cohort",
        "stewardship_ops_recipient",
        "stewardship_outbox_message",
        "stewardship_task_run",
    ],
)
def test_the_login_still_cannot_plan_address_or_queue_a_message(table):
    """What the design keeps from the login that holds the Family links' key."""
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        refused(f"INSERT INTO {table} DEFAULT VALUES", message="permission denied")


INSERT = "INSERT INTO stewardship_update_notice (id,outcome,state) VALUES (%s,%s,%s)"
UPDATE = "UPDATE stewardship_update_notice SET state=%s"
DENIED, FINAL = "permission denied", "may not take this state now"


def test_the_guard_keeps_each_row_and_its_order():
    """Mail dispatch writes the state alone, forward, and the database the
    times; a run that may have been told is never told again."""
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        for values, message in (
            ((RUN, "failed", "sent"), "starts unsent"),
            ((RUN, "failed", "unknown"), "starts unsent"),
            ((RUN, "done", "sending"), "update_notice_outcome"),
            (("x" * 16, "failed", "sending"), "update_notice_run"),
        ):
            refused(INSERT, values, message)
        sql(INSERT, (RUN, "failed", "sending"))
        refused(INSERT, (RUN, "failed", "sending"), "duplicate key")
        for change_ in ("outcome='refused'", "created_at=now()", "state_at=now()"):
            refused(f"UPDATE stewardship_update_notice SET {change_}", (), DENIED)
        refused("DELETE FROM stewardship_update_notice", (), DENIED)
        refused(UPDATE, ("sending",), FINAL)
        for step in ("undelivered", "sending", "sent"):
            sql(UPDATE, (step,))
        for step in ("sending", "undelivered", "unknown"):
            refused(UPDATE, (step,), FINAL)
        sql(INSERT, ("f" * 16, "failed", "sending"))
        sql(UPDATE + " WHERE id=%s", ("unknown", "f" * 16))
        refused(UPDATE + " WHERE id=%s", ("sending", "f" * 16), FINAL)
    refused("DELETE FROM stewardship_update_notice", (), "never deleted")


@pytest.mark.parametrize(
    ("ended", "began", "allowed"),
    [
        ("59 minutes", "23 hours", False),
        ("61 minutes", "23 hours", True),
        ("61 minutes", "24 hours 1 minute", False),
        # Written while the clock ran ahead, which was put right since.
        ("-59 minutes", "-59 minutes", False),
        ("-61 minutes", "-61 minutes", True),
    ],
)
def test_the_guard_holds_the_hour_and_the_day(ended, began, allowed):
    """Also against code that asks too soon or too late."""
    for identifier, state_ in ((RUN, "unknown"), ("f" * 16, "sending")):
        sql(
            "INSERT INTO stewardship_update_notice "
            "(id,outcome,state,state_at,created_at) VALUES "
            "(%s,'failed',%s,now()-%s::interval,now()-%s::interval)",
            [identifier, state_, ended, began],
        )
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        if not allowed:
            for identifier in (RUN, "f" * 16):
                refused(UPDATE + " WHERE id=%s", ("sending", identifier), FINAL)
            return
        sql(UPDATE, ("sending",))
        # Both times have been taken anew, so the hour begins again.
        refused(UPDATE, ("sending",), FINAL)


def test_the_worker_reads_when_a_run_was_told_and_no_other_login_reads_any():
    """And none of them writes one."""
    with task_login(ServiceRole.WORKER, exact=True):
        sql("SELECT created_at,state,state_at FROM stewardship_update_notice")
        refused("SELECT id FROM stewardship_update_notice", (), DENIED)
        refused(INSERT, (RUN, "failed", "sending"), DENIED)
        refused(UPDATE, ("sent",), DENIED)
    for role in (ServiceRole.WEB, ServiceRole.SCHEDULER):
        with task_login(role, exact=True):
            refused("SELECT state FROM stewardship_update_notice", (), DENIED)


# The migration.

(FILE,) = (SCHEMA_FILES / "migrations").glob("*_update_notice.sql")
NUMBER = FILE.name[:4]
FROZEN = FILE.read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
TABLE, GUARD = "stewardship_update_notice", "stewardship_update_notice_guard_v1"


def test_the_file_installs_whole_again():
    """On a database without its objects, as an upgraded site is."""
    with transaction.atomic():
        sql(f"DROP TABLE {TABLE}")
        sql(f"DROP FUNCTION {GUARD}()")
        sql(FROZEN)
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (f"DROP TABLE {TABLE}", "not installed"),
        (f"GRANT SELECT ON {TABLE} TO PUBLIC", "PUBLIC holds"),
        (f"ALTER TABLE {TABLE} DROP CONSTRAINT update_notice_run", "check or the"),
        (f"DROP INDEX {TABLE}_id_77aeb912_like", "check or the index"),
        (f"GRANT EXECUTE ON FUNCTION {GUARD}() TO PUBLIC", "guard is not"),
        (f"ALTER FUNCTION {GUARD}() SECURITY DEFINER", "guard is not"),
        (f"ALTER FUNCTION {GUARD}() SET search_path TO public", "guard is not"),
        (f"ALTER TABLE {TABLE} DISABLE TRIGGER {TABLE}_guard", "trigger was not"),
    ],
)
def test_the_closing_check_refuses(statement, message):
    """It passes on what the file installed, and refuses each other state."""
    with transaction.atomic():
        sql(CHECK)
        sql(statement)
        refused(CHECK, (), f"Migration {NUMBER}.*{message}")
        transaction.set_rollback(True)
