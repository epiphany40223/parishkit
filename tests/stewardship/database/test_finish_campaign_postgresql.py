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

import base64
import hashlib
import io
import json
import re
from dataclasses import asdict, replace
from datetime import timedelta
from html import unescape
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection
from django.db.models import F
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from parishkit.stewardship.accounts import (
    campaign_setup_file,
    campaign_setup_reader,
    family_maintenance,
    hosted_file_storage,
)
from parishkit.stewardship.accounts import delivery_control_commands as commands
from parishkit.stewardship.accounts import finish_campaign as finish
from parishkit.stewardship.accounts.branding_files import create_bundle
from parishkit.stewardship.accounts.branding_models import BrandingAsset, BrandingBundle
from parishkit.stewardship.accounts.configuration_models import (
    AppliedConfigurationVersion,
)
from parishkit.stewardship.accounts.hosted_file_models import HostedFile
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.read_guards import DownloadPool, ReadLimits
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.mail_queue import read_queue
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.reports.export_models import ExportRequest
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.web.content import prepare_content, prepare_graphics

from ..census_factory import address
from ..content_factory import content
from ..export_urls import export_action
from ..test_financial_answers import CHECK, OPTIONS
from .admin_cli_helpers.generic import from_browser, out
from .auth_builders import signed_in
from .campaign_builders import campaign_clock, change, close_campaign, restored_runtime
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
from .test_pledge_refresh_postgresql import ANSWER, accepted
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


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    """The deployment's media folder, which every real site has."""
    settings.STEWARDSHIP_MEDIA_ROOT = tmp_path / "site-media"
    settings.STEWARDSHIP_MEDIA_ROOT.mkdir(mode=0o700)


URL = "/admin/campaign/finish/"
SETUP_FILE = URL + "setup-file/"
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
    # To renew, then Leave to review.
    (renewals, (_label, count)), (_url, (_, undecided)) = found[
        "renewals"
    ].links.items()
    assert undecided == 0
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = read(browser, renewals)
    assert count == 1 and f">To renew ({count})</option>".encode() in body
    assert found["renewals"].words.startswith("Look")
    assert "The earliest ends on December 31, 2099. Do this first, before" in (
        found["renewals"].words
    )


def test_the_lists_for_later_open_whole(closed):
    """Each link opens its list with everything chosen, and a campaign without
    pledges or questions of its own links neither (#4244)."""
    _, browser = closed
    text = view(browser).decode().split('data-finish-row="lists">')[1]
    links = re.findall(
        r'<a href="/admin/reports/([^"]+)">', text.split("data-finish-row")[0]
    )
    chosen = {
        "census/?stage=all": '<option value="all" selected>Every stage',
        "ministries/?stage=all": '<option value="all" selected>Every stage',
        "information/?stage=history": '<option value="history" selected>History',
        "limitations/?stage=all": '<option value="all" selected>Every stage',
        "memberships-to-renew/?status=all": '<option value="all" selected>Every',
        "families/?responses=yes": 'name="responses" value="yes" checked',
    }
    assert links == list(chosen)
    for url, control in chosen.items():
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response, body = read(browser, f"/admin/reports/{url}")
        assert response.status_code == 200, url
        assert control in body.decode(), url


def test_a_cannot_contribute_answer_is_on_both_its_pages(response_service, google):
    """It waits on Pledges and on Limitations, and each count is its page's."""
    harness = response_service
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


