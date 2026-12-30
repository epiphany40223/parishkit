"""Open form's hand-off and Staff-entered responses (#529), over HTTP.

The campaign is ``live_response_service``: activated in Production, the
corpus Family (DUID 1) signed in with its own live code. An Administrator
opens the Family form for it through the hand-off, which is single-use,
bound to the Admin's browser and session, and never carries the code or the
secret in a URL; a response submitted in that session is marked as entered
by Staff on the timeline and the directory, never with the Admin's name.
Requests run as the restricted web login.
"""

import html
import re
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.accounts import assisted_entry
from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import (
    CampaignCredentialState,
    FamilyCampaign,
    FamilySession,
)
from parishkit.stewardship.campaigns.engagement_models import FamilyEngagement
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.source.snapshot_names import (
    FamilyFacts,
    current_snapshot,
    snapshot_family_facts,
)
from parishkit.stewardship.web.presentation import instant

from .auth_builders import signed_in, unguarded
from .earlier_guards import SUBMISSION_BEFORE_0277
from .response_builders import login
from .task_logins import task_login
from .test_information_followup_postgresql import search
from .test_report_workspace_postgresql import read as get
from .test_response_submission_postgresql import form_and_answers, submit

pytestmark = pytest.mark.django_db(transaction=True)

ORIGIN = {"HTTP_ORIGIN": "http://testserver"}
HANDOFF = re.compile(rb'name="handoff" value="([A-Za-z0-9_-]{43})"')
RETURN = re.compile(rb'data-return="([^"]*)"')
NEXT = re.compile(rb'name="next" value="([^"]*)"')
TOKEN = re.compile(rb'name="csrfmiddlewaretoken" value="([^"]+)"')
# Open form's notice on the form, and the way back for Staff (#3096).
MARK = b"Opened by parish staff with Open form."
MARKED = MARK.decode() + " Responses submitted here are marked as entered by Staff."
BACK = b'href="/admin/">Return to the Admin portal</a>'
DIRECTORY = b">Return to Campaign Family directory</a>"


def respond(harness):
    """One real final submission in the harness's Family session.

    The metrics suite's ``respond`` pins the campaign clock to the database
    clock, which falls outside this fixture's campaign dates; the fixture's
    own clock already admits the Family.
    """
    form, answers = form_and_answers(harness)
    assert submit(harness, form, answers).submission is not None


def as_web(callable_, *args, **kwargs):
    """Run one request as the restricted web login."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        return callable_(*args, **kwargs)


def open_form(browser, family, next=None):
    """POST Open form as the browser's Admin; the response and its secret.

    The route takes the current campaign (NAV-12), so only the Family is in it.
    ``next`` is the address of the page the button was on, when given.
    """
    fields = {"csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value}
    if next is not None:
        fields["next"] = next
    response = as_web(
        browser.post, f"/admin/reports/families/{family}/open-form/", fields
    )
    found = HANDOFF.search(response.content)
    return response, found.group(1).decode() if found else None


def redeem(browser, secret, **headers):
    """POST a hand-off to the Family form from ``browser``."""
    return as_web(
        browser.post, "/family/assisted", {"handoff": secret}, **(ORIGIN | headers)
    )


def test_open_form_marks_the_response_as_entered_by_staff(
    live_response_service, google
):
    """The whole hand-off, its refusals, and the marker where responses show."""
    harness = live_response_service
    campaign = harness.campaign.pk
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, login = signed_in()
    assert login.status_code == 302
    admin_id = PortalSession.objects.get(revoked_at__isnull=True).principal_id

    # The timeline offers Open form as a POST; the code is in no URL.
    timeline = f"/admin/reports/families/{family.pk}/"
    response, body = as_web(get, admin, timeline)
    assert response.status_code == 200
    assert f"/families/{family.pk}/open-form/".encode() in body
    assert b"#code=" not in body and harness.code.encode() + b'"' not in body

    # Open form: the hand-off page posts the secret, never the code.
    response, secret = open_form(admin, family.pk)
    assert response.status_code == 200 and secret
    assert response["Cache-Control"] == "no-store"
    assert harness.code.encode() not in response.content
    cookie = response.cookies[assisted_entry.BINDING_COOKIE]
    assert cookie["path"] == "/family/assisted" and cookie["httponly"]
    assert cookie["samesite"] == "Strict"
    opened = AuditEvent.objects.get(event_type="family_form_opened")
    assert opened.subject_id == family.pk and opened.campaign_reference == campaign
    assert set(opened.auditcontext.context) == {"outcome"}

    # Another browser cannot redeem it (no binding cookie), and that spends it.
    stranger = Client()
    refused = redeem(stranger, secret)
    assert refused.status_code == 403 and refused.content.count(BACK) == 1
    assert refused.content.count(DIRECTORY) == 1
    assert redeem(admin, secret).status_code == 403
    # Another site's page cannot post one; that refusal reads nothing, so the
    # Admin's own tab can still use it.
    _, secret = open_form(admin, family.pk)
    before = set(FamilySession.objects.values_list("pk", flat=True))
    assert redeem(admin, secret, HTTP_ORIGIN="https://evil.example").status_code == 403
    assert set(FamilySession.objects.values_list("pk", flat=True)) == before

    # The real hand-off: signed in as the Family, marked as opened by Staff.
    # Staff signing in is not the Family following its link, so the Family's
    # engagement (first link, last seen) is left exactly as it was.
    engagement = list(FamilyEngagement.objects.filter(family=family).values())
    redeemed = redeem(admin, secret)
    assert redeemed.status_code == 302 and redeemed["Location"] == "/family/"
    # Its Family cookie too goes when the browser closes (#3737).
    assert not redeemed.cookies["pk_family"]["max-age"]
    assert not redeemed.cookies["pk_family"]["expires"]
    session = FamilySession.objects.exclude(pk__in=before).get()
    assert session.family_id == family.pk and session.revoked_at is None
    # SQL records the Admin on Open form's session (#2294); the Family's own
    # sign-in, made by the fixture, records none.
    assert session.assisted_by_id == admin_id
    assert set(
        FamilySession.objects.filter(pk__in=before).values_list(
            "assisted_by_id", flat=True
        )
    ) == {None}
    assisted = AuditEvent.objects.get(event_type="family_assisted_login")
    assert assisted.subject_id == session.pk and assisted.actor_id == admin_id
    assert list(FamilyEngagement.objects.filter(family=family).values()) == engagement
    # The form says who opened it (#3096); the Family's own page does not,
    # whatever its browser asks for, and names no way to the Admin portal.
    page = as_web(admin.get, "/family/")
    assert page.status_code == 200 and MARK in page.content
    # The ended screen's two buttons (#4332), and the thank-you page's (#4046).
    assert page.content.count(BACK) == 2 and b"Sign in again" not in page.content
    assert page.content.count(DIRECTORY) == 2
    own = as_web(harness.client.get, "/family/?assisted=true")
    assert own.status_code == 200 and b"Sign in again" in own.content
    assert MARK not in own.content and b"/admin" not in own.content
    assert b"data-assisted-next" not in own.content
    # Replaying the same hand-off starts nothing.
    sessions = FamilySession.objects.count()
    assert redeem(admin, secret).status_code == 403
    assert FamilySession.objects.count() == sessions

    # A response submitted in that session records the Admin.
    staff = replace(harness, client=admin, request=redeemed.wsgi_request)
    respond(staff)
    entered = Submission.objects.get(family=family, mode="live")
    assert entered.entered_by_id == admin_id

    # It shows as entered by Staff, never by whom.
    _, body = as_web(get, admin, timeline)
    assert b"Entered by Staff" in body
    assert b"by Staff for the Family" not in body
    # The hand-off's sign-in reads as Staff's (#795); the Family's own code
    # sign-in, made by the fixture, still reads as a sign-in.
    assert body.count(b"Staff opened the form") == 1
    assert body.count(b"or a mail scanner checked the link") == 1
    _, body = as_web(get, admin, "/admin/reports/families/")
    assert b"(entered by Staff)" in body

    # The directory's tag follows the current response: once the Family
    # submits its own, it is no longer tagged.
    respond(harness)
    _, body = as_web(get, admin, "/admin/reports/families/")
    assert b"(entered by Staff)" not in body


def test_the_familys_own_response_is_not_marked(live_response_service):
    """The Family's own code sign-in leaves the marker empty."""
    harness = live_response_service
    respond(harness)
    assert Submission.objects.get(mode="live").entered_by_id is None
    assert not AuditEvent.objects.filter(event_type="family_assisted_login")


