"""Pause and resume mail in Testing (#531 Part 1), on a real Testing draft.

A real setup ready to go live (``ready_cleanup``) gives the current Testing
draft, its Admin and the restricted web login. The page's own functions
pause it: the current campaign's Testing mail is held, mail of the other
routing is not, new Testing mail is held as it is created, and a held
message is never submitted: a real Testing invitation and receipt meet the
pause in mail dispatch and stay unsent until Resume. Each Python
disposition reads the Testing pause, and the outbox state guard refuses to
submit Testing campaign mail and Ministry leader email while paused, but
not the test emails an Administrator sends. Go-live waits for the resume,
in readiness and in the database's Start go-live guard, and the go-live
gate refuses a Testing pause. The Testing resume needs no sender check and
releases every held message (admin-portal specification, "Pause and resume
in Testing"). Frozen file 0210's DO block refuses each definition it
replaces.
"""

# ruff: noqa: F811 -- imported fixtures are injected by pytest name.

import dataclasses
import re
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship import mail_halt_clear
from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts import go_live_commands
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import sign_in_instant
from parishkit.stewardship.campaigns.credential_models import (
    FamilyCampaign,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.runtime import campaign_transaction
from parishkit.stewardship.campaigns.runtime_models import (
    CampaignControlChange,
)
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import (
    read_transaction,
    work_transaction,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    disposition,
    finish_submission,
)
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.outbox_storage import create_message
from parishkit.stewardship.jobs.outbox_validation import (
    DeliveryIdentity,
    substitution_context,
)
from parishkit.stewardship.jobs.receipt_dispatch import receipt_disposition
from parishkit.stewardship.jobs.report_dispatch import report_disposition

from ..test_outbox_validation import rendering
from .campaign_builders import campaign_clock
from .clock_jumps import pause_ahead
from .credential_builders import sealed_for
from .family_mail_builders import claim as dispatch_claim
from .outbox_builders import permit
from .report_builders import add_digest, edit_report, prepare_due
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import task_login, web_login
from .test_bootstrap_postgresql import bootstrapped  # noqa: F401
from .test_configuration_service_postgresql import config_role  # noqa: F401
from .test_family_auth_postgresql import family_service  # noqa: F401
from .test_family_mail_dispatch_postgresql import prepare
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_go_live_cleanup_postgresql import ready_cleanup  # noqa: F401
from .test_outbox_boundaries_postgresql import control as ledger_control
from .test_outbox_postgresql import claim as task_claim
from .test_outbox_postgresql import submit
from .test_receipt_dispatch_postgresql import begin as begin_receipt
from .test_receipt_dispatch_postgresql import receipt
from .test_report_email_preview_postgresql import FIRST_SEND, daily_sent
from .test_setup_staging_postgresql import setup_service  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0210_testing_pause.sql"
)


def message(campaign, *, routing="testing_override", purpose="weekly_digest"):
    """A new unsent campaign message of ``routing``, as its producer writes it."""
    configuration_id = campaign.active_configuration.configuration_id
    return OutboxMessage.objects.get(
        pk=create_message(
            identity=DeliveryIdentity(
                scope_id=campaign.pk,
                campaign_id=campaign.pk,
                semantic_key=uuid4(),
                mode="production" if routing == "production" else "testing",
                routing=routing,
                purpose=purpose,
            ),
            render=rendering(configuration_id=configuration_id),
            actor_id=uuid4(),
            correlation_id=uuid4(),
            command_id=uuid4(),
            admit=lambda *args: True,
        ).message_id
    )


def control(request, service, campaign, action, reason):
    """Preview and confirm ``action`` through the page's own functions."""
    preview = commands.preview_pause if action == "pause" else commands.preview_resume
    with web_login():
        binding, token = preview(request, service, campaign.pk, reason=reason)
        commands.confirm(request, service, campaign.pk, token=token)
    campaign.refresh_from_db()
    return binding


def held(*messages):
    """Whether each message carries a pause hold now."""
    return [
        OutboxMessage.objects.get(pk=item.pk).pause_hold_id is not None
        for item in messages
    ]


