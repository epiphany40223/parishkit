"""Changing a live campaign's Ministries (#342): guard, answers, reports, audit."""

import re
from datetime import timedelta
from html import unescape
from uuid import uuid4

import pytest
from django.db import DatabaseError, transaction
from django.urls import reverse

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.configuration_installation import (
    DatabaseMaterializer,
    install_request,
)
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.campaigns import admission, configuration, live_ministries
from parishkit.stewardship.campaigns.lifecycle import Action
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.ministries import MinistryQuery, ministry_page
from parishkit.stewardship.reports.ministry_followup import FollowupQuery, followup_page
from parishkit.stewardship.source.version_models import SourceMinistry
from parishkit.stewardship.workflows.models import MinistryRequest

from .auth_builders import signed_in
from .campaign_builders import campaign_clock, change, close_campaign, command
from .packet_projection import packet, sections
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    respond,
    start,
)
from .task_logins import task_login
from .test_ministry_followup_postgresql import member_gone
from .test_ministry_followup_postgresql import read as followup
from .test_ministry_reports_postgresql import actor, page, setup
from .test_ministry_responses_postgresql import revisit
from .test_parish_views_postgresql import digest
from .test_policy_postgresql import user
from .test_renewals_postgresql import Reviewed, keep, refresh

pytestmark = pytest.mark.django_db(transaction=True)

NO_WAY_BACK = (
    "You can't add back a Ministry that is no longer in ParishSoft unless ParishSoft "
    "lists it again."
)


def select(harness, duids, *, patches=(), **values):
    """Request and install one live campaign change; return the receipt or error."""
    store = harness.service.store
    try:
        return change(
            store,
            store.active(),
            uuid4(),
            [
                {
                    "operation": "update",
                    "section": "campaigns",
                    "id": str(harness.campaign.pk),
                    "values": {
                        "ministry_duids": None if duids is None else list(duids),
                        **values,
                    },
                },
                *patches,
            ],
        )
    except (ConfigError, DatabaseError) as error:
        return error


def selected(harness):
    """The current campaign's applied Ministry selections."""
    harness.campaign.refresh_from_db()
    return harness.campaign.active_configuration.values["ministry_duids"]


def applied(result):
    """Whether a live change actually applied."""
    return getattr(result, "state", None) == "applied"


def open_requests(duid):
    """The current (not replaced or withdrawn) requests for one Ministry."""
    return MinistryRequest.objects.filter(ministry_duid=duid).exclude(
        state__in=("superseded", "cancelled")
    )


def summaries(harness):
    """Report summary rows keyed by DUID."""
    return {row["duid"]: row for row in page(harness)["summaries"]}


def test_removal_keeps_answers_marks_reports_and_readding_restores(
    response_service, google
):
    """Removing never deletes or hides answers; adding back shows them again."""
    harness = setup(response_service)
    assert harness.campaign.structural_locked and harness.campaign.state == "active"
    request = open_requests(9).get()
    assert applied(select(harness, [4]))
    assert selected(harness) == [4]
    request.refresh_from_db()
    assert request.state == "new" and open_requests(9).count() == 1
    rows = summaries(harness)
    assert rows[9]["in_campaign"] is False and rows[9]["joining"] == 1
    assert rows[4]["in_campaign"] is True
    # Staff follow-up keeps the request, marked, until staff close it.
    admin = user("admin@example.org")
    staff = Principal(admin.pk, frozenset({"staff"}), frozenset())
    queue = followup(harness, staff)
    assert {row["ministry_duid"]: row["in_campaign"] for row in queue["rows"]} == {
        9: False,
        4: True,
    }
    assert {row["duid"]: row["in_campaign"] for row in queue["ministries"]}[9] is False
    # The packet projection still offers the removed Ministry, marked.
    _, captured = sections(packet(harness, admin.pk, (9,)))
    assert captured[9]["in_campaign"] is False and len(captured[9]["rows"]) == 1
    # The Family no longer sees it; resubmitting does not withdraw the request.
    form = revisit(harness)
    assert [option["id"] for option in form["ministries"]["options"]] == [4]
    respond(harness, form, answers_for(form))
    assert open_requests(9).get().state == "new"
    # Adding it back restores the answer on the form and in reports.
    assert applied(select(harness, [4, 9]))
    assert summaries(harness)[9]["in_campaign"] is True
    form = revisit(harness)
    assert form["ministries"]["members"]["3"]["join"] == [9]