def test_a_confirmed_pledge_typed_twice_is_counted_and_listed(response_service, google):
    """After the close: none, then one, and its link shows that Family (#4459).
    No review count moves. Once a refresh can't prove its giving read, the row says
    Could not check, never none."""
    harness, _submission = accepted(response_service)
    close_campaign(harness.campaign, uuid4())
    browser, _ = signed_in()
    url = f"{reverse('admin:pledges_to_enter')}?stage=amount_changed"
    label = "Pledges: Confirmed, amount changed"
    counted = []
    for amounts in ((ANSWER,), (ANSWER, ANSWER)):
        pledge_refresh(harness, *amounts)
        found = rows(view(browser))
        links = found["mismatched"].links
        counted.append(links.pop(url))
        assert stage_count(browser, url) == counted[-1][1]
        assert not any(count for _, count in links.values())
        assert "Could not check" not in found["mismatched"].words
        assert found["accepted"].words.startswith("Done")
    assert counted == [(label, 0), (label, 1)]
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = read(browser, url)
    text = body.decode()
    assert "$2,469.00" in text and "changed after this was Confirmed" in text
    for unproven in ({"covered": False}, {"digest": "0" * 64}):
        pledge_refresh(harness, ANSWER, ANSWER, **unproven)
        row = rows(view(browser))["mismatched"]
        assert url not in row.links and f"{label} Could not check" in row.words


def test_a_membership_that_ended_is_counted_with_no_date(closed):
    """ParishSoft no longer sends it, so no date is left to name: it still
    waits, and the row says that it has ended."""
    harness, browser = closed
    refresh(harness, "2099-12-31", lapsed=True)
    found = rows(view(browser))["renewals"]
    (_label, count), (_, undecided) = found.links.values()
    assert (count, undecided) == (1, 0) and found.words.startswith("Look")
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
    # The whole directory is linked, never one Family's page.
    assert not re.search(r"/admin/reports/families/[^?\"]", main)
    # Its one form downloads next year's starting file.
    assert main[: main.index("</main>")].count("<form") == 1
    assert AuditEvent.objects.count() == before


def download(browser):
    """Post the starting file's form as the web login serves it."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return post(browser, SETUP_FILE)


def setup_events():
    """The context of each recorded download of the starting file, in order."""
    return list(
        AuditContext.objects.filter(event__event_type="campaign_setup_file_downloaded")
        .order_by("event__created_at")
        .values_list("context", flat=True)
    )


def logos(store, media):
    """Choose stored logos for the parish, as the installer does; their bundle."""
    actor, version = uuid4(), store.active()
    bundle = BrandingBundle.objects.create(
        owner_id=actor,
        actor_id=actor,
        session_id=uuid4(),
        base=AppliedConfigurationVersion.objects.get(digest=version.digest),
        expires_at=database_now() + timedelta(hours=1),
        correlation_id=uuid4(),
    )
    drawn = io.BytesIO()
    Image.new("RGB", (150, 80), "blue").save(drawn, format="PNG")
    drawn.seek(0)
    receipts = create_bundle(media, bundle.pk, prepare_graphics(drawn))
    for one in receipts:
        BrandingAsset.objects.create(
            id=one.reference,
            bundle=bundle,
            label=one.label,
            width=one.width,
            height=one.height,
            size=one.size,
            sha256=one.sha256,
            actor_id=actor,
            correlation_id=uuid4(),
        )
    BrandingBundle.objects.filter(pk=bundle.pk).update(
        state="ready", version=F("version") + 1, actor_id=actor
    )
    parish = store.active().document()["sections"]["parish"][0]
    patch = {
        "operation": "update",
        "section": "parish",
        "id": parish["id"],
        "values": {"branding": {one.label: str(one.reference) for one in receipts}},
    }
    assert change(store, store.active(), actor, [patch]).state == "applied"
    return media / "branding" / bundle.pk.hex


@pytest.fixture
def with_texts(response_service, google, settings):
    """A campaign whose Welcome page links a stored document and says a year,
    with logos. Returns the harness, the Administrator's browser, the document's
    bytes and the logos' folder."""
    data = b"%PDF-1.4 made up\n%%EOF\n"
    row = HostedFile.objects.create(
        slug="guide",
        original_name="Guide.pdf",
        kind="pdf",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        token="g" * 43,
        uploaded_by_id=uuid4(),
    )
    media = settings.STEWARDSHIP_MEDIA_ROOT
    hosted_file_storage.write(media, row.pk, data)
    harness = response_service
    harness.snapshot = refresh(harness, "2099-12-31")
    configure(harness)
    link = f"https://campaign.example.org/files/{row.token}"
    prepared = prepare_content(
        f'<p>Since 1950. <a href="{link}">Guide</a></p>',
        text=f"Since 1950. Guide: {link}",
    )
    owner = str(harness.campaign.pk)
    welcome = content(owner, html=prepared.html, text=prepared.text)
    patch = [
        {"operation": "add", "section": "content", **welcome},
        {
            "operation": "update",
            "section": "campaigns",
            "id": owner,
            "values": {"content_versions": {"welcome": welcome["id"]}},
        },
    ]
    store = harness.service.store
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    folder = logos(store, media)
    harness = activate_response_service(harness)
    close_campaign(harness.campaign, uuid4())
    browser, signed = signed_in()
    assert signed.status_code == 302
    return harness, browser, data, folder


