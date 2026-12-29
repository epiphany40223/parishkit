"""The Testing Family form before the campaign's start (#3143), end to end.

Every test starts from what a parish has in the weeks before its campaign:
Testing mode, a draft campaign three weeks before its start, Families with
their codes and the draft's active links, and no rehearsal. An ordinary
scheduler pass must then be enough: it creates the rehearsal, after which
Open form, a Family's code and a Family's link each open a Testing session,
submit, and send the receipt to the Testing recipient, while scheduled
Testing mail still waits for the start. Production is unchanged. Requests,
scheduler passes, preparation and dispatch run as their restricted logins.
"""

# ruff: noqa: F811 -- imported fixture dependencies are injected by pytest name.

import html
import logging
import re
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.test import Client
from django.urls import reverse

from parishkit.stewardship.accounts.family_authentication import FamilyRuntime
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyAccessToken,
    FamilyCampaign,
    FamilyCodeFingerprint,
    FamilySession,
    RehearsalEpoch,
)
from parishkit.stewardship.campaigns.family_schedule_planning import _planning_scope
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.family_delivery import FamilyDeliveryResult
from parishkit.stewardship.family_delivery import FamilyDeliveryStatus as Status
from parishkit.stewardship.jobs.family_mail_dispatch import finish_submission
from parishkit.stewardship.jobs.family_mail_models import FamilyMailPreparation
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.reports.directories import DirectoryQuery
from parishkit.stewardship.reports.directory_exports import create_directory_export
from parishkit.stewardship.reports.report_email_models import ReportEmailPreparation
from parishkit.stewardship.responses.models import (
    Submission,
    SubmissionReceiptOccurrence,
)

from . import response_builders
from .auth_builders import signed_in
from .campaign_builders import campaign_clock, change
from .credential_builders import family_code, family_link
from .earlier_guards import SUBMISSION, SUBMISSION_BEFORE_0277, definition_before
from .family_mail_builders import claim
from .report_builders import add_report, produce
from .response_builders import (
    answers_for,
    load_form,
    login,
    post,
    respond,
    schedule_production,
)
from .task_logins import task_login, web_login
from .test_family_mail_test_postgresql import deliver as deliver_test
from .test_family_mail_test_postgresql import (  # noqa: F401
    family_test,
    prepare_tests,
    request_tickets,
    review,
)
from .test_open_form_postgresql import as_web, open_form, redeem
from .test_receipt_dispatch_postgresql import begin
from .test_report_workspace_postgresql import read as read_page
from .test_scheduler_idle_postgresql import Loop, scheduling
from .test_system_health_postgresql import running_services

pytestmark = pytest.mark.django_db(transaction=True)

EARLY = timedelta(days=21)


MIGRATION = Path(__file__).resolve().parents[3] / (
    "src/parishkit/stewardship/schema/migrations/0231_testing_before_start.sql"
)
# The two of its five functions that later files replace, as they are now.
LATER = "\n".join(
    definition_before("9999", name)
    for name in (SUBMISSION, "stewardship_family_baseline_guard_v1")
)
# The date rule of each function 0231 replaces: its new text and its older one.
CHANGED = {
    "stewardship_family_mail_epoch_v1": (
        "             AND public.stewardship_campaign_now_v1()<p.ends_at",
        "             AND public.stewardship_campaign_now_v1()>=p.starts_at\n"
        "             AND public.stewardship_campaign_now_v1()<p.ends_at",
    ),
    "stewardship_family_login_v1": (
        "(testing OR config_row.starts_at<=public.stewardship_campaign_now_v1())",
        "config_row.starts_at<=public.stewardship_campaign_now_v1()",
    ),
    "stewardship_family_assisted_login_v1": (
        "(NOT testing AND public.stewardship_campaign_now_v1()<config_row.starts_at)",
        "public.stewardship_campaign_now_v1()<config_row.starts_at",
    ),
    "stewardship_family_baseline_guard_v1": (
        "(NEW.mode='test' OR campaign_config.starts_at <= "
        "public.stewardship_campaign_now_v1())",
        "campaign_config.starts_at <= public.stewardship_campaign_now_v1()",
    ),
    "stewardship_submission_guard_v1": (
        "(NEW.submitted_at < config_row.starts_at AND NEW.mode<>'test')",
        "NEW.submitted_at < config_row.starts_at",
    ),
}


