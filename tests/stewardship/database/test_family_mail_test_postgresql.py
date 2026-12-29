"""Chosen-Family Testing sends: real Admin intake, worker preparation and MAIL."""

import re
from datetime import date, timedelta
from html import unescape
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.core import signing
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import F
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse

from parishkit.stewardship.accounts import campaign_family_test as intake
from parishkit.stewardship.accounts.campaign_wizard import TEST_CHANGED
from parishkit.stewardship.accounts.content_models import ContentVersion
from parishkit.stewardship.accounts.go_live_views import code_emails_sent
from parishkit.stewardship.accounts.key_files import file_fingerprint
from parishkit.stewardship.accounts.models import PortalUser
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.cleanup_catalog import (
    CleanupCategory,
    inventory_queries,
)
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
)
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleFulfillment,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.dispatch import claim_hint
from parishkit.stewardship.jobs.family_mail_content import (
    CODE_PLACEHOLDER,
    open_family_credentials,
)
from parishkit.stewardship.jobs.family_mail_dispatch import (
    begin_submission,
    finish_submission,
)
from parishkit.stewardship.jobs.family_mail_dispatch_recovery import (
    cancel_abandoned_family_test,
)
from parishkit.stewardship.jobs.family_mail_models import FamilyMailTest
from parishkit.stewardship.jobs.family_mail_test_tasks import (
    TASK_TYPE,
    family_test_handler,
    recover_pending,
)
from parishkit.stewardship.jobs.lifetime import maintain_execution
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.outbox_storage import _status as delivery_status
from parishkit.stewardship.jobs.outbox_validation import (
    RenderInput,
    SealedSubstitutions,
)
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import _status

from ..content_factory import content
from . import campaign_builders
from .auth_builders import signed_in, unguarded
from .campaign_builders import campaign_clock, change
from .credential_builders import family_link
from .family_mail_builders import claim
from .response_builders import login
from .role_grants import web_login
from .task_logins import task_login
from .taskrun_builders import act
from .test_campaign_setup_review_postgresql import keep
from .test_outbox_postgresql import claim as claim_task
from .test_setup_views_postgresql import post

pytestmark = pytest.mark.django_db(transaction=True)
KEY = b"synthetic-installed-workspace-credential"
ORIGIN = "https://parish.example.org"
# What a cancelled test says on both test pages, whatever cancelled it (#4186).
CANCELLED = (
    "It wasn't sent: something changed first, such as settings, a user or the "
    "Family, or its email couldn't be prepared. Send a new test."
)


@pytest.fixture
def family_test(request, monkeypatch, google):
    """Source-backed Families, an applied invitation template and public mail identity.

    The root configuration publishes the sender and the Workspace fingerprint;
    no provider credential is mounted anywhere in these tests.
    """
    original = campaign_builders.configuration_document

    def document():
        value = original()
        value["sections"]["integrations"] += [
            {
                "id": str(uuid4()),
                "values": {
                    "kind": "google_workspace",
                    "settings": {"delegated_email": "sender@example.org"},
                    "credential_fingerprint": file_fingerprint(KEY),
                },
            },
            {
                "id": str(uuid4()),
                "values": {
                    "kind": "email",
                    "settings": {
                        "sender": "sender@example.org",
                        "reply_to": "reply@example.org",
                    },
                    "credential_fingerprint": None,
                },
            },
        ]
        return value

    monkeypatch.setattr(campaign_builders, "configuration_document", document)
    harness = request.getfixturevalue("response_service")
    definition = ScheduleDefinition.objects.get()
    template = content(
        str(harness.campaign.pk),
        kind="email",
        slot="initial",
        html="<p>Hello {{ family_name }}: {{ family_code }} {{ family_url }}</p>",
        text="Hello {{ family_name }}: {{ family_code }} {{ family_url }}",
    )
    assert (
        change(
            harness.service.store,
            harness.service.store.active(),
            uuid4(),
            [
                {"operation": "add", "section": "content", **template},
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(definition.pk),
                    "values": {
                        "template_version": template["id"],
                        "subject": template["values"]["subject"],
                    },
                },
            ],
        ).state
        == "applied"
    )
    browser, response = signed_in()
    assert response.status_code == 302
    path = reverse("admin:campaign_mail", args=[template["id"]])
    families = reverse("admin:campaign_mail_families", args=[template["id"]])
    return harness, browser, families, path


def review(browser, path, duids):
    """Submit DUIDs for review; the response carries the signed review token."""
    with web_login():
        page = post(
            browser,
            path,
            {"action": "preview", "families": "\n".join(str(duid) for duid in duids)},
        )
    assert page.status_code == 200, page.content
    return page


def request_tickets(browser, path, duids):
    """Review then confirm through real HTTP, CSRF, session and Web SQL identity."""
    page = review(browser, path, duids)
    token = page.context["confirm"]["preview"].value()
    with web_login():
        response = post(browser, path, {"action": "confirm", "preview": token})
    assert response.status_code == 302, response.content
    return list(FamilyMailTest.objects.order_by("created_at", "sequence")), token


def prepare_tests(harness):
    """Run the real general worker for every queued ticket; no provider is touched."""
    owner = family_test_handler(
        general=harness.rings.general,
        public=harness.rings.public,
        public_origin=ORIGIN,
    )
    for ticket in FamilyMailTest.objects.filter(state="queued").order_by("sequence"):
        with task_login(ServiceRole.WORKER, exact=True):
            execution = claim_hint(
                ticket.task_id,
                queue=WorkQueue.GENERAL,
                worker_id=uuid4(),
                handlers={TASK_TYPE: owner},
            )
            with maintain_execution(execution):
                owner.execute(execution)
    return list(
        OutboxMessage.objects.filter(purpose="family_test")
        .select_related("render")
        .order_by("created_at")
    )


def deliver(harness, message, status=Status.ACCEPTED, *, origin=ORIGIN, **refused):
    """Submit through the restricted MAIL role with a synthetic provider outcome.

    ``refused`` is what the outcome says of the one Testing recipient.
    """
    from parishkit.stewardship.campaigns.credential_keys import (
        initialize_key_inventories,
    )

    initialize_key_inventories(harness.rings.private)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        prepared = begin_submission(
            message.pk,
            execution.claim,
            private=harness.rings.private,
            public_origin=origin,
        )
        if prepared is None:
            message.refresh_from_db()
            return None
        mail, *_ = prepared
        finish_submission(
            message.pk,
            execution.claim,
            FamilyDeliveryResult(status, len(mail.recipients), **refused),
        )
    message.refresh_from_db()
    return mail


def send_family_test(login, service, campaign_id, rings):
    """Request, prepare and deliver the invitation of one Family that can be tried,
    for a login that has no page open. Returns the delivered message."""
    template = ContentVersion.objects.get(
        slot="initial", configuration_id=service.store.active().version_id
    )
    family = (
        FamilyCampaign.objects.filter(
            campaign_id=campaign_id, portal_eligible=True, email_deliverable=True
        )
        .order_by("family_duid")
        .first()
    )
    with web_login():
        preview = intake.prepare(
            login, service, campaign_id, template.record_id, (family.family_duid,)
        )
        intake.request_tests(
            login,
            service,
            campaign_id,
            template.record_id,
            preview_token=signing.dumps(preview.binding(), salt=intake.SALT),
        )
    harness = SimpleNamespace(rings=rings)
    message = prepare_tests(harness)[-1]
    deliver(harness, message)
    assert message.state == "delivered"
    return message