def sign_out(browser):
    """POST Cancel and sign out from ``browser``'s Family form."""
    return as_web(
        browser.post,
        "/family/logout",
        {"csrfmiddlewaretoken": browser.cookies["pk_family_csrf"].value},
    )


def test_signing_out_leads_staff_back_to_the_directory(live_response_service, google):
    """#3114: Cancel and sign out in a session Open form started goes to the
    Campaign Family directory; a Family's own goes to the Family code page.
    Which it was is the session row's alone, read before the session ends."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    own = FamilySession.objects.get(revoked_at__isnull=True)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    assert redeem(admin, secret).status_code == 302
    assert as_web(admin.get, "/family/").status_code == 200
    assisted = FamilySession.objects.get(assisted_by_id__isnull=False)
    out = sign_out(admin)
    assert out.status_code == 302 and out["Location"] == "/admin/reports/families/"
    assisted.refresh_from_db()
    assert assisted.revoked_at is not None
    assert AuditEvent.objects.filter(
        event_type="family_logout", subject_id=assisted.pk
    ).exists()
    # Staff's sign-out ends only Open form's session; the Admin portal's own
    # session and the Family's session are untouched.
    assert PortalSession.objects.filter(revoked_at__isnull=True).exists()
    own.refresh_from_db()
    assert own.revoked_at is None
    # The browser's Family session is a fresh, empty one now: signing out
    # again (a second tab) has nothing to read and goes to the Family pages.
    assert sign_out(admin)["Location"] == "/"
    # A Family's own sign-out, even asking for the directory, is unchanged.
    family_out = as_web(
        harness.client.post,
        "/family/logout?assisted=true&next=/admin/reports/families/",
        {
            "csrfmiddlewaretoken": harness.client.cookies["pk_family_csrf"].value,
            "assisted": "true",
        },
    )
    assert family_out.status_code == 302 and family_out["Location"] == "/"
    own.refresh_from_db()
    assert own.revoked_at is not None


def form_token(browser):
    """The CSRF token ``browser``'s Family form page was drawn with."""
    page = as_web(browser.get, "/family/")
    assert page.status_code == 200
    return TOKEN.search(page.content).group(1).decode()


def test_a_stale_tabs_sign_out_leaves_the_newer_open_form_session(
    live_response_service, google
):
    """#3207: Staff open a Family's form, then Open form again in another tab,
    which takes the browser's Family session. The first tab's check (the
    keepalive) and its Cancel and sign out are refused before either view
    runs, so the form Staff are working in stays signed in; the newer tab's
    own sign-out still ends it and leads back to the directory (#3114)."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    assert redeem(admin, secret).status_code == 302
    stale = form_token(admin)
    _, secret = open_form(admin, family.pk)
    assert redeem(admin, secret).status_code == 302
    newer = FamilySession.objects.get(
        assisted_by_id__isnull=False, revoked_at__isnull=True
    )
    current = form_token(admin)
    keepalive = {"HTTP_X_CSRFTOKEN": stale, "content_type": "application/json"}
    assert as_web(admin.post, "/family/keepalive", b"", **keepalive).status_code == 403
    refused = as_web(admin.post, "/family/logout", {"csrfmiddlewaretoken": stale})
    assert refused.status_code == 403
    newer.refresh_from_db()
    assert newer.revoked_at is None
    assert not AuditEvent.objects.filter(
        event_type__in=("family_logout", "family_session_ended"), subject_id=newer.pk
    ).exists()
    page = as_web(admin.get, "/family/")
    assert page.status_code == 200 and MARK in page.content
    out = as_web(admin.post, "/family/logout", {"csrfmiddlewaretoken": current})
    assert out.status_code == 302 and out["Location"] == "/admin/reports/families/"
    newer.refresh_from_db()
    assert newer.revoked_at is not None
    assert AuditEvent.objects.filter(
        event_type="family_logout", subject_id=newer.pk
    ).exists()


def test_signing_out_of_an_ended_open_form_session_leads_back(
    live_response_service, google
):
    """#3114: a session the server has already ended (its opener lost Open
    form, say) still names its opener, so its sign-out leads back too."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    assert redeem(admin, secret).status_code == 302
    assert as_web(admin.get, "/family/").status_code == 200
    row = FamilySession.objects.get(assisted_by_id__isnull=False)
    with unguarded():
        FamilySession.objects.filter(pk=row.pk).update(
            revoked_at=row.last_activity_at, version=row.version + 1
        )
    # The ended tab's reload has no live session: the Family code page, as
    # for any ended session (the parishioner-portal spec records why).
    assert as_web(admin.get, "/family/")["Location"] == "/"
    out = sign_out(admin)
    assert out.status_code == 302 and out["Location"] == "/admin/reports/families/"
    # Ending it again changed nothing: no second sign-out is recorded.
    assert not AuditEvent.objects.filter(
        event_type="family_logout", subject_id=row.pk
    ).exists()