def replaced(text, name):
    """``name``'s statements in 0231: as it installs it, and with the older rule."""
    start = text.index(f"CREATE OR REPLACE FUNCTION public.{name}(")
    body = re.compile(r".*?^END;?\s\$\$;", re.M | re.S).match(text, start)[0]
    definer = re.search(
        rf"^ALTER FUNCTION public\.{name}\(.*?SECURITY DEFINER;$", text, re.M
    )
    new, old = CHANGED[name]
    assert body.count(new) == 1
    return body, body.replace(new, old), definer[0] if definer else ""


def upgrade():
    """Put the last release's functions back, then upgrade through 0231 itself,
    and install today's submission and form guards, which would otherwise stay
    undone."""
    text = MIGRATION.read_text(encoding="utf-8")
    with connection.cursor() as cursor:
        for name in CHANGED:
            _, older, definer = replaced(text, name)
            cursor.execute(older + definer)
        for installs in (text, LATER):
            with transaction.atomic():
                cursor.execute(installs)


@pytest.fixture
def no_rehearsal(monkeypatch):
    """Let ``response_service`` build a draft that was never within its dates.

    The fixture opens the rehearsal and signs the Family in, as if the
    campaign had started; here neither has happened yet.
    """
    monkeypatch.setattr(response_builders, "rehearse", lambda campaign: None)
    monkeypatch.setattr(
        response_builders,
        "login",
        lambda code: (Client(), SimpleNamespace(status_code=302, wsgi_request=None)),
    )


@pytest.fixture
def early(no_rehearsal, request, google):
    """The waiting draft's harness, its clock three weeks before the start."""
    harness = request.getfixturevalue("response_service")
    yield from waiting(harness, harness)


@pytest.fixture
def early_test(no_rehearsal, request):
    """``family_test``'s harness, browser and pages for the same waiting draft."""
    built = request.getfixturevalue("family_test")
    yield from waiting(built[0], built)


def waiting(harness, value):
    """Check the starting state a live site has, then hold the early clock."""
    harness.campaign.refresh_from_db()
    assert harness.campaign.state == "draft"
    assert harness.campaign.active_token_generation_id is not None
    assert FamilyCampaign.objects.filter(code_ciphertext__isnull=False).exists()
    assert not RehearsalEpoch.objects.exists()
    assert not FamilySession.objects.exists()
    assert isinstance(harness.service, FamilyRuntime)
    with campaign_clock(harness.campaign.active_configuration.starts_at - EARLY):
        yield value


def scheduler_passes(harness, monkeypatch, *, passes=3):
    """Run whole loops of the scheduler's real compiled producers."""
    loop = Loop(harness.service.store, monkeypatch)
    with scheduling() as guard:
        for _ in range(passes):
            loop(guard)


def rehearsal(campaign):
    """The campaign's current rehearsal, or None."""
    return CampaignCredentialState.objects.get(campaign=campaign).rehearsal_epoch_id


def credentials():
    """Every stored code, code MAC and link, to prove none changed."""
    return (
        set(FamilyCampaign.objects.values_list("pk", "code_ciphertext")),
        set(FamilyCodeFingerprint.objects.values_list("family_id", "digest")),
        set(
            FamilyAccessToken.objects.values_list(
                "pk", "family_id", "digest", "ciphertext", "destroyed_at"
            )
        ),
    )


