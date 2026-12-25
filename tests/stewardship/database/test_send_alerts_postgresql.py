"""The alerts about mail that nothing sends without a person, on the real
database (#3724, #3734, frozen 0266).

Real delivery and preparation tasks fail, and the general worker's restricted
login judges what is stored, by the real episode trigger. Time passes by moving
the incidents and what was stored before back with triggers briefly disabled,
never by sleeping. The last tests upgrade the objects before the migration and check its
DO block. That SQL renders the kinds as Python does is the fan-out test's.
"""

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.catchup_tasks import admit_catchup
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.campaigns.rehearsals import (
    cleanup_rehearsal,
    invalidate_rehearsal,
)
from parishkit.stewardship.campaigns.runtime_models import ActivationCatchUpDemand
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition
from parishkit.stewardship.campaigns.schedule_production import (
    FamilyScheduleProducer,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import failed_send_health, operational_collection
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.failed_send_health import (
    any_failed,
    observe_failed_sends,
    observe_mail_preparation,
)
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    finish_submission,
)
from parishkit.stewardship.jobs.family_mail_models import FamilyMailPreparation
from parishkit.stewardship.jobs.family_mail_tasks import retry_preparation
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.scheduler import scheduler_session
from parishkit.stewardship.jobs.storage import _status, retry_failed
from parishkit.stewardship.observability import Event
from parishkit.stewardship.reports.report_email_models import ReportEmailPreparation
from parishkit.stewardship.reports.report_email_retry import retry_report

from . import test_send_progress_postgresql as send_progress_tests
from .auth_builders import signed_in, unguarded
from .campaign_builders import campaign_clock, command, complete_empty_catchup
from .earlier_guards import definition_before
from .family_mail_builders import claim
from .plan_work import rows_visited
from .report_builders import (
    DAILY_INSTANT,
    add_digest,
    allocated,
    edit_report,
    execute,
    fail_preparation,
    messages,
    produce,
)
from .response_builders import activate_response_service
from .task_logins import task_login
from .taskrun_builders import act
from .test_catchup_preparation_postgresql import execution_arguments
from .test_delivery_resolution_postgresql import failed_delivery, resolve
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import (
    allocate,
    family_mail,  # noqa: F401
)
from .test_family_send_stop_postgresql import stop
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_collection_postgresql import consume, schedule
from .test_outbox_boundaries_postgresql import control
from .test_policy_postgresql import user
from .test_report_email_send_now_postgresql import request
from .test_send_progress_postgresql import (
    add_noise,
    clone_families,
    clone_preparations,
    clone_rows,
    explain,
    give_up,
    relations,
    scope,
    shadowed,
    source,
)
from .test_stuck_mail_postgresql import end_run
from .test_taskrun_postgresql import expire
from .test_update_alerts_postgresql import installed, notices

pytestmark = pytest.mark.django_db(transaction=True)

PREPARATION, SEND = "mail_preparation_failed", "send_emails_failed"
OPENED, REPEATED, RESOLVED = ((SEND, p) for p in ("opened", "repeated", "resolved"))


def look():
    """One minute's check of both, as the general worker's login."""
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        observe_mail_preparation()
        observe_failed_sends()
    return notices()


def pass_time(**span):
    """Let the time ``span`` pass: move back what happened before it."""
    moves = {
        "stewardship_ops_incident": (
            "first_seen",
            "last_seen",
            "last_notice_at",
            "resolved_at",
        ),
        "stewardship_campaign_transition": ("created_at",),
    }
    with transaction.atomic(), connection.cursor() as cursor:
        for table, columns in moves.items():
            sets = ",".join(f"{column}={column}-%(span)s" for column in columns)
            cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
            cursor.execute(f"UPDATE {table} SET {sets}", {"span": timedelta(**span)})
            cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")


def again(harness, message_id, action="retry_unsent"):
    """An Administrator's Try again now on the email's page."""
    message = OutboxMessage.objects.get(pk=message_id)
    keys = {} if message.family_id else dict(general=None, public=None)
    resolve(harness, user("admin@example.org"), message, action, **keys)


def deliver(harness, message_id):
    """The mail service takes the email from its task's newest run."""
    message = OutboxMessage.objects.get(pk=message_id)
    newest = TaskRun.objects.filter(root_id=message.task_id).latest("retry_sequence")
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(SimpleNamespace(task_id=newest.pk))
        begin_submission(
            message.pk,
            execution.claim,
            private=harness.rings.private if message.family_id else None,
            public_origin="http://localhost:8000",
        )
        accepted = FamilyDeliveryResult(Status.ACCEPTED, 1)
        finish_submission(message.pk, execution.claim, accepted)


