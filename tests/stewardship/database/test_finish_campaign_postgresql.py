"""Finish the campaign (#527) on real data, as the restricted web login.

Each count must be the one its linked page shows, so the review rows are
checked against the Stage filter of the page each link opens, the
memberships against Memberships to renew and the unsent email against Pause
and resume mail, Mail queue and Held emails. Before the close, and for any
role but Administrator, the page refuses. A late answer or a pledge decision
after the archive was downloaded turns its row back to To do. A session of
``pk-admin`` reads the same page.
"""

# ruff: noqa: F811 -- pytest resolves the imported fixtures by name.

import re
from dataclasses import asdict, replace
from datetime import timedelta
from html import unescape
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts import family_maintenance
from parishkit.stewardship.accounts import finish_campaign as finish
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.read_guards import DownloadPool, ReadLimits
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.mail_queue import read_queue
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.reports.export_models import ExportRequest
from parishkit.stewardship.responses.models import Submission

from ..census_factory import address
from ..export_urls import export_action
from ..test_financial_answers import CHECK, OPTIONS
from .admin_cli_helpers.generic import from_browser, out
from .auth_builders import signed_in
from .campaign_builders import campaign_clock, close_campaign
from .report_builders import weekly_allocated
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    load_form,
    login,
    respond,
)
from .snapshots import db_snapshots  # noqa: F401
from .task_logins import task_login, web_login
from .test_campaign_archive_download_postgresql import (  # noqa: F401
    ROUTE,
    day_two,
    reader_here,
    scenario,
    work,
)
from .test_delivery_closed_postgresql import submit_while_paused
from .test_export_views_postgresql import post, restricted_download_pool
from .test_financial_report_postgresql import pledge
from .test_financial_source_postgresql import financial_source
from .test_greyed_pages_postgresql import PAGE as BROWSER
from .test_information_followup_postgresql import search
from .test_ministry_exports_postgresql import leader
from .test_ministry_reports_postgresql import setup
from .test_open_form_postgresql import (  # noqa: F401
    open_form,
    redeem,
    two_family_service,
)
from .test_pledge_refresh_postgresql import refresh as pledge_refresh
from .test_pledge_review_postgresql import decide
from .test_renewals_postgresql import refresh
from .test_report_workspace_postgresql import read
from .test_restore_review_postgresql import released_with_holds
from .test_stuck_mail_postgresql import end_run
from .test_withdrawal_postgresql import (  # noqa: F401
    bootstrapped,
    config_role,
    ready_cleanup,
    ready_links,
    scheduled,
    setup_service,
)

pytestmark = pytest.mark.django_db(transaction=True)

URL = "/admin/campaign/finish/"
REVIEW_ROWS = ("review", "accepted", "mismatched")


def rows(body):
    """Each row by key: its state's word, its text and its counted links."""
    text = body.decode()
    # Split after the tag, so a row's words begin with its state's word.
    parts = re.split(r'data-finish-row="(\w+)">', text)[1:]
    found = {}
    for key, html in zip(parts[::2], parts[1::2], strict=True):
        html = html.split("</section>")[0]
        links = re.findall(
            r'<a href="([^"]+)">([^<]+)</a> '
            r'<span class="finish-count(?: finish-none)?" data-finish-count>'
            r"([\d,]+)</span>",
            html,
        )
        words = " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())
        found[key] = SimpleNamespace(
            words=words,
            links={
                unescape(url): (unescape(label), int(count.replace(",", "")))
                for url, label, count in links
            },
        )
    return found


def view(browser):
    """The page as the web login serves it."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, URL)
    assert response.status_code == 200, body
    assert response["Cache-Control"] == "no-store"
    return body


def stage_count(browser, url):
    """The count beside the chosen choice of the linked worklist's Stage."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, url)
    assert response.status_code == 200, url
    control = re.search(
        r'<select id="[\w-]+-stage" name="stage".*?</select>', body.decode(), re.S
    )[0]
    chosen = re.search(r"<option [^>]*selected[^>]*>([^<]*)</option>", control)[1]
    return int(re.search(r"\(([\d,]+)\)$", chosen)[1].replace(",", ""))


def enter_for(harness, browser, duid):
    """Enter a late answer for Family ``duid`` through Staff's Open form."""
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=duid)
    _, secret = open_form(browser, family.pk)
    redeemed = redeem(browser, secret)
    staff = replace(harness, client=browser, request=redeemed.wsgi_request)
    with web_login():
        form = load_form(staff)
        answers = answers_for(form)
        answers["family"]["email_opt_out"] = True
        late = respond(staff, form, answers)
    assert late.entered_by_id is not None
    return late


