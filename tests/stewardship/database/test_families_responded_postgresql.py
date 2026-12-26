"""``{{ families_responded }}`` (#3261): the dashboard's count, once per send.

The bulk fixture's six mailable Families are planned, prepared and sent with
the real restricted scheduler, worker and mail logins. One response is real;
the others are copies of it dated where a test needs them, since only their
Family, mode and instant are counted.
"""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.accounts.campaign_mail_models import CampaignMailTest
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.credential_keys import initialize_key_inventories
from parishkit.stewardship.campaigns.credential_models import (
    FamilyCampaign,
    FamilyEligibilityChange,
)
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs import (
    family_mail_bulk,
    family_mail_delivery_tasks,
    family_mail_dispatch,
)
from parishkit.stewardship.jobs.admission import _scope
from parishkit.stewardship.jobs.family_mail_counts import families_responded
from parishkit.stewardship.jobs.family_mail_dispatch import begin_submission
from parishkit.stewardship.jobs.family_mail_inputs import load_family_mail_source
from parishkit.stewardship.jobs.family_mail_rendering import current_render
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.outbox_validation import DeliveryIdentity
from parishkit.stewardship.readiness_mail import COUNT_NOTE
from parishkit.stewardship.reports.responded import responded_families, responded_now
from parishkit.stewardship.reports.response_dashboard import scoped_metrics
from parishkit.stewardship.reports.response_metrics import (
    ResponseScope,
    response_metrics,
)
from parishkit.stewardship.reports.statistics import calculate_statistics
from parishkit.stewardship.reports.statistics_selection import capture_statistics

from ..content_factory import content
from . import response_builders
from . import test_family_mail_test_postgresql as family_tests
from . import test_schedule_entry_postgresql as schedule_pages
from .auth_builders import signed_in, unguarded
from .campaign_builders import campaign_clock, change, complete_empty_catchup
from .family_mail_builders import claim
from .response_builders import activate_response_service
from .retained_content_urls import RETAINED
from .role_grants import web_login
from .task_logins import task_login
from .test_campaign_views_postgresql import apply, post
from .test_content_views_postgresql import values as editor_fields
from .test_family_mail_bulk_postgresql import (  # noqa: F401
    Provider,
    due,
    families,
    plan,
    prepare_all,
    send_all,
)
from .test_family_mail_preparation_postgresql import family_mail  # noqa: F401
from .test_family_mail_test_postgresql import family_test, prepare_tests  # noqa: F401
from .test_family_mail_worker_postgresql import (  # noqa: F401
    dispatch_worker,
    wait_until_due,
)
from .test_parish_views_postgresql import token
from .test_recipient_suppressions_postgresql import refresh as refresh_source
from .test_response_submission_postgresql import form_and_answers, submit

pytestmark = pytest.mark.django_db(transaction=True)
COUNTED = "Families who have already responded: {{ families_responded }}."
ACCESS = " {{ family_code }} {{ family_url }}"
MINUTE = timedelta(minutes=1)


def extra(index):
    """One of the fixture's added mailable Families."""
    return FamilyCampaign.objects.get(family_duid=10000 + index)