@pytest.mark.parametrize("bypass", [False, True])
def test_guard_allows_only_selection_changes_on_a_live_campaign(
    response_service, monkeypatch, bypass
):
    """Every other structural field stays locked, beside a selection or alone.

    With the whole Python campaign admission bypassed, SQL's own structural
    lock still refuses the other field, so the exemption covers only
    ``ministry_duids``.
    """
    harness = setup(response_service)
    if bypass:
        monkeypatch.setattr(admission, "validate_installation", lambda *a, **k: None)
        # Two-sided: the exemption itself admits a selection-only change.
        assert applied(select(harness, [4]))
        assert applied(select(harness, [4, 9]))
    result = select(harness, [4], additional_information=False)
    assert not applied(result) and selected(harness) == [4, 9]
    if bypass:
        assert "Live structural settings are locked" in str(result)
        return
    assert "structural settings are locked" in str(
        admission_error(harness, [4], start_date="2054-01-02")
    )
    result = select(harness, [4, 9], modules=["ministry"])
    assert not applied(result) and selected(harness) == [4, 9]


def admission_error(harness, duids, **values):
    """Python admission's refusal of one candidate, without installing it."""
    document = harness.service.store.active().document()
    row = next(
        item
        for item in document["sections"]["campaigns"]
        if item["id"] == str(harness.campaign.pk)
    )
    row["values"].update(ministry_duids=list(duids), **values)
    with pytest.raises(ConfigError) as error:
        admission.validate_installation(document)
    return error.value


SQL_REFUSAL = "Live Ministry selections can only add current Ministries"


def refused(harness, result, refusals, expected=(4,), *, message):
    """A refused change leaves selections alone, refused by the expected layer.

    Python's refusal is a failed request (``refusals`` records the error the
    admission check raised). With that check bypassed, the installer reaches
    the SQL guard, whose refusal stops it; such a database then needs operator
    recovery, so each bypassed case is a separate test.
    """
    assert not applied(result), result
    assert selected(harness) == list(expected)
    if refusals is None:
        assert SQL_REFUSAL in str(result)
    else:
        assert result.state == "failed"
        assert result.failure_code == "invalid_candidate"
        assert [str(error) for error in refusals] == [message]


def checking(monkeypatch, *, bypass):
    """Bypass the Python admission check, or record what it refuses."""
    if bypass:
        monkeypatch.setattr(live_ministries, "check_live_selection", lambda *a: None)
        return None
    refusals, original = [], live_ministries.check_live_selection

    def spy(*args):
        """Record the Python refusal before the installer reports it."""
        try:
            return original(*args)
        except ConfigError as error:
            refusals.append(error)
            raise

    monkeypatch.setattr(live_ministries, "check_live_selection", spy)
    return refusals


@pytest.mark.parametrize("bypass", [False, True])
def test_added_ministry_must_be_current(response_service, monkeypatch, bypass):
    """Python refuses first; with Python bypassed, the SQL guard still refuses.

    There is no inactive Ministry any more (#1267): a Ministry in the
    ParishSoft catalog can always be added."""
    harness = setup(response_service)
    assert applied(select(harness, [4]))
    refusals = checking(monkeypatch, bypass=bypass)
    # DUID 123 is not in the ParishSoft catalog.
    refused(
        harness,
        select(harness, [4, 123]),
        refusals,
        message="Only current Ministries can be added.",
    )
    if not bypass:
        # The current Ministry can be added.
        assert applied(select(harness, [4, 9]))


