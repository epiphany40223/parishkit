"""The help centre and its topics through the portal, by role (#2614)."""

import json
import re
from uuid import uuid4

import pytest
from django.test import Client
from django.urls import reverse

from parishkit.stewardship.accounts.models import PortalSession
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.help import access, topics

from ..policy_factory import address
from .auth_builders import signed_in
from .campaign_builders import add_draft, change
from .leader_builders import make_leader

pytestmark = pytest.mark.django_db(transaction=True)
HTML = {"HTTP_ACCEPT": "text/html"}
CENTRE = "/admin/help/"


def sign_in(auth_service, google, role):
    """A browser signed in with ``role``, with a draft campaign."""
    store = auth_service.store
    add_draft(store, store.active(), uuid4())
    if role == "ministry_leader":
        make_leader(store, Campaign.objects.get(), "reader@example.org")
    elif role == "staff":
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
    if role != "administrator":
        google[0]["email"] = "reader@example.org"
    return signed_in()[0]


@pytest.mark.parametrize("role", ["administrator", "staff", "ministry_leader"])
def test_each_role_reads_its_topics_and_is_refused_the_rest(auth_service, google, role):
    """The centre, the foot and every topic's own address agree on the role."""
    browser = sign_in(auth_service, google, role)
    before = AuditEvent.objects.count()
    page = browser.get(CENTRE, **HTML)
    assert page.status_code == 200
    body = page.content.decode()
    assert "<h1>Help</h1>" in body
    assert '<a href="/admin/help/" aria-current="page">Help</a>' in body
    assert page["Cache-Control"] == "no-store"
    # The Staff reader holds no Family pledges designation (#3018), so the
    # topics of Pledges are refused to them.
    reader = access.reader(role, pledges=False)
    assert role != "staff" or not access.sees(reader, topics.load_topics()["pledges"])
    for slug, topic in topics.load_topics().items():
        answer = browser.get(reverse("admin:help_topic", args=[slug]), **HTML)
        text = answer.content.decode()
        if access.sees(reader, topic):
            assert answer.status_code == 200, slug
            assert f"<h1>{topic.title}</h1>" in text
            assert '<a href="/admin/help/" aria-current="true">Help</a>' in text
            assert f'<span aria-current="page">{topic.title}</span>' in text
        else:
            # The role refusal, as a page of theirs gives: no word of the topic.
            assert answer.status_code == 403, slug
            assert "Access unavailable" in text
            assert "Your access doesn" in text
            assert topic.title not in text and topic.summary not in text
            # A Staff member refused a Staff topic is told it needs the
            # Family pledges designation (#3018), as its page says.
            designation = "people designated to see individual Family pledges"
            assert (designation in text) is (
                role == "staff" and access.sees(access.reader("staff"), topic)
            ), slug
    # Help is a help page, not parish data: reading it is not audited.
    assert AuditEvent.objects.count() == before
    # Its foot entry is on every other page of the portal too.
    assert f'href="{CENTRE}"' in browser.get("/admin/", **HTML).content.decode()


@pytest.mark.parametrize(
    "state,phase",
    [
        ("draft", "Before the campaign"),
        ("scheduled", "Before the campaign"),
        ("active", "During the campaign"),
        ("closed", "After the campaign"),
        ("archived", "After the campaign"),
    ],
)
def test_the_phase_is_the_current_campaigns(
    auth_service, google, monkeypatch, state, phase
):
    """One card is marked, from the state the current campaign is stored in."""
    browser = sign_in(auth_service, google, "administrator")
    original = Campaign.from_db.__func__

    def stored(cls, *values):
        """The row as read, in ``state`` (its path there is not this test's)."""
        campaign = original(cls, *values)
        campaign.state = state
        return campaign

    monkeypatch.setattr(Campaign, "from_db", classmethod(stored))
    body = browser.get(CENTRE, **HTML).content.decode()
    assert body.count("You are here") == 1
    marked = body.split('class="panel help-phase" aria-current="step"')[1]
    assert f">{phase}</a></h3>" in marked.partition("</li>")[0]


def test_a_topic_greys_out_a_page_the_menu_greys_out_now(auth_service, google):
    """Navigation rule 6: a topic links a page only while the viewer may open it.

    On this draft the menu greys out Share options (it answers 409), so the
    topic shows it as the menu's greyed-out control with the same reason,
    while Parish settings, open now, stays a link.
    """
    browser = sign_in(auth_service, google, "administrator")
    share = reverse("admin:share_settings")
    # The menu's own reason for Share options, from Home.
    home = browser.get("/admin/", **HTML).content.decode()
    assert browser.get(share, **HTML).status_code == 409
    body = browser.get(f"{CENTRE}before-the-campaign/", **HTML).content.decode()
    assert f'href="{share}"' not in body
    control = re.search(
        r'<a class="disabled-control-link" role="link" aria-disabled="true"'
        r' tabindex="0" aria-describedby="(help-body-share-settings-\d+-tip)"'
        r' data-menu-tip>Share options</a><span class="admin-tip" id="\1"'
        r' role="tooltip">([^<]+)</span>',
        body,
    )
    assert control and control[2] in home
    assert f'href="{reverse("admin:parish_settings")}"' in body


