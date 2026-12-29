"""Load ParishSoft data, step 2 of the Campaign setup stepper (#1404 PR 5).

Real Google sessions, the restricted web role and the real refresh page:
while the current campaign is a Testing draft, Refresh from ParishSoft is
the stepper's Load ParishSoft data, which shows exactly one state: not
loaded (the load button), loading (the refresh's stage boxes following the
run, no button and no Continue), loaded (the Family count and Continue) or
failed (See what went wrong and Try again), with no
queue wording; a failed load says so on every other step too; once
loaded, Refresh now follows a later refresh and never undoes the step
(#4192); the
campaign's Families complete the step; outside the stepper the page is
unchanged. A campaign just created already shows the load the system starts
for it, before that refresh is requested (#1951).
"""

import re
from datetime import timedelta
from uuid import uuid4

import pytest
from django.test import Client
from django.urls import resolve, reverse
from django.utils import timezone

from parishkit.stewardship.accounts import campaign_wizard, refresh_views
from parishkit.stewardship.accounts.campaign_wizard import LOAD_START_WAIT
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.stages import QUEUED
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.family_identity import FamilyStatus
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.source.canonical import canonical_payload
from parishkit.stewardship.source.families_lost import FamiliesLost
from parishkit.stewardship.source.refresh_models import SourceRefreshRequest
from parishkit.stewardship.source.requests import TASK_TYPE

from ..source_samples import family
from . import refresh_harness
from .auth_builders import signed_in, unguarded
from .campaign_builders import command
from .credential_builders import keys, populate
from .leader_builders import grant_role
from .source_builders import pages
from .task_logins import task_login
from .test_campaign_stepper_postgresql import status_of, stepper
from .test_share_views_postgresql import setup
from .test_source_snapshots_postgresql import source_singletons  # noqa: F401

pytestmark = pytest.mark.django_db(transaction=True)
URL = reverse("admin:source_refresh")
# The step's own passive status while the system's load is awaited (#1951).
AWAITED = reverse("admin:campaign_load_status")
NO_FAMILIES = "The campaign's ParishSoft data loaded, but no Families matched."
NOT_LOADED = "This campaign's ParishSoft data hasn't been loaded yet."
LOADING = "Loading the campaign's ParishSoft data…"
# The step's own button before any load.
START = 'data-campaign-load-start class="btn btn-primary">'
OFFER = f"{START}Load the campaign's ParishSoft data</button>"
# The regular page's wording, never drawn on the step.
QUEUE = "No second refresh starts beside it"


def web():
    """Every browser request runs under the real restricted web role."""
    return task_login(ServiceRole.WEB, exact=True, reconnect=True)


def page(browser, path=URL):
    """One page, read under the web role, as text."""
    with web():
        response = browser.get(path)
    assert response.status_code == 200
    return response.content.decode()


def actions(html):
    """The stepper's action row at the bottom of the page."""
    match = re.search(r'<div id="campaign-step-actions".*?</div>', html, flags=re.S)
    return match.group(0)


def refresh_run(state, kind="full", **fields):
    """Seed one ParishSoft refresh run in ``state``, as the worker leaves it.

    Seeded as only a superuser could (the task tables' guards admit only
    their own owners), with the run as its own retry root and a request of
    the given ``kind`` ("full" or "delta"). ``fields`` sets other columns,
    such as an earlier ``created_at``.
    """
    task, request = uuid4(), uuid4()
    canonical, digest = canonical_payload({"campaign_id": None, "periods": []})
    with unguarded():
        TaskRun.objects.create(
            id=task,
            root_id=task,
            task_type=TASK_TYPE,
            state=state,
            domain_request_id=request,
            **fields,
        )
        SourceRefreshRequest.objects.create(
            id=request,
            task_root_id=task,
            configuration_id=SystemConfiguration.objects.get().active_configuration_id,
            organization_id=12345,
            kind=kind,
            window_canonical=canonical,
            window_digest=digest,
        )
    return task