@pytest.mark.parametrize("bypass", [False, True])
def test_closed_campaign_selections_cannot_change(
    response_service, monkeypatch, bypass
):
    """Once closed, even removal is refused, in Python and in SQL."""
    harness = setup(response_service)
    close_campaign(harness.campaign, uuid4())
    assert harness.campaign.state == "closed"
    refusals = checking(monkeypatch, bypass=bypass)
    refused(
        harness,
        select(harness, [4]),
        refusals,
        (4, 9),
        message="Campaign structural settings are locked.",
    )


def post(browser, url, values):
    """A CSRF-protected Admin form post."""
    return browser.post(
        url, values | {"csrfmiddlewaretoken": browser.cookies["pk_admin_csrf"].value}
    )


def live_post(browser, page, duids, **extra):
    """A live campaign's Review on Campaign settings, as a browser posts it.

    Only its open settings are sent: the Ministry list, the leader roles in
    effect and, while it may move, the end date at its saved value.
    """
    data = {
        "action": "preview",
        "ministry_duids": duids,
        "ministry_leader_roles": ["Chairperson", "Staff"],
        "base_digest": digest(page),
    }
    end = re.search(
        r'<input type="date" name="end_date" value="([^"]+)"(?![^>]*disabled)[^>]*>',
        page.content.decode(),
    )
    if end:
        data["end_date"] = end.group(1)
    return post(browser, reverse("admin:campaign_settings"), data | extra)


def ministry_list(page):
    """The Ministry list's select element on Campaign settings."""
    return re.search(
        r'<select name="ministry_duids".*?</select>', page.content.decode(), re.S
    ).group(0)


def test_campaign_settings_reviews_a_ministry_change_with_its_impact(
    response_service, google
):
    """A live campaign's Ministries change on Campaign settings (#1119): the
    review counts what removal touches; confirming records who and what."""
    harness = setup(response_service)
    browser, _ = signed_in()
    url = reverse("admin:campaign_settings")
    page = browser.get(url)
    listed = ministry_list(page)
    assert "disabled" not in listed.split(">", 1)[0]
    assert re.search(r'value="4"[^>]*selected', listed)
    # The old Campaign Ministries page is gone (no legacy URLs), and
    # Ministries links the Ministry list here.
    assert browser.get("/admin/parish/ministries/campaign/").status_code == 404
    ministries = browser.get(reverse("admin:ministries")).content.decode()
    assert f'href="{url}#ministry-selections"' in ministries
    review = live_post(browser, page, ["4"])
    assert review.status_code == 200, review.content
    body = unescape(review.content.decode())
    assert "data-review-answer" in body
    assert "Ministries to remove" in body and "Food pantry" in body
    # One submitted join request for Ministry 9, still awaiting follow-up.
    # The Ministry is named, with no DUID column (#1123).
    row = '<th scope="row">Food pantry</th>'
    assert (
        row + '<td class="numeric">1</td><td class="numeric">1</td>' in body
        and "DUID" not in body
    )
    # ParishSoft lists it, so it can be added back (#3774).
    assert NO_WAY_BACK not in body
    assert "Families with a form open now" in body
    assert "is left out of Memberships to renew for it" in body
    token = re.search(r'name="preview" value="([^"]+)"', review.content.decode())
    before = set(ConfigurationChangeRequest.objects.values_list("pk", flat=True))
    confirmed = post(
        browser, url, {"action": "confirm", "preview": unescape(token.group(1))}
    )
    assert confirmed.status_code == 302, confirmed.content
    request = ConfigurationChangeRequest.objects.exclude(pk__in=before).get()
    assert confirmed["Location"].startswith("/admin/changes/")
    assert request.patch == [
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(harness.campaign.pk),
            "values": {"ministry_duids": [4]},
        }
    ]
    audit = AuditContext.objects.get(event__event_type="campaign_ministries_requested")
    assert audit.event.subject_id == request.pk
    assert audit.event.actor_id == request.actor_id
    assert audit.event.campaign_reference == harness.campaign.pk
    assert audit.context == {
        "previous_ministry_duids": [4, 9],
        "ministry_duids": [4],
        "added_ministry_duids": [],
        "removed_ministry_duids": [9],
    }
    receipt = install_request(
        harness.service.store, request_id=request.pk, correlation_id=uuid4()
    )
    assert receipt.state == "applied" and selected(harness) == [4]
    # Adding it back says its earlier answer shows again, and the review
    # covers only the Ministries, so it never says changes apply together.
    readd = live_post(browser, browser.get(url), ["4", "9"])
    assert readd.status_code == 200, readd.content
    shown = unescape(readd.content.decode())
    assert "Ministries to add" in shown
    assert "1 earlier answer will show again" in shown
    assert "apply together" not in shown
    # Adding a Ministry that is not in the catalog is refused at the field.
    page = browser.get(url)
    refused = live_post(browser, page, ["4", "123"])
    assert refused.status_code == 400
    assert "Select a valid choice." in unescape(refused.content.decode())