def use(harness, words):
    """Send ``words`` in all three parts of the invitation's email."""
    template = content(
        str(harness.campaign.pk),
        kind="email",
        slot="initial",
        subject=words,
        html=f"<p>{words}{ACCESS}</p>",
        text=words + ACCESS,
    )
    patch = [
        {"operation": "add", "section": "content", **template},
        {
            "operation": "update",
            "section": "schedules",
            "id": str(ScheduleDefinition.objects.get().pk),
            "values": {"template_version": template["id"], "subject": words},
        },
    ]
    store = harness.service.store
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def respond(row, family, at):
    """Copy the real response ``row`` for another Family, submitted at ``at``."""
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO stewardship_submission SELECT (jsonb_populate_record(s, "
            "jsonb_build_object('id',%s::uuid,'family_id',%s::uuid,"
            "'baseline_id',%s::uuid,'submitted_at',%s::timestamptz,"
            "'campaign_sequence',(SELECT max(campaign_sequence)+1 "
            "FROM stewardship_submission),"
            "'family_version',(SELECT count(*)+1 FROM stewardship_submission "
            "WHERE family_id=%s)))).* "
            "FROM stewardship_submission s WHERE s.id=%s",
            [uuid4(), family.pk, uuid4(), at, family.pk, row.pk],
        )


def refresh(family, at, *, member):
    """Record that a ParishSoft refresh at ``at`` put a Family in or out."""
    with unguarded():
        FamilyCampaign.objects.filter(pk=family.pk).update(
            active=True,
            portal_eligible=member,
            code_ciphertext=family.code_ciphertext or "unused",
            first_eligible_at=family.first_eligible_at or at,
            first_eligible_source_generation=family.source_generation,
        )
        FamilyEligibilityChange.objects.create(
            family=family,
            family_version=10_000,
            source_generation=family.source_generation,
            active=True,
            portal_eligible=member,
            email_eligible=family.email_eligible,
            email_deliverable=family.email_deliverable,
            status_reason="test",
            deliverability_reason="test",
            created_at=at,
        )


@pytest.fixture(params=["production", "testing"])
def answered(request, families):  # noqa: F811
    """The harness in each mode, its key path and the first Family's response."""
    harness, path = families
    if request.param == "production":
        harness = activate_response_service(harness)
        complete_empty_catchup(harness.campaign, uuid4())
    use(harness, COUNTED)
    row = submit(harness, *form_and_answers(harness)).submission
    assert row.mode == ("live" if request.param == "production" else "test")
    return harness, path, row


def scope_of(row):
    """The answers a response belongs to, as a report's scope."""
    return ResponseScope(
        row.campaign_id,
        "production" if row.mode == "live" else "testing",
        row.rehearsal_epoch_id,
    )


class Mailbox(Provider):
    """The fake Gmail, keeping each email as it would arrive."""

    def __init__(self, **options):
        """Start empty."""
        super().__init__(**options)
        self.mails = []

    def __call__(self, value, settings, mail, **options):
        """Keep the email, then answer as the fake does."""
        self.mails.append(mail)
        return super().__call__(value, settings, mail, **options)


def test_one_send_shows_every_family_one_number(answered, monkeypatch):
    """Responses and departures during a send, a retry and a new worker
    change nothing: the number is the one at the send's due time."""
    harness, path, row = answered
    send_at = due()
    respond(row, extra(0), send_at)
    respond(row, extra(1), send_at - MINUTE)
    refresh(extra(1), send_at - MINUTE, member=False)
    mailbox = Mailbox(status=Status.TRANSIENT)
    monkeypatch.setattr(family_mail_delivery_tasks, "submit_family", mailbox)
    monkeypatch.setattr(family_mail_dispatch, "RETRY_BASE_SECONDS", 1)
    with campaign_clock(send_at):
        plan()
        prepare_all(harness)
        send_all(harness, path)
        tried = set(mailbox.keys)
        # None arrived yet. Two more Families respond and one leaves. In
        # Testing the next pass skips those two. They are the first it tries,
        # one per batch as on a slow machine, and it must still reach the
        # others (#3933).
        monkeypatch.setattr(family_mail_bulk, "HOLD_SECONDS", 0)
        emailed = [
            FamilyCampaign.objects.get(
                pk=OutboxMessage.objects.get(semantic_key=key).family_id
            )
            for key in mailbox.keys
        ]
        for family in [one for one in emailed if one not in (extra(0), extra(1))][:2]:
            respond(row, family, send_at + MINUTE)
        refresh(extra(0), send_at + MINUTE, member=False)
        mailbox.status = Status.ACCEPTED
        for message in OutboxMessage.objects.filter(semantic_key__in=tried):
            wait_until_due(message)
        # A new worker renders every email again.
        send_all(harness, path)
    assert len(tried) >= 3 and len(mailbox.mails) > len(tried)
    expected = "Families who have already responded: 2."
    for mail in mailbox.mails:
        assert expected in mail.subject
        assert expected in mail.html and expected in mail.text
    # Now: the first Family and the two that responded later.
    assert responded_families(scope_of(row)) == 3


def test_a_send_planned_late_counts_from_its_first_email(answered):
    """A campaign activated after the due time counts when planning began."""
    harness, _, row = answered
    send_at = due()
    with campaign_clock(send_at):
        plan()
    occurrences = list(ScheduleOccurrence.objects.order_by("pk"))
    with unguarded():
        for hours, occurrence in enumerate(occurrences, start=2):
            ScheduleOccurrence.objects.filter(pk=occurrence.pk).update(
                created_at=send_at + timedelta(hours=hours)
            )
    respond(row, extra(0), send_at + timedelta(hours=1))
    respond(row, extra(1), send_at + timedelta(hours=2, minutes=1))
    scope = scope_of(row)
    for occurrence in occurrences:
        assert families_responded(identity_of(scope, occurrence)) == "2"


def identity_of(scope, occurrence):
    """The delivery identity of one planned invitation."""
    return DeliveryIdentity(
        scope_id=scope.campaign_id,
        campaign_id=scope.campaign_id,
        semantic_key=occurrence.pk,
        family_id=UUID(occurrence.target.removeprefix("family:")),
        mode=occurrence.mode,
        routing=occurrence.routing,
        purpose="initial",
        credential_namespace="production",
        rehearsal_epoch_id=scope.rehearsal_epoch_id,
    )


def test_the_count_is_the_response_dashboards(answered):
    """The same Families and answers: one response each however many times it
    was sent, none that left the campaign and none of the other mode's."""
    harness, _, row = answered
    scope, at = scope_of(row), row.submitted_at
    respond(row, extra(0), at)
    respond(row, extra(0), at + MINUTE)
    respond(row, extra(1), at)
    assert responded_families(scope) == 3
    # A real ParishSoft refresh takes a Family that responded out.
    source = response_builders.response_source()
    source.family_groups[8] = "Inactive"
    source.families[10001]["famGroupID"] = 8
    refresh_source(harness, source)
    figures = calculate_statistics(capture_statistics(scope.campaign_id, scope))
    funnel = scoped_metrics(
        response_metrics(scope, at + MINUTE), figures.duids["current"]
    )
    assert figures.active.responses == funnel.stage("submitted") == 2
    assert responded_families(scope) == responded_now() == 2
    assert responded_now(scope.campaign_id) == 2
    assert responded_families(scope, at + MINUTE) == 2
    assert responded_families(scope, at - MINUTE) == 0
    other = (
        ResponseScope(scope.campaign_id)
        if scope.mode == "testing"
        else ResponseScope(scope.campaign_id, "testing", uuid4())
    )
    assert responded_families(other) == 0


def test_an_email_without_it_reads_nothing_more(answered):
    """Only an email that uses the count pays its three small reads."""
    harness, _, row = answered
    with campaign_clock(due()):
        plan()
        occurrence = ScheduleOccurrence.objects.first()
        identity = identity_of(scope_of(row), occurrence)
        family = FamilyCampaign.objects.get(pk=identity.family_id)

        def queries():
            """Render once; return the statements and the subject."""
            revision = ScheduleDefinition.objects.get().current_revision
            with work_transaction():
                scope = _scope(harness.campaign.pk)
                source = load_family_mail_source(family)
                with CaptureQueriesContext(connection) as captured:
                    render = current_render(
                        identity,
                        UUID(revision.values["template_version"]),
                        scope,
                        source,
                        public_origin="http://localhost:8000",
                    )
            return [item["sql"] for item in captured], render.subject

        used, subject = queries()
        assert "already responded: 1." in subject
    use(harness, "Please respond")
    plain, subject = queries()
    assert subject.endswith("Please respond")
    assert len(used) == len(plain) + 3
    assert not any("eligibility" in sql or "submission" in sql for sql in plain)


@pytest.fixture
def counted_test(request, monkeypatch):
    """The chosen-Family test fixture, its invitation using the count."""
    original = family_tests.content

    def counted(owner, **values):
        """The fixture's own email, with the count in front."""
        return original(
            owner,
            **values
            | {
                "html": f"<p>{COUNTED}</p>" + values["html"],
                "text": COUNTED + "\n\n" + values["text"],
            },
        )

    monkeypatch.setattr(family_tests, "content", counted)
    return request.getfixturevalue("family_test")


def test_samples_and_chosen_family_tests_show_testing_answers(counted_test):
    """The sample shows the count now; a real-Family test keeps the count at
    its request, prepared and sent under the real logins."""
    harness, browser, path, sample = counted_test
    row = submit(harness, *form_and_answers(harness)).submission
    # The request is dated by the real clock, the response by the campaign's.
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_submission SET submitted_at=%s WHERE id=%s",
            [database_now() - MINUTE, row.pk],
        )
    expected = "Families who have already responded: 1."
    with web_login():
        page = browser.get(sample)
    drawn = page.content.decode()
    assert page.status_code == 200 and expected in drawn
    assert drawn.count("is the count right now") == 1
    assert COUNT_NOTE not in drawn
    duid = FamilyCampaign.objects.get(portal_eligible=True).family_duid
    (ticket,), _ = family_tests.request_tickets(browser, path, [duid])
    other = FamilyCampaign.objects.filter(portal_eligible=False).first()
    refresh(other, database_now() - MINUTE, member=True)
    respond(row, other, database_now() + timedelta(days=1))
    prepare_tests(harness)
    initialize_key_inventories(harness.rings.private)
    message = OutboxMessage.objects.get(purpose="family_test")
    assert message.semantic_key == ticket.pk and expected in message.render.text
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        mail, *_ = begin_submission(
            message.pk,
            execution.claim,
            private=harness.rings.private,
            public_origin="https://parish.example.org",
        )
    assert expected in mail.html and expected in mail.text


