"""Capability-filtered Admin navigation, operational banners and passive work views."""

import json
import re
from uuid import uuid4

import pytest
from django.db import connection
from django.db.models import F
from django.test import Client
from django.urls import reverse

from parishkit.stewardship.accounts import admin_navigation
from parishkit.stewardship.accounts.models import PortalSession, PortalUser
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.phases import TaskPhase
from parishkit.stewardship.observability import Event

from ..log_samples import sample as log_sample
from ..policy_factory import address
from . import test_parish_views_postgresql as parish
from .auth_builders import signed_in
from .campaign_builders import add_draft, change
from .leader_builders import make_leader
from .task_logins import task_login
from .taskrun_builders import act, new
from .test_report_workspace_postgresql import read

pytestmark = pytest.mark.django_db(transaction=True)
STEPS = ["Make changes", "Review", "Apply"]
GO_LIVE = ["Check", "Prepare", "Confirm Production", "Activation"]


@pytest.mark.parametrize("role", ["administrator", "staff", "ministry_leader"])
def test_navigation_and_testing_banner_match_current_capabilities(
    auth_service, google, role
):
    """Ministry leaders never receive code links or Admin-only configuration details."""
    store = auth_service.store
    add_draft(store, store.active(), uuid4())
    if role == "ministry_leader":
        # A Ministry leader leads through a ParishSoft role (#922).
        make_leader(store, Campaign.objects.get(), "reader@example.org")
        google[0]["email"] = "reader@example.org"
    elif role != "administrator":
        change(
            store,
            store.active(),
            uuid4(),
            [
                {
                    "operation": "add",
                    "section": "login_rules",
                    **address("reader@example.org", roles=(role,)),
                }
            ],
        )
        google[0]["email"] = "reader@example.org"
    browser, _ = signed_in()
    response = browser.get("/admin/")
    assert response.status_code == 200
    body = response.content
    assert b"Testing mode" in body
    assert (b"test@example.org" in body) == (role == "administrator")
    # No ParishSoft capture yet, so Ministries is greyed out for them (#1242).
    assert b'href="/admin/parish/ministries/"' not in body
    assert (b'id="nav-reason-ministries"' in body) == (role == "administrator")
    # Who else holds access is offered to Administrators only.
    assert (b'href="/admin/users/"' in body) == (role == "administrator")
    assert (b"Parish settings" in body) == (role == "administrator")
    # The combined logs are offered to Administrators only.
    assert (b'href="/admin/system/logs/"' in body) == (role == "administrator")
    assert (b"Background work" in body) == (role == "administrator")
    assert (b"Campaign Family directory" in body) == (role != "ministry_leader")
    # The Postal outreach page merged into the family directory (#202).
    assert b"Postal outreach" not in body
    assert body.count(b'id="session-warning"') == 1
    assert body.count(b'id="session-expired"') == 1
    # Staff and Ministry leaders land on My review work instead (#1690).
    assert (b"Family participation" in body) == (role == "administrator")
    assert (b"<h1>My review work</h1>" in body) == (role != "administrator")
    # Pages and emails, and Dates and mail schedules, are first-class entries.
    assert (b"Pages and emails" in body) == (role == "administrator")
    assert (b"Dates and mail schedules" in body) == (role == "administrator")
    # The manual ParishSoft refresh has its own sidebar entry (#196).
    menu = body[body.index(b'aria-label="Administration"') :]
    menu = menu[: menu.index(b"</nav>")]
    assert (b'href="/admin/parish/parishsoft-refresh/"' in menu) == (
        role == "administrator"
    )
    assert body.count(b'aria-label="Administration"') == 1
    # Home is the current page; the home trail is just "Home", so no trail.
    assert b'aria-label="Breadcrumb"' not in body
    assert AuditEvent.objects.filter(event_type="dashboard_viewed").count() == 1