@pytest.mark.parametrize("end", ["2099-12-31", None])
def test_adding_a_ministry_says_whose_renewals_are_left_out(
    response_service, google, end
):
    """Member 3 is in Choir (4), which the campaign adds later (#4079). The
    review says that Memberships to renew leaves out Families that submitted
    without it, but not before one has, nor when the membership has no end
    date, nor when one of the Family's responses did have it (#4263)."""
    harness = response_service
    harness.snapshot = refresh(harness, end)
    configure(harness, selected=(9,))
    harness = activate_response_service(harness)
    browser, _ = signed_in()
    url = reverse("admin:campaign_settings")

    def said():
        """Whether the review of adding Choir names what is left out."""
        review = live_post(browser, browser.get(url), ["4", "9"])
        assert review.status_code == 200, review.content
        body = unescape(review.content.decode())
        assert "Ministries to add" in body
        return "is left out of Memberships to renew for it" in body

    assert not said()
    keep(harness)
    assert said() is (end is not None)
    if end is None:
        return
    assert applied(select(harness, [4, 9]))
    keep(harness)
    assert applied(select(harness, [9]))
    assert not said()
    keep(harness)
    assert not said()


def test_a_kept_ministry_stays_to_renew_once_it_is_removed(response_service, google):
    """The Family keeps Choir, which then leaves the campaign, and answers again on
    a form without it: that answer says nothing of Choir (#4263)."""
    harness = response_service
    harness.snapshot = refresh(harness, "2099-12-31")
    configure(harness)
    harness = activate_response_service(harness)
    keep(harness)
    page = Reviewed.over(harness, google)
    assert applied(select(harness, [9]))
    assert page.listed() == {"Choir": "To renew"}
    keep(harness)
    assert page.listed() == {"Choir": "To renew"}
    refresh(harness, "2100-12-31")
    assert page.listed() == {"Choir": "Renewed"}


def test_a_live_campaign_keeps_a_ministry(response_service, google):
    """Emptying a live campaign's list is refused at the field and records
    nothing (#3787). One already empty holds back no other setting: its
    leader roles are still reviewed."""
    harness = setup(response_service)
    browser, _ = signed_in()
    url = reverse("admin:campaign_settings")
    requests = ConfigurationChangeRequest.objects.count()
    refused = live_post(browser, browser.get(url), [])
    assert refused.status_code == 400
    assert "Choose at least one Ministry.</li>" in refused.content.decode()
    assert ConfigurationChangeRequest.objects.count() == requests
    assert selected(harness) == [4, 9]
    assert applied(select(harness, []))
    page = browser.get(url)
    review = live_post(browser, page, [], ministry_leader_roles=["Chairperson"])
    assert review.status_code == 200, review.content
    assert "Ministry leader roles" in review.content.decode()


