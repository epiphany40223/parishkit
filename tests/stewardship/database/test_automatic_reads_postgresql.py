"""Automatic reads after a change of roles or Ministries (#3991).

Every page or status region that an open page reads by itself is held to what
its reader may see now, and leaves the session, and its cookie, to the next
request a person makes.
"""

# ruff: noqa: F811 -- pytest resolves the imported fixture dependencies.

from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts.models import PortalSession, PortalUser
from parishkit.stewardship.accounts.users_schema import uses_users
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses.models import AdditionalInformationItem

from ..policy_factory import address, user
from .auth_builders import signed_in
from .campaign_builders import change
from .response_builders import ministry_source
from .source_builders import promote
from .task_logins import task_login
from .test_export_views_postgresql import create
from .test_export_views_postgresql import page as export_page
from .test_ministry_count_links_postgresql import PAGE, signed_in_as
from .test_ministry_reports_postgresql import LEADERS, prepare, setup
from .test_report_selection_postgresql import pointer
from .test_report_workspace_postgresql import http_scenario, read  # noqa: F401
from .test_weekly_observation_postgresql import respond

pytestmark = pytest.mark.django_db(transaction=True)

READER = "reader@example.org"
AUTOMATIC = {"HTTP_X_PARISHKIT_READ": "passive"}


def give(store, role):
    """Give the reader ``role`` in place of any they had, in the policy's form."""
    records = store.active().document()["sections"]["login_rules"]
    patch = [
        {"operation": "remove", "section": "login_rules", "id": row["id"]}
        for row in records
        if row["values"].get("email") == READER
    ]
    if patch:
        assert change(store, store.active(), uuid4(), patch).state == "applied"
    if uses_users(store.active().document()):
        rule = user(READER, role)
    else:
        rule = address(READER, roles=(role,))
    patch = [{"operation": "add", "section": "login_rules", **rule}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"


def automatic(browser, path, status):
    """Read ``path`` as an open page does: no cookie, the session untouched."""
    reader = PortalUser.objects.get(email=READER)
    row = PortalSession.objects.get(revoked_at__isnull=True, principal_id=reader.pk)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, path, **AUTOMATIC)
    assert response.status_code == status, (path, body[:500])
    assert not response.cookies, path
    kept = PortalSession.objects.get(pk=row.pk)
    assert (kept.revoked_at, kept.version) == (None, row.version), path
    return body


def person(browser):
    """The next page a person opens replaces the session."""
    old = browser.cookies["pk_admin"].value
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        assert browser.get("/admin/").status_code == 200
    assert browser.cookies["pk_admin"].value != old


def test_every_automatic_read_is_held_to_the_new_role(http_scenario, google):
    """Each view answers what the new role allows, and refuses what it
    doesn't, on the session of the old one. One scenario serves them all."""
    scenario, _ = http_scenario
    store, facts = scenario[0], scenario[2]
    pointer(facts)
    give(store, "administrator")
    google[0].update(sub="synthetic-reader", email=READER)
    browser, _ = signed_in()
    export = create((scenario, browser))
    figures = f"&scope=historical&shown={facts.pk}"
    staff = {
        "dashboard": reverse("admin:response_dashboard") + "?scope=historical",
        "figures": reverse("admin:response_dashboard_status")
        + "?view=dashboard"
        + figures,
        "comparison": reverse("admin:campaign_comparison"),
        "report emails": reverse("admin:report_emails"),
        "contacts": reverse("admin:information_contacts_status") + "?shown=0",
        "refused refresh": reverse("admin:refused_refresh_status") + "?reread=1",
        "export": export_page(export),
    }
    administrator = {
        "leaders": reverse("admin:user_leaders_status") + "?shown=0",
        "ministry leaders": reverse("admin:ministry_leaders_status")
        + "?shown=0&tab=leaders",
        "load": reverse("admin:campaign_load_status"),
    }
    give(store, "staff")
    for path in staff.values():
        automatic(browser, path, 200)
    for path in administrator.values():
        automatic(browser, path, 403)
    person(browser)
    give(store, "administrator")
    for path in (staff | administrator).values():
        automatic(browser, path, 200)
    person(browser)
    give(store, "ministry_leader")
    for path in (staff | administrator).values():
        automatic(browser, path, 403)


def test_a_requests_re_read_is_held_to_the_new_role(live_response_service, google):
    """An Information request's own re-read, whose words only Staff may see."""
    harness = live_response_service
    respond(harness, "Please call us")
    item = AdditionalInformationItem.objects.get()
    path = reverse("admin:information_item", args=[item.pk])
    store = harness.service.store
    give(store, "administrator")
    google[0]["email"] = READER
    browser, _ = signed_in()
    give(store, "staff")
    assert b"Please call us" in automatic(browser, path, 200)
    person(browser)
    give(store, "ministry_leader")
    assert b"Please call us" not in automatic(browser, path, 403)


def test_an_automatic_read_leaves_out_a_ministry_no_longer_led(
    response_service, google
):
    """The role stays and one of two Ministries goes: the leader's open list
    re-reads itself without it, on the same session (#3991)."""
    harness = setup(response_service)
    email = "leader-4-9@example.org"
    browser, _ = signed_in_as(harness, google, email, ["ministry_leader"])
    row = PortalSession.objects.get()

    def listed(**headers):
        """The whole list's answer, with whether it names each Ministry."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response, body = read(browser, PAGE + "?stage=all", **headers)
        assert response.status_code == 200
        return response, b"Choir" in body, b"Food pantry" in body

    assert listed()[1:] == (True, True)
    version = PortalSession.objects.get().version
    snapshot, claim = prepare(ministry_source(), {**LEADERS, email: [9]})
    promote(snapshot, claim, harness.campaign, harness.rings)
    response, *named = listed(**AUTOMATIC)
    assert named == [False, True] and not response.cookies
    kept = PortalSession.objects.get()
    assert (kept.pk, kept.revoked_at, kept.version) == (row.pk, None, version)
    # A person's own read says the same, on a new session.
    response, *named = listed()
    assert named == [False, True] and "pk_admin" in response.cookies