def opened_by_staff(harness):
    """Open form's whole hand-off for DUID 1; the redeeming browser's harness."""
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    response, secret = open_form(admin, family.pk)
    assert response.status_code == 200 and secret
    redeemed = redeem(admin, secret)
    assert redeemed.status_code == 302 and redeemed["Location"] == "/family/"
    return replace(harness, client=admin, request=redeemed.wsgi_request)


def by_code(harness):
    """The Family's own sign-in with its real code on the real page."""
    with web_login():
        client, response = login(harness.code)
    assert response.status_code == 302 and response["Location"] == "/family/"
    return replace(harness, client=client)


def by_link(harness):
    """The Family's own sign-in with the link of its one generation."""
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    client = Client(enforce_csrf_checks=True)
    response = as_web(client.get, "/access/" + family_link(harness.rings, family))
    assert response.status_code == 302 and response["Location"] == "/family/"
    return replace(harness, client=client)


def answer(harness):
    """Load the form over HTTP, check its Testing banner, and submit it."""
    page = as_web(harness.client.get, "/family/")
    assert page.status_code == 200 and b"Testing mode" in page.content
    with web_login():
        form = load_form(harness)
        row = respond(harness, form, answers_for(form))
    return row


def receipt_recipients(row):
    """Send the response's receipt as the mail login; who it went to."""
    receipt = SubmissionReceiptOccurrence.objects.get(submission=row)
    assert receipt.disposition == "queued"
    message = OutboxMessage.objects.get(pk=receipt.outbox_id)
    assert message.mode == "testing" and message.routing == "testing_override"
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True):
        execution = claim(message)
        mail, *_ = begin(message, execution)
        finish_submission(
            message.pk, execution.claim, FamilyDeliveryResult(Status.ACCEPTED, 1)
        )
    message.refresh_from_db()
    assert message.state == "delivered"
    return mail.recipients


@pytest.mark.parametrize(
    "enter", [opened_by_staff, by_code, by_link], ids=["open-form", "code", "link"]
)
def test_one_scheduler_pass_opens_the_form_weeks_before_the_start(
    early, monkeypatch, caplog, enter
):
    """The scheduler makes the rehearsal; then each way in reaches the form,
    submits a Testing response and sends its receipt to the Testing recipient
    only, and no code or link is created, replaced or logged."""
    harness, before = early, credentials()
    # Until the scheduler's pass the page says it is being prepared, and the
    # code is refused: the rehearsal scopes every Testing session.
    page = as_web(Client().get, "/")
    assert b"The Testing campaign is being prepared" in page.content
    assert as_web(Client().post, "/", {"code": harness.code}).status_code == 403
    caplog.set_level(logging.DEBUG)
    scheduler_passes(harness, monkeypatch, passes=1)
    epoch = rehearsal(harness.campaign)
    assert epoch is not None
    assert RehearsalEpoch.objects.get().state == "active"

    row = answer(enter(harness))
    starts = harness.campaign.active_configuration.starts_at
    assert row.mode == "test" and row.rehearsal_epoch_id == epoch
    assert row.submitted_at == starts - EARLY
    assert (row.entered_by_id is not None) is (enter is opened_by_staff)
    assert receipt_recipients(row) == ("test@example.org",)
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    assert family.effective_submission_id is None
    assert family.first_live_submission_id is None

    assert credentials() == before
    link = family_link(harness.rings, family)
    assert harness.code not in caplog.text and link not in caplog.text