def test_a_throttled_hand_off_leads_back_to_the_admin_portal(
    live_response_service, google, monkeypatch
):
    """#3114: too many attempts from the browser's address (429) gives the
    hand-off the refused page's way back; a Family's code entry, throttled
    alike, keeps its own way on and names no Admin portal."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    limiter = type(harness.service.limiter)
    monkeypatch.setattr(limiter, "counters", lambda self, counters, **_: 30)
    sessions = FamilySession.objects.count()
    throttled = redeem(admin, secret)
    assert throttled.status_code == 429
    assert throttled.content.count(BACK) == 1
    assert throttled.content.count(DIRECTORY) == 1
    assert b"Sign-in temporarily unavailable" in throttled.content
    assert b'href="/"' not in throttled.content
    assert FamilySession.objects.count() == sessions
    _, family_page = as_web(login, harness.code)
    assert family_page.status_code == 429
    assert b"Family codes are paused for now" in family_page.content
    assert b"Try signing in again" in family_page.content
    assert b"/admin" not in family_page.content


def test_a_hand_off_needs_a_live_admin_session(live_response_service, google):
    """Signing out of the Admin portal makes an unused hand-off useless."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    row = PortalSession.objects.get(revoked_at__isnull=True)
    with unguarded():
        PortalSession.objects.filter(pk=row.pk).update(
            revoked_at=row.last_activity_at, version=row.version + 1
        )
    sessions = FamilySession.objects.count()
    assert redeem(admin, secret).status_code == 403
    assert FamilySession.objects.count() == sessions