def aged(row):
    """Make the campaign older than the wait for the system's own load.

    A campaign created less than ``LOAD_START_WAIT`` ago with no full
    refresh shows the load the scheduler is about to start (#1951); one
    older than that, whose load the scheduler did not start, offers the
    button. Seeded as only a superuser could: the creation time is fixed.
    """
    with unguarded():
        Campaign.objects.filter(pk=row.pk).update(
            created_at=row.created_at - LOAD_START_WAIT - timedelta(seconds=1)
        )


def state(html):
    """The step's one state, as its status region names it."""
    return re.search(r'data-campaign-load-state="([a-z]+)"', html).group(1)


def summary(html):
    """The load region's visible summary line, without its sizing copies.

    The region also draws invisible, aria-hidden copies of every state's
    wording to size that line (#1618), so wording checks read the line itself.
    """
    return re.search(
        r'<p class="campaign-load-summary"[^>]*>(.*?)</p>', html, re.DOTALL
    ).group(1)


def test_load_step_shows_one_state_at_a_time(auth_service, google):
    """Not loaded, then loading with no button, then loaded (PR 5, D2.1)."""
    row, _, _ = setup(auth_service.store)
    aged(row)
    browser, _ = signed_in()
    html = page(browser)
    region = stepper(html.encode())
    assert "Step 2 of 8:" in region
    assert "<strong>Load ParishSoft data</strong>" in region
    assert status_of(region, "Load ParishSoft data") == "Current step. Not done yet"
    # Not loaded: the line, every stage box waiting, and the load button,
    # which acts in place and also redraws the action row.
    assert state(html) == "offer" and NOT_LOADED in summary(html)
    assert html.count('data-stage-state="waiting"') == 5
    assert OFFER in html
    assert 'data-in-place-only="campaign-step-actions"' in html
    assert ">Refresh now<" not in html and QUEUE not in html
    # The step draws no load notice of its own above the page.
    assert "data-campaign-load " not in html and "data-campaign-load>" not in html
    row_html = actions(html)
    assert f'href="{reverse("admin:campaign_settings")}"' in row_html
    assert "data-campaign-continue" not in row_html
    # Just requested, no worker has the run yet: Start the load is in
    # progress and the line after the boxes says it waits (#1916).
    refresh_run("queued")
    html = page(browser)
    assert state(html) == "loading" and LOADING in summary(html)
    assert 'data-load-stage="start" data-stage-state="active"' in html
    assert 'data-load-stage="fetching" data-stage-state="waiting"' in html
    assert f"data-campaign-load-count>{QUEUED}</p>" in html
    # Loading: the boxes follow the run, polled through its passive status
    # (?view=load); no button at all, and no Continue until it is loaded.
    claimed = timezone.now()
    task = refresh_run(
        "running",
        phase="staging",
        progress_current=10,
        progress_total=40,
        # A claimed run, as the worker leaves it (task_claim_shape).
        attempt=1,
        fence=1,
        worker_id=uuid4(),
        heartbeat_at=claimed,
        lease_expires_at=claimed + timedelta(minutes=5),
    )
    html = page(browser)
    assert state(html) == "loading" and LOADING in summary(html)
    status = reverse("admin:background_task_status", args=[task]) + "?view=load"
    assert f'data-live-url="{status}"' in html and "data-live-pending" in html
    assert 'data-load-stage="fetching" data-stage-state="done"' in html
    assert 'data-load-stage="staging" data-stage-state="active"' in html
    assert (
        "data-campaign-load-start" not in html
        and "<button"
        not in (
            html[html.index('id="refresh-run"') :].split('id="campaign-step-actions"')[
                0
            ]
        )
    )
    assert ">Refresh now<" not in html and QUEUE not in html
    assert "data-campaign-continue" not in actions(html)
    # The poll draws the same region from the run alone, and is passive:
    # polling never renews the session's idle time (#1517 review, L4).
    before = PortalSession.objects.get().last_activity_at
    for _ in range(2):
        polled = page(browser, status)
        assert state(polled) == "loading" and "data-live-pending" in polled
        assert 'data-load-stage="staging" data-stage-state="active"' in polled
    assert PortalSession.objects.get().last_activity_at == before
    # Every other step says the data is loading.
    content = page(browser, reverse("admin:content_catalog"))
    assert "ParishSoft data is loading; going live waits for it." in content
    # Outside the stepper (the campaign is no longer a draft) the page is
    # the ordinary Refresh from ParishSoft, with Refresh now and its wording.
    command(row, uuid4(), Action.ACTIVATE)
    html = page(browser)
    assert stepper(html.encode()) is None and NOT_LOADED not in html
    assert "data-campaign-load-state" not in html and ">Refresh now<" in html
    assert "data-in-place-only " in html or "data-in-place-only data-in" in html