def test_an_upgraded_site_opens_the_form_after_one_scheduler_pass(
    early_test, monkeypatch
):
    """As Staff will try it on a site upgraded weeks before its start: until
    the scheduler's pass every way in is refused and the pages say the
    rehearsal is being made. After it, a chosen-Family test is requested and
    sent, its link opens the form and its code signs in, and Open form works;
    each submits, and every email goes to the Testing recipient only."""
    harness, browser, path, _ = early_test
    upgrade()
    assert not RehearsalEpoch.objects.exists()
    # Open form refuses before it stores a hand-off, and says why (#3154).
    refused, secret = open_form(
        browser,
        FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1).pk,
    )
    assert refused.status_code == 403 and secret is None
    assert b"Testing rehearsal has not started yet" in refused.content
    page = as_web(Client().get, "/")
    assert b"The Testing campaign is being prepared" in page.content
    page = review(browser, path, [1])
    assert not page.context["epoch_ready"] and page.context["confirm"] is None
    assert b"The site is still getting this campaign ready for tests" in page.content
    scheduler_passes(harness, monkeypatch, passes=1)
    with web_login():
        page = browser.get(path)
    assert page.context["epoch_ready"]

    (ticket,), _ = request_tickets(browser, path, [1])
    assert ticket.rehearsal_epoch_id == rehearsal(harness.campaign)
    (message,) = prepare_tests(harness)
    mail = deliver_test(harness, message)
    assert message.state == "delivered" and mail.recipients == ("test@example.org",)
    link = re.search(r"/access/[A-Za-z0-9_.\-]+", mail.text)[0]
    client = Client(enforce_csrf_checks=True)
    response = as_web(client.get, link)
    assert response.status_code == 302 and response["Location"] == "/family/"
    first = answer(replace(harness, client=client))
    assert receipt_recipients(first) == ("test@example.org",)

    # The code in the same email; typed as a Family types it.
    assert harness.code in mail.text
    second = answer(by_code(harness))
    assert second.family_version == first.family_version + 1
    assert receipt_recipients(second) == ("test@example.org",)
    # Open form, by the same signed-in user.
    third = answer(opened_by_staff(harness))
    assert third.entered_by_id is not None and third.mode == "test"
    assert receipt_recipients(third) == ("test@example.org",)
    # The test is the only Family mail: nothing scheduled came with it.
    assert not ScheduleOccurrence.objects.exists()
    assert set(OutboxMessage.objects.values_list("purpose", flat=True)) == {
        "family_test",
        "receipt",
    }


def test_the_rehearsal_starts_no_scheduled_mail_before_the_start(
    early_test, monkeypatch
):
    """Scheduler passes before the start plan and prepare nothing although the
    rehearsal exists, and System health reports nothing held; at the start
    the same schedule goes out as it always did."""
    harness = early_test[0]
    store, campaign = harness.service.store, harness.campaign
    report = add_report(
        store,
        campaign,
        schedule={
            "type": "once",
            "date": str(campaign.active_configuration.start_date - timedelta(days=28)),
            "time": "07:00:00",
        },
    )
    starts = campaign.active_configuration.starts_at
    scheduler_passes(harness, monkeypatch)
    assert rehearsal(campaign) is not None

    def waiting_mail():
        """Nothing scheduled exists in any form."""
        return not (
            ScheduleOccurrence.objects.exists()
            or FamilyMailPreparation.objects.exists()
            or ReportEmailPreparation.objects.exists()
            or OutboxMessage.objects.exists()
        )

    # A one-time report email whose date has passed is due, and still waits:
    # with no rehearsal before the start, it always did.
    assert produce() == () and waiting_mail()
    with campaign_clock(starts - timedelta(seconds=1)):
        scheduler_passes(harness, monkeypatch)
        assert produce() == () and waiting_mail()
    with work_transaction(), pytest.raises(PermissionError, match="planning is held"):
        _planning_scope(campaign.pk)

    due = ScheduleDefinition.objects.exclude(pk=report).get().current_revision.due_at
    with campaign_clock(due):
        scheduler_passes(harness, monkeypatch)
        assert ReportEmailPreparation.objects.filter(definition_id=report).exists()
        assert FamilyMailPreparation.objects.exists()