def test_the_starting_file_downloads_and_the_row_says_so(with_texts):
    """The web login makes the file, records it by counts and digest alone, and
    the page then says who has it."""
    harness, browser, data, _ = with_texts
    before = rows(view(browser))["setup_file"].words
    assert before.startswith("To do") and "Not downloaded yet." in before
    assert "Family welcome: a year (“1950”)" in before
    response = download(browser)
    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    assert response["Cache-Control"] == "no-store"
    assert response["Content-Disposition"].startswith(
        'attachment; filename="stewardship-campaign-setup-2055.json"'
    )
    made = json.loads(response.content)
    # The Ministries' names are ParishSoft's, read by the web login.
    assert [one["number"] for one in made["campaign"]["ministries"]] == [4, 9]
    assert all(one["name"] for one in made["campaign"]["ministries"])
    found = {one["key"]: one for one in made["pictures"]}
    assert set(found) == {
        "file.guide",
        *(f"logo.{size}" for size in ("large", "menu", "icon", "favicon")),
    }
    assert base64.b64decode(found["file.guide"]["data"]) == data
    welcome = next(one for one in made["texts"] if one["key"] == "page.welcome")
    assert "{{ file.guide }}" in welcome["html"] and "/files/" not in welcome["text"]
    # Next year's site reads the same setup from it, and leaves nothing out.
    checked = campaign_setup_reader.read(response.content)
    assert {**made, **checked.setup} == made
    assert not checked.left and len(checked.pictures) == 5
    text = response.content.decode()
    for private in (str(harness.campaign.pk), harness.code, "admin@example.org"):
        assert private not in text
    (event,) = setup_events()
    assert event["count"] == 0 and event["matching_count"] == 5
    assert event["file_size"] == len(response.content)
    assert set(event) == {
        "outcome",
        "count",
        "matching_count",
        "file_size",
        "file_fingerprint",
    }
    after = rows(view(browser))["setup_file"].words
    assert after.startswith("Look") and "Downloaded by" in after