def due():
    """When the invitation falls due."""
    return ScheduleDefinition.objects.get(kind="initial").current_revision.due_at


def live(harness):
    """The site in Production, its mail prepared."""
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    return harness


def change_family(**values):
    """Change the Family's stored facts past their guards."""
    sets = ",".join(f"{column}=%s" for column in values)
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE stewardship_family_campaign SET {sets}", list(values.values())
        )


def test_a_failed_go_live_preparation_is_one_alert_until_it_completes(
    family_mail,  # noqa: F811
):
    """Not while it is still tried, once when it has failed for good, again
    after a day, neither told nor ended after Retry, and over once done."""
    with campaign_clock(due()):
        activate_response_service(family_mail)
        demand = ActivationCatchUpDemand.objects.get(completed_at__isnull=True)
        assert look() == []
        root = _status(TaskRun.objects.get(pk=demand.task_root_id))
        lost = expire(act(root, "claim", lease_seconds=1))
        assert look() == []
        given_up = act(lost, "recovery_fail")
        opened = [(PREPARATION, "opened")]
        assert look() == opened and look() == opened
        # A site with no source scope still takes this incident in.
        assert len(schedule()) == 1
        pass_time(hours=25)
        assert look() == look() == [*opened, (PREPARATION, "repeated")]
        with work_transaction():
            retry = retry_failed(
                run_id=given_up.run_id,
                command_id=uuid4(),
                actor_id=uuid4(),
                correlation_id=uuid4(),
                admit=admit_catchup,
            )
        pass_time(hours=25)
        assert len(look()) == 2
        with task_login(ServiceRole.WORKER, exact=True):
            assert execute_hint(
                **(execution_arguments(demand) | {"run_id": retry.run_id})
            )
        assert look()[2:] == [(PREPARATION, "resolved")]
        assert len(look()) == 3
    recovered = OperationalLog.objects.get(event=Event.INCIDENT_RECOVERED)
    assert recovered.context["incident_kind"] == PREPARATION


def test_a_failed_invitation_is_told_daily_until_it_is_settled(
    family_mail,  # noqa: F811
):
    """In Testing too. Trying it again at once, and failing again, sends
    nothing more; it ends 30 minutes after the mail service took the email."""
    with campaign_clock(due()):
        message = prepare(family_mail)
        assert message.mode == "testing" and look() == []
        end_run(message.pk)
        assert look() == look() == [OPENED]
        pass_time(minutes=10)
        # A minute's check costs no notice, but moves the time it was last seen.
        assert look() == [OPENED]
        again(family_mail, message.pk)
        pass_time(minutes=10)
        assert look() == [OPENED]
        end_run(message.pk)
        assert look() == [OPENED]
        pass_time(hours=25)
        assert look() == look() == [OPENED, REPEATED]
        message.refresh_from_db()
        again(family_mail, message.pk)
        deliver(family_mail, message.pk)
        pass_time(minutes=29)
        assert look() == [OPENED, REPEATED]
        pass_time(minutes=1)
        assert look() == look() == [OPENED, REPEATED, RESOLVED]


def test_a_retry_that_takes_longer_ends_the_alert_and_its_failure_opens_one(
    family_mail,  # noqa: F811
):
    """An email held for long after Try again now: told again if it fails."""
    with campaign_clock(due()):
        message = prepare(family_mail)
        end_run(message.pk)
        assert look() == [OPENED]
        again(family_mail, message.pk)
        pass_time(minutes=29)
        assert look() == [OPENED]
        pass_time(minutes=1)
        assert look() == look() == [OPENED, RESOLVED]
        end_run(message.pk)
        assert look() == look() == [OPENED, RESOLVED, OPENED]


@pytest.mark.parametrize("production", [False, True])
def test_an_invitation_that_could_not_be_prepared_alerts_too(
    family_mail,  # noqa: F811
    production,
):
    """No email exists. Retry on its task, once prepared, ends the alert."""
    if production:
        family_mail = live(family_mail)  # noqa: F811
    with campaign_clock(due()):
        ticket = allocate()
        assert look() == []
        give_up(ticket)
        assert not OutboxMessage.objects.filter(purpose="initial").exists()
        assert look() == look() == [OPENED]
        retry_preparation(
            family_mail.service.store,
            user("admin@example.org").pk,
            ticket.pk,
            command_id=uuid4(),
        )
        pass_time(minutes=30)
        assert look() == [OPENED, RESOLVED]