def test_a_testing_pause_holds_testing_mail_until_resumed(ready_cleanup):
    """Pause holds the Testing draft's Testing mail, new and old; Resume
    releases everything held with no sender check."""
    request, service, campaign = ready_cleanup
    # A production-routed message of the campaign (the other mode's) is not.
    before = message(campaign)
    live = message(campaign, routing="production")
    with web_login():
        page = commands.page(request, service, campaign.pk)
    assert page["available"] and page["testing"]
    assert page["inventory"]["queued"] >= 1

    binding = control(request, service, campaign, "pause", "Check the rehearsal")
    assert binding["selection"] == {}
    assert campaign.delivery_paused and campaign.pause_reason == "Check the rehearsal"
    # Every unsent Testing message of the campaign is held, the other
    # routing's is not, and new Testing mail is held as it is created.
    after = message(campaign)
    assert held(before, after, live) == [True, True, False]
    with web_login():
        # Clear the halt then says that mail is paused, not that it goes out (#4372).
        with read_transaction():
            assert mail_halt_clear._paused(service.store)
        page = commands.page(request, service, campaign.pk)
    assert page["resume_available"] and page["health"]["ready"]
    assert not page["health"]["required"]
    assert page["family_recovery"] is None and page["digest_recovery"] is None
    assert (
        page["inventory"]["held"]
        == OutboxMessage.objects.filter(
            campaign=campaign, mode="testing", pause_hold__isnull=False
        ).count()
    )

    # The Testing resume binds the plan "testing" and releases every held
    # message, with no test email first.
    binding = control(request, service, campaign, "resume", "Rehearsal checked")
    assert binding["selection"] == {"plan": "testing"}
    assert not campaign.delivery_paused
    with web_login(), read_transaction():
        assert not mail_halt_clear._paused(service.store)
    assert held(before, after, live) == [False, False, False]


def test_go_live_waits_for_a_testing_resume(ready_cleanup, monkeypatch):
    """Readiness lists the pause, and Start go-live is refused in the
    database even when readiness is bypassed; after Resume both pass."""
    request, service, campaign = ready_cleanup
    control(request, service, campaign, "pause", "Check the rehearsal")
    with web_login():
        inputs, verified, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
    assert "testing_mail_paused" in inputs.problems and not token
    real = go_live_commands.collect_inputs

    def unpaused(*args):
        """Readiness as if the pause had not been noticed."""
        found = real(*args)
        return dataclasses.replace(
            found,
            problems=tuple(p for p in found.problems if p != "testing_mail_paused"),
        )

    monkeypatch.setattr(go_live_commands, "collect_inputs", unpaused)
    with web_login():
        inputs, verified, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
        assert not inputs.problems and token, inputs.problems
        with pytest.raises(DatabaseError, match="Testing email to be resumed"):
            go_live_commands.start_cleanup(
                request, service, campaign.pk, preview_token=token, acknowledge=True
            )
    monkeypatch.setattr(go_live_commands, "collect_inputs", real)
    assert not ProductionTransitionRequest.objects.exists()
    control(request, service, campaign, "resume", "Rehearsal checked")
    with web_login():
        inputs, _, token = go_live_commands.verify_preview(
            request, service, campaign.pk
        )
    assert not inputs.problems and token, inputs.problems


def test_a_clock_set_back_stops_neither_resume_nor_pause(ready_cleanup):
    """Each is dated by the clock as it reads, before the one that lies ahead, and
    releases or holds the email as ever (#4453)."""
    request, service, campaign = ready_cleanup
    mail = message(campaign)
    control(request, service, campaign, "pause", "Before the step")
    pause_ahead(campaign)
    ahead = campaign.paused_at

    control(request, service, campaign, "resume", "After the step")
    assert not campaign.delivery_paused and held(mail) == [False]
    assert campaign.resumed_at < ahead == campaign.paused_at

    control(request, service, campaign, "pause", "Again")
    assert campaign.delivery_paused and held(mail) == [True]
    assert campaign.paused_at < ahead and campaign.resumed_at is None
    control(request, service, campaign, "resume", "And again")
    assert not campaign.delivery_paused

    # A resume can lie ahead too.
    pause_ahead(campaign)
    control(request, service, campaign, "pause", "After another step")
    assert campaign.delivery_paused and held(mail) == [True]


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_a_control_is_never_dated_before_the_last_one(family_service, action):
    """While the clock reads right, the order in time is still kept."""
    campaign = family_service.campaign
    ledger_control(campaign, "pause")
    if action == "pause":
        ledger_control(campaign, "resume")
    campaign.refresh_from_db()
    last = campaign.resumed_at or campaign.paused_at
    with (
        pytest.raises(DatabaseError, match="Delivery control time cannot regress"),
        campaign_transaction(campaign.pk, correlation_id=uuid4()),
    ):
        CampaignControlChange.objects.create(
            campaign=campaign,
            request_id=uuid4(),
            action=action,
            expected_version=campaign.version,
            expected_runtime_version=SystemConfiguration.objects.get().version,
            reason="Backdated",
            occurred_at=last - timedelta(microseconds=1),
            actor_id=uuid4(),
            correlation_id=uuid4(),
        )