def test_every_admin_page_offers_sign_out_in_the_menu(auth_service, google):
    """The sidebar ends with a CSRF-protected Sign out form that ends the
    session, at its foot after the menu (#2662)."""
    store = auth_service.store
    _, owner, _ = add_draft(store, store.active(), uuid4())
    browser, _ = signed_in()
    for path in (
        "/admin/",
        "/admin/campaign/content/",
        "/admin/system/logs/",
    ):
        body = browser.get(path).content.decode()
        menu = body[body.index('<aside class="sidebar"') : body.index("</aside>")]
        assert menu.index('aria-label="Administration"') < menu.index("Sign out")
        assert (
            '<form class="account-signout" method="post" action="/admin/logout"'
            ' autocomplete="off">' in (menu)
        )
        assert 'name="csrfmiddlewaretoken"' in menu and "Sign out" in menu
        # No page carries the old product footer.
        assert "Stewardship and census" not in body
    row = PortalSession.objects.get()
    response = browser.post(
        "/admin/logout", {"csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value}
    )
    assert response.status_code == 302
    row.refresh_from_db()
    assert row.revoked_at is not None


def test_campaign_pages_show_breadcrumbs_and_highlight_the_sidebar(
    auth_service, google
):
    """Campaign › Pages and emails › <email>, with the sidebar entry current."""
    store = auth_service.store
    result, owner, _ = add_draft(store, store.active(), uuid4())
    browser, _ = signed_in()
    catalog = "/admin/campaign/content/"
    body = browser.get(catalog).content
    assert b'aria-label="Breadcrumb"' in body
    assert b'<span aria-current="page">Pages and emails</span>' in body
    assert f'<a href="{catalog}" aria-current="page">'.encode() in body
    edit = browser.get(f"{catalog}email/initial/")
    assert edit.status_code == 200
    # The trail links back to the catalog and names the email being edited.
    trail = f'<li><a href="{catalog}?tab=emails">Pages and emails</a></li>'
    assert trail.encode() in edit.content
    assert b'<span aria-current="page">Initial invitation</span>' in edit.content
    # On the child page the catalog entry marks the location, not the page.
    assert f'<a href="{catalog}" aria-current="true">'.encode() in edit.content


def flow_steps(body):
    """The step indicator's labels and the current step, from a rendered page."""
    body = body.decode()
    if 'class="flow-steps"' not in body:
        return None
    block = body[body.index('class="flow-steps"') :]
    block = block[: block.index("</ol>")]
    labels = re.findall(r'class="flow-step-label">([^<]+)<', block)
    current = re.search(
        r'aria-current="step">.*?class="flow-step-label">([^<]+)<', block
    )
    return labels, current.group(1)


def placed_steps(response):
    """The flow steps the view placed for a response, as ``flow_steps`` reads them.

    Reads the view's placement rather than the page: inside the Campaign
    setup wizard the template draws no flow steps (#2976), so only this
    shows the view still places its flow.
    """
    placed = admin_navigation.placement(response.wsgi_request)
    steps = admin_navigation.steps(placed)
    if not steps:
        return None
    labels = [str(step["label"]) for step in steps]
    current = next(str(step["label"]) for step in steps if step["state"] == "current")
    return labels, current


def wizard_steps_only(response):
    """Whether a page's one step indicator is the Campaign setup stepper.

    Inside the wizard the change flow's steps give way to it (Stewardship
    UI conventions, "One step indicator", #2976), while the view still
    places the change flow at Make changes, as it does outside the wizard.
    """
    body = response.content
    return (
        b'id="campaign-stepper"' in body
        and flow_steps(body) is None
        and placed_steps(response) == (STEPS, "Make changes")
    )


def test_a_settings_change_shows_its_steps_and_leads_back_to_its_editor(
    auth_service, google
):
    """Edit, review and apply are shown, and the status page returns to Parish settings.

    The status page learns its origin from this sign-in's session, so another
    sign-in (or a bookmark after sign-out) still gets a trail, just not the
    editor's.
    """
    store = auth_service.store
    add_draft(store, store.active(), uuid4())
    browser, _ = signed_in()
    content = "/admin/campaign/content/email/initial/"
    # A Testing draft's email editor is inside the Campaign setup wizard,
    # whose stepper is its one step indicator (#2976); Parish settings is not.
    assert wizard_steps_only(browser.get(content))
    assert flow_steps(browser.get(parish.URL).content) == (STEPS, "Make changes")
    # Pages outside a flow show no indicator.
    assert flow_steps(browser.get("/admin/system/background/").content) is None
    # A refused review is the form again, step 1; an accepted one is the
    # review dialog's fragment (#750), which draws no indicator of its own.
    refused = parish.post(browser, parish.fields(store, phone="123"))
    assert refused.status_code == 400
    assert flow_steps(refused.content) == (STEPS, "Make changes")
    review = parish.post(browser, parish.fields(store, name="Renamed Parish"))
    assert flow_steps(review.content) is None
    confirmed = parish.post(
        browser, {"action": "confirm", "preview": parish.token(review)}
    )
    # Apply answers with Change status, which the dialog follows: step 3.
    status_url = reverse(
        "admin:configuration_request", args=[parish.requested(confirmed)]
    )
    assert confirmed["Location"] == status_url
    status = browser.get(status_url)
    assert status.status_code == 200
    body = status.content
    assert flow_steps(body) == (STEPS, "Apply")
    assert f'<li><a href="{parish.URL}">Parish settings</a></li>'.encode() in body
    assert b'<span aria-current="page">Change status</span>' in body
    assert f'<a href="{parish.URL}">Return to Parish settings</a>'.encode() in body
    # The sidebar marks the editor the change came from.
    assert f'<a href="{parish.URL}" aria-current="true">'.encode() in body
    # A different sign-in does not know the origin: the trail is just Home.
    other, _ = signed_in()
    body = other.get(status_url).content
    assert b'<a href="/admin/">Return to Home</a>' in body
    trail = body[body.index(b'aria-label="Breadcrumb"') :]
    assert b"Parish settings" not in trail[: trail.index(b"</nav>")]


def test_anonymous_and_family_pages_do_not_gain_admin_chrome(auth_service, google):
    """Rendering public/login/error content never derives a menu from runtime alone."""
    for path in ("/", "/admin/login"):
        response = Client().get(path)
        assert b'href="/admin/parish/ministries/"' not in response.content
        assert b"test@example.org" not in response.content


def test_background_html_shows_exact_progress_and_does_not_renew_idle(
    auth_service, google
):
    """Status shares API authorization and uses exact numeric formatting."""
    task = act(new(), "claim")
    act(task, "progress", progress=(1000, 3000), phase=TaskPhase.FETCHING)
    browser, _ = signed_in()
    activity = PortalSession.objects.get().last_activity_at
    response = browser.get("/admin/system/background/")
    assert response.status_code == 200
    # Each number is its own nowrap span (keep_numbers, #2342), so the
    # words between them can still wrap in a squeezed cell.
    assert (
        b'<span class="num">1,000</span> out of <span class="num">3,000</span>'
        b' (<span class="num">33.3%</span>)'
    ) in response.content
    assert b"data-local-instant" in response.content
    assert PortalSession.objects.get().last_activity_at == activity
    assert response["Cache-Control"] == "no-store"


@pytest.mark.parametrize("role", ["staff", "ministry_leader"])
def test_background_html_is_not_accessible_through_direct_non_admin_url(
    auth_service, google, role
):
    """The visible menu is not the security boundary."""
    store = auth_service.store
    if role == "ministry_leader":
        # A Ministry leader leads through a ParishSoft role (#922).
        add_draft(store, store.active(), uuid4())
        make_leader(store, Campaign.objects.get(), "reader@example.org")
    else:
        change(
            store,
            store.active(),
            uuid4(),
            [
                {
                    "operation": "add",
                    "section": "login_rules",
                    **address("reader@example.org", roles=(role,)),
                }
            ],
        )
    google[0]["email"] = "reader@example.org"
    browser, _ = signed_in()
    assert browser.get("/admin/system/background/").status_code == 403


def test_background_pagination_preserves_filtered_scope(auth_service, google):
    """Following a page link must not unexpectedly broaden a completed-task view."""
    for _ in range(2):
        act(act(new(), "claim"), "complete")
    browser, _ = signed_in()
    response = browser.get("/admin/system/background/?state=succeeded&size=1")
    assert response.status_code == 200
    following = b"state=succeeded&amp;sort=-created&amp;size=1&amp;page=2"
    assert following in response.content
    assert b'value="succeeded" selected' in response.content
    # Shared navigator and table styling; a windowed page shows a bounded total.
    assert b'class="table-nav"' in response.content
    assert b'class="data-table whole-words background-table"' in response.content
    assert b"Showing 1\xe2\x80\x931 of 2" in response.content
    assert b"Page 1 of 2" in response.content


def test_dashboard_failure_links_open_the_html_task_page(auth_service, google):
    """Home counts the failure and links Background work filtered to failed
    tasks (#1673); the task's page is HTML, never a JSON response."""
    task = act(act(new(), "claim"), "permanent_failure")
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB):
        response = browser.get("/admin/")
        assert response.status_code == 200
        assert b"1 background task failed in the past 24 hours." in response.content
        assert b'href="/admin/system/background/?state=failed"' in response.content
        path = f"/admin/system/background/{task.run_id}/"
        detail = browser.get(path)
        assert detail.status_code == 200
        assert detail["Content-Type"].startswith("text/html")
    # No page shows the task's identifiers (#2199): the logs keep them.
    correlation = TaskRun.objects.get(pk=task.run_id).correlation_id
    assert str(correlation).encode() not in detail.content
    assert b"Technical details" not in detail.content