def test_a_report_that_could_not_be_prepared_alerts_too(live_response_service):
    """Retry on its task makes its emails, and the alert ends."""
    harness = live_response_service
    with campaign_clock(DAILY_INSTANT):
        complete_empty_catchup(harness.campaign, uuid4())
        failed = fail_preparation(harness)
        assert not messages().exists()
        assert look() == look() == [OPENED]
        admin = user("admin@example.org").pk
        execute(
            retry_report(
                harness.service.store, admin, failed.run_id, command_id=uuid4()
            )
        )
        assert messages().exists()
        pass_time(minutes=30)
        assert look() == [OPENED, RESOLVED]


def test_a_report_that_a_later_preparation_made_is_not_counted(live_response_service):
    """The scheduler makes a new preparation after one that failed before it
    chose its send. Failed ones count until one completes, and one that fails
    after that counts again."""
    harness = live_response_service

    def failed():
        """The scheduler's next preparation, failed before it chose its send."""
        (status,) = produce()
        act(act(status, "claim"), "permanent_failure")
        row = ReportEmailPreparation.objects.get(task_id=status.run_id)
        assert (row.phase, row.occurrence_id) == ("dates", None)

    with campaign_clock(DAILY_INSTANT):
        add_digest(harness.service.store, harness.campaign)
        complete_empty_catchup(harness.campaign, uuid4())
        failed()
        assert look() == [OPENED]
        failed()
        pass_time(minutes=30)
        assert look() == [OPENED]
        (status,) = produce()
        execute(status)
        assert ReportEmailPreparation.objects.filter(phase="complete").count() == 1
        assert messages().exists()
        pass_time(minutes=30)
        assert look() == look() == [OPENED, RESOLVED]
    with campaign_clock(DAILY_INSTANT + timedelta(days=1)):
        failed()
        assert look() == [OPENED, RESOLVED, OPENED]


@pytest.mark.parametrize("prepared", [True, False])
def test_a_failed_report_counts_until_its_schedule_is_replaced(
    live_response_service, prepared
):
    """A pause doesn't end it; an edit, whose own sends replace it, does."""
    harness = live_response_service
    with campaign_clock(DAILY_INSTANT):
        identifier = add_digest(harness.service.store, harness.campaign)
        if prepared:
            allocated(harness, identifier=identifier)
            end_run(messages().first().pk)
        else:
            complete_empty_catchup(harness.campaign, uuid4())
            (status,) = produce()
            act(act(status, "claim"), "permanent_failure")
        control(harness.campaign, "pause")
        assert look() == [OPENED]
        edit_report(harness.service.store, identifier, subject="Changed")
        pass_time(minutes=30)
        assert look() == [OPENED, RESOLVED]


GONE = {
    "answered": {"effective_submission_id": uuid4()},
    "no address": {"email_deliverable": False},
    "left": dict.fromkeys(
        ("email_deliverable", "email_eligible", "portal_eligible", "active"), False
    ),
}


@pytest.mark.parametrize("prepared", [True, False])
@pytest.mark.parametrize("why", [*GONE, "ended", "stopped"])
def test_an_email_nobody_can_try_again_ends_the_alert_and_opens_none(
    family_mail,  # noqa: F811
    google,
    why,
    prepared,
):
    """Its Family answered or can't be emailed, the campaign ended, or an
    Administrator stopped the send; a pause changes nothing."""
    harness = live(family_mail)
    signed_in()
    harness.campaign.refresh_from_db()
    ends = harness.campaign.active_configuration.ends_at
    with campaign_clock(due()):
        if prepared:
            end_run(prepare(harness).pk)
        else:
            give_up(allocate())
        control(harness.campaign, "pause")
        assert look() == [OPENED]
        if why == "stopped":
            stop(harness.campaign)
        elif why in GONE:
            change_family(**GONE[why])
    with campaign_clock(ends if why == "ended" else due()):
        assert look() == [OPENED]
        pass_time(minutes=30)
        assert look() == look() == [OPENED, RESOLVED]