def test_a_changed_setup_is_to_do_again(with_texts):
    """A text saved after the download, read by the page from the setup now."""
    harness, browser, *_ = with_texts
    assert download(browser).status_code == 200
    assert rows(view(browser))["setup_file"].words.startswith("Look")
    receipt = prepare_content("<p>Thank you.</p>", text="Thank you.")
    added = content(
        str(harness.campaign.pk),
        kind="email",
        slot="confirmation",
        html=receipt.html,
        text=receipt.text,
    )
    store = harness.service.store
    patch = [{"operation": "add", "section": "content", **added}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    words = rows(view(browser))["setup_file"].words
    assert words.startswith("To do")
    assert "The setup has changed since the last download." in words
    made = json.loads(download(browser).content)
    assert "Thank you." in {one.get("text") for one in made["texts"]}
    assert rows(view(browser))["setup_file"].words.startswith("Look")


def test_a_lost_picture_is_named_and_never_looks_finished(with_texts):
    """A file that is gone shows before a download. One whose bytes changed shows
    after it, and again once it is put right, as the kept file lacks it."""
    _, browser, _, folder = with_texts
    menu, icon = folder / "menu.png", folder / "icon.png"
    kept = menu.read_bytes()
    menu.unlink()
    words = rows(view(browser))["setup_file"].words
    assert words.startswith("To do") and "then download the file: Menu" in words
    menu.write_bytes(kept)
    menu.chmod(0o600)
    whole = icon.read_bytes()
    icon.write_bytes(bytes(len(whole)))
    assert "at the last download" not in rows(view(browser))["setup_file"].words
    made = json.loads(download(browser).content)
    assert [one["key"] for one in made["left_out"]["pictures"]] == ["logo.icon"]
    assert setup_events()[-1]["count"] == 1
    words = rows(view(browser))["setup_file"].words
    assert words.startswith("To do")
    assert "1 picture or document could not be read at the last download" in words
    icon.write_bytes(whole)
    assert rows(view(browser))["setup_file"].words.startswith("To do")
    assert download(browser).status_code == 200
    assert rows(view(browser))["setup_file"].words.startswith("Look")


def test_one_starting_file_is_made_at_a_time(closed):
    """A second download, from any process, is told to try again in a moment."""
    _, browser = closed
    other = connection.copy()
    try:
        with other.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_lock(%s,%s)", campaign_setup_file.SETUP_FILE_LOCK
            )
        response = download(browser)
        assert response.status_code == 409
        assert b"Try again in a moment." in response.content
        assert setup_events() == []
    finally:
        other.close()
    assert download(browser).status_code == 200


def test_the_starting_file_is_refused_before_the_close(response_service, google):
    """While the campaign runs: the menu's reason, no file and no event."""
    setup(response_service)
    browser, _ = signed_in()
    response = download(browser)
    assert response.status_code == 409
    assert b"The campaign has not closed yet." in response.content
    assert setup_events() == []


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_only_an_administrator_may_download_it(response_service, google, role):
    """Staff and Ministry leaders are refused, and nothing is recorded."""
    harness = setup(response_service)
    browser, _, _, _ = leader(harness, google, roles=(role,))
    close_campaign(harness.campaign, uuid4())
    assert download(browser).status_code == 403
    assert setup_events() == []


def test_a_restore_under_review_gives_no_starting_file(closed, monkeypatch):
    """Refused by the gate, and by the view when the restore begins while the
    file is made."""
    _, browser = closed
    write = campaign_setup_file.write
    began = []

    def restored(*args, **values):
        """A restore begins once the file is made."""
        review = restored_runtime(timezone.now())
        review.__enter__()
        began.append(review)
        return write(*args, **values)

    monkeypatch.setattr(campaign_setup_file, "write", restored)
    try:
        # The test's own login: the fixture needs the schema's owner.
        assert post(browser, SETUP_FILE).status_code == 503
        assert len(began) == 1
        assert download(browser).status_code == 503
        assert len(began) == 1
    finally:
        for review in began:
            review.__exit__(None, None, None)
    assert setup_events() == []


def test_the_starting_file_is_a_post_without_filters(closed):
    """A link or another tab's address never makes it."""
    _, browser = closed
    assert browser.get(SETUP_FILE).status_code == 405
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        assert post(browser, SETUP_FILE + "?campaign=1").status_code == 400
    assert setup_events() == []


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


def test_pk_admin_saves_the_starting_file(closed, monkeypatch, tmp_path):
    """``pk-admin post`` of the page's form writes the browser's own file."""
    run, secret = from_browser(monkeypatch, tmp_path)
    code, payload, err = run.raw(
        *("post", "finish_campaign", "--form", "campaign-setup-file"),
        *("--out", "-"),
        secret=secret,
    )
    assert code == 0, err
    assert json.loads(payload)["format"] == campaign_setup_file.FORMAT
    assert len(setup_events()) == 1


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