def test_a_live_ministry_review_is_refused_in_the_dialog(response_service, google):
    """Nothing changed, a stale page, an out-of-date Apply and a Ministry
    change made with another change are refused in the server's words, for
    the review dialog; none records a change."""
    harness = setup(response_service)
    browser, _ = signed_in()
    url = reverse("admin:campaign_settings")
    page = browser.get(url)
    unchanged = live_post(browser, page, ["4", "9"])
    assert unchanged.status_code == 400
    assert unchanged.json()["refusal"]["message"] == "No settings have changed."
    stale = live_post(browser, page, ["4"], base_digest="a" * 64)
    assert stale.status_code == 409
    assert stale.json()["refusal"]["message"] == (
        "This page changed in another tab or session."
    )
    mixed = live_post(browser, page, ["4"], ministry_leader_roles=["Chairperson"])
    assert mixed.status_code == 400
    assert mixed.json()["refusal"]["message"].startswith(
        "Change the Ministries on their own"
    )
    review = live_post(browser, page, ["4"])
    token = re.search(r'name="preview" value="([^"]+)"', review.content.decode())
    # The same change lands elsewhere after the review: Apply is refused.
    requests = ConfigurationChangeRequest.objects.count()
    assert applied(select(harness, [4]))
    refused = post(
        browser, url, {"action": "confirm", "preview": unescape(token.group(1))}
    )
    assert refused.status_code == 409
    assert refused.json()["refusal"] == stale.json()["refusal"]
    assert ConfigurationChangeRequest.objects.count() == requests + 1
    assert selected(harness) == [4]


def test_a_closed_campaigns_ministries_stay_locked(response_service, google):
    """Once the campaign closes, its Ministry list is locked in place with
    the reason in its tip, and nothing posted changes it."""
    harness = setup(response_service)
    close_campaign(harness.campaign, uuid4())
    browser, _ = signed_in()
    page = browser.get(reverse("admin:campaign_settings"))
    assert "disabled" in ministry_list(page).split(">", 1)[0]
    assert "this campaign has closed" in page.content.decode()
    requests = ConfigurationChangeRequest.objects.count()
    refused = live_post(browser, page, ["4"])
    assert 400 <= refused.status_code < 500
    assert ConfigurationChangeRequest.objects.count() == requests
    assert selected(harness) == [4, 9]


def test_background_work_holds_the_ministry_list_with_its_reason(
    response_service, google
):
    """While background work holds campaign changes, the live Ministry list
    stays where it is, locked, its tip saying it can change once that work
    finishes."""
    from django.db import connection, transaction

    from parishkit.stewardship.campaigns.models import CampaignWorkGate

    harness = setup(response_service)
    # A work gate (a purge reservation), the owner's sentinel only.
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE stewardship_campaign_work_gate DISABLE TRIGGER USER"
        )
        CampaignWorkGate.objects.create(
            campaign=harness.campaign,
            request_id=uuid4(),
            initiated_by_id=uuid4(),
            state="preparing",
        )
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
        cursor.execute("ALTER TABLE stewardship_campaign_work_gate ENABLE TRIGGER USER")
    browser, _ = signed_in()
    page = browser.get(reverse("admin:campaign_settings"))
    assert "disabled" in ministry_list(page).split(">", 1)[0]
    tip = re.search(
        r'id="id_ministry_duids_tip"[^>]*>(.*?)</span>', page.content.decode(), re.S
    )
    assert tip and "The Ministries can change once the background work" in tip.group(1)


def installed(harness, duids):
    """Record a live change, then install it as the real installer login."""
    from parishkit.stewardship.accounts.configuration_requests import record_request

    store = harness.service.store
    receipt = record_request(
        base_digest=store.active().digest,
        patch=[
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": {"ministry_duids": list(duids)},
            }
        ],
        actor_id=uuid4(),
        request_key=uuid4(),
        correlation_id=uuid4(),
    )
    with task_login(ServiceRole.CONFIG_INSTALLER, exact=True):
        return install_request(
            store, request_id=receipt.request_id, correlation_id=uuid4()
        )