def test_open_form_is_refused_outside_its_scope(live_response_service, google):
    """An unknown Family gets the plain refusal. The route takes the current
    campaign itself (NAV-12), so no other campaign can be named."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    unknown = uuid4()
    response, secret = open_form(admin, unknown)
    assert response.status_code == 403 and secret is None
    assert b"Open form not available" in response.content
    # It cannot tell why, so it names no reason (#3142).
    assert b"cannot be opened now" in response.content
    assert b"Not available" not in response.content
    # The refusal is audited as denied, naming the Admin and what was asked.
    refused = AuditEvent.objects.get(event_type="family_form_opened")
    assert refused.subject_id == unknown and refused.actor_id is not None
    assert refused.auditcontext.context == {"outcome": "denied"}
    # A GET is not a hand-off.
    response = as_web(
        admin.get,
        f"/admin/reports/families/{family.pk}/open-form/",
    )
    assert response.status_code == 405


def test_a_role_without_family_codes_cannot_redeem(
    live_response_service, google, monkeypatch
):
    """A role that loses Open form before redemption cannot use its hand-off.

    No real role has Timeline access without Family codes, so the
    redemption's role check is narrowed for the redeeming request only; the
    session itself stays live.
    """
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    assert secret
    monkeypatch.setattr(assisted_entry, "may_open", lambda principal: False)
    sessions = FamilySession.objects.count()
    assert redeem(admin, secret).status_code == 403
    assert FamilySession.objects.count() == sessions
    assert not AuditEvent.objects.filter(event_type="family_assisted_login")


def test_open_form_opens_a_testing_session_before_go_live(response_service, google):
    """In Testing the same code opens a Testing session of the rehearsal,
    marked as opened by Staff; its answers are Testing answers (#205)."""
    harness = response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    epoch = CampaignCredentialState.objects.get(
        campaign=harness.campaign
    ).rehearsal_epoch_id
    admin, _ = signed_in()
    before = set(FamilySession.objects.values_list("pk", flat=True))
    response, secret = open_form(admin, family.pk)
    assert response.status_code == 200 and secret
    redeemed = redeem(admin, secret)
    assert redeemed.status_code == 302 and redeemed["Location"] == "/family/"
    session = FamilySession.objects.exclude(pk__in=before).get()
    assert session.family_id == family.pk and session.mode == "testing"
    assert session.rehearsal_epoch_id == epoch is not None
    assert session.assisted_by_id is not None
    form = as_web(admin.get, "/family/")
    assert form.status_code == 200
    # The Testing banner first, then Open form's notice (#3096).
    assert 0 < form.content.index(b"Testing mode") < form.content.index(MARK)


def test_open_form_in_testing_needs_the_portal_to_admit_testing_sign_ins(
    response_service, google
):
    """After the draft's end, or without a rehearsal, nothing opens, even with
    a hand-off made while it still could. Before its start the form opens
    (test_testing_before_start_postgresql.py)."""
    from .campaign_builders import campaign_clock

    harness = response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    sessions = FamilySession.objects.count()
    dates = harness.campaign.active_configuration
    _, secret = open_form(admin, family.pk)
    assert secret
    with campaign_clock(dates.ends_at):
        assert redeem(admin, secret).status_code == 403
    _, secret = open_form(admin, family.pk)
    assert secret
    with unguarded():
        CampaignCredentialState.objects.filter(campaign=harness.campaign).update(
            rehearsal_epoch=None
        )
    assert redeem(admin, secret).status_code == 403
    assert FamilySession.objects.count() == sessions


REASON = "Not available until the campaign starts on "
PASSED = "Not available: this Testing campaign's dates have passed."


def pages(browser, family):
    """The Timeline's and the directory's whole bodies, as text."""
    found = []
    for address in (f"/admin/reports/families/{family}/", "/admin/reports/families/"):
        response, body = as_web(get, browser, address)
        assert response.status_code == 200
        found.append(html.unescape(body.decode()))
    return found


def refused_with(browser, family, sentence):
    """POST Open form; it names ``sentence``, stores nothing and is denied."""
    denied = AuditEvent.objects.filter(event_type="family_form_opened")
    before = set(denied.values_list("pk", flat=True))
    response, secret = open_form(browser, family)
    assert response.status_code == 403 and secret is None
    assert assisted_entry.BINDING_COOKIE not in response.cookies
    shown = html.unescape(response.content.decode())
    assert f"{sentence} Close this tab and reload the Admin portal." in shown
    assert "cannot be opened now" not in shown
    event = denied.exclude(pk__in=before).get()
    assert event.subject_id == family and event.actor_id is not None
    assert event.auditcontext.context == {"outcome": "denied"}


def test_open_form_says_why_until_the_campaign_starts(live_response_service, google):
    """#3142: before the start in Production, every page and the POST give the
    campaign's start date; from the start on, each works.
    """
    from datetime import timedelta

    from .campaign_builders import campaign_clock

    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    dates = harness.campaign.active_configuration
    start = dates.start_date
    sentence = f"{REASON}{start:%B} {start.day}, {start.year}."
    with campaign_clock(dates.starts_at - timedelta(microseconds=1)):
        for body in pages(admin, family.pk):
            # Said once in view; the directory's button also holds it as its tip.
            assert body.count(f">{sentence}</span>") == 1
            assert "data-open-form " not in body and "/open-form/" not in body
        refused_with(admin, family.pk, sentence)
    with campaign_clock(dates.starts_at):
        for body in pages(admin, family.pk):
            assert REASON not in body and "data-open-form " in body
        response, secret = open_form(admin, family.pk)
        assert response.status_code == 200 and secret


def test_open_form_is_offered_in_testing_before_the_start(response_service, google):
    """#3143: a Testing draft offers Open form before its start, with no
    reason on either page, and the POST makes a hand-off."""
    from datetime import timedelta

    from .campaign_builders import campaign_clock

    harness = response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    starts = harness.campaign.active_configuration.starts_at
    with campaign_clock(starts - timedelta(days=1)):
        for body in pages(admin, family.pk):
            assert REASON not in body and "data-open-form " in body
        response, secret = open_form(admin, family.pk)
    assert response.status_code == 200 and secret


def test_open_form_says_a_testing_campaigns_dates_have_passed(response_service, google):
    """#3142: at a draft's end in Testing the reason is that its dates passed."""
    from .campaign_builders import campaign_clock

    harness = response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    with campaign_clock(harness.campaign.active_configuration.ends_at):
        for body in pages(admin, family.pk):
            assert body.count(f">{PASSED}</span>") == 1
            assert "/open-form/" not in body
        refused_with(admin, family.pk, PASSED)


def test_a_familys_own_reason_comes_before_the_campaigns(live_response_service, google):
    """#3142: a Family out of the campaign is told that, not a start date that
    would not help it, and the POST agrees with its Timeline."""
    from datetime import timedelta

    from .campaign_builders import campaign_clock

    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    with unguarded():
        FamilyCampaign.objects.filter(pk=family.pk).update(
            portal_eligible=False, version=family.version + 1
        )
    sentence = str(assisted_entry.REASONS["not_eligible"])
    starts = harness.campaign.active_configuration.starts_at
    with campaign_clock(starts - timedelta(days=1)):
        _, body = as_web(get, admin, f"/admin/reports/families/{family.pk}/")
        body = html.unescape(body.decode())
        assert body.count(sentence) == 1 and REASON not in body
        refused_with(admin, family.pk, sentence)


def test_a_user_who_may_not_open_forms_learns_no_reason(
    live_response_service, google, monkeypatch
):
    """#3142: before the start, a reader without Family codes sees no sentence
    on either page, and the POST gives the general words only."""
    from datetime import timedelta

    from parishkit.stewardship.accounts import policy

    from .campaign_builders import campaign_clock

    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    allows = policy.allows

    def without_codes(principal, capability, *args, **kwargs):
        """The real policy, without Family codes for anyone."""
        return capability is not policy.Capability.FAMILY_CODES and allows(
            principal, capability, *args, **kwargs
        )

    for module in (
        "accounts.assisted_entry",
        "reports.directory_views",
        "reports.timeline_views",
    ):
        monkeypatch.setattr(f"parishkit.stewardship.{module}.allows", without_codes)
    starts = harness.campaign.active_configuration.starts_at
    with campaign_clock(starts - timedelta(days=1)):
        for body in pages(admin, family.pk):
            assert "campaign starts on" not in body and "open-form" not in body
        response, secret = open_form(admin, family.pk)
    assert response.status_code == 403 and secret is None
    shown = response.content.decode()
    assert "cannot be opened now" in shown and "Not available" not in shown
    denied = AuditEvent.objects.get(event_type="family_form_opened")
    assert denied.auditcontext.context == {"outcome": "denied"}


def test_a_hand_off_made_in_testing_never_opens_a_production_session(
    live_response_service, google, monkeypatch
):
    """The hand-off names the mode Open form was clicked in (#205)."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    consume = assisted_entry.consume
    for record in ({"mode": "testing"}, {"mode": ""}):
        _, secret = open_form(admin, family.pk)
        assert secret
        monkeypatch.setattr(
            assisted_entry,
            "consume",
            lambda client, value, changed=record: consume(client, value) | changed,
        )
        sessions = FamilySession.objects.count()
        assert redeem(admin, secret).status_code == 403
        assert FamilySession.objects.count() == sessions
        monkeypatch.setattr(assisted_entry, "consume", consume)
    _, secret = open_form(admin, family.pk)
    assert redeem(admin, secret).status_code == 302


def test_a_family_no_longer_admitted_is_not_signed_in(live_response_service, google):
    """A Family that leaves the portal before redemption gets no session."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    assert secret
    with unguarded():
        FamilyCampaign.objects.filter(pk=family.pk).update(
            portal_eligible=False, version=family.version + 1
        )
    sessions = FamilySession.objects.count()
    assert redeem(admin, secret).status_code == 403
    assert FamilySession.objects.count() == sessions
    assert not AuditEvent.objects.filter(event_type="family_assisted_login")


def test_a_family_no_longer_eligible_sees_open_form_unavailable(
    live_response_service, google
):
    """The timeline shows Open form unavailable, with why, for a Family that
    may no longer use the Family form; a posted hand-off is still refused
    (#1331)."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    timeline = f"/admin/reports/families/{family.pk}/"

    def page():
        """The timeline's whole body, read through the real read guard."""
        response, content = as_web(get, admin, timeline)
        assert response.status_code == 200
        return content.decode()

    assert "data-open-form" in page()
    with unguarded():
        FamilyCampaign.objects.filter(pk=family.pk).update(
            portal_eligible=False, version=family.version + 1
        )
    body = page()
    assert "data-open-form" not in body
    assert '<button type="button" disabled aria-describedby="open-form-reason"' in body
    assert "this Family is no longer in this campaign" in body
    response, secret = open_form(admin, family.pk)
    assert response.status_code == 403 and secret is None


def test_back_returns_to_the_page_open_form_was_clicked_on(
    live_response_service, google
):
    """``next`` names where Back returns: the directory, with the filters a
    link may carry, or the Family's timeline; nothing else, so it is never an
    open redirect. A query the directory's own GET would refuse is dropped,
    and the timeline replaces an address that is too long (#4354)."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    timeline = f"/admin/reports/families/{family.pk}/"
    plain = "/admin/reports/families/"
    directory = plain + "?response=submitted&sort=duid&reach=mail&mailing=yes"
    cases = {
        None: timeline,
        plain: plain,
        directory: directory,
        directory + "&search=Lee": plain,
        plain + "?exact_code=ABCDEFGH": plain,
        plain + "?page=2": plain,
        plain + "?response=Smith": plain,
        plain + "?mailing=Smith": plain,
        plain + "?response=": plain,
        plain + "?response=submitted&response=started": plain,
        plain + "?" + "&" * 600: plain,
        plain + "?sort=" + "a" * 1024: timeline,
        plain + "../../../": timeline,
        timeline: timeline,
        "https://evil.example/admin/reports/families/": timeline,
        "//evil.example/admin/reports/families/": timeline,
        "/\\evil.example/admin/reports/families/": timeline,
        "javascript:alert(1)": timeline,
        "/admin/reports/": timeline,
        f"/admin/reports/families/{uuid4()}/": timeline,
        "/admin/nowhere/": timeline,
    }
    for given, expected in cases.items():
        response, secret = open_form(admin, family.pk, next=given)
        assert response.status_code == 200 and secret, given
        found = RETURN.search(response.content).group(1).decode()
        assert html.unescape(found) == expected, given


def test_back_from_open_form_keeps_the_directorys_filters(
    live_response_service, google, caplog
):
    """Filters travel in the POST body, so the page names its own address:
    Back from the form opens the same list (#4354). A name search or a code
    is private: with one applied, neither the row's form, the address Back
    opens, nor a log line holds it, and Back opens the plain directory."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    plain = "/admin/reports/families/"

    def back(filters):
        """The row's ``next`` with ``filters`` applied, as the hand-off keeps it."""
        response, body = as_web(search, admin, plain, filters)
        assert response.status_code == 200
        given = html.unescape(NEXT.search(body).group(1).decode())
        response, secret = open_form(admin, family.pk, next=given)
        assert response.status_code == 200 and secret
        found = html.unescape(RETURN.search(response.content).group(1).decode())
        assert found == given
        return found, response.content

    address, _ = back({"response": "not-submitted", "sort": "duid"})
    assert address == plain + "?response=not-submitted&sort=duid"
    response, body = as_web(get, admin, address)
    assert response.status_code == 200
    assert b'<option value="not-submitted" selected>' in body
    # In capitals, since the parish's own name on the page holds the word.
    for private in ({"search": "EXAMPL"}, {"exact_code": harness.code}):
        address, handoff = back({"response": "not-submitted"} | private)
        assert address == plain
        (value,) = private.values()
        assert value.encode() not in handoff and value not in caplog.text


MIGRATIONS = Path(__file__).resolve().parents[3] / (
    "src/parishkit/stewardship/schema/migrations"
)


def context_body(name):
    """``stewardship_safe_context_v1``'s whole definition in frozen file ``name``."""
    text = (MIGRATIONS / name).read_text(encoding="utf-8")
    start = text.index("CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1")
    return text[start : text.index("$_$;", start) + 4]


# The token change 0065 makes to the removed response lists' report_sort list.
SORTS = "'problem','-problem')"
STAFF_SORTS = "'problem','-problem','staff_entered','-staff_entered')"


@pytest.mark.parametrize(
    "older",
    [
        # Every database before 0065: 0059's body, the latest replacement.
        lambda: context_body("0059_campaign_archives.sql"),
        # A stale rebuild from 0050's body, which would drop 0059's archive
        # words while adding the staff sort tokens.
        lambda: context_body("0050_directory_response_filters.sql").replace(
            SORTS, STAFF_SORTS
        ),
    ],
    ids=["0059", "0050-plus-staff-sorts"],
)
def test_migration_self_check_refuses_an_older_context_body(older):
    """0065's DO block fails on 0059's context body and on 0050's with only
    the staff sort tokens added; on the installed body it passes.

    Each older body runs inside a rolled-back transaction, so the installed
    function is left as the full migration made it.
    """
    text = (MIGRATIONS / "0065_staff_entered.sql").read_text(encoding="utf-8")
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    body = older()
    assert body.count(STAFF_SORTS) + body.count(SORTS) == 1
    with connection.cursor() as cursor:
        # The grants the DO block compares against, as the file records them.
        cursor.execute(
            "SELECT set_config('stewardship.migration_0065_acl', (SELECT"
            " string_agg(p.proname||'='||coalesce(p.proacl::text,'default'),';'"
            " ORDER BY p.proname) FROM pg_proc p JOIN pg_namespace n ON"
            " n.oid=p.pronamespace WHERE n.nspname='public' AND"
            " p.proname='stewardship_safe_context_v1'), false)"
        )
        cursor.execute(check)
        with transaction.atomic():
            cursor.execute(body)
            with (
                pytest.raises(DatabaseError, match="Entered by Staff sorts"),
                transaction.atomic(),
            ):
                cursor.execute(check)
            transaction.set_rollback(True)
        cursor.execute(check)


def after_close(harness):
    """Close the harness's campaign through its real boundary; a later clock.

    The Family's own response comes first, as in Production, where the
    campaign's first response is long recorded before it closes. Returns
    the campaign clock three days after the end, for ``with``.
    """
    from datetime import timedelta

    from .campaign_builders import campaign_clock, close_campaign

    respond(harness)
    close_campaign(harness.campaign, uuid4())
    assert harness.campaign.state == "closed"
    return campaign_clock(
        harness.campaign.active_configuration.ends_at + timedelta(days=3)
    )


def test_open_form_enters_a_late_response_after_close(live_response_service, google):
    """#2294: after close, the Family's own code, link and session are still
    refused with the ended page, while Staff's Open form signs in, submits a
    response marked as entered by Staff and Late, and gets its receipt."""
    from parishkit.stewardship.responses.models import SubmissionReceiptOccurrence

    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    with after_close(harness):
        # The Family's own code is refused with the after-close page, and its
        # session from before the close ends at its next request.
        before = set(FamilySession.objects.values_list("pk", flat=True))
        own = as_web(Client().post, "/", {"code": harness.code})
        assert own.status_code == 403
        assert b"Sorry, the campaign is over" in own.content
        assert as_web(harness.client.get, "/family/").status_code == 302
        assert set(FamilySession.objects.values_list("pk", flat=True)) == before

        # Staff's Open form still works, marked with the Admin in SQL.
        admin, _ = signed_in()
        admin_id = PortalSession.objects.get(revoked_at__isnull=True).principal_id
        timeline = f"/admin/reports/families/{family.pk}/"
        _, body = as_web(get, admin, timeline)
        assert b"data-open-form" in body
        # The page's help, the timeline topic since its About panel went
        # (#3196), says Open form works after the close.
        assert b'data-help-toggle="/admin/help/timeline/"' in body
        _, topic = as_web(get, admin, "/admin/help/timeline/")
        assert b"it still works after the campaign closes" in b" ".join(topic.split())
        response, secret = open_form(admin, family.pk)
        assert response.status_code == 200 and secret
        redeemed = redeem(admin, secret)
        assert redeemed.status_code == 302 and redeemed["Location"] == "/family/"
        session = FamilySession.objects.exclude(pk__in=before).get()
        assert session.assisted_by_id == admin_id
        assert as_web(admin.get, "/family/").status_code == 200

        # A changed answer, so the late response has review items of its
        # own: the Family's earlier ones keep their own submitted time.
        staff = replace(harness, client=admin, request=redeemed.wsgi_request)
        form, answers = form_and_answers(staff)
        answers["family"]["email_opt_out"] = True
        assert submit(staff, form, answers).submission is not None
        late = Submission.objects.filter(family=family, mode="live").latest(
            "family_version"
        )
        assert late.entered_by_id == admin_id
        assert late.submitted_at >= harness.campaign.active_configuration.ends_at
        assert SubmissionReceiptOccurrence.objects.filter(submission=late).exists()

        # Late shows on the Timeline line, and on the review worklist rows.
        _, body = as_web(get, admin, timeline)
        assert body.count(b"Late: after the campaign closed") == 1
        _, body = as_web(get, admin, "/admin/reports/census/")
        assert b"Late: after the campaign closed" in body


@pytest.fixture
def two_family_service(monkeypatch, request):
    """``live_response_service`` with a second eligible Family, DUID 4.

    DUID 4 is a copy of DUID 1's household with its own Member and address;
    the fixture's own sign-in stays DUID 1's.
    """
    from . import response_builders

    original = response_builders.response_source

    def two_families():
        """The response corpus plus DUID 4 and its Member 5."""
        data = original()
        data.families[4] = data.families[1] | {
            "familyDUID": 4,
            "familyID": 14,
            "lastName": "Second",
            "eMailAddress": "second@example.org",
        }
        data.members[5] = data.members[3] | {
            "memberDUID": 5,
            "familyDUID": 4,
            "lastName": "Second",
            "emailAddress": "second@example.org",
        }
        return data

    monkeypatch.setattr(response_builders, "response_source", two_families)
    return request.getfixturevalue("live_response_service")


def family_page(browser):
    """The Family form page ``browser`` is served, and the statements run."""
    with CaptureQueriesContext(connection) as queries:
        page = as_web(browser.get, "/family/")
    assert page.status_code == 200
    # Without the GRANTs that as_web's own login runs, which name every table.
    statements = [q["sql"] for q in queries.captured_queries]
    return page.content.decode(), [s for s in statements if "GRANT " not in s]


def form_notice(page):
    """The words of the page's Open form notice, one paragraph a line."""
    notice = page[page.index("data-assisted>") : page.index("</section>")]
    return [
        " ".join(html.unescape(re.sub(r"<[^>]+>", "", words)).split())
        for words in re.findall(r"<p id=[^>]*>(.*?)</p>", notice, re.S)
    ]


def test_the_open_form_notice_names_the_family_and_its_earlier_answer(
    two_family_service, google
):
    """#4352: Staff read whose form it is, as the directory names the Family,
    and that it already answered, when, and whether online or by Staff. Each
    page load says what is true then; the Family's own page has none of it
    and reads nothing for it, whatever its browser asks."""
    harness = two_family_service
    families = {
        duid: FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=duid)
        for duid in (1, 4)
    }
    facts = snapshot_family_facts(current_snapshot(), [1, 4])
    assert facts[1].name != facts[4].name and "Second" in facts[4].name
    who = {
        duid: f"{fact.name} · "
        + (
            f"Envelope number {fact.envelope}"
            if fact.envelope
            else f"Family DUID {duid}"
        )
        for duid, fact in facts.items()
    }
    admin, _ = signed_in()

    def opened(duid):
        """Open the Family's form in Staff's browser; its request."""
        _, secret = open_form(admin, families[duid].pk)
        redeemed = redeem(admin, secret)
        assert redeemed.status_code == 302
        return redeemed.wsgi_request

    opened(1)
    page, _ = family_page(admin)
    assert form_notice(page) == [who[1], MARKED]
    assert '"notice notice-info" data-assisted>' in page

    # The Family answers online while no form of Staff's is open.
    respond(harness)
    online = Submission.objects.get(family=families[1])
    request = opened(1)
    page, statements = family_page(admin)
    assert form_notice(page) == [
        who[1],
        MARKED,
        f"This Family already submitted on {instant(online.submitted_at)}, online. "
        "If you are entering an older paper form, ask the Family first.",
    ]
    # A browser opening the page reads that time in words from the start, in
    # the parish's zone, before the script writes its own (#3840).
    opened_page = as_web(admin.get, "/family/", headers={"Sec-Fetch-Dest": "document"})
    [first] = re.findall(
        rf'<time datetime="{re.escape(instant(online.submitted_at))}"'
        r" data-local-instant>([^<]+)</time>",
        opened_page.content.decode(),
    )
    assert re.search(r"\d{4} at \d{1,2}:\d{2} [AP]M [A-Z]{3}$", first), first
    assert f'<strong translate="no">{html.escape(facts[1].name)}</strong>' in page
    # The DUID, the snapshot, the Family in it and the latest response.
    read = [sql for sql in statements if "stewardship_submission" in sql]
    named = [sql for sql in statements if "stewardship_snapshot_family" in sql]
    assert len(read) == len(named) == 1

    # Staff's Submit is the later one: the next page load says so.
    respond(replace(harness, client=admin, request=request))
    entered = Submission.objects.filter(family=families[1]).latest("family_version")
    assert entered.entered_by_id is not None
    opened(1)
    page, _ = family_page(admin)
    assert form_notice(page)[2].startswith(
        f"This Family already submitted on {instant(entered.submitted_at)}, "
        "entered by Staff. "
    )

    # Another Family's form in the same browser: a tab restored later is drawn
    # again for the session it now has, so name and form are the same Family's.
    opened(4)
    page, _ = family_page(admin)
    assert form_notice(page) == [who[4], MARKED]
    assert facts[1].name not in html.unescape(page)

    # The Family's own page, after it signs in again.
    own, _ = as_web(login, harness.code)
    page, statements = family_page(own)
    assert "data-assisted" not in page and "already submitted" not in page
    assert html.escape(facts[1].name) not in page and "Family DUID" not in page
    assert not [
        sql
        for sql in statements
        if "stewardship_submission" in sql or "stewardship_snapshot_family" in sql
    ]


def test_the_open_form_notice_follows_the_testing_rehearsal(response_service, google):
    """#4352: in Testing the earlier answer is the current rehearsal's, as the
    form's is, never an earlier rehearsal's."""
    from .test_member_request_authority_postgresql import restart_rehearsal

    harness = response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    respond(harness)
    assert Submission.objects.get(family=family).mode == "test"
    admin, _ = signed_in()

    def noticed():
        """Open the form anew; the notice's paragraphs."""
        _, secret = open_form(admin, family.pk)
        assert redeem(admin, secret).status_code == 302
        return form_notice(family_page(admin)[0])

    assert ", online. If you are entering an older paper form" in noticed()[2]
    restart_rehearsal(harness)
    assert Submission.objects.filter(family=family).count() == 1
    assert len(noticed()) == 2


def test_the_open_form_notice_without_a_name_or_an_envelope_number(
    live_response_service, google, monkeypatch, caplog
):
    """#4352: no current ParishSoft data, a Family missing from it, one
    without a name, and envelope number 0 (none) still show which Family it
    is. A database error in these reads is logged, and the form opens with
    the notice's fixed words."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    assert redeem(admin, secret).status_code == 302
    current = assisted_entry.current_snapshot
    read = assisted_entry.snapshot_family_facts
    for snapshot in (None, uuid4()):
        monkeypatch.setattr(assisted_entry, "current_snapshot", lambda s=snapshot: s)
        assert form_notice(family_page(admin)[0]) == ["Family DUID 1", MARKED]
    monkeypatch.setattr(assisted_entry, "current_snapshot", current)
    monkeypatch.setattr(
        assisted_entry, "snapshot_family_facts", lambda snapshot, _: read(snapshot, [9])
    )
    assert form_notice(family_page(admin)[0]) == ["Family DUID 1", MARKED]
    monkeypatch.setattr(
        assisted_entry,
        "snapshot_family_facts",
        lambda *_: {1: FamilyFacts("", 0, "")},
    )
    assert form_notice(family_page(admin)[0]) == ["Family DUID 1", MARKED]

    def broken(*_):
        """A statement the database refuses."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1/0")

    monkeypatch.setattr(assisted_entry, "snapshot_family_facts", broken)
    caplog.clear()
    assert form_notice(family_page(admin)[0]) == [MARKED]
    assert [
        r.levelname for r in caplog.records if r.msg == "report_shaping_failed"
    ] == ["WARNING"]
    # In a caller's transaction, that transaction goes on.
    session = FamilySession.objects.get(assisted_by_id__isnull=False)
    with transaction.atomic():
        assert assisted_entry.form_family(session) is None
        assert FamilyCampaign.objects.filter(pk=family.pk).exists()