def test_failed_load_says_so_and_offers_try_again(auth_service, google):
    """A failed load is named on the step and every other one (PR 5, L6)."""
    setup(auth_service.store)
    browser, _ = signed_in()
    task = refresh_run("failed")
    task_link = f'href="{reverse("admin:background_task_page", args=[task])}"'
    html = page(browser)
    assert "The campaign's ParishSoft data did not load." in html
    assert task_link in html
    assert state(html) == "failed" and ">See what went wrong<" in html
    assert f"{START}Try again</button>" in html
    assert 'data-stage-state="failed"' in html and ">Refresh now<" not in html
    assert "data-campaign-continue" not in actions(html)
    content = page(browser, reverse("admin:content_catalog"))
    assert "The campaign's ParishSoft data did not load." in content
    assert task_link in content and ">Try again<" in content
    assert '<input type="hidden" name="return_step" value="content">' in content
    # A cancelled run after it says nothing (#4198): the last one that ended
    # by itself did fail. A newer run under way replaces it.
    refresh_run("cancelled")
    html = page(browser)
    assert state(html) == "failed" and task_link in html
    refresh_run("queued")
    html = page(browser)
    assert state(html) == "loading" and "did not load" not in summary(html)
    assert "data-campaign-continue" not in actions(html)


def test_families_complete_the_load_step(auth_service, google):
    """The campaign's Families complete the step, with no stored review."""
    row, _, _ = setup(auth_service.store)
    browser, _ = signed_in()
    refresh_run("succeeded")
    populate(row, keys(), [FamilyStatus(1, True, True, True, True)])
    html = page(browser)
    region = stepper(html.encode())
    assert status_of(region, "Load ParishSoft data") == "Current step. Completed"
    assert "2 of 8 steps completed" in region
    assert "did not load" not in summary(html)
    assert "data-campaign-load-start" not in html
    # Loaded: every box done, the Family count, and Continue.
    assert state(html) == "loaded" and html.count('data-stage-state="done"') == 5
    assert "The campaign's ParishSoft data is loaded." in summary(html)
    assert re.search(r"data-campaign-load-count>1 Family[,.]", html)
    # The one button there is Refresh now, secondary to Continue (#4192).
    region = html[html.index('id="refresh-run"') :]
    region = region.split('id="campaign-step-actions"')[0]
    assert region.count("<button") == 1
    assert re.search(r"<button[^>]*button-secondary[^>]*>Refresh now</button>", region)
    assert "Continue to Share options</a>" in actions(html)
    # Every other step drops the load notice, and Home goes on past it.
    assert "data-campaign-load" not in page(browser, reverse("admin:content_catalog"))
    assert "Continue campaign setup: Share options" in page(browser, "/admin/")


def finished_step(html):
    """Assert that the step is done, with Continue, and the refresh button."""
    region = stepper(html.encode())
    assert status_of(region, "Load ParishSoft data") == "Current step. Completed"
    assert "2 of 8 steps completed" in region
    assert "Continue to Share options</a>" in actions(html)
    assert ">Refresh now</button>" in html and "data-campaign-load-start" not in html