def test_a_test_of_unsaved_text_says_what_its_number_is(counted_test):
    """Stored past the database's closed fields, with the note in its text."""
    _, browser, _, sample = counted_test
    text = f"<p>{COUNTED}{ACCESS}</p>"
    with web_login():
        answer = post(
            browser,
            reverse("admin:schedule_email_test"),
            {
                "template_version": sample.rstrip("/").rsplit("/", 1)[-1],
                "subject": "Edited",
                "html": text,
                "generate_text": "on",
            },
        )
    assert answer.status_code == 200 and answer.json() == {"queued": True}
    mail = CampaignMailTest.objects.get().mail
    assert mail["text"].startswith(COUNT_NOTE + "\n\nFamilies who")
    assert COUNT_NOTE not in mail["html"] and "responded: 0." in mail["html"]


@override_settings(ROOT_URLCONF="tests.stewardship.database.retained_content_urls")
def test_every_page_with_a_sample_says_it_is_the_count_now(auth_service, google):
    """The editor's review, Edit scheduled email's review and content history
    each say it once, and say nothing for an email without the number. The
    confirmation email refuses the placeholder at its field."""
    note = "is the count right now"
    store = auth_service.store
    campaign, _ = schedule_pages.setup(store)
    browser, _ = signed_in()
    emails = "/admin/campaign/content/email/"
    used = f"<p>{COUNTED}{ACCESS}</p>"

    def saved(slot):
        """The saved email's ID, new after every change to it."""
        (row,) = (
            row
            for row in store.active().document()["sections"]["content"]
            if row["values"]["slot"] == slot
        )
        return row["id"]

    def submitted(values):
        """Post the saved Reminder's editor."""
        return post(browser, f"{emails}reminder/{saved('reminder')}/", values)

    def review(html):
        """Preview changes to the Reminder's text."""
        page = submitted(editor_fields(store, subject="Please respond", html=html))
        assert page.status_code == 200, page.content
        return page

    assert note not in review(f"<p>{ACCESS}</p>").content.decode()
    reviewed = review(used)
    assert reviewed.content.decode().count(note) == 1
    apply(store, submitted({"action": "confirm", "preview": token(reviewed)}))
    # The current text uses it, the proposed one no longer does.
    assert review(f"<p>{ACCESS}</p>").content.decode().count(note) == 1

    refused = post(
        browser,
        emails + "confirmation/",
        editor_fields(store, subject="Thank you", html=f"<p>{COUNTED}</p>"),
    )
    assert refused.status_code == 400
    assert "families_responded works only in an Initial" in refused.content.decode()

    history = RETAINED.format(campaign=campaign.pk)
    for slot, said in (("reminder", 1), ("initial", 0)):
        page = browser.get(history + saved(slot) + "/")
        assert page.status_code == 200
        assert page.content.decode().count(note) == said

    reminder = schedule_pages.definition("reminder")
    for html, said in ((used, 1), (f"<p>{ACCESS}</p>", 0)):
        page = post(
            browser,
            f"/admin/campaign/schedules/{reminder.pk}/",
            schedule_pages.entry(
                store,
                date="2054-10-25",
                time="09:00",
                template_version=saved("reminder"),
            )
            | schedule_pages.email_fields(subject="Last call", html=html),
        )
        assert page.status_code == 200, page.content
        assert "New email for this schedule" in page.content.decode()
        assert page.content.decode().count(note) == said
