"""The Family hub's census tabs under the real web login (#1678 slice 2).

A live Family answers twice through the real HTTP owner: first it renames
Member 3 (an Automatic change) and gives itself a new home address (By
hand); then it answers again, keeping both and adding a Member. The hub's
read (``hub_census.read_hub_census``) is checked as the restricted web
login, through the same stage mapping as the review worklist, and the page
itself for its Family and Member panels, its two extra statements and its
single audited view.
"""

from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.hub_census import read_hub_census
from parishkit.stewardship.reports.hub_streams import (
    read_hub_other,
    read_member_ministry,
)
from parishkit.stewardship.responses.effective import proposal_index
from parishkit.stewardship.responses.models import ProposedChange, Submission

from ..census_factory import address, member
from ..policy_factory import address as rule_address
from .auth_builders import signed_in
from .campaign_builders import change
from .census_decisions import decide
from .response_builders import answers_for, load_form, response_source
from .role_grants import web_login
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_census_resolution_postgresql import prepared, resolve
from .test_census_review_postgresql import review
from .test_member_requests_postgresql import revisit, send
from .test_ministry_submit_postgresql import Home, joins
from .test_report_workspace_postgresql import read as get
from .test_stale_submit_postgresql import Device, two_members

pytestmark = pytest.mark.django_db(transaction=True)

# Text only the hub's census statements hold (hub_census.SUBMISSION,
# PROPOSALS and ROSTER), to count them among a page load's statements.
CENSUS_SQL = (
    "'proposed_members', s.answers->'proposed_members'",
    "FROM stewardship_proposed_change p\nJOIN stewardship_submission s",
    "FROM stewardship_source_current c\nJOIN stewardship_family_campaign f",
)


def answer_twice(harness):
    """Rename Member 3 and move house, then answer again adding a Member."""
    added = str(uuid4())
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["members"]["3"]["first_name"] = "Requested"
        answers["family"]["home_address"] = address(line1="9 Census Way")
        send(harness, form, answers)
        form = revisit(harness)
        answers = answers_for(form)
        answers["proposed_members"][added] = member(first_name="Zed")
        send(harness, form, answers)
    return added


def hub(harness, family_id):
    """Read the hub's census tabs as the restricted web login."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        transaction.atomic(),
        CaptureQueriesContext(connection) as queries,
    ):
        census = read_hub_census(harness.campaign.pk, family_id, census=True)
    return census, len(queries)


def test_fields_and_stages_follow_the_change_rows_in_force(response_service, settings):
    """The response's rows, staged as the worklist stages them, as they move."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    harness, admin, staff, home, name = prepared(response_service)
    family_id = home.submission.family_id
    census, statements = hub(harness, family_id)
    assert statements == 2
    (row,) = census.family.changed
    assert row.label == "Home address" and "9 Census Way" in row.answer
    assert row.stage_label == "To review" and row.baseline_read is True
    assert {item.label for item in census.family.unchanged} >= {
        "Opt out of regular parish emails"
    }
    renamed = next(item for item in census.members if item.changed)
    (first,) = renamed.changed
    assert (first.label, first.answer, first.stage_label) == (
        "First name",
        "Requested",
        "To review",
    )
    assert first.baseline and first.baseline != "Requested"
    assert renamed.label.endswith(", Requested")
    # Accepting the rename and entering the address by hand move their
    # stages, through the real review and resolution services.
    review(harness, admin, name, "approved")
    resolve(harness, staff, home, "entered")
    census, _ = hub(harness, family_id)
    assert census.family.changed[0].stage_label == "Entered by hand"
    renamed = next(item for item in census.members if item.changed)
    assert renamed.changed[0].stage_label == "Ready to update"
    assert renamed.changed[0].placement.decision.label == "Accepted"
    # With the site's ParishSoft update off, staff enter the rename (#3713).
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = False
    census, _ = hub(harness, family_id)
    renamed = next(item for item in census.members if item.changed)
    assert renamed.changed[0].stage_label == "To enter by hand"
    # Another Family, with no response and no ParishSoft Member, has no
    # subjects; the response and its current Members are looked for.
    other = FamilyCampaign.objects.exclude(pk=family_id).values_list("pk", flat=True)
    census, statements = hub(harness, other[0])
    assert census.family is None and census.members == () and statements == 2