def test_system_health_names_no_wait_because_of_the_rehearsal(early_test, monkeypatch):
    """Why sends are waiting reads the same with the rehearsal as without it."""
    harness, browser = early_test[:2]
    path = reverse("admin:system_health")

    def panel():
        """Whether the page says nothing waits, and whether planning is held."""
        with web_login():
            page = browser.get(path)
        assert page.status_code == 200
        return b"Nothing is holding Family email" in page.content, (
            b"Planning is held" in page.content
        )

    running_services()
    before = panel()
    scheduler_passes(harness, monkeypatch)
    assert rehearsal(harness.campaign) is not None
    assert panel() == before == (True, False)


def test_admin_pages_read_the_early_rehearsal(early, monkeypatch):
    """The pages that read a Testing rehearsal by the campaign's dates work
    before the start, with a response and without one."""
    harness, (browser, _) = early, signed_in()
    scheduler_passes(harness, monkeypatch)
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    pages = (
        reverse("admin:index"),
        reverse("admin:response_dashboard"),
        reverse("admin:family_directory"),
        reverse("admin:go_live"),
        reverse("admin:presence"),
        f"/admin/reports/families/{family.pk}/",
    )

    def all_load():
        """Each page answers on the web login's own connection."""
        for path in pages:
            with task_login(ServiceRole.WEB, exact=True, reconnect=True):
                page, body = read_page(browser, path)
            assert page.status_code == 200 and body, path

    all_load()
    answer(by_code(harness))
    all_load()


def test_a_draft_past_its_end_is_still_refused(early, monkeypatch):
    """Only the start moved: once the draft's dates have passed, no rehearsal
    is created and the code, link and Open form are all refused."""
    harness = early
    ends = harness.campaign.active_configuration.ends_at
    with campaign_clock(ends):
        scheduler_passes(harness, monkeypatch)
        assert rehearsal(harness.campaign) is None
    scheduler_passes(harness, monkeypatch)
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    link = family_link(harness.rings, family)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    session = by_code(harness)
    sessions = FamilySession.objects.count()
    with campaign_clock(ends):
        assert as_web(Client().post, "/", {"code": harness.code}).status_code == 403
        assert as_web(Client().get, "/access/" + link).status_code == 403
        assert secret is None or redeem(admin, secret).status_code == 403
        # A session from before the end ends too.
        assert as_web(session.client.get, "/family/").status_code == 302
        assert_sql_refuses(harness, family)
    assert FamilySession.objects.count() == sessions


def directory_text(browser):
    """The Campaign Family directory as the web login serves it, as text."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        page, body = read_page(browser, reverse("admin:family_directory"))
    assert page.status_code == 200
    return html.unescape(body.decode())


def directory_export(harness, google):
    """A Campaign Family directory export by the signed-in Administrator."""
    actor = PortalUser.objects.get(google_subject=google[0]["sub"]).pk
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return create_directory_export(
            harness.service.store,
            actor,
            campaign_id=harness.campaign.pk,
            query=DirectoryQuery(),
            postal=False,
            format="csv",
            browser_timezone="UTC",
            request_key=uuid4(),
            mac=harness.rings.mac,
        ).pk


def export_notice(browser, request_id):
    """The export status page's Testing notice, as the web login serves it."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        page, body = read_page(
            browser, reverse("admin:report_export", args=[request_id])
        )
    assert page.status_code == 200
    text = html.unescape(body.decode())
    return text[text.index("data-testing-codes") :].split("</p>")[0]