def test_open_form_enters_a_familys_first_response_after_close(
    two_family_service, google
):
    """#2294: after close, Open form submits the first response of a Family
    that never responded: its first-response pointer is set, the receipt is
    queued, the response records the Admin, and it is marked Late."""
    from parishkit.stewardship.responses.models import SubmissionReceiptOccurrence

    harness = two_family_service
    second = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=4)
    assert second.portal_eligible and second.first_live_submission_id is None
    with after_close(harness):
        assert not Submission.objects.filter(family=second)
        admin, _ = signed_in()
        admin_id = PortalSession.objects.get(revoked_at__isnull=True).principal_id
        response, secret = open_form(admin, second.pk)
        assert response.status_code == 200 and secret
        redeemed = redeem(admin, secret)
        assert redeemed.status_code == 302 and redeemed["Location"] == "/family/"

        staff = replace(harness, client=admin, request=redeemed.wsgi_request)
        form, answers = form_and_answers(staff)
        answers["family"]["email_opt_out"] = True
        late = submit(staff, form, answers).submission
        assert late is not None and late.family_id == second.pk
        assert late.entered_by_id == admin_id and late.family_version == 1
        assert late.submitted_at >= harness.campaign.active_configuration.ends_at
        second.refresh_from_db()
        assert second.first_live_submission_id == late.pk
        assert second.effective_submission_id == late.pk
        receipt = SubmissionReceiptOccurrence.objects.get(submission=late)
        assert receipt.disposition == "queued" and receipt.outbox_id is not None

        _, body = as_web(get, admin, f"/admin/reports/families/{second.pk}/")
        assert body.count(b"Late: after the campaign closed") == 1
        assert b"Entered by Staff" in body
        assert b"by Staff for the Family" not in body
        _, body = as_web(get, admin, "/admin/reports/census/")
        assert b"Late: after the campaign closed" in body