def test_going_live_ends_testings_alert_and_production_has_its_own(
    family_mail,  # noqa: F811
):
    """Within the 30 minutes too, so a first Production failure is not taken
    for the rehearsal's."""
    with campaign_clock(due()):
        give_up(allocate())
        assert look() == [OPENED]
        live(family_mail)
        assert look() == [OPENED, RESOLVED]
        assert look() == [OPENED, RESOLVED]
        with (
            task_login(ServiceRole.SCHEDULER, exact=True),
            scheduler_session() as guard,
        ):
            FamilyScheduleProducer(uuid4())(guard)
        give_up(FamilyMailPreparation.objects.get(mode="production"))
        assert look() == look() == [OPENED, RESOLVED, OPENED]


def test_going_back_to_testing_ends_productions_alert(response_service):
    """Before the start, when only a report can have failed. Its schedule was
    replaced, as a withdrawal admits no open send; the change of mode then ends
    the alert at once."""
    harness = response_service
    starts = harness.campaign.active_configuration.starts_at
    with campaign_clock(starts - timedelta(days=1)):
        identifier = add_digest(harness.service.store, harness.campaign, weekly=True)
        epoch = invalidate_rehearsal(
            campaign_id=harness.campaign.pk, admit=lambda *args: True
        )
        while cleanup_rehearsal(epoch):
            pass
        command(harness.campaign, uuid4(), Action.ACTIVATE)
        status = request(harness, user("admin@example.org"), uuid4())
        act(act(status, "claim"), "permanent_failure")
        assert look() == look() == [OPENED]
        edit_report(harness.service.store, identifier, subject="Changed")
        assert look() == [OPENED]
        command(harness.campaign, uuid4(), Action.WITHDRAW, reason="Correct setup")
        assert look() == look() == [OPENED, RESOLVED]


@pytest.mark.parametrize("how", ["retryable_failure", "lease_expired"])
def test_an_email_still_tried_by_itself_alerts_nobody(family_mail, how):  # noqa: F811
    """Its task waits to retry, or recovery takes it over."""
    with campaign_clock(due()):
        end_run(prepare(family_mail).pk, how)
        assert look() == []


@pytest.mark.parametrize("status", [Status.PERMANENT, Status.UNKNOWN])
def test_a_refused_or_uncertain_email_alerts_nobody(family_mail, status):  # noqa: F811
    """Each has a place of its own, although its task failed too."""
    with campaign_clock(due()):
        failed_delivery(family_mail, status)
        assert look() == []


def test_held_mail_alerts_nobody_and_a_restore_review_judges_nothing(
    family_mail,  # noqa: F811
):
    """A pause leaves an email waiting with a live task. What failed before it
    was held still waits for a person, but not while a restore is reviewed."""

    def review(value):
        """Set the restore review's flag past its guards."""
        table = "stewardship_system_configuration"
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
            cursor.execute(f"UPDATE {table} SET restore_review_required=%s", [value])
            cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")

    harness = activate_response_service(family_mail)
    complete_empty_catchup(harness.campaign, uuid4())
    with campaign_clock(due()):
        message = prepare(harness)
        control(harness.campaign, "pause")
        assert look() == []
        end_run(message.pk)
        review(True)
        assert look() == []
        review(False)
        assert look() == [OPENED]


def test_the_collector_judges_both_and_names_a_check_that_fails(
    family_mail,  # noqa: F811
    monkeypatch,
):
    """Through the real minute task; a broken check leaves its entry."""
    with campaign_clock(due()):
        end_run(prepare(family_mail).pk)
        monkeypatch.setattr(
            operational_collection, "needs_failed_send_observation", lambda: True
        )

        def broken():
            raise RuntimeError("synthetic")

        monkeypatch.setattr(operational_collection, "observe_mail_preparation", broken)
        key = uuid4()
        monkeypatch.setattr(operational_collection, "_minute_key", lambda now: key)
        (identifier,) = schedule()
        assert consume(identifier)
    # This site has no fresh ParishSoft data, which alerts too.
    assert [each for each in notices() if each[0] in (PREPARATION, SEND)] == [
        (SEND, "opened")
    ]
    entry = OperationalLog.objects.get(event=Event.TASK_FAILED)
    assert (entry.level, entry.context["failure"]) == ("ERROR", "mail_health_check")