def test_the_directory_and_open_form_wait_for_the_rehearsal(early, google, monkeypatch):
    """#3154: until the scheduler makes the rehearsal, the directory says the
    codes don't work yet, in the chosen-Family test page's words, and Open
    form is refused before any hand-off with the same reason the page gives;
    the export status page says so too, with what the rehearsal waits for.
    Once it exists, the directory says the codes work now and Open form
    opens the form. The directory reads the rehearsal once (#3170)."""
    from parishkit.stewardship.accounts import assisted_entry

    harness, (admin, _) = early, signed_in()
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    waiting_words = (
        "This campaign's Testing rehearsal has not started yet, so these codes "
        "don't work yet."
    )
    reason = (
        "Not available: this campaign's Testing rehearsal has not started yet. "
        "The scheduler makes it within a few minutes"
    )
    reads = []
    real = assisted_entry.rehearsal_refusal
    monkeypatch.setattr(
        assisted_entry,
        "rehearsal_refusal",
        lambda campaign_id: reads.append(campaign_id) or real(campaign_id),
    )

    text = directory_text(admin)
    assert reads == [harness.campaign.pk]
    assert waiting_words in text and reason in text
    assert "These codes work now" not in text
    notice = export_notice(admin, directory_export(harness, google))
    assert waiting_words in notice
    assert "The scheduler makes it within a few minutes" in notice
    assert "These codes work now" not in notice
    refused, secret = open_form(admin, family.pk)
    assert refused.status_code == 403 and secret is None
    assert reason in html.unescape(refused.content.decode())

    scheduler_passes(harness, monkeypatch, passes=1)
    assert rehearsal(harness.campaign) is not None
    text = directory_text(admin)
    assert "These codes work now, in Testing" in text
    assert "has not started yet" not in text
    response, secret = open_form(admin, family.pk)
    assert response.status_code == 200 and secret
    assert redeem(admin, secret).status_code == 302


def test_a_draft_past_its_end_says_so_on_the_export_page(early, google, monkeypatch):
    """#3170: nothing ends a draft's rehearsal at its end, yet its codes no
    longer open the form, so the export status page, as the directory does,
    keeps only the warning instead of saying the codes work now."""
    harness, (admin, _) = early, signed_in()
    scheduler_passes(harness, monkeypatch, passes=1)
    assert rehearsal(harness.campaign) is not None
    request_id = directory_export(harness, google)
    assert "These codes work now" in export_notice(admin, request_id)
    with campaign_clock(harness.campaign.active_configuration.ends_at):
        assert rehearsal(harness.campaign) is not None
        notice = export_notice(admin, request_id)
        text = directory_text(admin)
    assert "Not available: this Testing campaign's dates have passed." in text
    assert "give codes to Families before go-live." in notice
    assert "These codes work now" not in notice and "test invitation" not in notice
    assert "has not started yet" not in notice


def sql_login(harness, family, *, token=None):
    """Call the Family's own SQL sign-in directly, past Python's admission."""
    from parishkit.stewardship.accounts.family_authentication import _mint_session

    client = Client()
    session = client.session
    session.save()
    with transaction.atomic(), unguarded_key_set(harness):
        digests = (
            None
            if token is not None
            else harness.rings.mac.lookups(harness.campaign.pk, harness.code)
        )
        return _mint_session(
            session.session_key, family.pk, digests=digests, token=token
        )


def unguarded_key_set(harness):
    """The shared key-set lock a code lookup holds."""
    from parishkit.stewardship.campaigns.credential_keys import key_set_lock

    return key_set_lock(harness.rings.mac)


def assert_sql_refuses(harness, family):
    """The database refuses the code and the link by itself."""
    assert sql_login(harness, family) is None
    link = family_link(harness.rings, family)
    assert sql_login(harness, family, token=link) is None


def test_production_before_its_start_still_refuses_everyone(
    response_service, google, monkeypatch
):
    """A scheduled Production campaign opens to nobody before its start: not
    a code, a link or Open form, in Python or in SQL, and shows its
    before-start page."""
    harness = response_service
    early = harness.campaign.active_configuration.starts_at - EARLY
    with campaign_clock(early):
        schedule_production(harness.campaign)
        family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
        page = as_web(Client().get, "/")
        assert "This campaign hasn't opened yet" in html.unescape(page.content.decode())
        assert as_web(Client().post, "/", {"code": harness.code}).status_code == 403
        link = family_link(harness.rings, family)
        assert as_web(Client().get, "/access/" + link).status_code == 403
        admin, _ = signed_in()
        refused, secret = open_form(admin, family.pk)
        assert secret is None or redeem(admin, secret).status_code == 403
        # Production's reason is its start, never the Testing rehearsal (#3154).
        assert b"Not available until the campaign starts on" in refused.content
        assert b"Testing rehearsal" not in refused.content
        text = directory_text(admin)
        assert "Not available until the campaign starts on" in text
        assert "data-testing-codes" not in text and "has not started yet" not in text
        assert_sql_refuses(harness, family)
        assert not FamilySession.objects.exists()
        scheduler_passes(harness, monkeypatch)
        assert rehearsal(harness.campaign) is None