@pytest.mark.parametrize("revoke", [False, True])
def test_dashboard_render_releases_work_lock_and_rechecks_authority(
    auth_service, google, monkeypatch, revoke
):
    """Template work cannot serialize task claims or bypass a concurrent revocation."""
    from parishkit.stewardship.accounts import authentication

    browser, _ = signed_in()
    original = authentication.render
    observed = []

    def render(request, *args, **kwargs):
        """Probe the actual backend before rendering the captured observation."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT EXISTS(SELECT 1 FROM pg_locks WHERE pid=pg_backend_pid() "
                "AND locktype='advisory' AND classid=736220 AND objid=1 "
                "AND objsubid=2 AND granted)"
            )
            assert cursor.fetchone()[0] is False
        observed.append(True)
        result = original(request, *args, **kwargs)
        if revoke:
            PortalUser.objects.update(disabled=True, version=F("version") + 1)
        return result

    monkeypatch.setattr(authentication, "render", render)
    response = browser.get("/admin/")
    assert response.status_code == (403 if revoke else 200)
    assert observed == [True]
    assert AuditEvent.objects.filter(event_type="dashboard_viewed").count() == (
        0 if revoke else 1
    )
    if revoke:
        assert b"test@example.org" not in response.content


@pytest.mark.parametrize("revoke", [False, True])
def test_a_dashboard_page_load_revoked_after_render_keeps_sign_in(
    auth_service, google, monkeypatch, revoke
):
    """A browser's page load refused by home's recheck is not drawn signed in.

    Home admitted the session, so its principal is still on the request when
    its post-render recheck refuses and answers ``denial()``. A session
    revoked in between keeps the sign-in wording and draws no menu from its
    old roles. Only a session that passes the middleware's fresh read-only
    check (here, a recheck refused for another reason) gets the signed-in
    refusal, with its menu (#2165).
    """
    body = _refused_dashboard(
        monkeypatch, revoke, {"Accept": "text/html", "Sec-Fetch-Mode": "navigate"}
    ).content.decode()
    menu = 'href="/admin/system/background/"'
    if revoke:
        assert "Sign-in is unavailable. Please try again." in body
        assert 'href="/admin/login">Try signing in again</a>' in body
        assert "Your access doesn&#x27;t include" not in body
        assert menu not in body
    else:
        assert "Your access doesn&#x27;t include this page." in body
        assert "Sign-in is unavailable" not in body
        assert menu in body


@pytest.mark.parametrize("revoke", [False, True])
def test_an_in_place_read_refused_after_render_says_why(
    auth_service, google, monkeypatch, revoke
):
    """The in-place answer to the same refusal follows the same split (#2172).

    A live session gets the typed ``denied`` JSON with the signed-in
    wording, which the region shows beside its control; a session revoked
    in between keeps ``denial()``'s sign-in page.
    """
    response = _refused_dashboard(
        monkeypatch,
        revoke,
        {"Accept": "application/json", "X-Requested-With": "fetch"},
    )
    body = response.content.decode()
    if revoke:
        assert "Sign-in is unavailable. Please try again." in body
        assert "Your access doesn" not in body
    else:
        data = json.loads(body)
        assert data["errors"][0]["code"] == "denied"
        assert data["refusal"]["message"] == "Your access doesn't include this page."
        assert "Sign in" not in body


def _refused_dashboard(monkeypatch, revoke, headers):
    """Admin home's answer when its post-render recheck refuses the session.

    With ``revoke`` the user is disabled first, so the middleware's fresh
    read-only check refuses it too; otherwise only home's recheck refuses.
    """
    from parishkit.stewardship.accounts import authentication

    browser, _ = signed_in()
    original = authentication.authenticated_admin

    def recheck(caller, **kwargs):
        """Admit as usual; at home's post-render recheck, refuse."""
        if not kwargs.get("read_only"):
            return original(caller, **kwargs)
        if revoke:
            PortalUser.objects.update(disabled=True, version=F("version") + 1)
            return original(caller, **kwargs)
        return None

    monkeypatch.setattr(authentication, "authenticated_admin", recheck)
    response = browser.get("/admin/", headers=headers)
    assert response.status_code == 403
    assert AuditEvent.objects.filter(event_type="dashboard_viewed").count() == 0
    return response


def test_restricted_web_role_can_read_dashboard_and_status_pages(auth_service, google):
    """Dashboard reads use the same real grants as container startup admission."""
    browser, _ = signed_in()
    with task_login(ServiceRole.WEB):
        assert browser.get("/admin/").status_code == 200
        assert browser.get("/admin/system/background/").status_code == 200


@pytest.mark.parametrize("error", [ValueError, TypeError, LookupError])
def test_unexpected_dashboard_failures_use_the_global_closed_error_boundary(
    auth_service, google, monkeypatch, error
):
    """Programming errors remain 500, but never expose private exception values."""
    from parishkit.stewardship.accounts import admin_dashboard

    browser, _ = signed_in()
    browser.raise_request_exception = False

    def failed(*args):
        """Simulate a defect, not known retryable configuration unavailability."""
        raise error("PRIVATE-DASHBOARD-FAILURE")

    monkeypatch.setattr(admin_dashboard, "summary", failed)
    response = browser.get("/admin/")
    assert response.status_code == 500
    assert response.content == b"The request could not be completed.\n"
    assert b"PRIVATE-DASHBOARD-FAILURE" not in response.content
    assert b"test@example.org" not in response.content


def test_critical_event_warning_is_persistent_and_admin_only(auth_service, google):
    """The warning reports recent critical events without exposing their context."""
    operational(Event.TASK_FAILED, level="CRITICAL", **log_sample(Event.TASK_FAILED))
    browser, _ = signed_in()
    for path in ("/admin/", "/admin/system/background/", "/admin/parish/settings/"):
        response = browser.get(path)
        assert b"Critical problems in the past 24 hours" in response.content
    store = auth_service.store
    change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "add",
                "section": "login_rules",
                **address("reader@example.org", roles=("staff",)),
            }
        ],
    )
    google[0]["email"] = "reader@example.org"
    browser, _ = signed_in()
    assert b"Critical problems" not in browser.get("/admin/").content