def test_the_close_keeps_open_forms_session(live_response_service, google):
    """#2294: the close revokes every Family's own session but not one Open
    form started, so Staff mid-entry at the close can still submit."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    own = FamilySession.objects.get(revoked_at__isnull=True)
    admin, _ = signed_in()
    _, secret = open_form(admin, family.pk)
    redeemed = redeem(admin, secret)
    assert redeemed.status_code == 302
    assisted = FamilySession.objects.get(assisted_by_id__isnull=False)
    with after_close(harness):
        own.refresh_from_db()
        assisted.refresh_from_db()
        assert own.revoked_at is not None
        assert assisted.revoked_at is None
        assert as_web(harness.client.get, "/family/").status_code == 302
        staff = replace(harness, client=admin, request=redeemed.wsgi_request)
        form, answers = form_and_answers(staff)
        answers["family"]["email_opt_out"] = True
        late = submit(staff, form, answers).submission
        assert late is not None and late.entered_by_id == assisted.assisted_by_id


def test_a_family_session_cannot_reach_the_late_admission(
    live_response_service, google
):
    """#2294: the after-close admission is bound to Open form's hand-off.

    A Family's own session has no ``assisted_by_id``, and the web login can
    neither set one nor sign in through the assisted function without a
    live Admin session; the Family's own sign-in function still refuses
    after close.
    """
    from parishkit.stewardship.accounts.family_authentication import _mint_session

    from .test_family_login_sql_postgresql import fresh_key

    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    own = FamilySession.objects.get(revoked_at__isnull=True)
    assert own.assisted_by_id is None
    digests = harness.service.mac.lookups(harness.campaign.pk, harness.code)
    admin, _ = signed_in()
    portal = PortalSession.objects.get(revoked_at__isnull=True)

    def mint(**options):
        """One SQL sign-in as the web login, in its own transaction."""
        with transaction.atomic():
            return _mint_session(fresh_key(), family.pk, **options)

    def rebind():
        """Try to mark the Family's own session as Staff's, as the web login."""
        with transaction.atomic():
            FamilySession.objects.filter(pk=own.pk).update(
                assisted_by_id=portal.principal_id, version=own.version + 1
            )

    # The web login, which may update Family sessions, cannot do that.
    with pytest.raises(DatabaseError, match="immutable"):
        as_web(rebind)
    with after_close(harness):
        # The Family's own sign-in refuses after close, whatever it presents.
        assert as_web(mint, digests=digests) is None
        # The assisted one needs a live Admin portal session.
        assert as_web(mint, digests=digests, assisted_session=uuid4()) is None
        assert as_web(mint, digests=digests, assisted_session=own.pk) is None
        with unguarded():
            PortalSession.objects.filter(pk=portal.pk).update(
                revoked_at=portal.last_activity_at, version=portal.version + 1
            )
        assert as_web(mint, digests=digests, assisted_session=portal.pk) is None
        # It never takes a link.
        with pytest.raises(ValueError):
            mint(token="x" * 43, assisted_session=portal.pk)
        assert not FamilySession.objects.filter(assisted_by_id__isnull=False)


def frozen_body(name, function):
    """``function``'s whole CREATE definition in frozen file ``name``."""
    text = (MIGRATIONS / name).read_text(encoding="utf-8")
    start = re.search(rf"CREATE (OR REPLACE )?FUNCTION public\.{function}\(", text)
    start = start.start()
    return text[start : text.index("$$;", start) + 3]