def assisted_sql(harness, admin_session):
    """Call Open form's SQL sign-in directly, past Python's admission."""
    from parishkit.stewardship.accounts.family_authentication import _mint_session

    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    session = Client().session
    session.save()
    with transaction.atomic(), unguarded_key_set(harness):
        return _mint_session(
            session.session_key,
            family.pk,
            digests=harness.rings.mac.lookups(harness.campaign.pk, harness.code),
            assisted_session=admin_session,
        )


@pytest.mark.parametrize("production", [False, True])
def test_open_forms_sql_sign_in_follows_the_mode_before_the_start(
    response_service, google, production
):
    """The database itself admits a Testing draft and refuses Production."""
    from parishkit.stewardship.accounts.models import PortalSession
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    from .response_builders import activate_response_service

    harness = response_service
    if production:
        harness = activate_response_service(harness)
    signed_in()
    admin_session = PortalSession.objects.get(revoked_at__isnull=True).pk
    assert SystemConfiguration.objects.get().mode == (
        "production" if production else "testing"
    )
    with campaign_clock(harness.campaign.active_configuration.starts_at - EARLY):
        assert (assisted_sql(harness, admin_session) is None) is production


@pytest.mark.parametrize("production", [False, True])
def test_the_form_guards_follow_the_mode_before_the_start(
    response_service, monkeypatch, production
):
    """With Python's date check answering yes, SQL alone refuses to open or
    submit the form for a live response before the start; a Testing one
    passes both."""
    from parishkit.stewardship.accounts import family_authentication

    from .response_builders import activate_response_service
    from .test_response_submission_postgresql import form_and_answers, submit

    harness = response_service
    if production:
        harness = activate_response_service(harness)
    form, answers = form_and_answers(harness)
    monkeypatch.setattr(
        family_authentication, "portal_admitted", lambda facts, now: True
    )
    early = harness.campaign.active_configuration.starts_at - EARLY
    with campaign_clock(early):
        if production:
            with pytest.raises(DatabaseError, match="provenance or admission"):
                submit(harness, form, answers)
            with pytest.raises(DatabaseError):
                form_and_answers(harness)
            assert not Submission.objects.exists()
        else:
            assert submit(harness, form, answers).submission.mode == "test"