# The Admin chrome's queries on one report page: (NAV-1, now). NAV-1 is this
# same test run on 8ad079ba, before the menu of Home and six groups
# (ADM-12.02 to .04). Building the menu reads only what the chrome already
# loads, so no role may pay more (admin-portal spec, "Stable menu shape").
# The Administrator's count with a campaign fell by one: the campaign and its
# configuration are now read together (admin_context._current_campaign).
# The deliberate additions are the open counts' query (#585), paid only by
# a viewer whose menu links Census changes (#1590), Additional information or
# Ministry follow-up,
# and whether ParishSoft data has been downloaded (#1242), paid only by a
# viewer whose menu needs it: Administrators (Ministries) and Staff with a
# campaign (the directory). These fixtures promote no ParishSoft capture,
# so Additional information is greyed out; Administrators and Staff with the
# draft pay for the open counts again since Census changes is counted (the
# draft includes the census). A Ministry leader exists only in
# a campaign that asks about Ministries (#922), so the leader's draft has
# the Ministry module and a promoted source, a page NAV-1 never measured
# for leaders: its count is today's, including the open counts' query.
CHROME_QUERIES = {
    ("administrator", False): (4, 5),
    ("administrator", True): (7, 8),
    ("staff", False): (2, 2),
    ("staff", True): (4, 6),
    ("ministry_leader", True): (7, 7),
}
# Not menu cost: since #456 the Administrator's chrome also reads whether an
# integration key change holds the settings queue (one small indexed query),
# for the banner that says other changes wait.
BANNER_QUERIES = {"administrator": 1}
# Not menu cost either: since #2663 every role's chrome reads the signed-in
# person's Name for the sidebar's foot (actor_names: one query, its user row
# a subquery); the role comes from the principal, with no read.
ACCOUNT_QUERIES = 1
ROLE_WORDS = {
    "administrator": "Administrator",
    "staff": "Staff",
    "ministry_leader": "Ministry leader",
}
# In Testing mode the menu's counts are of the current rehearsal's answers
# (#3151), whose epoch is one small read.
REHEARSAL_QUERIES = 1
OPEN_COUNTS = {("administrator", True), ("staff", True)}
DOWNLOADED = {("administrator", False), ("administrator", True), ("staff", True)}