def test_an_unreadable_help_file_keeps_the_refusal_page(
    auth_service, google, monkeypatch, caplog
):
    """A failed help-file read drops the menu, not the refusal page (#3382).

    The failure is raised at the help topics' own file read, which the
    chrome reaches through its Help entry. The greyed-out Share options
    page still answers 409 with its explanation, without the sidebar it
    has otherwise, and one WARNING names the error page's menu step.
    """
    from parishkit.logging import STRUCTURED_EXTRA_FIELD
    from parishkit.stewardship.observability import Event

    browser = sign_in(auth_service, google, "administrator")
    share = reverse("admin:share_settings")
    drawn = browser.get(share, **HTML)
    assert drawn.status_code == 409 and 'id="sidebar"' in drawn.content.decode()

    def unreadable(path):
        """The file read fails as an outage would; the text is private."""
        raise OSError("private path")

    # ``load_topics`` caches only a success, so the next read reaches the file.
    topics.load_topics.cache_clear()
    monkeypatch.setattr(topics, "_read", unreadable)
    with caplog.at_level("WARNING", logger="parishkit.stewardship"):
        answer = browser.get(share, **HTML)
    body = answer.content.decode()
    assert answer.status_code == 409
    assert "Share options" in body and 'id="sidebar"' not in body
    assert "private" not in body
    lines = [r for r in caplog.records if r.msg == Event.REPORT_SHAPING_FAILED]
    assert [r.levelname for r in lines] == ["WARNING"]
    logged = getattr(lines[0], STRUCTURED_EXTRA_FIELD)
    assert logged["failure_kind"] == "filesystem_unavailable"
    assert logged["error_class"] == "builtins.OSError"
    assert logged["shaping"] == "error_page_menu"
    assert "private" not in json.dumps(logged, default=str)


def test_no_phase_is_marked_without_a_campaign(auth_service, google):
    """Nothing is guessed: no card is marked and no campaign is named."""
    body = signed_in()[0].get(CENTRE, **HTML).content.decode()
    assert "Before the campaign" in body
    assert "You are here" not in body and "data-help-phase" not in body


def test_an_unknown_topic_is_missing_and_a_visitor_signs_in(auth_service, google):
    """No topic there is a 404 that leads to Help; no session goes to sign-in."""
    for path in (CENTRE, f"{CENTRE}glossary/", f"{CENTRE}connect-parishsoft/"):
        answer = Client().get(path, **HTML)
        assert answer.status_code == 302 and "/admin/login" in answer["Location"]
    # A visitor cannot tell a topic's address from any other.
    answer = Client().get(f"{CENTRE}nothing-here/", **HTML)
    assert answer.status_code == 302 and "/admin/login" in answer["Location"]
    browser, _ = signed_in()
    answer = browser.get(f"{CENTRE}nothing-here/", **HTML)
    assert answer.status_code == 404
    body = answer.content.decode()
    assert "There is no help topic at this address." in body
    assert 'href="/admin/help/"' in body
    assert browser.post(CENTRE).status_code in {403, 405}
    assert browser.get("/admin/help")["Location"] == CENTRE
    assert browser.get("/admin/help/glossary")["Location"] == f"{CENTRE}glossary/"


def test_a_leader_who_leads_no_ministry_is_refused_by_scope(
    auth_service, google, monkeypatch
):
    """Of the topics, they have their start page alone; the requests' is refused."""
    browser = sign_in(auth_service, google, "ministry_leader")
    from dataclasses import replace

    from parishkit.stewardship.accounts import help_views

    found = help_views.authenticated_admin
    monkeypatch.setattr(
        help_views,
        "authenticated_admin",
        lambda *args, **kwargs: replace(found(*args, **kwargs), ministries=frozenset()),
    )
    body = browser.get(CENTRE, **HTML).content.decode()
    assert "For Ministry leaders" in body
    assert f'href="{CENTRE}start-page/"' in body
    assert f'href="{CENTRE}ministry-requests/' not in body
    answer = browser.get(f"{CENTRE}ministry-requests/", **HTML)
    assert answer.status_code == 403
    assert "Decide the requests" not in answer.content.decode()