def test_a_testing_resume_is_refused_without_the_testing_plan(ready_cleanup):
    """The guard admits a Testing resume only with the plan ``testing``."""
    request, service, campaign = ready_cleanup
    control(request, service, campaign, "pause", "Check the rehearsal")
    with web_login():
        binding, _ = commands.preview_resume(
            request, service, campaign.pk, reason="Forged"
        )
    forged = binding | {"selection": {"plan": "before_start", "health": {}}}
    with (
        web_login(),
        pytest.raises(DatabaseError, match="Testing resume requires"),
        campaign_transaction(campaign.pk, correlation_id=uuid4()),
    ):
        commands.DeliveryControlCommand.objects.create(
            id=uuid4(),
            campaign_id=campaign.pk,
            actor_id=request.portal_session.principal_id,
            action="resume",
            preview_at=commands.datetime.fromisoformat(forged["observed"]),
            expires_at=commands.datetime.fromisoformat(forged["expires"]),
            expected_campaign_version=forged["campaign_version"],
            expected_runtime_version=forged["runtime_version"],
            inventory=forged["inventory"],
            selection=forged["selection"],
            reason=forged["reason"],
            control_id=uuid4(),
            session_id=request.portal_session.pk,
            authenticated_at=sign_in_instant(request),
            correlation_id=uuid4(),
        )
    campaign.refresh_from_db()
    assert campaign.delivery_paused


def unsent_message(service, purpose):
    """One unsent Testing message of ``purpose``, written by its storage owner.

    A chosen-Family test carries its Family's code and link, sealed
    as preparation seals it. Returns the storage status. (A Testing
    Ministry leader email needs its recipient receipt, so its guard is
    tested with a real one in test_leader_emails_postgresql.)
    """
    campaign = service.campaign
    values = dict(
        scope_id=campaign.pk,
        campaign_id=campaign.pk,
        semantic_key=uuid4(),
        mode="testing",
        routing="testing_override",
        purpose=purpose,
    )
    if purpose == "family_test":
        values |= dict(
            family_id=FamilyCampaign.objects.get().pk,
            credential_namespace="production",
            rehearsal_epoch_id=RehearsalEpoch.objects.get().pk,
        )
    identity = DeliveryIdentity(**values)
    render = rendering(configuration_id=campaign.active_configuration.configuration_id)
    sealed = None
    if purpose == "family_test":
        sealed = sealed_for(
            campaign,
            service.rings.public.encrypt(
                b"synthetic-token", context=substitution_context(identity, render)
            ),
        )
    return create_message(
        identity=identity,
        render=render,
        sealed=sealed,
        actor_id=uuid4(),
        correlation_id=uuid4(),
        command_id=uuid4(),
        admit=permit,
    )


def test_the_outbox_guard_refuses_unheld_testing_mail_while_paused(family_service):
    """Testing campaign mail written unheld just as the pause began is
    refused at submission ("Testing delivery is paused"); the test emails
    an Administrator sends (a
    chosen-Family test, a report email test) still go; after Resume the
    refused ones go too."""
    campaign = family_service.campaign
    refused = ("weekly_digest",)
    sent = ("family_test", "admin_report_test")
    statuses = {
        purpose: unsent_message(family_service, purpose) for purpose in refused + sent
    }
    tasks = {purpose: task_claim(status) for purpose, status in statuses.items()}
    # The pause ledger alone, as a pause racing a producer leaves it: no
    # message carries a hold, so the guard, not the hold, refuses.
    ledger_control(campaign, "pause")
    campaign.refresh_from_db()
    assert campaign.delivery_paused
    assert not OutboxMessage.objects.filter(pause_hold__isnull=False).exists()
    for purpose in refused:
        with pytest.raises(IntegrityError, match="Testing delivery is paused"):
            submit(statuses[purpose], task=tasks[purpose])
    for purpose in sent:
        assert submit(statuses[purpose], task=tasks[purpose]).attempt == 1
    ledger_control(campaign, "resume")
    for purpose in refused:
        assert submit(statuses[purpose], task=tasks[purpose]).attempt == 1