def test_go_live_and_its_stop_work_with_an_early_rehearsal(early, google, monkeypatch):
    """Start go-live ends the early sessions and cleanup deletes the early
    answers and rehearsal; after Stop the next scheduler pass makes a fresh
    rehearsal and the form opens again. Codes and links stay. While go-live
    runs, the pages give go-live's words, never a rehearsal "within a few
    minutes" that the scheduler won't make (#3170)."""
    from parishkit.stewardship.campaigns.cleanup_requests import request_cancellation
    from parishkit.stewardship.campaigns.production_models import (
        ProductionTransitionRequest,
    )

    from .cleanup_builders import queued, run

    harness, before = early, credentials()
    scheduler_passes(harness, monkeypatch)
    first = rehearsal(harness.campaign)
    (admin, _), request_id = signed_in(), directory_export(harness, google)
    row = answer(by_code(harness))
    open_session = by_link(harness)
    receipt_recipients(row)

    cleanup = queued(harness)
    assert rehearsal(harness.campaign) is None
    go_live = "Not available for this campaign now."
    text = directory_text(admin)
    assert go_live in text and "within a few minutes" not in text
    assert "has not started yet" not in text and "These codes work now" not in text
    notice = export_notice(admin, request_id)
    assert "within a few minutes" not in notice and "has not started yet" not in notice
    assert "These codes work now" not in notice
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    refused, secret = open_form(admin, family.pk)
    assert refused.status_code == 403 and secret is None
    assert go_live in html.unescape(refused.content.decode())
    assert RehearsalEpoch.objects.get(pk=first).state != "active"
    assert as_web(open_session.client.get, "/family/").status_code == 302
    assert as_web(Client().post, "/", {"code": harness.code}).status_code == 403
    assert run(cleanup)
    assert not Submission.objects.exists() and not FamilySession.objects.exists()
    assert not OutboxMessage.objects.filter(mode="testing").exists()
    # No pass during go-live makes a rehearsal, before the start either.
    scheduler_passes(harness, monkeypatch)
    assert rehearsal(harness.campaign) is None

    request = ProductionTransitionRequest.objects.get(pk=cleanup.request_id)
    request_cancellation(
        request_id=request.pk,
        command_id=uuid4(),
        expected_version=request.version,
        actor_id=uuid4(),
        correlation_id=uuid4(),
        admit=lambda *args: True,
    )
    scheduler_passes(harness, monkeypatch)
    assert rehearsal(harness.campaign) not in {None, first}
    assert answer(opened_by_staff(harness)).mode == "test"
    assert credentials() == before


def test_the_drafts_dates_still_change_with_an_early_rehearsal(early, monkeypatch):
    """Moving the start, with the rehearsal and an early answer present, is
    applied as before, and the form still opens under the new dates."""
    harness = early
    scheduler_passes(harness, monkeypatch)
    answer(by_code(harness))
    epoch = rehearsal(harness.campaign)
    schedule = ScheduleDefinition.objects.get()
    result = change(
        harness.service.store,
        harness.service.store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": {"start_date": "2054-10-08"},
            },
            {
                "operation": "update",
                "section": "schedules",
                "id": str(schedule.pk),
                "values": {"date": "2054-10-08"},
            },
        ],
    )
    assert result.state == "applied"
    harness.campaign.refresh_from_db()
    assert str(harness.campaign.active_configuration.start_date) == "2054-10-08"
    scheduler_passes(harness, monkeypatch)
    assert rehearsal(harness.campaign) == epoch
    assert answer(by_code(harness)).family_version == 2


@pytest.mark.parametrize("name", sorted(CHANGED))
def test_migration_self_check_refuses_each_older_function(name):
    """0231's DO block passes on the schema before 0277 and refuses it with any one
    function's older date rule, or a sign-in without SECURITY DEFINER."""
    text = MIGRATION.read_text(encoding="utf-8")
    check = re.search(r"^DO \$check\$.*?^\$check\$;", text, re.M | re.S)[0]
    record = re.search(r"^SELECT set_config\(.*?\), true\);", text, re.M | re.S)[0]
    body, older, definer = replaced(text, name)
    broken = [older + definer]
    if definer:
        broken.append(body.replace(" SECURITY DEFINER", ""))
    with connection.cursor() as cursor:
        for statement in broken:
            with transaction.atomic():
                cursor.execute(SUBMISSION_BEFORE_0277)
                cursor.execute(record)
                cursor.execute(check)
                cursor.execute(statement)
                with (
                    pytest.raises(DatabaseError, match="Migration 0231"),
                    transaction.atomic(),
                ):
                    cursor.execute(check)
                transaction.set_rollback(True)


def test_family_code_is_the_one_production_uses(early, monkeypatch):
    """The code typed in Testing is the Family's one real code."""
    family = FamilyCampaign.objects.get(campaign=early.campaign, family_duid=1)
    assert family_code(early.rings, family) == early.code
    scheduler_passes(early, monkeypatch)
    client = by_code(early).client
    assert post(client, "/family/form", {}).status_code == 200