def test_before_a_response_each_member_has_a_marked_tab(
    live_response_service, auth_service, google
):
    """R39 finding 8: before the Family answers, each of its active, living
    Members in the current ParishSoft data has a tab marked No submission
    yet, named from ParishSoft, read as the restricted web login; an
    inactive or deceased Member has none. The page reads two census
    statements (the response, then the Members) on every tab."""
    harness = live_response_service
    data = response_source()
    base = data.members[3]
    data.members[4] = {**base, "memberDUID": 4, "firstName": "Second"}
    data.members[5] = {**base, "memberDUID": 5, "memberStatus": "Inactive"}
    data.members[6] = {**base, "memberDUID": 6, "memberStatus": "Deceased"}
    snapshot, claim = prepare(data)
    with task_login(ServiceRole.WORKER, exact=True):
        promote(snapshot, claim, harness.campaign, harness.rings)
    family_id = FamilyCampaign.objects.get(family_duid=1).pk
    census, statements = hub(harness, family_id)
    assert census.family is None and statements == 2
    assert [
        (item.key, item.label, item.mark, item.duid, item.rows)
        for item in census.members
    ] == [
        ("member-1", "Example, Member", "unsubmitted", 3, ()),
        ("member-2", "Example, Second", "unsubmitted", 4, ()),
    ]
    page = reverse("admin:timeline", args=[family_id])
    admin, login = signed_in()
    assert login.status_code == 302
    response, body, timeline_statements = as_web(admin, page)
    assert response.status_code == 200
    assert 'data-tab="member-2"' in body and 'data-tab="member-3"' not in body
    response, body, member_statements = as_web(admin, page + "?tab=member-1")
    assert response.status_code == 200
    panel = body.split('id="family-tabs-panel-member-1"')[1]
    assert '<span class="status-badge">No submission yet</span>' in panel
    assert "Open Census changes" not in panel
    assert timeline_statements == member_statements == 2


def test_a_second_response_keeps_each_change_once(live_response_service):
    """A Family answering again: the changes in force, an added Member last.

    The second answer left the first one's changes as its reviewed form
    showed them (#1705), so they stay in force on the first response and no
    row is replaced; the hub still shows each once."""
    harness = live_response_service
    added = answer_twice(harness)
    assert ProposedChange.objects.filter(execution="superseded").count() == 0
    family_id = ProposedChange.objects.values_list(
        "submission__family_id", flat=True
    ).first()
    census, _ = hub(harness, family_id)
    assert len(census.family.changed) == 1
    assert sum(len(item.changed) for item in census.members if item.mark != "new") == 1
    (new,) = [item for item in census.members if item.mark == "new"]
    assert new.key == f"member-{len(census.members)}"
    assert new.addition.stage_label == "To review"
    assert ("First name", "Zed") in [(row.label, row.answer) for row in new.rows]
    assert ProposedChange.objects.get(field="new_member").entity_key == added


def as_web(client, path):
    """GET ``path`` as the restricted web login, through the real read guard."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        CaptureQueriesContext(connection) as queries,
    ):
        response, body = get(client, path)
    # The hub's census statements, told apart by their own SQL text: the
    # rest of the page (sessions, guards, the timeline) is slice 1's.
    census = [
        query["sql"]
        for query in queries.captured_queries
        if any(text in query["sql"] for text in CENSUS_SQL)
    ]
    return response, body.decode(), len(census)


def test_the_hub_draws_each_census_panel_with_no_new_audit(
    live_response_service, auth_service, google
):
    """Family and Member panels; the same statements whichever tab is chosen."""
    harness = live_response_service
    answer_twice(harness)
    family_id = ProposedChange.objects.values_list(
        "submission__family_id", flat=True
    ).first()
    page = reverse("admin:timeline", args=[family_id])
    admin, login = signed_in()
    assert login.status_code == 302
    viewed = AuditEvent.objects.filter(event_type="family_timeline_viewed").count()
    response, body, timeline_statements = as_web(admin, page)
    assert response.status_code == 200
    assert 'data-tab="family"' in body and 'data-tab="member-1"' in body
    response, body, family_statements = as_web(admin, page + "?tab=family")
    assert response.status_code == 200
    panel = body.split('id="family-tabs-panel-family"')[1]
    assert "9 Census Way" in panel and "To review" in panel
    assert "Show unchanged" in panel
    response, body, member_statements = as_web(admin, page + "?tab=member-1")
    assert response.status_code == 200 and 'id="hub-member-1-changed-caption"' in body
    # The census read is the same two statements on every tab, so a Member
    # panel costs what the Family or Timeline panel does.
    assert timeline_statements == family_statements == member_statements == 2
    # Each load is one audited view, as before the hub; nothing else.
    assert (
        AuditEvent.objects.filter(event_type="family_timeline_viewed").count()
        == viewed + 3
    )
    # Staff see the same tabs.
    store = auth_service.store
    rule = rule_address("staff@example.org", roles=("staff",))
    applied = change(
        store,
        store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **rule}],
    )
    assert applied.state == "applied"
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    staff, _ = signed_in()
    response, body, _ = as_web(staff, page + "?tab=family")
    assert response.status_code == 200 and "9 Census Way" in body


def test_a_kept_request_names_a_member_parishsoft_no_longer_lists(
    live_response_service,
):
    """Member 3's Deceased request survives ParishSoft moving the Member out
    and a later response; the hub's rows equal ``proposal_index``'s."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["members"]["3"] = {
            "deceased_status": True,
            "confirmed": True,
            "death_date": "2026-01-01",
        }
        send(harness, form, answers)
    data = response_source()
    # Another active Member keeps the household able to sign in.
    data.members[4] = {**data.members[3], "memberDUID": 4, "firstName": "Survivor"}
    data.members[3]["familyDUID"] = 2
    snapshot, claim = prepare(data)
    with task_login(ServiceRole.WORKER, exact=True):
        promote(snapshot, claim, harness.campaign, harness.rings)
    with web_login():
        form = revisit(harness)
        send(harness, form, answers_for(form))
    latest = Submission.objects.order_by("-family_version").first()
    census, _ = hub(harness, latest.family_id)
    kept = [item for item in census.members if item.mark == "missing"]
    # Both are heads by the ParishSoft records in hand, so Member 3 keeps the
    # place its DUID gives it, with the number it has always had (#3259).
    assert [(item.key, item.mark) for item in census.members] == [
        ("member-2", "missing"),
        ("member-1", ""),
    ]
    assert "Survivor" in census.members[1].label
    # Named from the ParishSoft record the Family first answered from.
    assert kept[0].label != "Name not recorded in ParishSoft"
    assert [row.label for row in kept[0].rows] == ["Deceased", "Death date"]
    # The SQL restatement selects exactly the rows proposal_index does.
    with work_transaction():
        expected = {
            (kind, "" if kind == "family" else key, field): row.execution
            for (kind, key, field), row in proposal_index(latest).items()
            if row.execution not in {"superseded", "cancelled"}
        }
    shown = {
        ("member", "3", "deceased_status"),
        ("member", "3", "death_date"),
    }
    assert shown <= set(expected)
    assert {key for key in expected if key[0] == "member"} == shown