def test_a_launch_size_send_is_judged_by_index(
    family_mail,  # noqa: F811
    monkeypatch,
    capsys,
):
    """834 Families beside years of finished mail, in every state that costs:
    nothing failed, all failed, and all failed with nobody left to email."""
    real = source(family_mail)
    family = OutboxMessage.objects.get(pk=real[0]).family_id
    campaign, mode, cycle = scope()
    definition = ScheduleDefinition.objects.get()
    count, label = 834, "pk3734"
    monkeypatch.setattr(send_progress_tests, "CHAINS", ((count, ("queued",)),))
    # The first row is what the noise copies: an email sent long ago.
    rows = [(9999, "succeeded", "delivered", 30, 0, "")]
    rows += [(n, "pending", None, None, 0, "") for n in range(1, count + 1)]
    rows += [(n, "pending", "pending", None, 1, "") for n in range(1, count + 1)]
    values, told = {"campaign": campaign, "mode": mode}, []

    def measure(name, expected):
        """The answer, and a plan that reads each large table by index."""
        cursor.execute("ANALYZE")
        assert any_failed(campaign, mode) is expected
        found = explain(cursor, failed_send_health._ANY_FAILED, values)
        scanned = relations(found["Plan"], "Seq Scan")
        assert not scanned & {
            "stewardship_task_run",
            "stewardship_outbox_message",
            "stewardship_schedule_occurrence",
        }, name
        assert rows_visited(found["Plan"]) < 40000, name
        told.append(f"{name} {found['Execution Time']:.1f} ms")

    with shadowed(), campaign_clock(due()), connection.cursor() as cursor:
        clone_rows(
            rows,
            source=real,
            cycle=cycle,
            definition=definition.pk,
            due_minutes=1,
            label=label,
        )
        clone_preparations(rows, source=real[1], label=label)
        clone_families(family, range(1, count + 1), label=label)
        add_noise(1, 50000)
        measure("nothing failed", False)
        failed = "UPDATE pg_temp.stewardship_task_run SET state='failed' "
        # One Family's preparation, then all of them.
        cursor.execute(failed + "WHERE root_id=md5('pk3734t'||500)::uuid")
        measure("one failed", True)
        cursor.execute(failed + "WHERE state='queued'")
        measure("all failed", True)
        cursor.execute(
            "UPDATE pg_temp.stewardship_family_campaign SET email_deliverable=false"
        )
        measure("all failed, none can be emailed", False)
    with capsys.disabled():
        print("\n#3734 check at 834 Families: " + "; ".join(told))


(FILE,) = (SCHEMA_FILES / "migrations").glob("*_send_alerts.sql")
NUMBER = FILE.name[:4]
FROZEN = FILE.read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index(f"SELECT set_config('stewardship.migration_{NUMBER}_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
CONTENT = "stewardship_ops_content_v2"
KINDS = FROZEN[FROZEN.index("ALTER TABLE public.stewardship_ops_incident DROP") :]
KINDS = KINDS[: KINDS.index("]));") + 4]
OLDER = {
    "kinds": KINDS.replace(
        f", ('{PREPARATION}'::varchar)::text, ('{SEND}'::varchar)::text", ""
    ),
    "content": definition_before(NUMBER, CONTENT),
}
# This file's own body: "~" sorts after the "_" in its name.
OWN = definition_before(f"{NUMBER}~", CONTENT)


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the objects before it, the whole file installs what an empty
    database's migrations did, and an open incident stays as it was."""
    assert OLDER["kinds"] != KINDS
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in (KINDS, OWN):
            cursor.execute(statement)
        fresh = installed(cursor)
        for statement in OLDER.values():
            cursor.execute(statement)
        older = {row[0] for row in installed(cursor)}
        assert len(older - {row[0] for row in fresh}) == 2
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (OLDER["kinds"], "does not admit exactly"),
        (OLDER["content"], "did not replace"),
        (f"ALTER FUNCTION {CONTENT}(uuid,text,uuid) SECURITY DEFINER", "did not"),
        (f"ALTER FUNCTION {CONTENT}(uuid,text,uuid) RESET search_path", "changed"),
        (
            f"REVOKE EXECUTE ON FUNCTION {CONTENT}(uuid,text,uuid) FROM PUBLIC",
            "changed",
        ),
    ],
)
def test_the_closing_check_refuses(statement, message):
    """It passes on the file's own objects, and refuses each other state."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(FROZEN)
        cursor.execute(ACL)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration {NUMBER}.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