def test_the_go_live_gate_refuses_a_testing_pause(family_service):
    """Once go-live has started (its gate is set), the campaign control
    refuses a Testing pause; without the gate the same pause is admitted."""
    campaign = family_service.campaign

    def gate(on):
        """Set the go-live gate as the schema owner, as go-live's start does."""
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE stewardship_campaign_credentials SET go_live_gate=%s,"
                " version=version+1 WHERE campaign_id=%s",
                [on, campaign.pk],
            )

    gate(True)
    with pytest.raises(DatabaseError, match="Campaign control has stale or blocked"):
        ledger_control(campaign, "pause")
    campaign.refresh_from_db()
    assert not campaign.delivery_paused
    gate(False)
    ledger_control(campaign, "pause")
    campaign.refresh_from_db()
    assert campaign.delivery_paused


def test_a_held_testing_invitation_is_never_submitted(family_mail):
    """A real Testing invitation meets the pause: the dispositions read it,
    mail dispatch holds the message without an attempt, and only Resume lets
    it go. The leader email checks have their own test."""
    harness = family_mail
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        assert message.mode == "testing" and message.pause_hold_id is None
        # The pause ledger alone: dispatch, not the page's effect, holds it.
        ledger_control(harness.campaign, "pause")
        with work_transaction():
            assert disposition(message) == "delivery_paused"
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = dispatch_claim(message)
            assert (
                begin_submission(
                    message.pk,
                    execution.claim,
                    private=harness.rings.private,
                    public_origin="http://localhost:8000",
                )
                is None
            )
        message.refresh_from_db()
        assert (message.state, message.attempt) == ("pending", 0)
        assert message.pause_hold_id is not None
        ledger_control(harness.campaign, "resume")
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            assert (
                begin_submission(
                    message.pk,
                    execution.claim,
                    private=harness.rings.private,
                    public_origin="http://localhost:8000",
                )
                is not None
            )
            finish_submission(
                message.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
            )
    message.refresh_from_db()
    assert message.state == "delivered" and message.pause_hold_id is None


def test_a_held_testing_receipt_is_never_submitted(response_service):
    """A Testing receipt written while paused is held as it is created; its
    disposition reads the pause, mail dispatch leaves it unsent, and Resume
    lets it go."""
    harness = response_service
    ledger_control(harness.campaign, "pause")
    message = receipt(harness)
    assert message.mode == "testing" and message.pause_hold_id is not None
    with work_transaction():
        assert receipt_disposition(message) == "delivery_paused"
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = dispatch_claim(message)
        assert begin_receipt(message, execution) is None
    message.refresh_from_db()
    assert (message.state, message.attempt) == ("pending", 0)
    ledger_control(harness.campaign, "resume")
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        assert begin_receipt(message, execution) is not None
        finish_submission(
            message.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
        )
    message.refresh_from_db()
    assert message.pause_hold_id is None and message.state == "delivered"


def test_a_testing_report_email_reads_the_pause(family_mail):
    """A Testing report email prepared while paused (preparation goes on in
    Testing) is held as it is created, and its disposition reads the pause."""
    ledger_control(family_mail.campaign, "pause")
    daily_sent(family_mail)
    message = OutboxMessage.objects.get(purpose="admin_report")
    assert message.mode == "testing" and message.pause_hold_id is not None
    with campaign_clock(FIRST_SEND), work_transaction():
        assert report_disposition(message) == "delivery_paused"


def test_a_testing_resume_leaves_a_paused_report_to_its_own_resume(ready_cleanup):
    """Testing's Resume has no recovery plan, so it counts and creates nothing
    of a report, paused or not; a paused report's owed send still waits for its
    own Resume, and is then made once (#3783)."""
    request, service, campaign = ready_cleanup
    now = campaign.active_configuration.starts_at + timedelta(days=2, hours=12)
    began = {"start": (now - timedelta(hours=1)).isoformat(), "end": None}
    with campaign_clock(now):
        identifier = add_digest(service.store, campaign)
        edit_report(service.store, identifier, paused_ranges=[began])
        control(request, service, campaign, "pause", "Check the rehearsal")
        with web_login():
            assert commands.digest_recovery_impact(campaign.pk)["selected"] == 0
        binding = control(request, service, campaign, "resume", "Rehearsal checked")
        assert binding["selection"] == {"plan": "testing"}
        made = ScheduleOccurrence.objects.filter(definition_id=identifier)
        assert prepare_due() == [] and not made.exists()
        ended = began | {"end": now.isoformat()}
        edit_report(service.store, identifier, paused_ranges=[ended])
        assert len(prepare_due()) == 1 and prepare_due() == []
        assert set(made.values_list("mode", flat=True)) == {"testing"}