@pytest.fixture
def live_response_service(response_service):
    """The harness that ``two_family_service`` builds on, here with a
    Ministry, so that Memberships to renew reads each Family's answer."""
    response_service.snapshot = refresh(response_service, "2099-12-31")
    configure(response_service)
    return activate_response_service(response_service)


@pytest.fixture
def closed(response_service, google):
    """A closed campaign with one answer: a rename, a move, a request in the
    Family's own words, a Ministry joined and one kept. Returns the harness and
    the Administrator's browser."""
    harness = response_service
    harness.snapshot = refresh(harness, "2099-12-31")
    configure(harness)
    harness = activate_response_service(harness)
    client, response = login(harness.code)
    assert response.status_code == 302
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["members"]["3"]["first_name"] = "Requested"
        answers["family"]["home_address"] = address(line1="9 Census Way")
        answers["additional_information"] = "Please call this household."
        answers["ministries"]["members"]["3"] = {"join": [9], "leave": []}
        respond(harness, form, answers)
    close_campaign(harness.campaign, uuid4())
    browser, signed = signed_in()
    assert signed.status_code == 302
    return harness, browser


def checked_counts(browser, found):
    """Check each review count against its linked page; the total counted."""
    checked = 0
    for key in REVIEW_ROWS:
        for url, (label, count) in found[key].links.items():
            if url.endswith("stage=not_seen") and not count:
                continue  # A worklist offers that choice only above zero.
            # Update ParishSoft has no Stage filter: Census changes counts it.
            if "?stage=" not in url:
                url = "/admin/reports/census/?stage=ready_to_update"
            assert stage_count(browser, url) == count, (key, label)
            checked += count
    return checked


def test_each_count_is_its_linked_pages(closed):
    """Every counted link opens a page that shows the same number."""
    _, browser = closed
    found = rows(view(browser))
    # The rename, the move, the request and the join wait for review.
    assert checked_counts(browser, found) >= 4
    assert found["review"].words.startswith("To do")
    ((renewals, (_label, count)),) = found["renewals"].links.items()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = read(browser, renewals)
    assert count == 1 and f">To renew ({count})</option>".encode() in body
    assert found["renewals"].words.startswith("Look")
    assert "The earliest ends on December 31, 2099. Do this first, before" in (
        found["renewals"].words
    )


def test_a_cannot_contribute_answer_is_on_both_its_pages(response_service, google):
    """It waits on Pledges and on Limitations, and each count is its page's."""
    harness = response_service
    # Limitations needs Ministries, so the campaign asks about both.
    financial_source(
        harness,
        modules=["financial", "ministry"],
        options=map(asdict, OPTIONS),
        selected=(4,),
    )
    harness = activate_response_service(harness)
    # ParishSoft holds a pledge, so the answer differs and waits for review.
    pledge_refresh(harness, "300.00")
    with web_login():
        pledge(
            harness,
            load_form(harness),
            annual_pledge="",
            frequency="",
            shares={},
            cannot_give=True,
        )
    close_campaign(harness.campaign, uuid4())
    browser, _ = signed_in()
    found = rows(view(browser))
    assert checked_counts(browser, found) == 2
    assert {label for label, count in found["review"].links.values() if count} == {
        "Pledges: To review",
        "Limitations: To review",
    }


def test_a_membership_that_ended_is_counted_with_no_date(closed):
    """ParishSoft no longer sends it, so no date is left to name: it still
    waits, and the row says that it has ended."""
    harness, browser = closed
    refresh(harness, "2099-12-31", lapsed=True)
    found = rows(view(browser))["renewals"]
    ((_label, count),) = found.links.values()
    assert count == 1 and found.words.startswith("Look")
    assert "1 has already ended. Do this first." in found.words
    assert "ends on" not in found.words


def test_the_page_names_no_family_and_records_nothing(closed):
    """Counts and links only, and a read leaves no event of its own."""
    harness, browser = closed
    before = AuditEvent.objects.count()
    text = view(browser).decode()
    main = text[text.index('id="finish-checklist"') :]
    assert "Requested" not in main and "9 Census Way" not in main
    assert "Please call" not in main and harness.code not in main
    assert "/admin/reports/families/" not in main
    assert "<form" not in main[: main.index("</main>")]
    assert AuditEvent.objects.count() == before