def test_refresh_now_follows_its_run_and_the_step_stays_done(auth_service, google):
    """Refresh now on the loaded step asks for one refresh and follows it (#4192).

    A second press joins the waiting run; no other step and not Home say
    that the data is loading or did not load, whatever the refresh does.
    """
    row, _, _ = setup(auth_service.store)
    populate(row, keys(), [FamilyStatus(1, True, True, True, True)])
    browser, _ = signed_in()
    assert state(page(browser)) == "loaded"

    def press():
        """Post the page's own form, as the button does; return its run."""
        key = re.search(r'name="request_key" value="([^"]+)"', page(browser)).group(1)
        token = browser.cookies["pk_admin_csrf"].value
        with web():
            answer = browser.post(
                URL, {"request_key": key, "csrfmiddlewaretoken": token}
            )
        assert answer.status_code == 302, answer.content
        assert answer["Location"] == URL + "#refresh-run"
        return SourceRefreshRequest.objects.get().task_root_id

    root = press()
    html = page(browser)
    assert state(html) == "refreshing"
    assert "The data loaded before stays in use." in summary(html)
    assert f"data-campaign-load-count>{QUEUED}</p>" in html
    status = reverse("admin:background_task_status", args=[root]) + "?view=later"
    assert f'data-live-url="{status}"' in html and "data-live-pending" in html
    finished_step(html)
    assert press() == root
    assert TaskRun.objects.filter(task_type=TASK_TYPE).count() == 1
    before = PortalSession.objects.get().last_activity_at
    polled = page(browser, status)
    assert state(polled) == "refreshing" and "data-live-pending" in polled
    assert PortalSession.objects.get().last_activity_at == before
    assert "data-campaign-load" not in page(browser, reverse("admin:content_catalog"))
    assert "Continue campaign setup: Share options" in page(browser, "/admin/")


def test_a_later_refresh_that_fails_keeps_the_step_and_its_data(auth_service, google):
    """Whoever started it, a refresh that did not finish says so (#4192).

    The runs seeded here name no requester, as the nightly schedule's do.
    The way to the reason, the Family count and the button are on the page,
    the step stays done, and the next refresh that finishes clears it.
    """
    row, _, _ = setup(auth_service.store)
    refresh_run("succeeded")
    populate(row, keys(), [FamilyStatus(1, True, True, True, True)])
    browser, _ = signed_in()
    task = refresh_run("failed")
    html = page(browser)
    assert state(html) == "kept"
    assert "The last refresh from ParishSoft did not finish." in summary(html)
    assert "The data loaded before stays in use." in summary(html)
    assert f'href="{reverse("admin:background_task_page", args=[task])}"' in html
    assert re.search(r"data-campaign-load-count>1 Family[,.]", html)
    finished_step(html)
    status = reverse("admin:background_task_status", args=[task]) + "?view=later"
    polled = page(browser, status)
    assert state(polled) == "kept" and "data-live-follow" in polled
    # No other step, nor Home, goes back to a load that failed.
    assert "data-campaign-load" not in page(browser, reverse("admin:content_catalog"))
    assert "Continue campaign setup: Share options" in page(browser, "/admin/")
    refresh_run("succeeded")
    html = page(browser)
    assert state(html) == "loaded"
    finished_step(html)


def test_a_cancelled_refresh_is_no_failure(auth_service, google):
    """The system cancels a refresh for data that isn't needed any more (#4198).

    Nothing went wrong, so the loaded step says loaded, on the page and in the
    poll of a page that followed the run. A campaign without its Families gets
    the plain offer, not "did not load".
    """
    row, _, _ = setup(auth_service.store)
    aged(row)
    browser, _ = signed_in()
    task = refresh_run("cancelled")
    status = reverse("admin:background_task_status", args=[task])
    for html in (page(browser), page(browser, status + "?view=load")):
        assert state(html) == "offer" and NOT_LOADED in summary(html)
        assert "See what went wrong" not in summary(html)
    refresh_run("succeeded")
    task = refresh_run("cancelled")
    populate(row, keys(), [FamilyStatus(1, True, True, True, True)])
    html = page(browser)
    finished_step(html)
    status = reverse("admin:background_task_status", args=[task])
    polled = page(browser, status + "?view=later")
    assert "data-live-follow" in polled
    for text in (html, polled):
        assert state(text) == "loaded" and "is loaded." in summary(text)
        assert "did not finish" not in summary(text)