def age_session(delta):
    """Move the single Admin session's Google sign-in back or forward in time.

    ``authenticated_at`` is immutable to every runtime login, so this is a
    disposable schema-owner fixture edit with the row's guards suspended only
    for this statement; every application check afterwards runs fully guarded.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("ALTER TABLE stewardship_portal_session DISABLE TRIGGER USER")
        cursor.execute(
            "UPDATE stewardship_portal_session "
            "SET authenticated_at=authenticated_at-%s",
            [delta],
        )
        cursor.execute("ALTER TABLE stewardship_portal_session ENABLE TRIGGER USER")


def code_of(harness, message):
    """Open the sealed reference with the private key MAIL would use."""
    retained = message.render
    render = RenderInput(
        **{
            field: getattr(retained, field)
            for field in RenderInput.__dataclass_fields__
        }
    )
    return open_family_credentials(
        identity=delivery_status(message).identity,
        render=render,
        sealed=SealedSubstitutions(
            message.sealed_substitutions,
            message.token_generation_id,
            message.credential_epoch_id,
        ),
        private=harness.rings.private,
    ).code


def test_chosen_family_gets_its_own_code_and_only_the_testing_recipient(family_test):
    """Intake, preparation and dispatch reuse the Family's existing Testing credential.

    The message is bound to the ticket, so it neither creates nor satisfies the
    Family's scheduled invitation, which planning still allocates afterwards.
    """
    harness, browser, path, sample = family_test
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    with web_login():
        page = browser.get(sample)
        assert page.status_code == 200 and page.context["families_url"] == path
        page = browser.get(path)
        assert page.status_code == 200 and page.context["epoch_ready"]
    tickets, token = request_tickets(browser, path, [1])
    assert len(tickets) == 1 and tickets[0].state == "queued"
    assert tickets[0].family_id == family.pk and tickets[0].outbox_id is None
    assert TaskRun.objects.get(pk=tickets[0].task_id).task_type == TASK_TYPE
    with web_login():
        # Replaying the same review returns the original tickets, no second task.
        assert (
            post(
                browser,
                path,
                {"action": "confirm", "preview": token},
            ).status_code
            == 302
        )
    assert FamilyMailTest.objects.count() == 1
    occurrences = ScheduleOccurrence.objects.count()
    (message,) = prepare_tests(harness)
    ticket = FamilyMailTest.objects.get()
    assert ticket.state == "prepared" and ticket.family_id is None
    assert ticket.outbox_id == message.pk and message.semantic_key == ticket.pk
    assert TaskRun.objects.get(pk=ticket.task_id).state == "succeeded"
    assert message.family_id == family.pk and message.state == "pending"
    assert message.render.routed_recipients == ["test@example.org"]
    assert message.render.intended_recipients == ["valid@example.org"]
    assert message.render.subject.startswith("[TEST] ")
    assert CODE_PLACEHOLDER in message.render.html
    assert harness.code not in message.render.html
    assert code_of(harness, message) == harness.code
    link = family_link(harness.rings, family)
    assert ScheduleOccurrence.objects.count() == occurrences
    mail = deliver(harness, message)
    assert mail.recipients == ("test@example.org",)
    assert harness.code in mail.text and "/access/" + link in mail.text
    assert message.state == "delivered" and message.sealed_substitutions is None
    assert ScheduleOccurrence.objects.count() == occurrences
    assert not ScheduleFulfillment.objects.exists()
    with web_login():
        page = browser.get(path)
    assert page.status_code == 200
    (item,) = page.context["items"]
    assert item["duid"] == 1 and item["message_state"] == "delivered"
    # The real scheduled invitation is still due and still allocated later.
    from .test_family_mail_preparation_postgresql import allocate

    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        allocate()
    assert ScheduleOccurrence.objects.filter(
        target=f"family:{family.pk}", state="pending"
    ).exists()


def test_family_test_pages_show_their_email_trail_and_steps(family_test):
    """The sample and Family pages sit under the email's editor (#196).

    The Family page shows Choose and send, then Open and try once a send is
    made (#3227 D10): a check is part of choosing, with no Review step.
    """
    harness, browser, path, sample = family_test
    template = resolve(sample).kwargs["revision_id"]
    editor = reverse("admin:content_revision", args=["email", "initial", template])
    with web_login():
        page = browser.get(sample)
    body = page.content.decode()
    assert f'<li><a href="{editor}">Initial invitation</a></li>' in body
    assert '<span aria-current="page">Preview and test email</span>' in body

    def current(page):
        """The label of the step the page marks current."""
        steps = page.context["admin_chrome"]["flow_steps"]
        return [step["label"] for step in steps if step["state"] == "current"]

    with web_login():
        page = browser.get(path)
    body = page.content.decode()
    assert f'<li><a href="{sample}">Preview and test email</a></li>' in body
    assert f'<li><a href="{editor}">Initial invitation</a></li>' in body
    assert current(page) == ["Choose and send"]

    def chosen(page):
        """The DUIDs of the Chosen Families table's rows."""
        return [row["duid"] for row in page.context["families"]]

    assert chosen(page) == []
    assert current(review(browser, path, [1])) == ["Choose and send"]
    # A reload draws the Families last checked (UI-R-012).
    with web_login():
        page = browser.get(path)
    assert current(page) == ["Choose and send"] and chosen(page) == [1]
    request_tickets(browser, path, [1])
    with web_login():
        page = browser.get(path)
    # The sent list is not kept for the next Choose and send.
    assert current(page) == ["Open and try"] and chosen(page) == []
    # Try more Families (an empty check) returns to Choose and send, with
    # nothing chosen, also on a reload.
    assert current(review(browser, path, [])) == ["Choose and send"]
    with web_login():
        page = browser.get(path)
    assert current(page) == ["Choose and send"] and chosen(page) == []


def test_the_family_page_names_a_later_copy_by_its_number(family_test):
    """The page names its email as Pages and emails does (#3421): the later of
    two invitations with one subject reads "(copy 2)", not its bare subject."""
    harness, browser, path, _sample = family_test
    store = harness.service.store
    first = resolve(path).kwargs["revision_id"]
    row = next(
        row
        for row in store.active().document()["sections"]["content"]
        if row["id"] == str(first)
    )
    later = content(
        str(harness.campaign.pk),
        kind="email",
        slot="initial",
        subject=row["values"]["subject"],
    )
    patch = [
        {"operation": "add", "section": "content", **later},
        {
            "operation": "update",
            "section": "schedules",
            "id": str(ScheduleDefinition.objects.get().pk),
            "values": {"template_version": later["id"]},
        },
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    with web_login():
        page = browser.get(reverse("admin:campaign_mail_families", args=[later["id"]]))
    assert page.status_code == 200
    name = f"{row['values']['subject']} (copy 2)"
    assert page.context["email_name"] == name
    assert f"— {name}</" in unescape(page.content.decode())


def replace_invitation(harness):
    """Delete the invitation schedule and add the same one again.

    The deleted definition's row stays, with no current revision, and sorts
    before the new one's id.
    """
    store = harness.service.store
    (row,) = store.active().document()["sections"]["schedules"]
    last = "ffffffff-ffff-4fff-bfff-ffffffffffff"
    for operation in (
        {"operation": "remove", "section": "schedules", "id": row["id"]},
        {"operation": "add", "section": "schedules", **row, "id": last},
    ):
        applied = change(store, store.active(), uuid4(), [operation])
        assert applied.state == "applied"
    first, second = ScheduleDefinition.objects.order_by("pk")
    assert first.current_revision is None and str(second.pk) == last


def test_a_deleted_invitation_schedule_does_not_hide_the_send(family_test):
    """The link to the chosen-Family send follows the schedule in use."""
    harness, _, path, _ = family_test
    replace_invitation(harness)
    runtime = SystemConfiguration.objects.get()
    assert intake.chosen_family_test_url(runtime, harness.campaign) == path


def test_the_worker_sends_the_code_that_signs_in_until_the_campaigns_end(
    family_test,
):
    """Without an epoch the form refuses; with one the worker sends the real code."""
    from parishkit.stewardship.campaigns.rehearsals import (
        cleanup_rehearsal,
        invalidate_rehearsal,
        release_rehearsal_gate,
    )
    from parishkit.stewardship.jobs.family_mail_epochs import (
        ensure_preparation_epoch,
    )
    from parishkit.stewardship.jobs.scheduler import scheduler_session

    harness, browser, path, _ = family_test
    campaign = harness.campaign
    previous = invalidate_rehearsal(campaign_id=campaign.pk, admit=lambda _: True)
    while cleanup_rehearsal(previous):
        pass
    release_rehearsal_gate(campaign_id=campaign.pk, admit=lambda _: True)
    page = review(browser, path, [1])
    assert not page.context["epoch_ready"] and page.context["confirm"] is None
    assert not FamilyMailTest.objects.exists()
    starts_at = campaign.active_configuration.starts_at
    with (
        campaign_clock(starts_at),
        task_login(ServiceRole.SCHEDULER, exact=True),
        scheduler_session() as guard,
    ):
        ensure_preparation_epoch(guard, campaign.pk, uuid4())
    epoch_id = CampaignCredentialState.objects.get(campaign=campaign).rehearsal_epoch_id
    assert epoch_id is not None and epoch_id != previous
    (ticket,), _ = request_tickets(browser, path, [1])
    assert ticket.rehearsal_epoch_id == epoch_id
    (message,) = prepare_tests(harness)
    assert message.rehearsal_epoch_id == epoch_id
    assert message.credential_namespace == "production"
    # The Family's one code: the same in every rehearsal.
    code = code_of(harness, message)
    assert code == harness.code
    # From the end the portal offers no sign-in at all; the code is not a
    # bypass. Before it the same code opens a Testing session, before the
    # start too (#3143, test_testing_before_start_postgresql.py).
    from django.test import Client

    from parishkit.stewardship.campaigns.credential_models import FamilySession

    client = Client(enforce_csrf_checks=True)
    with campaign_clock(starts_at):
        assert client.get("/").status_code == 200
    csrf = client.cookies["pk_family_csrf"].value
    with campaign_clock(campaign.active_configuration.ends_at):
        # The portal itself is closed, and a code posted anyway is refused.
        client.get("/")
        assert (
            "pk_family_csrf" not in client.cookies
            or client.cookies["pk_family_csrf"].value == csrf
        )
        response = client.post("/", {"code": code, "csrfmiddlewaretoken": csrf})
        assert response.status_code != 302
        assert not FamilySession.objects.filter(rehearsal_epoch_id=epoch_id).exists()
    with campaign_clock(starts_at):
        _, response = login(code)
        assert response.status_code == 302
    assert FamilySession.objects.filter(rehearsal_epoch_id=epoch_id).exists()


def test_intake_refuses_production_ineligible_families_and_a_forged_sign_in(
    family_test, monkeypatch
):
    """Web preparation and the SQL ticket guard refuse independently."""
    harness, browser, path, sample = family_test
    page = review(browser, path, [1, 2, 999])
    labels = {
        row["duid"]: (row["eligible"], str(row["label"]))
        for row in page.context["families"]
    }
    assert labels[1][0] and not labels[2][0] and not labels[999][0]
    assert labels[999][1] == "not part of this campaign"
    assert labels[1][1] == "Ready"
    # Add a Family's answer gives the same reasons, so a Family that can't
    # be tried is never offered Add (#3227 D8); Web may read them.
    with task_login(ServiceRole.WEB, exact=True), transaction.atomic():
        reasons = intake.pick_reasons(harness.campaign.pk, [1, 2, 999])
    assert reasons[1] is None
    assert str(reasons[2]) == labels[2][1] and str(reasons[999]) == labels[999][1]
    assert page.context["confirm"] is not None and not page.context["sendable"]
    token = page.context["confirm"]["preview"].value()
    with web_login():
        response = post(browser, path, {"action": "confirm", "preview": token})
        assert response.status_code == 409
    # The retired acknowledgement checkbox (#3227) is now an unexpected
    # field, so a post that still carries it records nothing either.
    page = review(browser, path, [1])
    token = page.context["confirm"]["preview"].value()
    with web_login():
        stray = dict(action="confirm", preview=token, acknowledge="on")
        assert post(browser, path, stray).status_code == 400
    assert not FamilyMailTest.objects.exists()
    # A forged sign-in timestamp is refused by SQL against the actual
    # session record. (A sign-in of any age is admitted, #1547.)
    with monkeypatch.context() as patch:
        patch.setattr(
            intake,
            "sign_in_instant",
            lambda request: (
                request.portal_session.authenticated_at - timedelta(minutes=1)
            ),
        )
        with web_login():
            response = post(
                browser,
                path,
                {"action": "confirm", "preview": token},
            )
        assert response.status_code == 503, response.content
    assert not FamilyMailTest.objects.exists()
    assert not TaskRun.objects.filter(task_type=TASK_TYPE).exists()
    # Production offers no chosen-Family test at all.
    from .response_builders import activate_response_service

    activate_response_service(harness)
    with web_login():
        assert browser.get(path).status_code == 403
        page = browser.get(sample)
    # An unpaused Production campaign has no fictional sample either, so the
    # page is refused, saying why rather than asking for a reload (#923), and
    # offers no chosen-Family link anywhere.
    assert page.status_code == 404 and b"/families" not in page.content
    assert page.json()["refusal"]["link"]["url"] == reverse("admin:delivery_control")


def test_at_most_ten_tests_may_be_in_progress_per_campaign(family_test, monkeypatch):
    """The allowance counts queued tickets and unsettled messages together."""
    harness, browser, path, _ = family_test
    for _ in range(10):
        request_tickets(browser, path, [1])
    assert FamilyMailTest.objects.filter(state="queued").count() == 10
    page = review(browser, path, [1])
    assert page.context["available"] == 0 and not page.context["sendable"]
    token = page.context["confirm"]["preview"].value()
    with web_login():
        response = post(browser, path, {"action": "confirm", "preview": token})
    assert response.status_code == 409
    # Even if web miscounted, the SQL guard holds the line and rolls back the task.
    monkeypatch.setattr(intake, "FAMILY_TEST_LIMIT", 11)
    tasks = TaskRun.objects.filter(task_type=TASK_TYPE).count()
    with web_login():
        response = post(browser, path, {"action": "confirm", "preview": token})
    assert response.status_code == 503
    assert FamilyMailTest.objects.count() == 10
    assert TaskRun.objects.filter(task_type=TASK_TYPE).count() == tasks


def test_a_test_that_failed_before_it_was_sent_says_so(family_test):
    """A test whose delivery task, or whose preparation, failed for good reads
    Failed and says to send a new one (#3741), never Still sending."""
    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    request_tickets(browser, path, [1])
    unmade = FamilyMailTest.objects.get(state="queued")

    def shown():
        """Each test's status word and help key, by its ticket."""
        page = review(browser, path, [])
        return {
            item["id"]: (str(item["label"]), item["help"])
            for item in page.context["items"]
        }

    made = FamilyMailTest.objects.get(outbox_id=message.pk).pk
    sending = ("Still sending", "sending")
    assert shown() == {made: sending, unmade.pk: sending}
    for task_id in (message.task_id, unmade.task_id):
        act(claim_task(SimpleNamespace(task_id=task_id)), "permanent_failure")
    assert shown() == {made: ("Failed", "stuck"), unmade.pk: ("Failed", "unmade")}


def test_scheduler_settles_stale_tickets_and_worker_cancels_their_tasks(family_test):
    """A revoked Admin cancels queued tickets; a failed task marks its ticket failed."""
    from .taskrun_builders import act

    harness, browser, path, _ = family_test
    (first,), _ = request_tickets(browser, path, [1])
    (_, second), _ = request_tickets(browser, path, [1])
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 0
    status = act(_status(TaskRun.objects.get(pk=second.task_id)), "claim")
    act(status, "permanent_failure")
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 1
    second.refresh_from_db()
    assert second.state == "failed" and second.family_id is None
    PortalUser.objects.filter(pk=first.requested_by_id).update(
        disabled=True, version=F("version") + 1
    )
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 1
        assert recover_pending() == 0
    first.refresh_from_db()
    assert first.state == "cancelled" and first.family_id is None
    owner = family_test_handler(
        general=harness.rings.general,
        public=harness.rings.public,
        public_origin=ORIGIN,
    )
    with task_login(ServiceRole.WORKER, exact=True):
        execution = claim_hint(
            first.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={TASK_TYPE: owner},
        )
        with maintain_execution(execution):
            owner.execute(execution)
    assert TaskRun.objects.get(pk=first.task_id).state == "cancelled"
    assert not OutboxMessage.objects.filter(purpose="family_test").exists()
    # A restored Administrator sees both settled tickets without a Family.
    # Re-enabling is refused in SQL (#306); only the owner can undo it.
    with unguarded():
        PortalUser.objects.filter(pk=first.requested_by_id).update(
            disabled=False, version=F("version") + 1
        )
    # Try more Families (an empty check) lists every earlier test, not
    # only the last send's.
    page = review(browser, path, [])
    assert {item["state"] for item in page.context["items"]} == {"cancelled", "failed"}
    assert all(item["duid"] is None for item in page.context["items"])
    # Neither says that its Family left ParishSoft; the cancelled one says why
    # and what to do (#4186).
    words = page.content.decode().replace("&#x27;", "'")
    assert words.count("A Family's test") == 2
    assert "Not in ParishSoft" not in words and words.count(CANCELLED) == 1


def test_restricted_roles_cannot_write_outside_their_paths(family_test):
    """Web, worker, scheduler and MAIL each own exactly one ticket transition."""
    harness, browser, path, _ = family_test
    (ticket,), _ = request_tickets(browser, path, [1])
    with (
        web_login(),
        pytest.raises(DatabaseError) as error,
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(
            "UPDATE stewardship_family_mail_test SET state='cancelled',"
            "family_id=NULL,version=version+1 WHERE id=%s",
            [ticket.pk],
        )
    assert error.value.__cause__.sqlstate == "42501"
    with (
        task_login(ServiceRole.WORKER, exact=True),
        pytest.raises(DatabaseError) as error,
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("INSERT INTO stewardship_family_mail_test DEFAULT VALUES")
    assert error.value.__cause__.sqlstate == "42501"
    # A worker without a live claim for this ticket cannot complete it.
    with (
        task_login(ServiceRole.WORKER, exact=True),
        pytest.raises(IntegrityError, match="live preparation worker"),
        work_transaction(),
    ):
        FamilyMailTest.objects.filter(pk=ticket.pk).update(
            state="prepared",
            family_id=None,
            outbox_id=uuid4(),
            version=F("version") + 1,
            actor_id=uuid4(),
            correlation_id=uuid4(),
        )
    # The scheduler cannot settle a ticket whose scope is still live.
    with (
        task_login(ServiceRole.SCHEDULER, exact=True),
        pytest.raises(IntegrityError, match="stale unsent"),
        work_transaction(),
    ):
        FamilyMailTest.objects.filter(pk=ticket.pk).update(
            state="cancelled", family_id=None, actor_id=None, version=F("version") + 1
        )
    (message,) = prepare_tests(harness)
    family = FamilyCampaign.objects.get(pk=message.family_id)
    definition = ScheduleDefinition.objects.get()
    with campaign_clock(definition.current_revision.due_at):
        from .test_family_mail_preparation_postgresql import allocate

        allocate()
    occurrence = ScheduleOccurrence.objects.get(target=f"family:{family.pk}")
    # A test sender under its real MAIL claim cannot move schedule state.
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        with (
            pytest.raises(IntegrityError, match="fulfillment scope"),
            work_transaction(),
        ):
            ScheduleFulfillment.objects.create(
                definition_id=definition.pk,
                mode="testing",
                target=occurrence.target,
                slot=occurrence.slot,
                disposition="delivered",
                occurrence_id=occurrence.pk,
                actor_id=execution.claim.worker_id,
                correlation_id=execution.claim.run_id,
            )
        with (
            pytest.raises(IntegrityError, match="occurrence scope"),
            work_transaction(),
        ):
            ScheduleOccurrence.objects.filter(pk=occurrence.pk).update(
                state="running",
                task_id=execution.claim.run_id,
                worker_id=execution.claim.worker_id,
                fence=execution.claim.fence,
                actor_id=execution.claim.worker_id,
                correlation_id=execution.claim.run_id,
                version=F("version") + 1,
            )
    occurrence.refresh_from_db()
    assert occurrence.state == "pending" and not ScheduleFulfillment.objects.exists()


def test_scope_change_cancels_unsent_test_and_cleanup_inventories_the_rest(
    family_test,
):
    """Go-live invalidation cancels an unsent test; sent ones await cleanup."""
    from parishkit.stewardship.campaigns.cleanup_preview import cleanup_preview
    from parishkit.stewardship.campaigns.rehearsals import invalidate_rehearsal

    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    with work_transaction():
        assert cleanup_preview(harness.campaign.pk).unresolved
    with work_transaction():
        queries = inventory_queries(harness.campaign.pk)
        assert list(queries[CleanupCategory.OUTBOX].values_list("pk", flat=True)) == [
            message.pk
        ]
    invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    assert deliver(harness, message) is None
    assert message.state == "cancelled" and message.attempt == 0
    ticket = FamilyMailTest.objects.get()
    assert ticket.state == "prepared" and ticket.family_id is None
    with work_transaction():
        assert not cleanup_preview(harness.campaign.pk).unresolved


def test_revoked_admin_stops_preparation_before_the_sweep(family_test, monkeypatch):
    """The worker rechecks the Admin's authority itself; SQL rechecks it again."""
    harness, browser, path, _ = family_test
    (ticket,), _ = request_tickets(browser, path, [1])
    PortalUser.objects.filter(pk=ticket.requested_by_id).update(
        disabled=True, version=F("version") + 1
    )
    owner = family_test_handler(
        general=harness.rings.general,
        public=harness.rings.public,
        public_origin=ORIGIN,
    )
    # Even a worker that believes the scope is live cannot write the message.
    with monkeypatch.context() as patch:
        patch.setattr(
            "parishkit.stewardship.jobs.family_mail_test_tasks.scope_live",
            lambda ticket: True,
        )
        with task_login(ServiceRole.WORKER, exact=True):
            execution = claim_hint(
                ticket.task_id,
                queue=WorkQueue.GENERAL,
                worker_id=uuid4(),
                handlers={TASK_TYPE: owner},
            )
            with (
                maintain_execution(execution),
                pytest.raises(IntegrityError, match="preparation ownership"),
            ):
                owner.execute(execution)
    assert not OutboxMessage.objects.filter(purpose="family_test").exists()
    task = TaskRun.objects.get(pk=ticket.task_id)
    assert task.state == "running"
    ticket.refresh_from_db()
    assert ticket.state == "queued" and ticket.family_id is not None
    # Unpatched, the worker recognises the lost authority and cancels its task.
    # The claim is still live; a fresh execution lifetime continues it.
    from parishkit.stewardship.jobs.dispatch import Execution

    execution = Execution(execution.claim, owner, execution.correlation_id)
    with task_login(ServiceRole.WORKER, exact=True), maintain_execution(execution):
        owner.execute(execution)
    assert TaskRun.objects.get(pk=ticket.task_id).state == "cancelled"
    assert not OutboxMessage.objects.filter(purpose="family_test").exists()
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 1
    ticket.refresh_from_db()
    assert ticket.state == "cancelled" and ticket.family_id is None


def test_temporary_gate_defers_without_charging_or_cancelling(family_test, monkeypatch):
    """Restore review holds a claimed ticket; it is retried once the gate lifts."""
    from threading import Event

    from parishkit.stewardship.jobs.family_mail_delivery_tasks import (
        preparation_attempts,
    )
    from parishkit.stewardship.jobs.phases import TaskPhase

    from .campaign_builders import restored_runtime

    harness, browser, path, _ = family_test
    (ticket,), _ = request_tickets(browser, path, [1])
    monkeypatch.setattr(
        "parishkit.stewardship.jobs.family_mail_test_tasks.HELD_RETRY_SECONDS", 1
    )
    owner = family_test_handler(
        general=harness.rings.general,
        public=harness.rings.public,
        public_origin=ORIGIN,
    )
    with task_login(ServiceRole.WORKER, exact=True):
        execution = claim_hint(
            ticket.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={TASK_TYPE: owner},
        )
    with restored_runtime(harness.campaign.active_configuration.starts_at):
        with task_login(ServiceRole.WORKER, exact=True), maintain_execution(execution):
            owner.execute(execution)
        status = _status(TaskRun.objects.get(pk=ticket.task_id))
        assert status.state == "retry_wait" and status.phase is TaskPhase.RECONCILING
        assert preparation_attempts(status) == 0
        ticket.refresh_from_db()
        assert ticket.state == "queued" and ticket.family_id is not None
        # The sweep leaves a temporarily held ticket alone, and a new claim
        # is refused while the gate holds; the scan skips it and comes back.
        with task_login(ServiceRole.SCHEDULER, exact=True):
            assert recover_pending() == 0
        Event().wait(1.1)
        with (
            task_login(ServiceRole.WORKER, exact=True),
            pytest.raises(PermissionError, match="not admitted"),
        ):
            claim_hint(
                ticket.task_id,
                queue=WorkQueue.GENERAL,
                worker_id=uuid4(),
                handlers={TASK_TYPE: owner},
            )
    assert not OutboxMessage.objects.exists()
    assert TaskRun.objects.get(pk=ticket.task_id).state == "retry_wait"
    (message,) = prepare_tests(harness)
    ticket.refresh_from_db()
    assert ticket.state == "prepared" and ticket.outbox_id == message.pk
    assert TaskRun.objects.get(pk=ticket.task_id).state == "succeeded"


def test_exhausted_dispatch_preparation_cancels_the_unsent_test(
    family_test, monkeypatch, tmp_path
):
    """A test the mail worker can never prepare ends cancelled, never pending."""
    from parishkit.stewardship.accounts.key_files import write_private
    from parishkit.stewardship.campaigns.credential_keys import (
        initialize_key_inventories,
    )
    from parishkit.stewardship.jobs.family_mail_delivery_tasks import delivery_handler
    from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE as DISPATCH

    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    initialize_key_inventories(harness.rings.private)
    credential = tmp_path / "workspace"
    write_private(credential, KEY)

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic rendering failure")

    monkeypatch.setattr(
        "parishkit.stewardship.jobs.family_mail_dispatch_content.current_content",
        broken,
    )
    monkeypatch.setattr(
        "parishkit.stewardship.jobs.family_mail_delivery_tasks.MAX_ATTEMPTS", 1
    )
    owner = delivery_handler(
        harness.service.store,
        private=harness.rings.private,
        public_origin=ORIGIN,
        credential_path=credential,
    )
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        execution = claim_hint(
            message.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={DISPATCH: owner},
        )
        with maintain_execution(execution):
            owner.execute(execution)
    message.refresh_from_db()
    assert message.state == "cancelled" and message.reason == "preparation_failed"
    assert message.attempt == 0 and message.sealed_substitutions is None
    assert TaskRun.objects.get(pk=message.task_id).state == "cancelled"
    from parishkit.stewardship.campaigns.cleanup_preview import cleanup_preview

    with work_transaction():
        assert not cleanup_preview(harness.campaign.pk).unresolved
    # Nothing changed here, which the page's reason allows for (#4186).
    page = review(browser, path, [])
    (item,) = page.context["items"]
    assert item["badge"] == "cancelled" and item["duid"] == 1
    assert CANCELLED in page.content.decode().replace("&#x27;", "'")


def test_lost_template_and_lasting_ineligibility_cancel_the_test(family_test):
    """Durable losses after preparation cancel; only reconciliation waits hold."""
    from .response_builders import response_source
    from .test_recipient_suppressions_postgresql import refresh

    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    request_tickets(browser, path, [1])
    first, second = prepare_tests(harness)
    # A clean, current reconciliation that leaves the Family without a
    # deliverable address is not a wait: the Family's real mail would not go.
    data = response_source()
    data.members[3]["emailAddress"] = ""
    refresh(harness, data)
    assert deliver(harness, first) is None
    assert first.state == "cancelled" and first.reason == "family_ineligible"
    page = review(browser, path, [])
    assert CANCELLED in page.content.decode().replace("&#x27;", "'")
    refresh(harness, response_source())
    # Replace the schedule's template and remove the original record: the
    # remaining message's ticket names a template the configuration lost.
    definition = ScheduleDefinition.objects.get()
    replacement = content(
        str(harness.campaign.pk),
        kind="email",
        slot="initial",
        html="<p>Replaced {{ family_code }} {{ family_url }}</p>",
        text="Replaced {{ family_code }} {{ family_url }}",
    )
    original = FamilyMailTest.objects.get(outbox_id=second.pk).template.record_id
    assert (
        change(
            harness.service.store,
            harness.service.store.active(),
            uuid4(),
            [
                {"operation": "add", "section": "content", **replacement},
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(definition.pk),
                    "values": {
                        "template_version": replacement["id"],
                        "subject": replacement["values"]["subject"],
                    },
                },
                {"operation": "remove", "section": "content", "id": str(original)},
            ],
        ).state
        == "applied"
    )
    assert deliver(harness, second) is None
    assert second.state == "cancelled" and second.reason == "scope_replaced"
    assert FamilyMailTest.objects.filter(state="prepared").count() == 2


def abandon_until_settled(message, owner):
    """Claim, let a one-second lease expire and run real recovery until terminal.

    Lost leases, not in-process exceptions. Each round is a real claim; the
    recovery owner decides the disposition from durable evidence alone.
    """
    from threading import Event

    from parishkit.stewardship.jobs.dispatch import recover_hint
    from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE as DISPATCH

    from .taskrun_builders import act
    from .test_taskrun_postgresql import expire

    rounds = 0
    while True:
        status = _status(TaskRun.objects.get(pk=message.task_id))
        if status.state in {"succeeded", "failed", "cancelled"}:
            return rounds
        if status.state != "running":
            Event().wait(1.1)  # The recovery retry delay must have elapsed.
            status = act(status, "claim")
        status = act(status, "heartbeat", lease_seconds=1)
        expire(status)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            assert recover_hint(
                message.task_id,
                queue=WorkQueue.MAIL,
                worker_id=uuid4(),
                handlers={DISPATCH: owner},
            )
        rounds += 1
        assert rounds <= 10, "recovery never settled the abandoned test"


@pytest.mark.parametrize("transient_first", [False, True])
def test_abandoned_dispatch_recovery_cancels_the_unsent_test(
    family_test, monkeypatch, transient_first
):
    """Recovery cancels a definitely unsent test once the budget is spent.

    Until then the message stays unsent and the task waits to retry; the
    last round cancels the message and settles the task, so the test can
    never block Testing cleanup with no live task left to settle it. A
    transient provider refusal before abandonment is a definite
    non-acceptance and cancels the same way.
    """
    from pathlib import Path

    from parishkit.stewardship.campaigns.cleanup_preview import cleanup_preview
    from parishkit.stewardship.jobs.family_mail_delivery_tasks import (
        MAX_ATTEMPTS,
        delivery_handler,
    )

    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    monkeypatch.setattr(
        "parishkit.stewardship.jobs.family_mail_delivery_tasks.RECOVERY_RETRY_SECONDS",
        1,
    )
    if transient_first:
        deliver(harness, message, Status.TRANSIENT)
        assert message.state == "retry_wait" and message.attempt == 1
    owner = delivery_handler(None, credential_path=Path("/unused"))
    rounds = abandon_until_settled(message, owner)
    message.refresh_from_db()
    task = TaskRun.objects.get(pk=message.task_id)
    assert message.state == "cancelled" and task.state == "cancelled"
    assert message.reason == "preparation_failed"
    assert message.attempt == (1 if transient_first else 0)
    assert message.sealed_substitutions is None
    # The provider attempt's claim is the first abandoned round.
    assert rounds == MAX_ATTEMPTS
    with work_transaction():
        assert not cleanup_preview(harness.campaign.pk).unresolved


def recovery_cancel(status, message, *, reason="preparation_failed"):
    """Attempt the raw recovery cancel the MAIL owner would issue."""
    from parishkit.stewardship.jobs.delivery_states import DeliveryAction
    from parishkit.stewardship.jobs.outbox_storage import change_message
    from parishkit.stewardship.jobs.outbox_validation import DeliveryEvidence

    return change_message(
        message_id=message.pk,
        action=DeliveryAction.CANCEL_UNSENT,
        command_id=uuid4(),
        expected_version=message.version,
        actor_id=uuid4(),
        correlation_id=status.run_id,
        evidence=DeliveryEvidence(reason=reason),
        admit=lambda *args: True,
    )


def abandon(message, times):
    """Abandon the message's task the given number of times without recovery."""
    from threading import Event

    from .taskrun_builders import act
    from .test_taskrun_postgresql import expire

    status = _status(TaskRun.objects.get(pk=message.task_id))
    for _ in range(times):
        if status.state == "abandoned":
            status = act(status, "recovery_retry")
            Event().wait(1.1)  # The one-second retry delay must have elapsed.
        if status.state != "running":
            status = act(status, "claim")
        status = act(status, "heartbeat", lease_seconds=1)
        status = expire(status)
    return status


@pytest.mark.parametrize("case", ["budget", "purpose", "reason", "uncertain"])
def test_mail_role_recovery_cancel_is_refused_outside_its_exact_conditions(
    family_test, case
):
    """SQL admits the recovery cancel only for an exhausted, definitely unsent test."""
    from parishkit.stewardship.campaigns.credential_keys import (
        initialize_key_inventories,
    )
    from parishkit.stewardship.jobs.family_mail_delivery_tasks import MAX_ATTEMPTS

    harness, browser, path, _ = family_test
    if case == "purpose":
        from .test_family_mail_dispatch_postgresql import prepare

        with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
            message = prepare(harness)
    else:
        request_tickets(browser, path, [1])
        (message,) = prepare_tests(harness)
    if case == "uncertain":
        # An idempotent retry keeps its payload and outcome; nothing may cancel it.
        from parishkit.stewardship.jobs.delivery_states import DeliveryAction
        from parishkit.stewardship.jobs.outbox_storage import change_message
        from parishkit.stewardship.jobs.outbox_validation import DeliveryEvidence

        initialize_key_inventories(harness.rings.private)
        with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
            execution = claim(message)
            begin_submission(
                message.pk,
                execution.claim,
                private=harness.rings.private,
                public_origin=ORIGIN,
            )
        message.refresh_from_db()
        with work_transaction():
            change_message(
                message_id=message.pk,
                action=DeliveryAction.RETRY_IDEMPOTENT,
                command_id=uuid4(),
                expected_version=message.version,
                actor_id=execution.claim.worker_id,
                correlation_id=execution.claim.run_id,
                evidence=DeliveryEvidence(
                    evidence_digest="a" * 64,
                    evidence_note="synthetic uncertain retry",
                    reason="smtp_transient",
                ),
                retry_seconds=1,
                admit=lambda *args: True,
            )
        message.refresh_from_db()
        assert message.state == "retry_wait" and message.action == "retry_idempotent"
    status = abandon(message, 1 if case == "budget" else MAX_ATTEMPTS)
    assert status.state == "abandoned"
    message.refresh_from_db()
    # Outside the exact recovery conditions the write needs a live claim,
    # which an abandoned task no longer has.
    with (
        task_login(ServiceRole.MAIL_DISPATCH, exact=True),
        pytest.raises(IntegrityError, match="live exact claim"),
        work_transaction(),
    ):
        recovery_cancel(
            status,
            message,
            reason="recovery_unknown" if case == "reason" else "preparation_failed",
        )
    message.refresh_from_db()
    assert message.state in {"pending", "retry_wait"}
    if case == "uncertain":
        with pytest.raises(PermissionError), work_transaction():
            cancel_abandoned_family_test(status, actor_id=uuid4())


def test_recovery_of_an_already_cancelled_test_only_settles_the_task(family_test):
    """A test cancelled under its claim, then abandoned, needs no second cancel."""
    from pathlib import Path

    from parishkit.stewardship.campaigns.credential_keys import (
        initialize_key_inventories,
    )
    from parishkit.stewardship.campaigns.rehearsals import invalidate_rehearsal
    from parishkit.stewardship.jobs.dispatch import recover_hint
    from parishkit.stewardship.jobs.family_mail_delivery_tasks import delivery_handler
    from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE as DISPATCH

    from .taskrun_builders import act
    from .test_taskrun_postgresql import expire

    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    initialize_key_inventories(harness.rings.private)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
    invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda *args: True)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        assert (
            begin_submission(
                message.pk,
                execution.claim,
                private=harness.rings.private,
                public_origin=ORIGIN,
            )
            is None
        )
    message.refresh_from_db()
    assert message.state == "cancelled" and message.reason == "scope_replaced"
    version = message.version
    status = act(
        _status(TaskRun.objects.get(pk=message.task_id)), "heartbeat", lease_seconds=1
    )
    expire(status)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        assert recover_hint(
            message.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={
                DISPATCH: delivery_handler(None, credential_path=Path("/unused"))
            },
        )
    message.refresh_from_db()
    assert message.state == "cancelled" and message.version == version
    assert TaskRun.objects.get(pk=message.task_id).state == "cancelled"


def test_scheduler_recovery_hint_admission_writes_nothing(family_test):
    """The recovery plan is a pure predicate; the scheduler cannot write outbox rows."""
    from parishkit.stewardship.jobs.family_mail_delivery_tasks import (
        MAX_ATTEMPTS,
        delivery_handler,
        recover_delivery,
    )

    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    status = abandon(message, MAX_ATTEMPTS)
    handler = delivery_handler(None, scheduler=True)
    assert handler.recover is recover_delivery
    with task_login(ServiceRole.SCHEDULER, exact=True), work_transaction():
        assert handler.admit("recovery_hint", status) is True
        assert handler.admit("recovery_cancel", status) is True
    message.refresh_from_db()
    assert message.state == "pending" and message.version == 1
    assert TaskRun.objects.get(pk=message.task_id).state == "abandoned"


def test_queued_ticket_for_a_lastingly_ineligible_family_is_cancelled(family_test):
    """The worker cancels its task; the sweep records a cancellation, not a failure."""
    from .response_builders import response_source
    from .test_recipient_suppressions_postgresql import refresh

    harness, browser, path, _ = family_test
    (ticket,), _ = request_tickets(browser, path, [1])
    data = response_source()
    data.members[3]["emailAddress"] = ""
    refresh(harness, data)
    owner = family_test_handler(
        general=harness.rings.general,
        public=harness.rings.public,
        public_origin=ORIGIN,
    )
    with task_login(ServiceRole.WORKER, exact=True):
        execution = claim_hint(
            ticket.task_id,
            queue=WorkQueue.GENERAL,
            worker_id=uuid4(),
            handlers={TASK_TYPE: owner},
        )
        with maintain_execution(execution):
            owner.execute(execution)
    assert TaskRun.objects.get(pk=ticket.task_id).state == "cancelled"
    assert not OutboxMessage.objects.filter(purpose="family_test").exists()
    with task_login(ServiceRole.SCHEDULER, exact=True):
        assert recover_pending() == 1
    ticket.refresh_from_db()
    assert ticket.state == "cancelled" and ticket.family_id is None


def test_the_test_page_survives_a_failing_family_link_query(family_test, monkeypatch):
    """The link runs in its own savepoint: the page still draws, its button
    unavailable, and says that it couldn't tell."""

    def broken(*args, **kwargs):
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    monkeypatch.setattr(
        "parishkit.stewardship.accounts.campaign_family_test.families_link", broken
    )
    _, browser, _, sample = family_test
    with web_login():
        page = browser.get(sample)
    assert page.status_code == 200 and page.context["families_url"] is None
    html = page.content.decode().replace("&#x27;", "'")
    assert "Whether a test can be sent couldn't be read." in html
    assert 'aria-describedby="campaign-test-unavailable"' in html


def test_no_page_asks_for_a_test_that_no_schedule_sends(family_test):
    """A test counted, then every schedule is deleted (#4186). Home leads to Dates and
    mail schedules, Check names the missing schedule alone, and no page asks to send
    the test again until a schedule sends the invitation once more."""
    harness, browser, path, sample = family_test
    store = harness.service.store

    def applied(operation, identity, values=None):
        """Apply one change of a schedule."""
        item = {"operation": operation, "section": "schedules", "id": identity}
        item |= {} if values is None else {"values": values}
        assert change(store, store.active(), uuid4(), [item]).state == "applied"

    def told():
        """Where Home leads and what it costs, the test's step, Check's problems
        about them, and which of the three pages ask for the test again."""
        with web_login():
            with CaptureQueriesContext(connection) as queries:
                home = browser.get("/admin/")
            step_page, check = (
                browser.get(sample),
                browser.get(reverse("admin:go_live")),
            )
        pages = [home, step_page, check]
        assert [page.status_code for page in pages] == [200] * 3
        leads = re.search(r"Continue campaign setup: ([^<]+)<", home.content.decode())
        stepper = step_page.context["admin_chrome"]["campaign_wizard"]
        (step,) = [step for step in stepper.steps if step.key == "mail_test"]
        problems = {"initial_schedule_required", "family_test_mail_required"}
        return (
            leads[1],
            str(step.status),
            problems & set(check.context["preview"].problems),
            [str(TEST_CHANGED) in page.content.decode() for page in pages],
        ), len(queries)

    schedule = ScheduleDefinition.objects.get()
    identity = str(schedule.pk)
    applied("update", identity, {"time": "10:00:00"})
    assert keep(browser, "images").status_code == 303
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    deliver(harness, message)
    told()  # Fill per-process caches first.
    found, cost = told()
    assert found == ("Go live", "Completed", set(), [False] * 3)

    schedule.refresh_from_db()
    values = schedule.current_revision.values
    applied("remove", identity)
    missing = {"initial_schedule_required"}
    found, after = told()
    assert found == ("Dates and mail schedules", "Not done yet", missing, [False] * 3)
    assert after <= cost
    with web_login():
        page = browser.get(sample).content.decode()
    assert "so there is nothing to test yet" in page
    # Going on without schedules on purpose stays allowed.
    assert keep(browser, "schedules").status_code == 303
    found, _ = told()
    assert found == ("Preview and test email", "Not done yet", missing, [False] * 3)
    # Scheduled again, the invitation needs a new test, and every page says so.
    applied("add", str(uuid4()), values)
    found, _ = told()
    assert found == (
        "Preview and test email",
        str(TEST_CHANGED),
        {"family_test_mail_required"},
        [True] * 3,
    )


def test_a_delivered_test_counts_for_go_live_and_both_pages_say_so(family_test):
    """Needed to go live until one is delivered; then both pages say Done for
    go-live, the first lists the test by its Family, and Check no longer asks for
    one (#4168). While it is on its way it counts nowhere, and Check waits for it."""
    harness, browser, path, sample = family_test

    def told():
        """Each page's badge, and Check's problems."""
        with web_login():
            pages = [browser.get(sample), browser.get(path)]
            check = browser.get(reverse("admin:go_live"))
        assert [page.status_code for page in [*pages, check]] == [200] * 3
        return (
            [page.context["go_live"] for page in pages],
            check.context["preview"].problems,
        )

    badges, problems = told()
    assert badges == ["needed"] * 2 and "family_test_mail_required" in problems
    assert "testing_delivery_unresolved" not in problems
    request_tickets(browser, path, [1])
    # Asked for, and not made yet: Start would have to wait for it.
    badges, problems = told()
    assert badges == ["needed"] * 2 and "testing_delivery_unresolved" in problems
    assert "family_test_mail_required" in problems
    with web_login():
        page = browser.get(sample)
    assert page.context["pending"] and "data-live-pending" in page.content.decode()
    (message,) = prepare_tests(harness)
    badges, problems = told()
    assert badges == ["needed"] * 2 and "testing_delivery_unresolved" in problems
    deliver(harness, message)
    badges, problems = told()
    assert badges == ["done"] * 2
    assert not {"family_test_mail_required", "testing_delivery_unresolved"} & set(
        problems
    )
    with web_login():
        pages = [browser.get(sample), browser.get(path)]
    for page in pages:
        (item,) = page.context["items"]
        html = page.content.decode()
        assert item["counts"] and "Counts for go-live." in html
        assert item["name"] in html
        assert "Done for go-live: tested with the invitation" in html
        assert "Invitation, requested" in html
    assert not pages[0].context["pending"]
    # Any later change asks for a new one, and both lists say why.
    add_an_email(harness)
    badges, problems = told()
    assert badges == ["needed"] * 2 and "family_test_mail_required" in problems
    with web_login():
        pages = [browser.get(sample), browser.get(path)]
    for page in pages:
        assert "sent before your last change." in page.content.decode()


def test_choose_families_opens_a_new_choice_once_the_last_send_is_over(family_test):
    """The page keeps a send's step while it is on its way, and while it reads itself;
    opened again after that, or after a change, it offers a new choice, with the
    tests among Earlier test emails (#4168)."""
    harness, browser, path, _ = family_test
    passive = {"HTTP_X_PARISHKIT_READ": "passive"}

    def opened(**headers):
        """Whether the page shows the send's step, and how many tests it lists."""
        with web_login():
            page = browser.get(path, **headers)
        return page.context["sent"] is not None, len(page.context["items"])

    request_tickets(browser, path, [1])
    assert opened() == (True, 1)
    (message,) = prepare_tests(harness)
    assert opened() == (True, 1)
    deliver(harness, message)
    # Somebody who watched it settle keeps what to do next.
    assert opened(**passive) == (True, 1)
    assert opened() == (False, 1)
    assert opened(**passive) == (False, 1)
    # A test still on its way that a change has made useless holds nothing either.
    request_tickets(browser, path, [1])
    assert opened() == (True, 1)
    add_an_email(harness)
    assert opened() == (False, 2)


def test_each_email_page_names_the_email_that_was_tested(family_test):
    """One test is enough for the campaign, so the reminder's page says that the
    invitation was tested; two reminders are told apart by their dates (#4168)."""
    from parishkit.stewardship.accounts.campaign_mail import email_labels

    harness, browser, path, _ = family_test
    store, campaign = harness.service.store, str(harness.campaign.pk)
    (first,) = store.active().document()["sections"]["schedules"]
    day = date.fromisoformat(first["values"]["date"])
    reminders = [
        content(campaign, kind="email", slot="reminder", subject=f"Reminder {number}")
        for number in (1, 2)
    ]
    patch = [{"operation": "add", "section": "content", **row} for row in reminders]
    patch += [
        {
            "operation": "add",
            "section": "schedules",
            "id": str(uuid4()),
            "values": first["values"]
            | {
                "kind": "reminder",
                "date": (day + timedelta(days=after)).isoformat(),
                "template_version": row["id"],
                "subject": row["values"]["subject"],
            },
        }
        for after, row in enumerate(reminders, 1)
    ]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    deliver(harness, message)
    with web_login():
        page = browser.get(reverse("admin:campaign_mail", args=[reminders[0]["id"]]))
    assert page.context["go_live"] == "done"
    assert str(page.context["tested"]) == "invitation"
    assert [str(item["email"]) for item in page.context["items"]] == ["invitation"]
    labels = email_labels(store.active().document(), campaign)
    assert set(labels) == {row["id"] for row in reminders}
    assert all(label.startswith("reminder of ") for label in labels.values())
    assert len(set(labels.values())) == 2


def add_an_email(harness):
    """Apply a change that has nothing to do with the invitation."""
    store = harness.service.store
    template = content(str(harness.campaign.pk), kind="email", slot="confirmation")
    row = {"operation": "add", "section": "content", **template}
    assert change(store, store.active(), uuid4(), [row]).state == "applied"


def test_in_campaign_setup_the_families_page_leads_back_to_the_step(family_test):
    """It draws the stepper with Preview and test email current, and Return to it
    (#4168), as the other sub-pages of a step do."""
    _, browser, path, sample = family_test
    with web_login():
        page = browser.get(path)
    wizard = page.context["admin_chrome"]["campaign_wizard"]
    assert wizard is not None and wizard.sub
    (step,) = [step for step in wizard.steps if step.key == "mail_test"]
    assert step.url == sample
    html = page.content.decode()
    assert "Return to Preview and test email" in html
    assert 'id="campaign-stepper"' in html


def test_scheduler_hints_a_queued_family_test_under_its_own_grants(family_test):
    """The scheduler routes a queued test without reading the Family's source.

    The scheduler role may read only a few FamilyCampaign columns; the source
    check (full Family row plus snapshot) belongs to the worker's claim and
    preparation. Admitting the hint must not need it, or the test stays queued.
    """
    from parishkit.stewardship.jobs.scanning import collect_hints

    harness, browser, path, _ = family_test
    (ticket,), _ = request_tickets(browser, path, [1])
    with (
        campaign_clock(harness.campaign.active_configuration.starts_at),
        task_login(ServiceRole.SCHEDULER, exact=True),
    ):
        hints, _ = collect_hints(
            handlers={TASK_TYPE: family_test_handler(scheduler=True)}
        )
    assert [hint.run_id for hint in hints] == [ticket.task_id]


def test_scheduler_hints_a_prepared_family_test_message_under_its_grants(
    family_test, monkeypatch
):
    """After preparation, the outbox delivery hint also needs no private reads.

    Its disposition rechecks the Family's current-generation eligibility, which
    the scheduler may read as flags (never recipients or answers).
    """
    from parishkit.stewardship.jobs.family_mail_dispatch import (
        TASK_TYPE as DISPATCH,
    )
    from parishkit.stewardship.jobs.outbox_dispatch import delivery_handler
    from parishkit.stewardship.jobs.scanning import collect_hints

    monkeypatch.setattr(
        "parishkit.stewardship.jobs.family_mail_delivery_tasks.mail_authority",
        lambda store: None,
    )
    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    with (
        campaign_clock(harness.campaign.active_configuration.starts_at),
        task_login(ServiceRole.SCHEDULER, exact=True),
    ):
        hints, _ = collect_hints(
            handlers={DISPATCH: delivery_handler(harness.service.store, scheduler=True)}
        )
    assert [hint.run_id for hint in hints] == [message.task_id]


PAGE = {"HTTP_ACCEPT": "text/html,*/*;q=0.8", "HTTP_SEC_FETCH_MODE": "navigate"}


def test_an_old_sign_in_sends_and_shows_the_confirmation(family_test):
    """A sign-in older than five minutes sends at once (#1547): the review
    offers Send, and a real send then shows a one-time confirmation."""
    harness, browser, path, sample = family_test
    age_session(timedelta(minutes=10))
    try:
        page = review(browser, path, [1])
        assert b"Confirm with Google" not in page.content
        assert b'name="action" value="confirm"' in page.content
        token = page.context["confirm"]["preview"].value()
        with web_login():
            response = post(
                browser,
                path,
                {"action": "confirm", "preview": token},
            )
            assert response.status_code == 302
            page = browser.get(path)
    finally:
        age_session(-timedelta(minutes=10))
    assert page.context["sent"]["count"] == 1 and page.context["refresh"]
    assert b'data-live-status="family-tests" data-live-pending' in page.content
    (item,) = page.context["items"]
    assert item["badge"] == "queued" and str(item["label"]) == "Still sending"
    # Each test names its Family, as the review does (#3227).
    assert item["name"] and item["name"].encode() in page.content
    with web_login():
        # Open and try stays on a reload...
        assert browser.get(path).context["sent"]["count"] == 1
        # ...and a POST response (here an invalid review) never auto-reloads,
        # since reloading it would resubmit the form.
        invalid = post(browser, path, {"action": "preview", "families": "x"})
    assert invalid.status_code == 400
    # The refused review is the page again, whose recent tests follow
    # themselves by re-reading the page (a GET), never by reloading it.
    assert b"http-equiv" not in invalid.content
    assert b"data-reload-while-pending" not in invalid.content


def test_a_refused_list_has_an_error_summary(family_test):
    """A list the check refuses (a repeated DUID, which only the command
    line can post) is the page again, 400, with an error summary linking to
    Add a Family, since the list itself is never shown (#519, #3227)."""
    harness, browser, path, sample = family_test
    with web_login():
        refused = post(browser, path, {"action": "preview", "families": "1\n1"})
    assert refused.status_code == 400, refused.content
    assert b"data-error-summary" in refused.content
    assert b'href="#family-test-search"' in refused.content
    assert b'id="family-test-review"' in refused.content


def test_testing_mode_explains_live_codes_and_offers_a_test_send(family_test):
    """Admin pages that list live codes point to the chosen-Family test send."""
    harness, browser, families, _ = family_test
    settings_page = browser.get("/admin/campaign/settings/").content
    assert b"Try the Family form as a chosen Family" in settings_page
    assert families.encode() in settings_page


def test_reviewed_families_show_the_surname_and_heads(family_test):
    """Each reviewed Family is named as in the Family codes directory (#232)."""
    from parishkit.stewardship.source.family_names import family_display_name
    from parishkit.stewardship.source.snapshot_models import SourceCurrent
    from parishkit.stewardship.source.version_models import SnapshotFamily

    harness, browser, path, sample = family_test
    current = SourceCurrent.objects.get(singleton=True)
    values = (
        SnapshotFamily.objects.select_related("payload")
        .get(snapshot_id=current.snapshot_id, source_key="1")
        .payload.payload
    )
    surname = family_display_name(values, "Family")
    page = review(browser, path, [1, 999999])
    known, unknown = page.context["families"]
    assert known["duid"] == 1 and known["name"].startswith(surname)
    if values.get("active_head_duids"):
        assert known["name"].startswith(f"{surname}, ")
    assert unknown["duid"] == 999999 and unknown["name"] == ""
    assert known["name"].encode() in page.content


def test_revoked_admin_or_unscheduled_template_cancels_a_prepared_test(family_test):
    """Dispatch rechecks the ticket's durable scope, not only preparation (#382 L6).

    A later publish alone does not cancel a prepared test; losing the
    requesting Administrator's authority, or the template leaving every
    current invitation and reminder schedule while the configuration still
    carries it, cancels it unsent before any provider call.
    """
    harness, browser, path, _ = family_test
    for _ in range(3):
        request_tickets(browser, path, [1])
    first, second, third = prepare_tests(harness)
    requester = FamilyMailTest.objects.get(outbox_id=first.pk).requested_by_id
    definition = ScheduleDefinition.objects.get()
    replacement = content(
        str(harness.campaign.pk),
        kind="email",
        slot="initial",
        html="<p>Replaced {{ family_code }} {{ family_url }}</p>",
        text="Replaced {{ family_code }} {{ family_url }}",
    )
    store = harness.service.store
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [{"operation": "add", "section": "content", **replacement}],
        ).state
        == "applied"
    )
    assert deliver(harness, first) is not None
    assert first.state == "delivered"
    PortalUser.objects.filter(pk=requester).update(
        disabled=True, version=F("version") + 1
    )
    assert deliver(harness, second) is None
    assert second.state == "cancelled" and second.reason == "scope_replaced"
    assert second.attempt == 0
    # Re-enabling is refused in SQL (#306); only the owner can undo it.
    with unguarded():
        PortalUser.objects.filter(pk=requester).update(
            disabled=False, version=F("version") + 1
        )
    original = FamilyMailTest.objects.get(outbox_id=third.pk).template.record_id
    assert (
        change(
            store,
            store.active(),
            uuid4(),
            [
                {
                    "operation": "update",
                    "section": "schedules",
                    "id": str(definition.pk),
                    "values": {
                        "template_version": replacement["id"],
                        "subject": replacement["values"]["subject"],
                    },
                }
            ],
        ).state
        == "applied"
    )
    # The configuration still carries the template; no schedule uses it.
    from parishkit.stewardship.accounts.content_models import ContentVersion

    assert ContentVersion.objects.filter(
        configuration_id=SystemConfiguration.objects.get().active_configuration_id,
        record_id=original,
    ).exists()
    assert deliver(harness, third) is None
    assert third.state == "cancelled" and third.reason == "scope_replaced"
    assert third.attempt == 0
    assert FamilyMailTest.objects.filter(state="prepared").count() == 3