def test_before_the_close_the_page_says_why(response_service, google):
    """While the campaign runs, the menu's reason answers, as a 409."""
    setup(response_service)
    browser, signed = signed_in()
    assert signed.status_code == 302
    response = browser.get(URL, **BROWSER)
    assert response.status_code == 409
    assert b"The campaign has not closed yet." in response.content
    assert b"data-finish-row" not in response.content


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_only_an_administrator_may_open_it(response_service, google, role):
    """Staff and Ministry leaders are refused, and their menu never names it."""
    harness = setup(response_service)
    browser, _, _, _ = leader(harness, google, roles=(role,))
    close_campaign(harness.campaign, uuid4())
    response = browser.get(URL)
    assert response.status_code == 403
    assert b"data-finish-row" not in response.content
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, home = read(browser, "/admin/")
    assert b"Finish the campaign" not in home


def test_a_campaign_nobody_answered_has_no_archive_to_download(
    response_service, google
):
    """There is no file, so the row does not ask for one."""
    harness = activate_response_service(response_service)
    close_campaign(harness.campaign, uuid4())
    browser, _ = signed_in()
    archive = rows(view(browser))["archive"].words
    assert archive.startswith("Done") and "No Family answered" in archive


def test_emails_undecided_since_a_restore_are_counted(auth_service, google):
    """What Held emails lists is unsent too, whatever the queue holds."""
    released_with_holds(auth_service)
    with web_login():
        found = finish._held(
            SimpleNamespace(mode="production"), Campaign.objects.get(), None
        )
    assert found["undecided"] == 8


def shown_held(campaign):
    """The Held count that Pause and resume mail shows for ``campaign``."""
    read = commands.read_inventory(campaign.pk)
    return commands.shown_inventory(*read)["held"]


def test_mail_paused_at_the_close_is_counted_as_not_sent(scheduled, settings):
    """A receipt and report emails held at the close: Email not sent yet is To
    do, with the numbers that Pause and resume mail and Mail queue show. One
    that then fails before it is sent is Failed on both (#3734), so it moves
    to the next row."""
    item = scheduled
    opened = item.campaign.active_configuration.starts_at
    with campaign_clock(opened + timedelta(hours=1)):
        with web_login():
            _, token = commands.preview_pause(*item.arguments, reason="Review mail")
            commands.confirm(*item.arguments, token=token)
        submit_while_paused(item, settings)
    with campaign_clock(opened + timedelta(days=9)):
        weekly_allocated(
            SimpleNamespace(campaign=item.campaign, service=item.arguments[1])
        )
        close_campaign(item.campaign, uuid4())
    ended = item.campaign.active_configuration.ends_at
    with campaign_clock(ended + timedelta(hours=1)), web_login():
        held = shown_held(item.campaign)
        queue = read_queue(SystemConfiguration.objects.get().mode)
        body = item.browser.get(URL).content
    found = rows(body)["held"]
    assert held > 0 and found.words.startswith("To do")
    assert found.links == {
        reverse("admin:delivery_control"): ("Pause and resume mail", held),
        reverse("admin:mail_queue"): (
            "Mail queue",
            queue.total - queue.column("paused"),
        ),
        reverse("admin:held_emails"): ("Held emails", 0),
    }
    with campaign_clock(ended + timedelta(hours=1)):
        message = OutboxMessage.objects.filter(
            campaign=item.campaign, pause_hold__isnull=False, state="pending"
        ).first()
        end_run(message.pk)
        with web_login():
            assert shown_held(item.campaign) == held - 1
            after = rows(item.browser.get(URL).content)
    pause = reverse("admin:delivery_control")
    assert after["held"].links[pause] == ("Pause and resume mail", held - 1)
    failed = f"{reverse('admin:deliveries')}?state=needs_attention&mode=production"
    assert after["uncertain"].links == {failed: ("Sent mail", 1)}
    assert after["uncertain"].words.startswith("Look")