def changed(harness, values, role):
    """Record one campaign change, then install it as ``role``'s real login."""
    from parishkit.stewardship.accounts.configuration_requests import record_request

    store = harness.service.store
    receipt = record_request(
        base_digest=store.active().digest,
        patch=[
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": values,
            }
        ],
        actor_id=uuid4(),
        request_key=uuid4(),
        correlation_id=uuid4(),
    )
    with task_login(role, exact=True):
        return install_request(
            store, request_id=receipt.request_id, correlation_id=uuid4()
        )


@pytest.mark.parametrize(
    "role", [ServiceRole.CONFIG_INSTALLER, ServiceRole.ADMIN_RECOVERY], ids=str
)
def test_only_an_addition_needs_the_catalog_function(
    response_service, monkeypatch, role
):
    """A login without the catalog grant still fires the pointer guard freely.

    PostgreSQL checks EXECUTE on a function when a statement naming it starts,
    whatever a CASE or AND would evaluate, and PL/pgSQL switches a trigger's
    statements to a generic plan after five runs in a session. So the guard
    names the catalog function only in a statement it reaches for an actual
    addition to a locked campaign. Here the login holds no catalog grant and
    applies seven guarded changes on one connection: a removal, then names.
    The real installer login holds the grant and adds Ministries elsewhere;
    setup completion runs as the worker (test_setup_completion_postgresql).
    """
    from . import task_logins as grants

    harness = setup(response_service)
    monkeypatch.setattr(grants, "runtime_functions", lambda *a, **k: frozenset())
    assert changed(harness, {"ministry_duids": [4]}, role).state == "applied"
    for number in range(6):
        result = changed(harness, {"name": f"Renamed {number}"}, role)
        assert result.state == "applied", result
    assert selected(harness) == [4]


def test_installer_login_applies_removal_and_addition(response_service):
    """pk_stewardship_config_installer has no source grants, yet both apply.

    A removal reads no catalog; an addition reads catalog presence through
    the definer function its runtime_functions() grant names, in Python
    preflight, at activation and in the SQL guard.
    """
    harness = setup(response_service)
    removal = installed(harness, [4])
    assert removal.state == "applied" and selected(harness) == [4]
    addition = installed(harness, [4, 9])
    assert addition.state == "applied" and selected(harness) == [4, 9]
    # Not in the catalog: a terminal refusal, never a request left queued.
    refused = installed(harness, [4, 9, 123])
    assert refused.state == "failed" and refused.failure_code == "invalid_candidate"
    assert selected(harness) == [4, 9]


def test_activation_recheck_refuses_a_ministry_dropped_after_preflight(
    response_service, monkeypatch
):
    """A promotion between preflight and activation is refused and restored.

    Preflight is skipped here, standing in for one that ran before the
    catalog changed. The recheck under the work-order lock refuses the
    addition, records the request as failed and selects the previous YAML
    again, so the next change applies without operator recovery.
    """
    harness = setup(response_service)
    monkeypatch.setattr(admission, "validate_installation", lambda *a, **k: None)
    result = installed(harness, [4, 9, 123])
    assert result.state == "failed" and result.failure_code == "invalid_candidate"
    assert selected(harness) == [4, 9]
    assert installed(harness, [4]).state == "applied" and selected(harness) == [4]


# A float never reaches SQL: the YAML layer refuses non-integer numbers.
@pytest.mark.parametrize("value", [None, [4, 4], ["4", 9], [9, 4]], ids=str)
def test_sql_requires_a_canonical_selection_list(response_service, monkeypatch, value):
    """With every Python check bypassed, SQL refuses a malformed live value.

    A missing key reaches the same test as JSON null: ``jsonb_typeof`` of SQL
    NULL is not 'array'. A request cannot remove the key through a patch.
    """
    harness = setup(response_service)
    monkeypatch.setattr(configuration, "_duids", lambda values: None)
    monkeypatch.setattr(admission, "validate_installation", lambda *a, **k: None)
    monkeypatch.setattr(live_ministries, "live_selection_admitted", lambda *a: True)
    result = select(harness, value)
    assert not applied(result) and selected(harness) == [4, 9]
    assert SQL_REFUSAL in str(result)