def test_a_member_parishsoft_adds_after_the_response_gets_a_joined_tab(
    live_response_service,
):
    """#2319: the Family answers with Member 3, then ParishSoft adds Member
    4 (and an inactive Member 5) to it. The hub keeps Member 3's tab and
    adds a fieldless Joined tab for Member 4, named from ParishSoft, still
    in the same two census statements; the inactive Member has none."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
        send(harness, form, answers_for(form))
    data = response_source()
    base = data.members[3]
    data.members[4] = {**base, "memberDUID": 4, "firstName": "Second"}
    data.members[5] = {**base, "memberDUID": 5, "memberStatus": "Inactive"}
    snapshot, claim = prepare(data)
    with task_login(ServiceRole.WORKER, exact=True):
        promote(snapshot, claim, harness.campaign, harness.rings)
    family_id = Submission.objects.get().family_id
    census, statements = hub(harness, family_id)
    assert statements == 2
    assert [
        (item.key, item.mark, item.duid, bool(item.rows)) for item in census.members
    ] == [("member-1", "", 3, True), ("member-2", "joined", 4, False)]
    assert census.members[1].label == "Example, Second"


def test_a_member_the_submitted_page_did_not_show_is_marked(live_response_service):
    """#3483: ParishSoft lists Member 4 while the form is open. The response names
    them, and the tab still says that the Family did not answer for them, until a
    Submit from a page that shows them. ParishSoft's refresh of Member 3, whom the
    page did show, marks nobody."""
    harness = live_response_service
    device = Device.open(harness)
    data = two_members()
    data.members[3]["nickName"] = "Newer"
    promote(*prepare(data), harness.campaign, harness.rings)
    cards = {"members": {"3": "ok"}, "ministries": {}}
    row, _ = device.submit(card_answers=cards)
    assert set(row.answers["members"]) == {"3", "4"}
    assert row.card_answers == {"members": {}, "ministries": {}, "unseen": ["4"]}

    def marks():
        """Each Member tab's DUID and mark, and the count of statements."""
        census, statements = hub(harness, row.family_id)
        return [(item.duid, item.mark) for item in census.members], statements

    assert marks() == ([(3, ""), (4, "joined")], 2)
    later = Device.open(harness)
    assert later.form["card_answers"] == {"members": {}, "ministries": {}}
    cards = {"members": {"3": "ok", "4": "ok"}, "ministries": {}}
    row, _ = later.submit(card_answers=cards)
    assert row.card_answers == cards
    assert marks() == ([(3, ""), (4, "")], 2)