# Each body 0188 replaces, with its #2294 admission undone the way an older
# or partial install would lack it; and the receipt guard without its rights.
STALE_0188 = {
    "session-guard": (
        "stewardship_family_session_mutable_v1",
        'OR NEW."assisted_by_id" IS DISTINCT FROM OLD."assisted_by_id" ',
        "",
    ),
    "form-guard": (
        "stewardship_family_baseline_guard_v1",
        "(session_row.assisted_by_id IS NULL OR campaign_row.state<>'closed')",
        "true",
    ),
    "submit-guard": (
        "stewardship_submission_guard_v1",
        "(campaign_row.state='closed' AND session_row.assisted_by_id IS NOT NULL)",
        "false",
    ),
    "receipt-guard": (
        "stewardship_submission_receipt_command_v1",
        "WHERE b.id=s.baseline_id AND fs.assisted_by_id IS NOT NULL",
        "WHERE false",
    ),
    "close-revocation": (
        "stewardship_token_campaign_effects_v1",
        "\n          AND (NEW.state<>'closed' OR assisted_by_id IS NULL);",
        ";",
    ),
}
# The SECURITY DEFINER functions 0188 replaces, each also tested as invoker.
INVOKERS_0188 = {
    "receipt-invoker": "stewardship_submission_receipt_command_v1",
    "effects-invoker": "stewardship_token_campaign_effects_v1",
}