# These tests check only what the portal adds (middleware, the real session).
# The shared Help panel's contracts hold the markup and the answers in
# test_admin_page_help, without a database. No database test may import or
# even name the shared UI test helpers' package, so a change there skips the
# PostgreSQL group (quality_paths.database_free, #2975).
PANEL_READ = {"HTTP_X_PARISHKIT_READ": "passive", "HTTP_X_PARISHKIT_REGION": "help"}


def test_the_panel_reads_a_topic_alone_and_renews_no_sign_in(auth_service, google):
    """The help panel's read (#3196) gets the topic alone, sets no cookie and
    leaves the session's last activity as it was (UI-S-003); with no session
    it is the 401 the panel names, never a redirect to sign in."""
    browser = sign_in(auth_service, google, "administrator")
    before = PortalSession.objects.get().last_activity_at
    answer = browser.get(f"{CENTRE}users/", **PANEL_READ)
    assert answer.status_code == 200
    assert answer["Content-Type"].startswith("text/html")
    assert answer["X-ParishKit-Region"] == "help"
    assert answer["Cache-Control"] == "no-store"
    assert not answer.cookies
    assert answer.content.decode().lstrip().startswith("<h3>Users</h3>")
    assert PortalSession.objects.get().last_activity_at == before
    refused = Client().get(f"{CENTRE}users/", **PANEL_READ)
    assert refused.status_code == 401
    assert refused["Content-Type"].startswith("application/json")
    assert refused["Cache-Control"] == "no-store"
    assert not refused.cookies
    assert json.loads(refused.content) == {"error": "signed_out"}


def test_the_panel_greys_out_a_page_the_menu_greys_out_now(auth_service, google):
    """Navigation rule 6 in the help panel too (#3202): its read draws the
    viewer's chrome, so a topic's link to Share options, which this draft's
    menu greys out, is the greyed-out control with the menu's reason, as on
    the topic's own page. The read stays passive: no cookie, nothing written
    to the session's row, and no audit event."""
    browser = sign_in(auth_service, google, "administrator")
    share = reverse("admin:share_settings")
    home = browser.get("/admin/", **HTML).content.decode()
    session = PortalSession.objects.values().get()
    audited = AuditEvent.objects.count()
    answer = browser.get(f"{CENTRE}before-the-campaign/", **PANEL_READ)
    assert answer.status_code == 200
    assert answer["X-ParishKit-Region"] == "help"
    assert answer["Cache-Control"] == "no-store"
    assert not answer.cookies
    assert PortalSession.objects.values().get() == session
    assert AuditEvent.objects.count() == audited
    body = answer.content.decode()
    assert f'href="{share}"' not in body
    control = re.search(
        r'<a class="disabled-control-link" role="link" aria-disabled="true"'
        r' tabindex="0"'
        r' aria-describedby="(help-before-the-campaign-link-share-settings-\d+-tip)"'
        r' data-menu-tip>Share options</a><span class="admin-tip" id="\1"'
        r' role="tooltip">([^<]+)</span>',
        body,
    )
    assert control and control[2] in home
    assert f'href="{reverse("admin:parish_settings")}"' in body
    # No page round it: the chrome is read, never drawn.
    assert body.lstrip().startswith("<h3>") and "<nav" not in body


def test_the_panel_read_skips_the_menus_open_counts(auth_service, google, monkeypatch):
    """The topic shows no count, so the panel's read (#3202) does not run
    the menu's open-item statement, which every page load would pay again
    while Help stays open; the full Help page and the menu keep theirs."""
    from parishkit.stewardship.accounts import admin_context

    reads = []
    real = admin_context._read_open_counts

    def spy(*args, **kwargs):
        """The statement's reads, counted."""
        reads.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(admin_context, "_read_open_counts", spy)
    browser = sign_in(auth_service, google, "administrator")
    browser.get("/admin/", **HTML)
    assert len(reads) == 1
    browser.get(f"{CENTRE}before-the-campaign/", **PANEL_READ)
    assert len(reads) == 1
    browser.get(f"{CENTRE}before-the-campaign/", **HTML)
    assert len(reads) == 2


@pytest.mark.parametrize("role", ["administrator", "staff"])
def test_home_has_a_help_control_and_no_about_panel(auth_service, google, role):
    """An Administrator's Home has no About panel, and Staff's My review work
    lost its with batch 1 (#3196), so each has its Help control and the
    panel, opening its topic."""
    browser = sign_in(auth_service, google, role)
    body = browser.get("/admin/", **HTML).content.decode()
    assert body.count('data-help-toggle="/admin/help/start-page/"') == 1
    assert body.count("data-help-panel") == 1
    assert body.count("/static/parishkit/help.js") == 1
    assert "About this page" not in body