def additional(home, row, census):
    """The lines of the Additional tab, as the restricted web login reads them."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        other = read_hub_other(
            home.harness.campaign.pk,
            row.family_id,
            census.members,
            ministry=True,
            information=False,
        )
    return [str(line.label) for line in other.subject.rows]


def test_an_unseen_member_keeps_a_request_from_before(response_service):
    """#3483: the first response asks for a Ministry for Member 4, whom ParishSoft
    then leaves out, as does the second response, and lists again while the form is
    open. The request stays on the tab and in its list, and nobody answered No."""
    home = Home(response_service, members=("4",))
    home.submit(joins("4", 9))
    home.refresh(missing=("4",))
    assert set(home.submit().answers["members"]) == {"3"}
    device = Device.open(home.harness)
    home.refresh()
    row, _ = device.submit()
    assert row.card_answers == {"unseen": ["4"], "not_asked": ["4"]}
    assert row.answers["service"]["members"]["4"]["cannot_serve"] is False
    census, _ = hub(home.harness, row.family_id)
    four = next(item for item in census.members if item.duid == 4)
    assert four.mark == "joined"
    campaign = home.harness.campaign.pk
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        asked = read_member_ministry(campaign, row.family_id, four.entity)
    assert [(line.answer, line.stage_label) for line in asked] == [
        ("Join", "To review")
    ]
    assert home.stages() == {str(home.request("4", 9).pk): "to_review"}
    labels = additional(home, row, census)
    assert len(labels) == 2 and "Member 4" not in labels[1]


def test_nobody_answered_no_for_a_member_both_pages_had_as_moved(response_service):
    """#3490: the laptop and the phone show the Family's report that Member 4 moved,
    so neither asks about their Ministries. The phone submits, Staff ignore the
    report, and the laptop's Submit then stores a No for the Member, whom its page
    did show: no Joined mark, and no No on the Additional tab."""
    home = Home(response_service, members=("4",))

    def moved(answers):
        """Report the move, which takes the Member's Ministries off the page."""
        answers["members"]["4"] = {"moved_household": True, "confirmed": True}
        del answers["ministries"]["members"]["4"]

    home.submit(moved)
    laptop, phone = Device.open(home.harness), Device.open(home.harness)
    assert phone.submit()[0].card_answers is None
    reports = ProposedChange.objects.filter(field="moved_household")
    report = reports.latest("submission__family_version")
    decide(home.harness, home.admin, [report], "ignore")
    row, _ = laptop.submit()
    assert "4" in laptop.answers["members"]
    assert row.answers["service"]["members"]["4"]["cannot_serve"] is False
    assert row.card_answers == {"not_asked": ["4"]}
    census, _ = hub(home.harness, row.family_id)
    assert "joined" not in [item.mark for item in census.members]
    labels = additional(home, row, census)
    assert len(labels) == 2 and "Member 4" not in labels[1]


def test_a_member_answered_for_on_the_other_device_is_not_marked(live_response_service):
    """#3483: the phone's page shows Member 4, the laptop's, opened earlier, does
    not. The laptop's response holds what the phone said of them."""
    harness = live_response_service
    laptop = Device.open(harness)
    promote(*prepare(two_members()), harness.campaign, harness.rings)
    phone = Device.open(harness)
    phone.answers["members"]["4"]["nickname"] = "Phone"
    phone.submit()
    row, _ = laptop.submit()
    assert row.answers["members"]["4"]["nickname"] == "Phone"
    assert row.card_answers is None
    census, _ = hub(harness, row.family_id)
    assert [(item.duid, item.mark) for item in census.members] == [(3, ""), (4, "")]


def test_an_added_member_entered_by_hand_keeps_one_tab(response_service):
    """#2321: the Family adds a Member, and a refresh then lists Member 7 in
    the Family. Until Staff mark the addition Entered by hand naming Member
    7, the hub shows a Joined tab for 7 and the New Member tab; once marked,
    only the New Member tab, carrying DUID 7, in the same two statements."""
    from .test_census_refresh_sources_postgresql import answered
    from .test_published_refresh_postgresql import ADDED, mark, new_member, with_added

    harness, staff, rows = answered(response_service, new_member)
    with_added(harness)
    family_id = Submission.objects.get().family_id

    def tabs():
        """The hub's Member tabs as (mark, DUID, entity kind), and its count
        of statements."""
        census, statements = hub(harness, family_id)
        found = [(item.mark, item.duid, item.entity[0]) for item in census.members]
        return found, statements

    assert tabs() == (
        [
            ("", 3, "member"),
            ("joined", ADDED, "member"),
            ("new", None, "proposed_member"),
        ],
        2,
    )
    mark(harness, staff, rows["new_member"], str(ADDED))
    assert tabs() == (
        [("", 3, "member"), ("entered", ADDED, "proposed_member")],
        2,
    )