@pytest.mark.parametrize("change", ["answer", "decision"])
def test_a_change_after_the_download_is_to_do_again(
    scenario, settings, tmp_path, change
):
    """The final archive's row turns from To do to Look once it is downloaded,
    naming who and when, and back to To do after a late answer or a pledge
    decision, with the reason while no new file can be made."""
    harness, _ready, browser, actor = scenario
    close_campaign(harness.campaign, actor)
    root = tmp_path / "archive-reports"
    root.mkdir(mode=0o700)
    settings.STEWARDSHIP_REPORTS_ROOT = root
    settings.STEWARDSHIP_DOWNLOAD_POOL = DownloadPool(ReadLimits(process_pool_size=1))
    fields = {"request_key": str(uuid4())}
    with day_two(harness), task_login(ServiceRole.WEB, exact=True, reconnect=True):
        job = post(browser, ROUTE, fields)["Location"]
    work(harness, ExportRequest.objects.get(request_key=fields["request_key"]), root)
    before = rows(view(browser))["archive"].words
    assert before.startswith("To do") and "Not downloaded yet." in before
    with restricted_download_pool(settings):
        response, _ = search(browser, export_action(job, "download"), {})
    assert response.status_code == 200
    found = rows(view(browser))
    assert found["archive"].words.startswith("Look")
    assert "Downloaded by" in found["archive"].words
    assert "Keep it in the parish's restricted archive folder." in (
        found["archive"].words
    )
    outdated = "An answer or a pledge decision came after the last download."
    if change == "decision":
        pledged = Submission.objects.get(family__family_duid=1, mode="live")
        decide(harness, actor, "accept", [pledged])
        after = rows(view(browser))["archive"].words
        assert after.startswith("To do") and outdated in after
        return
    waiting = sum(count for _, count in found["review"].links.values())
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    late = harness.campaign.active_configuration.ends_at + timedelta(days=1)
    with campaign_clock(late):
        _, secret = open_form(browser, family.pk)
        redeemed = redeem(browser, secret)
        staff = replace(harness, client=browser, request=redeemed.wsgi_request)
        with web_login():
            form = load_form(staff)
            late_answer = pledge(
                staff,
                form,
                annual_pledge="999",
                frequency="annual",
                shares={CHECK: ""},
            )
        after = rows(view(browser))
    assert late_answer.entered_by_id == actor
    assert after["archive"].words.startswith("To do")
    assert outdated in after["archive"].words
    assert "Available tomorrow: a response was entered today" in (
        after["archive"].words
    )
    assert after["review"].words.startswith("To do")
    assert sum(count for _, count in after["review"].links.values()) >= waiting


def test_more_answers_cost_no_more_statements(two_family_service, google, monkeypatch):
    """The page runs as many statements after another Family's late answer,
    with Ministries on, whose renewals are read from every answer."""
    # Cached for seconds per process: its expiry would add an unrelated read.
    monkeypatch.setattr(family_maintenance, "CACHE_SECONDS", 3600)
    harness = two_family_service
    client, response = login(harness.code)
    own = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(own)
        respond(own, form, answers_for(form))
    close_campaign(harness.campaign, uuid4())
    ended = harness.campaign.active_configuration.ends_at
    with campaign_clock(ended + timedelta(days=3)):
        admin, _ = signed_in()

        def cost():
            """How many statements one view of the page runs, and its rows."""
            with (
                task_login(ServiceRole.WEB, exact=True, reconnect=True),
                CaptureQueriesContext(connection) as queries,
            ):
                response, body = read(admin, URL)
            assert response.status_code == 200
            return len(queries), rows(body)

        # The first late answer changes what the archive's row reads.
        enter_for(harness, admin, 1)
        cost()  # Fill per-process caches first.
        before, found = cost()
        assert found["renewals"].links  # The memberships were counted.
        enter_for(harness, admin, 4)
        assert cost()[0] == before


def test_reading_it_again_renews_no_sign_in(closed):
    """The re-read on return is passive: the session's activity stays."""
    _, browser = closed
    view(browser)
    before = PortalSession.objects.get(revoked_at__isnull=True).last_activity_at
    with web_login():
        response = browser.get(URL, HTTP_X_PARISHKIT_READ="passive")
    assert response.status_code == 200
    after = PortalSession.objects.get(revoked_at__isnull=True).last_activity_at
    assert after == before


def test_pk_admin_reads_the_page(closed, monkeypatch, tmp_path):
    """``pk-admin get finish_campaign`` reads it as it reads every page: its
    links by page, and its text."""
    run, secret = from_browser(monkeypatch, tmp_path)
    code, page, summary = out(run, "get", "finish_campaign", secret=secret)
    assert code == 0, summary
    names = {link["page"] for link in page["links"]}
    assert {"memberships_to_renew", "delivery_control", "census_changes"} <= names
    code, text, err = run.raw("get", "finish_campaign", "--text", secret=secret)
    assert code == 0, err
    assert b"Finish the answers" in text and b"Final archive file" in text


def test_pk_admin_is_told_why_before_the_close(
    response_service, google, monkeypatch, tmp_path
):
    """A command session gets the menu's reason too, which the access gate
    leaves to the view."""
    setup(response_service)
    signed_in()
    run, secret = from_browser(monkeypatch, tmp_path)
    code, page, summary = out(run, "get", "finish_campaign", secret=secret)
    assert code == 1 and page is None
    assert summary["error"]["code"] == "not_available", summary