def go_live_gate(campaign, value):
    """Set or clear the go-live gate as the schema owner, guards suspended.

    Only the owned go-live journal may set it at runtime; this disposable
    fixture edit isolates dispatch's response to the gate itself.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE stewardship_campaign_credentials DISABLE TRIGGER USER"
        )
        cursor.execute(
            "UPDATE stewardship_campaign_credentials SET go_live_gate=%s "
            "WHERE campaign_id=%s",
            [value, campaign.pk],
        )
        cursor.execute(
            "ALTER TABLE stewardship_campaign_credentials ENABLE TRIGGER USER"
        )


def test_go_live_gate_holds_a_prepared_test_without_cancelling(family_test):
    """The shared scope refuses during a go-live gate; dispatch must only hold.

    The gate is checked before the durable scope (#382 L6), so the test
    stays pending with no attempt spent and is live again once the gate clears.
    """
    from parishkit.stewardship.jobs.family_mail_dispatch import (
        FamilyDeliveryHeld,
        disposition,
    )

    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    go_live_gate(harness.campaign, True)
    with pytest.raises(FamilyDeliveryHeld, match="campaign authority"):
        deliver(harness, message)
    message.refresh_from_db()
    assert message.state == "pending" and message.attempt == 0
    assert FamilyMailTest.objects.get(outbox_id=message.pk).state == "prepared"
    go_live_gate(harness.campaign, False)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True), work_transaction():
        assert disposition(message) is None


@pytest.mark.parametrize("waiting", ["pending", "retry_wait"])
def test_test_held_behind_an_uncertain_email_says_why(family_test, waiting):
    """A test waiting on another "Not sure it arrived" email names that wait."""
    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    request_tickets(browser, path, [1])
    first, second = prepare_tests(harness)
    if waiting == "retry_wait":
        # A definite non-acceptance first, then the sibling turns uncertain.
        deliver(harness, second, Status.TRANSIENT)
        assert second.state == "retry_wait"
    deliver(harness, first, Status.UNKNOWN)
    assert first.state == "delivery_unknown"
    # Earlier test emails (after Try more Families) lists both sends' tests.
    page = review(browser, path, [])
    items = {item["id"]: item for item in page.context["items"]}
    held = items[FamilyMailTest.objects.get(outbox_id=second.pk).pk]
    uncertain = items[FamilyMailTest.objects.get(outbox_id=first.pk).pk]
    assert held["message_state"] == waiting and held["behind_unknown"]
    assert held["badge"] == "waiting" and str(held["label"]) == "Waiting"
    assert b"Settle it on Sent mail" in page.content
    assert not uncertain["behind_unknown"]
    assert uncertain["label"] == "Not sure it arrived"


def test_a_review_made_for_another_recipient_is_refused_at_send(
    family_test, monkeypatch
):
    """Changing the Testing recipient after the review makes the review stale.

    The signed review binds the recipient (by digest), so Send after a change
    is refused (409) and records no ticket and no task: the only confirmation
    artifact is the review, and ``request_tests`` must compare it afresh.
    """
    harness, browser, path, sample = family_test
    page = review(browser, path, [1])
    token = page.context["confirm"]["preview"].value()
    original = intake.editable_configuration

    def changed(service):
        """The runtime configuration as if its Testing recipient had changed."""
        runtime = original(service)
        runtime.testing_recipient = "someone-else@example.org"
        return runtime

    monkeypatch.setattr(intake, "editable_configuration", changed)
    tasks = TaskRun.objects.count()
    with web_login():
        refused = post(browser, path, {"action": "confirm", "preview": token})
    assert refused.status_code == 409, refused.content
    assert not FamilyMailTest.objects.exists()
    assert TaskRun.objects.count() == tasks


def test_a_review_made_before_a_readiness_change_is_refused_at_send(family_test):
    """A campaign readiness revision bump after the review makes it stale too."""
    harness, browser, path, sample = family_test
    page = review(browser, path, [1])
    token = page.context["confirm"]["preview"].value()
    # The revision is schema-owner state that no runtime login may write.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("ALTER TABLE stewardship_campaign DISABLE TRIGGER USER")
        cursor.execute(
            "UPDATE stewardship_campaign SET readiness_revision=readiness_revision+1"
        )
        cursor.execute("ALTER TABLE stewardship_campaign ENABLE TRIGGER USER")
    tasks = TaskRun.objects.count()
    with web_login():
        refused = post(browser, path, {"action": "confirm", "preview": token})
    assert refused.status_code == 409, refused.content
    assert not FamilyMailTest.objects.exists()
    assert TaskRun.objects.count() == tasks


def go_live_count(browser):
    """Go live's Check step: its count of delivered emails with a real
    Family's sign-in code, and the problems it lists."""
    with web_login():
        page = browser.get(reverse("admin:go_live"))
    assert page.status_code == 200, page.content
    count = page.context["code_emails"]
    assert (b"data-go-live-code-emails" in page.content) is bool(count)
    if count:
        notice = page.content.split(b"data-go-live-code-emails")[1]
        assert b"test@example.org" in notice.split(b"</div>")[0]
    return count, page.context["preview"].problems


def test_go_live_counts_the_delivered_emails_with_real_codes(family_test):
    """Check counts each delivered email of this campaign, the same Family's
    again too (#3234). Such an email is the test going live needs (#4168), so it
    has that much less to fix."""
    harness, browser, path, _ = family_test
    none, before = go_live_count(browser)
    assert none == 0
    request_tickets(browser, path, [1])
    (first,) = prepare_tests(harness)
    # Still on its way: not sent yet, so not counted.
    assert go_live_count(browser)[0] == 0
    deliver(harness, first)
    assert first.state == "delivered"
    assert "family_test_mail_required" in before
    after = tuple(code for code in before if code != "family_test_mail_required")
    assert go_live_count(browser) == (1, after)
    request_tickets(browser, path, [1])
    deliver(harness, prepare_tests(harness)[-1])
    assert go_live_count(browser) == (2, after)
    # Another campaign's Check doesn't count them.
    assert code_emails_sent(harness.campaign.pk) == 2
    assert code_emails_sent(uuid4()) == 0


def test_go_live_leaves_out_failed_and_cancelled_real_family_emails(family_test):
    """Neither reached an inbox, so there is nothing to delete (#3234)."""
    from .response_builders import response_source
    from .test_recipient_suppressions_postgresql import refresh

    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    request_tickets(browser, path, [1])
    failed, cancelled = prepare_tests(harness)
    deliver(harness, failed, Status.PERMANENT)
    assert failed.state == "permanent_failure"
    # The Family lost its address, so its test is cancelled unsent.
    data = response_source()
    data.members[3]["emailAddress"] = ""
    refresh(harness, data)
    assert deliver(harness, cancelled) is None
    assert cancelled.state == "cancelled"
    assert go_live_count(browser)[0] == 0


@pytest.mark.parametrize("by_policy", [True, False])
def test_a_test_refused_by_policy_fails_at_once(family_test, by_policy):
    """Whoever tests a text sees at once that a policy refuses it (#3747), and
    the test's place is free again; a 4xx is still tried again."""
    harness, browser, path, _ = family_test
    request_tickets(browser, path, [1])
    (message,) = prepare_tests(harness)
    deliver(harness, message, Status.TRANSIENT, transient=(0,), by_policy=by_policy)
    assert message.attempt == 1
    assert message.state == ("permanent_failure" if by_policy else "retry_wait")
    assert intake.in_progress_count(harness.campaign.pk) == (0 if by_policy else 1)


def test_go_live_counts_a_scheduled_testing_email(family_test):
    """A scheduled invitation delivered in Testing carries the Family's real
    code too, so it counts (#3234). The same email sent in Production, or
    recorded before #205 with a code that no longer works, does not."""
    from .test_family_mail_dispatch_postgresql import prepare

    harness, browser, _, _ = family_test
    with campaign_clock(ScheduleDefinition.objects.get().current_revision.due_at):
        message = prepare(harness)
        # The origin ``prepare`` rendered it with.
        deliver(harness, message, origin="http://localhost:8000")
    assert message.purpose == "initial" and message.state == "delivered"
    assert go_live_count(browser)[0] == 1
    # The guards refuse to reclassify a message, so they are off for this.
    row = OutboxMessage.objects.filter(pk=message.pk)
    epoch = message.rehearsal_epoch_id
    with unguarded():
        row.update(mode="production", routing="production", rehearsal_epoch_id=None)
    assert code_emails_sent(harness.campaign.pk) == 0
    with unguarded():
        row.update(
            mode="testing",
            routing="testing_override",
            rehearsal_epoch_id=epoch,
            credential_namespace="rehearsal",
            token_generation_id=None,
            credential_epoch_id=None,
        )
    assert code_emails_sent(harness.campaign.pk) == 0


def test_go_live_leaves_out_a_receipt(family_test):
    """A receipt delivered in Testing carries no code (#3234)."""
    from .test_receipt_dispatch_postgresql import receipt

    harness, browser, _, _ = family_test
    message = receipt(harness)
    deliver(harness, message)
    assert (message.mode, message.state) == ("testing", "delivered")
    assert go_live_count(browser)[0] == 0


def test_go_live_leaves_out_a_report_email(family_test):
    """A report email, which replaced the digests, carries no code (#3234)."""
    from .report_builders import DAILY_INSTANT, allocated, settle_messages

    harness, *_ = family_test
    with campaign_clock(DAILY_INSTANT):
        allocated(harness)
        settle_messages()
    message = OutboxMessage.objects.get(purpose="admin_report")
    assert (message.mode, message.state) == ("testing", "delivered")
    assert code_emails_sent(harness.campaign.pk) == 0