def test_no_families_matched_can_be_loaded_again(auth_service, google):
    """Try again on that state, on another step too, starts a load (#4192)."""
    setup(auth_service.store)
    browser, _ = signed_in()
    refresh_run("succeeded")
    content_url = reverse("admin:content_catalog")
    content = page(browser, content_url)
    told = content[content.index("no Families matched") :]
    key = re.search(r'name="request_key" value="([^"]+)"', told).group(1)
    with web():
        answer = browser.post(
            URL,
            {
                "request_key": key,
                "return_step": "content",
                "csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value,
            },
        )
    assert answer.status_code == 302 and answer["Location"] == content_url
    assert SourceRefreshRequest.objects.count() == 2
    assert state(page(browser)) == "loading"


def test_the_loaded_step_warns_of_many_fewer_families(
    auth_service, google, monkeypatch
):
    """The alert email sends people here to read it (#4192).

    It stands above the step's panel. The page's own re-read always draws its
    region, empty once the loss is over, so the warning can go in place; an
    ordinary load without a loss draws none, so a new one never pushes in.
    """
    row, _, _ = setup(auth_service.store)
    loss = FamiliesLost(1500, 1380, timezone.now())
    monkeypatch.setattr(refresh_views, "shown_loss", lambda now: loss)
    browser, _ = signed_in()
    assert "refresh-loss" not in page(browser)
    populate(row, keys(), [FamilyStatus(1, True, True, True, True)])
    html = page(browser)
    warning = html.index("120 fewer Families")
    assert html.index('id="refresh-loss"') < warning < html.index('id="refresh-run"')
    assert "1,380 now, 1,500 before" in html
    monkeypatch.setattr(refresh_views, "shown_loss", lambda now: None)
    assert "refresh-loss" not in page(browser)
    with web():
        reread = browser.get(URL, HTTP_X_PARISHKIT_READ="passive").content.decode()
    assert re.search(
        r'id="refresh-loss"[^>]*><div id="refresh-loss-room" data-grow-only></div>',
        reread,
    )


@pytest.mark.usefixtures("source_singletons")
def test_a_real_refresh_loads_only_the_campaigns_families(tmp_path, monkeypatch):
    """Families that the campaign's rule leaves out are no load (#4192).

    The worker's real refresh keeps a row for every ParishSoft Family. While
    none is the campaign's, the step is "empty"; once one is, it counts that
    one alone.
    """

    def none_match(**options):
        """The one Family, whose only Member is inactive."""
        return pages(member_change={"memberStatus": "Inactive"}, **options)

    def one_matches():
        """That Family with an active Member, and one with no Member at all."""
        values = pages()
        values[1][0] |= {"totalResults": 2}
        values[1].append(
            family(2, total=2, row=2)
            | {"familyID": 12, "registeredOrganizationID": 12345}
        )
        return values

    def step():
        """The step's state, its Family count and whether it is done."""
        system = campaign_wizard._system()
        campaign = system.current_campaign
        wizard = campaign_wizard.for_request(resolve(URL), campaign, system)
        done = "load" in campaign_wizard.completed(
            campaign, system.active_configuration
        )
        assert campaign_wizard.current_campaign_has_families() is done
        return wizard.load_view, wizard.families, done

    monkeypatch.setattr(refresh_harness, "pages", none_match)
    refreshes = refresh_harness.Refreshes(tmp_path, monkeypatch)
    assert FamilyCampaign.objects.count() == 1
    assert step() == ("empty", None, False)
    monkeypatch.setattr(refresh_harness, "pages", one_matches)
    refreshes.again()
    assert FamilyCampaign.objects.count() == 2
    assert step() == ("loaded", 1, True)