def scheduled(harness):
    """Activate the harness campaign before it starts, so it is scheduled."""
    from parishkit.stewardship.campaigns.rehearsals import (
        cleanup_rehearsal,
        invalidate_rehearsal,
    )

    start(harness)
    epoch = invalidate_rehearsal(campaign_id=harness.campaign.pk, admit=lambda *a: True)
    while cleanup_rehearsal(epoch):
        pass
    before = harness.campaign.active_configuration.starts_at - timedelta(days=1)
    with campaign_clock(before):
        command(harness.campaign, uuid4(), Action.ACTIVATE)
    harness.campaign.refresh_from_db()
    assert harness.campaign.state == "scheduled"
    assert harness.campaign.structural_locked
    return harness


@pytest.mark.parametrize("bypass", [False, True])
def test_scheduled_campaign_takes_the_exemption(response_service, monkeypatch, bypass):
    """SQL admits the change for a scheduled campaign too, Python bypassed or not."""
    harness = scheduled(response_service)
    if bypass:
        monkeypatch.setattr(admission, "validate_installation", lambda *a, **k: None)
        monkeypatch.setattr(live_ministries, "live_selection_admitted", lambda *a: True)
    assert applied(select(harness, [4])) and selected(harness) == [4]
    assert applied(select(harness, [4, 9])) and selected(harness) == [4, 9]


def test_a_removed_ministry_leaves_its_leaders_scope(response_service):
    """A Ministry's leaders lead it only while the campaign asks about it (#922).

    Removing it from a live campaign keeps its requests for Administrators
    and Staff, but its ParishSoft leaders no longer lead it, so the campaign
    leaves their report list.
    """
    harness = setup(response_service)
    leader = actor(harness, ("ministry_leader",), (9,))
    other = actor(harness, ("ministry_leader",), (77,))
    staff = actor(harness, ("staff",), ())

    def readable(principal):
        """Whether the reader's Ministry report reads the campaign, as the
        web login (``ministry_page`` refuses one it may not read)."""
        try:
            with (
                task_login(ServiceRole.WEB, exact=True, reconnect=True),
                transaction.atomic(),
            ):
                ministry_page(harness.campaign.pk, MinistryQuery(), principal)
        except PermissionError:
            return False
        return True

    assert readable(leader)
    assert not readable(other)
    assert applied(select(harness, [4]))
    assert not readable(leader)
    assert readable(staff)
    assert 9 in summaries(harness)


def test_removed_ministry_without_current_requests_leaves_reports(response_service):
    """A removed Ministry whose requests were all withdrawn is not listed."""
    harness = setup(response_service)
    form = revisit(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"]["join"] = []
    respond(harness, form, answers)
    assert not open_requests(9).exists()
    assert applied(select(harness, [4]))
    assert 9 not in summaries(harness)
    # The leader's report refuses the campaign, and the packet projection
    # asked for it has no section for it.
    leader = actor(harness, ("ministry_leader",), (9,))
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        transaction.atomic(),
        pytest.raises(PermissionError),
    ):
        ministry_page(harness.campaign.pk, MinistryQuery(), leader)
    assert 9 not in sections(packet(harness, user("admin@example.org").pk, (9,)))[1]