@pytest.mark.parametrize("stale", [*STALE_0188, *INVOKERS_0188])
def test_migration_0188_self_check_refuses_a_stale_install(stale):
    """0188's DO block passes on its own schema and fails when any one
    replaced body lacks #2294's change, or a replaced definer lost SECURITY
    DEFINER. Each stale install runs in a rolled-back transaction, with
    0188's own Open form sign-in, which 0215 (#205) replaced, and the submission
    guard as before 0277 (#3904) split it."""
    text = (MIGRATIONS / "0188_staff_open_after_close.sql").read_text(encoding="utf-8")
    check = re.search(r"^DO \$check\$.*?\$check\$;", text, re.M | re.S)[0]
    sign_in = frozen_body(
        "0188_staff_open_after_close.sql", "stewardship_family_assisted_login_v1"
    )
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(sign_in.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
        cursor.execute(
            "ALTER FUNCTION public.stewardship_family_assisted_login_v1("
            "character varying, uuid, uuid, jsonb, uuid) SECURITY DEFINER"
        )
        cursor.execute(SUBMISSION_BEFORE_0277)
        cursor.execute(check)
        with transaction.atomic():
            if stale in INVOKERS_0188:
                cursor.execute(
                    f"ALTER FUNCTION public.{INVOKERS_0188[stale]}() SECURITY INVOKER"
                )
            else:
                function, new, old = STALE_0188[stale]
                body = frozen_body("0188_staff_open_after_close.sql", function)
                assert body.count(new) == 1
                cursor.execute(body.replace(new, old))
            with (
                pytest.raises(DatabaseError, match="Migration 0188"),
                transaction.atomic(),
            ):
                cursor.execute(check)
            transaction.set_rollback(True)
        transaction.set_rollback(True)