def test_only_refreshes_since_creation_and_families_count(auth_service, google):
    """A run before the campaign, or one with no Families, is not a load.

    A refresh requested before the campaign was created could not load it
    (its request binds no campaign), so even a failed one leaves the plain
    offer. A newest run that succeeded but left no Families reads as
    "loaded, no Families", on the page and in its status poll alike: only
    the Families complete the step.
    """
    row, _, _ = setup(auth_service.store)
    aged(row)
    browser, _ = signed_in()
    refresh_run("failed", created_at=row.created_at - timedelta(days=1))
    html = page(browser)
    assert OFFER in html and "did not load" not in summary(html)
    assert "data-campaign-continue" not in actions(html)
    succeeded = refresh_run("succeeded")
    html = page(browser)
    region = stepper(html.encode())
    assert status_of(region, "Load ParishSoft data") == "Current step. Not done yet"
    assert state(html) == "empty" and NO_FAMILIES in summary(html)
    assert OFFER not in html and NOT_LOADED not in summary(html)
    # Try again (#4192), not the plain Load again, and no Continue.
    assert f"{START}Try again</button>" in html
    assert "data-campaign-continue" not in actions(html)
    # Every stage is done; the run is linked, never this page itself.
    assert html.count('data-stage-state="done"') == 5
    assert f'href="{reverse("admin:background_task_page", args=[succeeded])}"' in html
    assert ">See the load<" in html and f'href="{URL}"' not in summary(html)
    assert "Check that ParishSoft has matching Families" in summary(html)
    # Every other step says the same, with Try again, which returns to it.
    content = page(browser, reverse("admin:content_catalog"))
    assert NO_FAMILIES in content and "data-campaign-load-start" not in content
    told = content[content.index("no Families matched") :]
    form = told[told.index("<form") : told.index("</form>")]
    assert f'action="{URL}"' in form and ">Try again</button>" in form
    assert 'name="return_step" value="content"' in form
    key = re.search(r'name="request_key" value="([0-9a-f-]{36})"', form)
    assert key
    # Its poll says the same, never "loaded" just before the re-read says
    # it is not (#1517 review, L2); once the Families exist, it is loaded.
    status = reverse("admin:background_task_status", args=[succeeded]) + "?view=load"
    # A Family that the campaign leaves out changes nothing (#4192).
    left_out = FamilyStatus(2, False, False, False, False, "inactive", "ineligible")
    populate(row, keys(), [left_out])
    assert state(page(browser)) == "empty"
    polled = page(browser, status)
    assert state(polled) == "empty" and NO_FAMILIES in summary(polled)
    assert "is loaded." not in summary(polled) and "data-live-follow" in polled
    matching = FamilyStatus(1, True, True, True, True)
    populate(row, keys(), [matching, left_out], generation=2)
    polled = page(browser, status)
    assert state(polled) == "loaded" and "is loaded." in summary(polled)
    assert re.search(r"data-campaign-load-count>1 Family[,.]", page(browser))


def test_quick_refreshes_never_count_as_the_load(auth_service, google):
    """Only full refreshes decide the step; a quick one is invisible (#1587).

    A quick refresh under way does not show Loading, a newer failed or
    succeeded one does not hide the full load's failure, and with only quick
    refreshes the step is still the plain offer.
    """
    row, _, _ = setup(auth_service.store)
    aged(row)
    browser, _ = signed_in()
    refresh_run("queued", kind="delta")
    refresh_run("failed", kind="delta")
    html = page(browser)
    assert state(html) == "offer" and OFFER in html and NOT_LOADED in summary(html)
    failed = refresh_run("failed")
    refresh_run("succeeded", kind="delta")
    refresh_run("queued", kind="delta")
    html = page(browser)
    assert state(html) == "failed" and f"{START}Try again" in html
    assert f'href="{reverse("admin:background_task_page", args=[failed])}"' in html