def statement(text, name):
    """``name``'s whole CREATE statement in ``text`` (the last one), or None."""
    found = list(
        re.finditer(
            rf"^CREATE (OR REPLACE )?FUNCTION public\.{name}\(", text, re.MULTILINE
        )
    )
    if not found:
        return None
    start = found[-1].start()
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    end = text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1
    return text[start:end].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def earlier(name):
    """``name``'s latest statement in a frozen file before 0210, or None."""
    latest = None
    for path in sorted(FROZEN.parent.glob("*.sql")):
        if path.name < FROZEN.name:
            latest = statement(path.read_text(encoding="utf-8"), name) or latest
    return latest


# The two replaced functions no frozen file defined before 0210: their
# earlier bodies are the baseline's, which now carries 0210's. Each is
# 0210's statement with these changes undone (the old text is the
# baseline's before #531).
UNDONE = {
    "stewardship_control_guard_v1": [
        (
            re.escape("OR NEW.actor_id IS NULL OR r.restore_review_required"),
            "OR NEW.actor_id IS NULL OR r.mode<>'production'"
            " OR r.restore_review_required",
        ),
        (
            r"\n {7}-- Production's scheduled.*?\('pause','resume'\)\)\)\n {7}OR",
            "\n       OR c.state NOT IN ('scheduled','active','closed') OR",
        ),
    ],
    "stewardship_go_live_admin_v1": [
        (re.escape("OPERATOR(pg_catalog.@>)"), "@>"),
    ],
}
# 0210's own additions, each removed alone: the block refuses any one missing.
GO_LIVE_GATE = re.compile(
    r"    -- Nor once go-live has started.*?\n    END IF;\n", re.DOTALL
)
TESTING_PAUSED_START = re.compile(
    r"        -- Start go-live waits for Testing email.*?\n        END IF;\n",
    re.DOTALL,
)
DEFINERS = {
    "stewardship_delivery_control_guard_v1",
    "stewardship_delivery_control_effect_v1",
    "stewardship_delivery_new_hold_v1",
}


def old_definitions(text):
    """Each earlier definition 0210 replaces, as statements to install.

    A function keeps 0210's rights and search_path, so only its body
    differs; the view is 0161's, and the hold shape check the baseline's,
    with the production routing.
    """
    names = re.findall(r"^CREATE OR REPLACE FUNCTION public\.(\w+)\(", text, re.M)
    assert len(names) == 6
    found = []
    for name in names:
        new = statement(text, name)
        old = earlier(name)
        if old is None:
            old = new
            for before, after in UNDONE[name]:
                old, count = re.subn(before, after, old, count=1, flags=re.DOTALL)
                assert count == 1, name
            undo = (
                GO_LIVE_GATE
                if name == "stewardship_control_guard_v1"
                else TESTING_PAUSED_START
            )
            assert undo.search(old), name
            # 0210 without only its newest addition, then the earlier body.
            found.append(undo.sub("", new, count=1))
            old = undo.sub("", old, count=1)
        assert old != new, name
        rights = "SECURITY DEFINER" if name in DEFINERS else "SECURITY INVOKER"
        path = "SET search_path TO pg_catalog, public, pg_temp"
        found.append(
            f"{old}\nALTER FUNCTION public.{name}() {rights};"
            f"\nALTER FUNCTION public.{name}() {path};"
        )
    view = re.search(
        r"^CREATE OR REPLACE VIEW public\.stewardship_delivery_control_inventory"
        r" AS.*?FROM scope;$",
        (FROZEN.parent / "0161_report_conversion.sql").read_text(encoding="utf-8"),
        re.MULTILINE | re.DOTALL,
    )[0]
    assert "routing='production'" in view
    shape = re.search(
        r"^ALTER TABLE public\.stewardship_outbox_message\n.*?;$",
        text,
        re.MULTILINE | re.DOTALL,
    )[0]
    routed = shape.replace(
        "(pause_version IS NOT NULL) AND",
        "(pause_version IS NOT NULL) AND ((routing)::text = 'production'::text) AND",
    )
    assert routed != shape
    return found + [view, routed]


def test_0210s_do_block_passes_installed_and_refuses_each_old_definition():
    """0210's closing block passes as installed and refuses each earlier
    function body (and 0210's without its go-live gate or its paused-start
    refusal), the earlier inventory view and the earlier hold shape check.

    Each refusal runs in a transaction that rolls back, so the installed
    definitions stay.
    """
    text = FROZEN.read_text(encoding="utf-8")
    block = text[text.index("DO $check$") :]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(block)
    olds = old_definitions(text)
    assert len(olds) == 10
    for old in olds:
        with (
            pytest.raises(DatabaseError, match="Migration 0210"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(old)
            cursor.execute(block)