@pytest.mark.parametrize(
    "role, draft",
    [
        (role, draft)
        for role in ("administrator", "staff", "ministry_leader")
        for draft in (False, True)
        # A Ministry leader leads through a ParishSoft role in the current
        # campaign (#922), so there is no leader without one.
        if (role, draft) != ("ministry_leader", False)
    ],
)
def test_building_the_menu_adds_only_the_open_counts_query(
    auth_service, google, monkeypatch, role, draft
):
    """The chrome's query count on a fresh report page is NAV-1's, plus one
    for the menu's open counts where the viewer has a counted entry (#585)
    and one for whether ParishSoft data is downloaded (#1242).

    The real context processor is wrapped where the template engine keeps
    it, so the count is of the one call the page's own render makes, with
    nothing loaded beforehand by the test.
    """
    from django.template import engines
    from django.test.utils import CaptureQueriesContext

    from parishkit.stewardship.accounts import admin_context, family_maintenance

    # The Family portal switch is cached per process for a few seconds;
    # start cold, so the count does not depend on the tests run before.
    monkeypatch.setitem(family_maintenance._cache, "at", None)
    store = auth_service.store
    if draft:
        add_draft(store, store.active(), uuid4())
    if role == "ministry_leader":
        make_leader(store, Campaign.objects.get(), "reader@example.org")
        google[0]["email"] = "reader@example.org"
    elif role != "administrator":
        change(
            store,
            store.active(),
            uuid4(),
            [
                {
                    "operation": "add",
                    "section": "login_rules",
                    **address("reader@example.org", roles=(role,)),
                }
            ],
        )
        google[0]["email"] = "reader@example.org"
    engine = engines["django"].engine
    counts = []

    def counted(request):
        """The real chrome, with the queries its one call runs counted."""
        with CaptureQueriesContext(connection) as chrome:
            result = admin_context.portal_chrome(request)
        if result:
            counts.append(len(chrome.captured_queries))
        return result

    processors = tuple(
        counted if processor is admin_context.portal_chrome else processor
        for processor in engine.template_context_processors
    )
    assert counted in processors
    monkeypatch.setitem(engine.__dict__, "template_context_processors", processors)
    browser, _ = signed_in()
    # A report page the role may open now. An Administrator's or Staff
    # member's draft has no Ministry module, so Ministry requests is greyed
    # out for them (its page shows that reason, #1128) and they read Report
    # emails, or Home with no campaign at all (#1786: the retired page these
    # read before needed no campaign); a leader's draft asks about Ministry 9, so
    # Ministry requests renders.
    page = (
        "ministry_report"
        if role == "ministry_leader"
        else "report_emails"
        if draft
        else "index"
    )
    response, content = read(browser, reverse(f"admin:{page}"))
    assert response.status_code == 200
    assert b'aria-label="Administration"' in content
    # The read pays for the person at the sidebar's foot: a name, and the
    # role the principal holds.
    assert b'<span class="account-name">' in content
    assert f'<span class="account-role">{ROLE_WORDS[role]}</span>'.encode() in content
    before, now = CHROME_QUERIES[(role, draft)]
    if page == "index":
        # Home hands the chrome the instant it read in its own snapshot
        # (``_stewardship_display_now``), so its chrome reads no clock.
        before, now = before - 1, now - 1
    rehearsal = REHEARSAL_QUERIES if draft else 0
    assert counts == [
        now + BANNER_QUERIES.get(role, 0) + ACCOUNT_QUERIES + rehearsal
    ], counts
    allowed = ((role, draft) in OPEN_COUNTS) + ((role, draft) in DOWNLOADED)
    assert now <= before + allowed, counts