def test_a_new_campaign_shows_the_load_the_system_starts(auth_service, google):
    """Just created, the step is already loading, before any run (#1951).

    Creating the campaign starts its load by itself: the scheduler's next
    loop requests the full refresh for the new campaign's scope. Until that
    refresh exists the step shows Start the load in progress with the queued
    sentence and no button, and polls its own passive status, which never
    renews idle time; that status then follows the run, and settles once
    the wait is over with no load, so the page re-reads itself to the offer.
    """
    row, _, _ = setup(auth_service.store)
    browser, _ = signed_in()
    html = page(browser)
    assert state(html) == "loading" and LOADING in summary(html)
    assert 'data-load-stage="start" data-stage-state="active"' in html
    assert html.count('data-stage-state="waiting"') == 4
    assert f"data-campaign-load-count>{QUEUED}</p>" in html
    assert f'data-live-url="{AWAITED}"' in html and "data-live-pending" in html
    assert OFFER not in html and "data-campaign-load-start" not in html
    assert "data-campaign-continue" not in actions(html)
    # Every other step says the data is loading rather than offering it.
    content = page(browser, reverse("admin:content_catalog"))
    assert "ParishSoft data is loading; going live waits for it." in content
    assert "data-campaign-load-start" not in content
    # Its poll draws the same region, and is passive.
    before = PortalSession.objects.get().last_activity_at
    for _ in range(2):
        polled = page(browser, AWAITED)
        assert state(polled) == "loading" and "data-live-pending" in polled
        assert f'data-live-url="{AWAITED}"' in polled
        assert "data-live-follow" not in polled
    assert PortalSession.objects.get().last_activity_at == before
    # The scheduler requests the load: the poll now follows the run, and
    # hands the region over to the run's own passive status.
    task = refresh_run("queued")
    run_status = reverse("admin:background_task_status", args=[task]) + "?view=load"
    polled = page(browser, AWAITED)
    assert state(polled) == "loading" and f'data-live-url="{run_status}"' in polled
    assert 'data-load-stage="start" data-stage-state="active"' in polled
    assert f'data-live-url="{run_status}"' in page(browser)


def test_the_wait_for_the_system_load_ends_with_the_offer(auth_service, google):
    """No load requested within the wait: the poll settles, the page offers it.

    A scheduler that has not requested the new campaign's load within
    ``LOAD_START_WAIT`` is not going to (#1951), so the poll answers the
    plain offer with its follow-up link, which re-reads the page in place
    to draw the Load button.
    """
    row, _, _ = setup(auth_service.store)
    browser, _ = signed_in()
    assert state(page(browser)) == "loading"
    aged(row)
    polled = page(browser, AWAITED)
    assert state(polled) == "offer" and NOT_LOADED in summary(polled)
    assert "data-live-pending" not in polled and "data-live-follow" in polled
    html = page(browser)
    assert state(html) == "offer" and OFFER in html
    # A query the status does not take is refused.
    with web():
        assert browser.get(AWAITED + "?x=1").status_code == 400


@pytest.mark.parametrize("role", [None, "staff", "ministry_leader"])
def test_the_awaited_load_status_is_administrator_only(auth_service, google, role):
    """Signed out, Staff and Ministry leaders are refused, as on the page (#1984).

    The passive status keeps Load ParishSoft data's Administrator-only
    access: a browser with no sign-in, and a signed-in user without the
    Administrator role, get exactly 403 and none of the load region.
    """
    setup(auth_service.store)
    if role is None:
        browser = Client()
    else:
        grant_role(auth_service.store, "reader@example.org", role)
        google[0]["email"] = "reader@example.org"
        browser, signed = signed_in()
        assert signed.status_code == 302
    with web():
        response = browser.get(AWAITED)
    assert response.status_code == 403
    assert b"data-live-status" not in response.content
    assert b"data-load-stage" not in response.content