@pytest.mark.parametrize("case", ["moved", "inactive"])
def test_removed_ministry_kept_only_by_gone_members_leaves_reports(
    response_service, case
):
    """A removed Ministry whose only current requests are for Members no
    longer in ParishSoft is not listed empty in the queue's Ministry filter,
    the report summary or a packet; Staff still reach it where they list
    those requests, and it is back once the Member is current (#1219)."""
    harness = setup(response_service)
    admin = user("admin@example.org")
    staff = Principal(admin.pk, frozenset({"staff"}), frozenset())
    (request,) = open_requests(9)
    assert applied(select(harness, [4]))

    def listed():
        """Where the removed Ministry 9 appears: queue filter, summary, packet."""
        queue = {row["duid"] for row in followup(harness, staff)["ministries"]}
        _, captured = sections(packet(harness, admin.pk))
        return 9 in queue, 9 in summaries(harness), 9 in captured

    assert listed() == (True, True, True)
    member_gone(harness, case)
    assert listed() == (False, False, False)
    # Ministry 4 is still selected, so it stays, now empty.
    assert summaries(harness)[4]["requests"] == 0
    assert 9 not in sections(packet(harness, admin.pk, (9,)))[1]
    # Staff's own views of those requests keep it: the Status choice, the
    # roster list's "any" and the request page by id.
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        every = followup_page(
            harness.campaign.pk, FollowupQuery(), staff, every_member=True
        )
    for queue in (followup(harness, staff, state="not_in_parishsoft"), every):
        assert 9 in {row["duid"] for row in queue["ministries"]}
        assert [row["id"] for row in queue["rows"] if row["ministry_duid"] == 9] == [
            str(request.pk)
        ]
    (row,) = followup(harness, staff, request_id=request.pk)["rows"]
    assert row["ministry_duid"] == 9 and row["in_campaign"] is False
    member_gone(harness, "current")
    assert listed() == (True, True, True)
    assert summaries(harness)[9]["joining"] == 1


def test_editor_never_offers_a_ministry_parishsoft_no_longer_lists(
    response_service, google, monkeypatch
):
    """A locally active Ministry absent from ParishSoft is not addable live, and
    the review of its removal says so first (#3774)."""
    harness = setup(response_service)
    # Source versions are immutable, so read Ministry 9 as ParishSoft no
    # longer listing it; it stays locally active and in the settings catalog.
    original = SourceMinistry.payload

    def payload(self):
        """Ministry 9 as a later promotion would show it."""
        value = original.fget(self)
        if self.source_key == "9":
            value["catalog_present"] = False
        return value

    monkeypatch.setattr(SourceMinistry, "payload", property(payload))
    browser, _ = signed_in()
    page = browser.get(reverse("admin:campaign_settings"))
    assert 'value="9"' in ministry_list(page)
    review = live_post(browser, page, ["4"])
    assert review.status_code == 200, review.content
    assert NO_WAY_BACK in unescape(review.content.decode())
    # Removing the other one, which ParishSoft lists, says nothing of it.
    other = live_post(browser, page, ["9"])
    assert other.status_code == 200, other.content
    assert NO_WAY_BACK not in unescape(other.content.decode())
    assert applied(select(harness, [4]))
    form = browser.get(reverse("admin:campaign_settings"))
    assert form.status_code == 200, form.content
    assert 'value="4"' in ministry_list(form)
    assert 'value="9"' not in ministry_list(form)


def test_checkpoint_refusal_needs_a_structurally_locked_campaign(
    response_service, monkeypatch
):
    """The activation refusal a live change may record is refused for a draft,
    once its request stands at yaml_activated, as a release before #4091 left it."""
    harness = response_service
    start(harness)
    harness.campaign.refresh_from_db()
    assert not harness.campaign.structural_locked
    monkeypatch.setattr(live_ministries, "live_selection_admitted", lambda *a: False)
    prepare = DatabaseMaterializer.prepare

    def left_behind(materializer, version):
        """Prepare, and record the switch as the older release did."""
        prepare(materializer, version)
        materializer.checkpoint("yaml_activated")

    monkeypatch.setattr(DatabaseMaterializer, "prepare", left_behind)
    before = harness.service.store.active()
    result = select(harness, [4])
    assert not applied(result)
    assert "Invalid configuration installer transition" in str(result)
    assert harness.service.store.active() == before
    assert not ConfigurationChangeRequest.objects.filter(
        checkpoints__state="failed"
    ).exists()
