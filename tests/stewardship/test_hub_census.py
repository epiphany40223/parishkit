"""The Family hub's census tabs, shaped and drawn from plain values (#1678).

``hub_census.shape`` turns one response's census answers and its change
rows in force into the Family tab and the Member tabs; the page draws the
chosen one with ``hub-census-panel.html``. The database read is covered by
``database/test_hub_census_postgresql.py``.
"""

import json
from datetime import timedelta
from html import unescape
from uuid import UUID

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.help import rendering
from parishkit.stewardship.pipeline import Placement, Stage
from parishkit.stewardship.reports.hub_census import (
    FieldRow,
    HubCensus,
    unsubmitted,
)
from parishkit.stewardship.reports.timeline_views import page_context
from parishkit.stewardship.responses.member_census import MEMBER_FIELDS
from parishkit.stewardship.web.dates import using

from .hub_samples import ANSWERS, HOME, NAMES, NEW_HOME, ROWS, change, member
from .hub_samples import hub_shape as shape
from .response_samples import START
from .timeline_samples import CAMPAIGN, FAMILY, IDENTITY, TIMELINE


def test_the_family_tab_compares_each_household_field():
    """A change shows its baseline, answer and stage; the rest is unchanged."""
    family = shape(ANSWERS, NAMES, ROWS).family
    assert (family.key, str(family.label), family.mark) == ("family", "Family", "")
    (home,) = family.changed
    assert home.label == "Home address" and home.changed
    assert home.baseline == "1 Old Road, Town, IN, United States"
    assert home.answer == "9 Census Way, Town, IN, United States"
    # A Family address is always By hand: unreviewed reads To review.
    assert home.stage_label == "To review" and home.stage_look == ""
    # No form asks for a mailing address (#3274), so a blank one is no answer.
    assert [(row.label, row.answer) for row in family.unchanged] == [
        ("Opt out of regular parish emails", "No"),
    ]
    assert not family.reviewer_column


def test_a_mailing_address_given_before_still_shows():
    """#3274: an earlier answer stays on the Family tab, with its change where
    it has one."""
    answers = ANSWERS | {"family": ANSWERS["family"] | {"mailing_address": HOME}}
    family = shape(answers, NAMES, ROWS).family
    assert ("Mailing address", "1 Old Road, Town, IN, United States") in [
        (row.label, row.answer) for row in family.unchanged
    ]
    asked = change("family", "1234", "mailing_address", NEW_HOME)
    family = shape(answers, NAMES, [*ROWS, asked]).family
    assert [row.label for row in family.changed] == ["Home address", "Mailing address"]


def test_member_tabs_follow_the_spec_order_with_their_marks():
    """ParishSoft Members of no known type by DUID, whatever their marks,
    then the added ones in the order added (their ids'); each keeps the key
    it was numbered with."""
    members = shape(ANSWERS, NAMES, ROWS).members
    assert [(item.key, item.label, item.mark) for item in members] == [
        ("member-1", "Adams, Requested", ""),
        ("member-2", "Adams, Dee", "moved"),
        ("member-3", "Adams, Eve", "deceased"),
        ("member-5", "Adams, Gus", "missing"),
        ("member-4", "Adams, Bo", ""),
        ("member-7", "Adams, Zed", "new"),
        ("member-6", "Adams, Cy", "new"),
    ]
    # A ParishSoft Member's DUID goes beside the panel heading; a Member the
    # Family added has none yet.
    assert [item.duid for item in members] == [3, 4, 5, 7, 12, None, None]
    assert str(members[1].mark_label) == "No longer in this household"
    assert str(members[3].mark_label) == "Not in ParishSoft"
    assert "not in ParishSoft yet" in str(members[5].mark_note)


def test_heads_of_household_come_first_and_every_tab_keeps_its_key():
    """#3259: the tabs are in household order, a moved, deceased or kept
    Member in their own place. A Member's key never depends on the order, so
    a changed type, or an address from before it, opens the same tab."""
    names = {
        "3": ["Ann", "Adams", "Daughter", "2012-04-01"],
        "4": ["Dee", "Adams", "Wife", None],
        "5": ["Eve", "Adams", "Young Adult", None],
        "7": ["Gus", "Adams", "Husband", None],
        "12": ["Bo", "Adams", "Son", "2009-02-03"],
    }
    roster = [("9", "Ida", "Cole", "Head", None), ("12", *names["12"])]
    members = shape(ANSWERS, names, ROWS, roster).members
    assert [item.entity[1] for item in members[:6]] == ["9", "7", "4", "5", "12", "3"]
    assert [item.mark for item in members[6:]] == ["new", "new"]
    before = shape(ANSWERS, NAMES, ROWS, [row[:3] for row in roster]).members
    assert [item.entity for item in before] != [item.entity for item in members]
    assert {item.key: item.entity for item in before} == {
        item.key: item.entity for item in members
    }
    # The current ParishSoft record places a Member before the answered one.
    moved = shape(ANSWERS, names, ROWS, [("3", "Ann", "Adams", "Head", None)]).members
    assert moved[0].entity == ("member", "3") and moved[0].key == "member-1"
    page = render("family", shape(ANSWERS, names, ROWS, roster))
    assert page.index(">Cole, Ida</a>") < page.index(">Adams, Requested</a>")
    for private in ("Husband", "Daughter", "Young Adult", "2012-04-01"):
        assert private not in page


def test_a_member_tab_shows_its_change_stage_and_reviewers_value():
    """Accepted (edited) and API-writable reads Ready to update, with the
    Reviewer's value; a superseded row is no change."""
    members = shape(ANSWERS, NAMES, ROWS).members
    ann = members[0]
    (first,) = ann.changed
    assert (first.label, first.baseline, first.answer) == (
        "First name",
        "Ann",
        "Requested",
    )
    assert first.reviewer == "Anne" and ann.reviewer_column
    assert first.stage_label == "Ready to update"
    assert first.placement.decision.label == "Accepted (edited)"
    assert len(ann.unchanged) == len(MEMBER_FIELDS) - 1
    assert ("Email address", "ann@example.org") in [
        (row.label, row.answer) for row in ann.unchanged
    ]
    # With the site's update off (#3713) the same change waits for a person.
    (first,) = shape(ANSWERS, NAMES, ROWS, updates_on=False).members[0].changed
    assert first.stage_label == "To enter by hand"
    assert first.placement.decision.label == "Accepted (edited)"
    # Bo's only row is history, so every field is unchanged.
    assert members[4].changed == () and len(members[4].unchanged) == len(MEMBER_FIELDS)


def test_a_member_tab_shows_several_emails_as_parishsoft_takes_them():
    """With ";", as Census changes does (#3717), changed or not."""
    stored = "a@example.org, b@example.org"
    typed = "a@example.org; b@example.org"
    answers = ANSWERS | {"members": {"3": member("Ann", "Adams", email=stored)}}
    edited = change(
        "member",
        "3",
        "email",
        stored,
        stored,
        admin_value_set=True,
        admin_value=stored,
    )
    (found,) = shape(answers, NAMES, [edited]).members[0].changed
    assert (found.baseline, found.answer, found.reviewer) == (typed, typed, typed)
    # A comma that ParishSoft itself holds between them is shown (#4364).
    held = edited | {"baseline_emails": [stored]}
    (found,) = shape(answers, NAMES, [held]).members[0].changed
    assert (found.baseline, found.answer) == (stored, typed)
    unchanged = shape(answers, NAMES, []).members[0].unchanged
    assert ("Email address", typed) in [(row.label, row.answer) for row in unchanged]


def test_moved_deceased_and_kept_members_show_only_their_requests():
    """The form asked nothing else about them; each request has its stage."""
    members = shape(ANSWERS, NAMES, ROWS).members
    moved, deceased, kept = members[1], members[2], members[3]
    assert [(row.label, row.answer, row.stage_label) for row in moved.rows] == [
        ("No longer in this household", "Yes", "Entered by hand")
    ]
    assert moved.rows[0].baseline == "No"
    assert [(row.label, row.answer, row.stage_label) for row in deceased.rows] == [
        ("Deceased", "Yes", "To review"),
        ("Death date", "2026-09-01", "To review"),
    ]
    # A death date ParishSoft never held reads (not read), not (blank).
    assert deceased.rows[1].baseline_read is False
    assert [(row.label, row.stage_label) for row in kept.rows] == [
        ("No longer in this household", "Confirmed")
    ]


def test_an_added_member_shows_the_addition_once_and_its_answers():
    """The addition's stage is the tab's; its rows are the Family's answers."""
    members = shape(ANSWERS, NAMES, ROWS).members
    zed, cy = members[5], members[6]
    assert zed.addition.stage_label == "To review"
    assert [row.label for row in zed.rows] == [field.label for field in MEMBER_FIELDS]
    assert ("First name", "Zed") in [(row.label, row.answer) for row in zed.rows]
    # An added Member with no change row in force (none expected) has no stage.
    assert cy.addition is None


def test_names_fall_back_to_parishsoft_then_the_shared_words():
    """A Member with no name anywhere is "Name not recorded in ParishSoft"."""
    answers = {"family": {"home_address": None}, "members": {"8": {}, "9": {}}}
    members = shape(answers, {"8": [" Hal ", "Ito"]}, []).members
    assert [item.label for item in members] == [
        "Ito, Hal",
        "Name not recorded in ParishSoft",
    ]


def test_without_census_member_tabs_are_named_only():
    """A Ministry-only campaign: no Family tab subject and no rows."""
    answers = {"family": {}, "members": {"3": {}, "12": {}}, "proposed_members": {}}
    census = shape(answers, NAMES, [], census=False)
    assert census.family is None and not census.census
    assert [(item.label, item.rows) for item in census.members] == [
        ("Adams, Ann", ()),
        ("Adams, Bo", ()),
    ]
    # A census campaign whose responses carry no census answers yet.
    assert shape(answers, NAMES, []) == HubCensus()


def test_entered_incorrectly_takes_the_error_look():
    """The needs-correction stage's chip is the Error look, with its icon."""
    row = FieldRow(
        "Email address", "a@b", True, placement=Placement(Stage.ENTERED_INCORRECTLY)
    )
    assert row.stage_look == "error"
    chip = render_to_string("stewardship/hub-stage.html", {"row": row})
    assert 'class="stage-chip status-error"' in chip and "level-icon-error" in chip
    assert "Entered incorrectly" in chip
    failed = FieldRow(
        "First name", "X", True, placement=Placement(Stage.READY_TO_UPDATE, failed=True)
    )
    chip = render_to_string("stewardship/hub-stage.html", {"row": failed})
    assert 'class="stage-chip"' in chip and "Last update failed" in chip


def render(tab, census, **options):
    """The hub page with ``tab`` chosen, as the view renders it."""
    with using("us_long"):
        context = page_context(
            CAMPAIGN,
            FAMILY,
            IDENTITY,
            TIMELINE,
            START + timedelta(days=1),
            full=True,
            show_codes=True,
            parameters={"tab": tab},
            sections=("family", "members"),
            census=census,
            **options,
        )
        return render_to_string("stewardship/timeline.html", context)


@pytest.mark.parametrize("testing", [False, True])
def test_testing_records_carry_a_notice_above_the_tabs(testing):
    """While the page shows Testing records (#3151), one shared warning
    notice above the tabs says they are Testing answers that going live
    deletes; Production pages draw none. (These rows have no worklist, so
    they offer no action.)"""
    page = render("family", shape(ANSWERS, NAMES, ROWS), testing=testing)
    assert ("data-testing-answers" in page) is testing
    if testing:
        notice = page.split("data-testing-answers")[1].split("</p>")[0]
        assert "Testing answers" in notice and "going live deletes" in notice
        assert "with every decision made on it" in notice
        assert "reviewed yet" not in page
        assert 'class="notice notice-warning"' in page.split("data-testing-answers")[0]
        assert page.index("data-testing-answers") < page.index('role="tablist"')
    panel = page.split('id="family-tabs-panel-family"')[1]
    assert "table-actions" not in panel


def test_the_family_panel_is_the_only_one_drawn():
    """The chosen census tab's panel alone, with its tables and no link
    sentence (#3180)."""
    page = render("family", shape(ANSWERS, NAMES, ROWS))
    assert page.count("data-tab-loaded") == 1
    panel = page.split('id="family-tabs-panel-family"')[1]
    # The heading carries the Family DUID, as the header strip writes it.
    assert '<h2 id="hub-family-heading">Family (DUID 1234)</h2>' in panel
    assert 'id="hub-family-changed-caption"' in panel
    assert "Reviewer's value</th>" not in panel
    assert '<span class="status-word">To review</span>' in panel
    assert "Show unchanged (1 field)" in panel
    # The menu leads to Census changes; the panel no longer does (#3180).
    region = panel.split('id="hub-family-content"')[1].split('role="tabpanel"')[0]
    assert 'href="/admin/reports/census/"' not in region
    assert "Open Census changes" not in region and "not here" not in region
    # The tabs are named, each Member by name; no Member DUID is an address.
    assert 'aria-controls="family-tabs-panel-member-5"' in page
    assert ">Adams, Requested</a>" in page and "tab=3" not in page
    staff = Principal(UUID(int=7), frozenset({"staff"}))
    topic = " ".join(unescape(rendering.topic_html("timeline", staff)).split())
    assert "The Family tab and one tab per Member" in topic


def test_a_member_panel_draws_its_mark_and_reviewers_value():
    """A Member tab's panel: Reviewer's value column only when one is set."""
    census = shape(ANSWERS, NAMES, ROWS)
    page = render("member-1", census)
    panel = page.split('id="family-tabs-panel-member-1"')[1]
    assert '<h2 id="hub-member-1-heading">Adams, Requested (DUID 3)</h2>' in panel
    assert "Reviewer's value</th>" in panel and "<td>Anne</td>" in panel
    assert "Ready to update" in panel and 'id="hub-member-1-unchanged-caption"' in panel
    page = render("member-2", census)
    panel = page.split('id="family-tabs-panel-member-2"')[1]
    assert '<span class="status-badge">No longer in this household</span>' in panel
    assert "Show unchanged" not in panel.split("</section>")[0]
    page = render("member-7", census)
    panel = page.split('id="family-tabs-panel-member-7"')[1]
    # An added Member has no DUID yet: the name alone, and its New Member badge.
    assert '<h2 id="hub-member-7-heading">Adams, Zed</h2>' in panel
    assert "Adding this Member:" in panel and "The Family's answers" in panel


def test_before_any_response_the_family_tab_says_so():
    """No census answers yet and no ParishSoft Member: no Member tab."""
    page = render("family", HubCensus())
    assert "has not submitted census answers yet" in page
    assert 'data-tab="member-1"' not in page


def test_before_any_response_every_member_has_a_marked_tab():
    """R39 finding 8: each current Member's tab shows, marked No submission
    yet, named from ParishSoft, with its DUID and no census table."""
    census = unsubmitted(
        [("3", "Anne", "Adams", "Head", None), ("5", None, None, None, None)]
    )
    assert [(item.key, item.label, item.duid) for item in census.members] == [
        ("member-1", "Adams, Anne", 3),
        ("member-2", "Name not recorded in ParishSoft", 5),
    ]
    page = render("family", census)
    assert "has not submitted census answers yet" in page
    assert ">Adams, Anne</a>" in page and 'data-tab="member-2"' in page
    page = render("member-1", census)
    panel = page.split('id="family-tabs-panel-member-1"')[1]
    assert '<h2 id="hub-member-1-heading">Adams, Anne (DUID 3)</h2>' in panel
    assert '<span class="status-badge">No submission yet</span>' in panel
    assert "They appear here once it does." in panel
    assert "No changes" not in panel and "<table" not in panel
    assert "Open Census changes" not in panel


def test_before_any_response_the_tabs_are_in_household_order():
    """#3259: a child whose record is older than the parents' is last, and
    keeps the key of its place by DUID."""
    census = unsubmitted(
        [
            ("3", "Cy", "Adams", "Child", "2015-01-02"),
            ("4", "Dee", "Adams", "Wife", "1980-01-02"),
            ("5", "Al", "Adams", "Husband", "1981-01-02"),
        ]
    )
    assert [(item.key, item.label) for item in census.members] == [
        ("member-3", "Adams, Al"),
        ("member-2", "Adams, Dee"),
        ("member-1", "Adams, Cy"),
    ]


def test_a_response_from_before_census_marks_its_members_apart():
    """A Family that answered before census joined did submit: its Members'
    tabs say No census answers yet, not No submission yet."""
    census = unsubmitted([("3", "Anne", "Adams", "Head", None)], responded=True)
    (only,) = census.members
    assert only.mark == "unanswered" and only.awaiting
    page = render("member-1", census)
    panel = page.split('id="family-tabs-panel-member-1"')[1]
    assert '<span class="status-badge">No census answers yet</span>' in panel
    assert "answered before the census questions" in panel
    assert "not submitted" not in panel and "<table" not in panel


def test_a_change_with_no_stage_is_shown_without_one(caplog):
    """A state the SQL guards never store neither breaks the page nor
    guesses a stage: the change shows no chip and the failure is logged."""
    rows = [change("family", "1", "home_address", NEW_HOME, HOME, decision="odd")]
    with caplog.at_level("WARNING"):
        (home,) = shape(ANSWERS, NAMES, rows).family.changed
    assert home.placement is None and home.stage_label == ""
    assert render_to_string("stewardship/hub-stage.html", {"row": home}).strip() == ""
    (record,) = [
        item for item in caplog.records if "report_shaping_failed" in item.getMessage()
    ]
    assert "hub_census_stage" in str(vars(record))


JOINED_BADGE = (
    '<span class="status-badge">Joined in ParishSoft after the Family opened the '
    "form</span>"
)


def test_a_member_parishsoft_added_after_the_response_gets_a_joined_tab():
    """#2319: a response naming one Member, a roster of two: the Member
    ParishSoft added after the Family answered gets a fieldless tab, named
    from ParishSoft and marked apart, with no census table or link."""
    answers = {"family": ANSWERS["family"], "members": {"3": member("Ann", "Adams")}}
    roster = [("3", "Ann", "Adams"), ("8", "Hal", "Baker")]
    census = shape(answers, NAMES, [], roster)
    assert [
        (item.key, item.label, item.mark, item.duid) for item in census.members
    ] == [
        ("member-1", "Adams, Ann", "", 3),
        ("member-2", "Baker, Hal", "joined", 8),
    ]
    joined = census.members[1]
    assert joined.rows == () and joined.awaiting
    page = render("member-2", census)
    panel = page.split('id="family-tabs-panel-member-2"')[1]
    assert '<h2 id="hub-member-2-heading">Baker, Hal (DUID 8)</h2>' in panel
    assert JOINED_BADGE in panel
    assert "so that form did not ask about them" in panel
    assert "<table" not in panel and "Open Census changes" not in panel


def test_a_joined_member_sits_among_the_responses_and_the_kept_ones():
    """#2319: beside moved, deceased and added Members, a joined one has its
    place in the household; a roster Member the response names gets no
    second tab. A Member only earlier requests keep who is in the roster
    again (Gus, #2321) is not Not in ParishSoft: marked rejoined, it keeps
    its request fields."""
    roster = [("3", "Ann", "Adams"), ("7", "Gus", "Adams"), ("12", "Bo", "Adams")]
    roster.insert(1, ("9", "Ida", "Cole"))
    members = shape(ANSWERS, NAMES, ROWS, roster).members
    assert [(item.key, item.label, item.mark) for item in members] == [
        ("member-1", "Adams, Requested", ""),
        ("member-2", "Adams, Dee", "moved"),
        ("member-3", "Adams, Eve", "deceased"),
        ("member-5", "Adams, Gus", "rejoined"),
        ("member-6", "Cole, Ida", "joined"),
        ("member-4", "Adams, Bo", ""),
        ("member-8", "Adams, Zed", "new"),
        ("member-7", "Adams, Cy", "new"),
    ]
    assert members[4].entity == ("member", "9")
    gus = members[3]
    assert gus.entity == ("member", "7") and gus.duid == 7 and not gus.awaiting
    assert [row.label for row in gus.changed] == ["No longer in this household"]
    assert "earlier requests are shown" in str(gus.mark_note)
    page = render("member-5", shape(ANSWERS, NAMES, ROWS, roster))
    panel = page.split('id="family-tabs-panel-member-5"')[1]
    assert "Not in ParishSoft" not in panel
    assert JOINED_BADGE in panel
    # Without the roster Member, Gus stays Not in ParishSoft.
    assert shape(ANSWERS, NAMES, ROWS, roster[:1]).members[3].mark == "missing"


ZED = "6f1c1b6e-0000-4000-8000-000000000001"


def test_an_added_member_entered_by_hand_is_not_a_second_joined_tab():
    """#2321: staff marked Zed's addition Entered by hand with Member ID 20,
    which the refreshed roster now lists. Zed keeps one tab, the New Member
    one, with the DUID in its heading and a note that staff entered them;
    Member 20 gets no Joined tab. An ID the roster does not list yet leaves
    the New Member tab as it was."""
    answers = {
        "family": ANSWERS["family"],
        "members": {"3": member("Ann", "Adams")},
        "proposed_members": {ZED: member("Zed", "Adams")},
    }
    rows = [change("proposed_member", ZED, "new_member", member("Zed", "Adams"))]
    roster = [("3", "Ann", "Adams"), ("20", "Zed", "Adams")]
    census = shape(answers, NAMES, rows, roster, {ZED: 20})
    assert [
        (item.key, item.label, item.mark, item.duid) for item in census.members
    ] == [
        ("member-1", "Adams, Ann", "", 3),
        ("member-2", "Adams, Zed", "entered", 20),
    ]
    zed = census.members[1]
    assert zed.entity == ("proposed_member", ZED) and zed.addition is not None
    assert str(zed.mark_label) == "New Member"
    page = render("member-2", census)
    panel = page.split('id="family-tabs-panel-member-2"')[1]
    assert '<h2 id="hub-member-2-heading">Adams, Zed (DUID 20)</h2>' in panel
    assert '<span class="status-badge">New Member</span>' in panel
    assert "Staff entered them in ParishSoft by hand" in panel
    assert "The Family's answers for this Member" in panel
    assert "Joined in ParishSoft" not in page
    # The ID is not in the roster yet: the plain New Member tab, and the
    # roster's other Members still join.
    early = shape(answers, NAMES, rows, roster[:1], {ZED: 20}).members
    assert [(item.mark, item.duid) for item in early] == [("", 3), ("new", None)]
    other = shape(answers, NAMES, rows, roster, {ZED: 21}).members
    assert [(item.mark, item.duid) for item in other] == [
        ("", 3),
        ("joined", 20),
        ("new", None),
    ]


def unseen_hub(rows=(), entered=None, *, left=False, **answers):
    """The hub of a response whose page did not show Hal Baker (Member 8), whom
    ParishSoft lists, or, with ``left``, no longer does."""
    answers = {
        "family": ANSWERS["family"],
        "members": {"3": member("Ann", "Adams"), "8": member("Hal", "Baker")},
        "unseen": ["8"],
    } | answers
    roster = [("3", "Ann", "Adams"), ("8", "Hal", "Baker")]
    return shape(answers, NAMES, list(rows), roster[: 1 if left else 2], entered)


def test_a_member_the_submitted_page_did_not_show_stays_joined():
    """#3483: the response names Hal with ParishSoft's values, which the Family
    never saw. The tab says what it said before the Submit, not No changes."""
    census = unseen_hub()
    ann, hal = census.members
    assert (ann.mark, hal.mark, hal.key) == ("", "joined", "member-2")
    assert hal.awaiting and hal.rows == ()
    panel = render("member-2", census).split('id="family-tabs-panel-member-2"')[1]
    assert JOINED_BADGE in panel
    assert "No changes:" not in panel and "Show unchanged" not in panel
    assert "<table" not in panel
    other = render("member-1", census).split('id="family-tabs-panel-member-1"')[1]
    assert "No changes: every answered field matched ParishSoft." in other


@pytest.mark.parametrize("unseen", [None, []])
def test_a_response_that_names_nobody_marks_nobody(unseen):
    """Every older response, and one from a page that shows the Member."""
    census = unseen_hub(unseen=unseen)
    assert [item.mark for item in census.members] == ["", ""]
    panel = render("member-2", census).split('id="family-tabs-panel-member-2"')[1]
    assert "No changes: every answered field matched ParishSoft." in panel


def test_an_unseen_member_keeps_an_earlier_request():
    """One still in force shows as it does for a Member ParishSoft lists again,
    and, once ParishSoft no longer lists them, for any other such Member."""
    request = change("member", "8", "moved_household", True, False)
    for left, mark in ((False, "rejoined"), (True, "missing")):
        hal = unseen_hub([request], left=left).members[1]
        assert (hal.mark, hal.awaiting) == (mark, False)
        assert [row.label for row in hal.changed] == ["No longer in this household"]
        assert hal.unchanged == ()


def test_an_unseen_member_who_left_has_no_tab():
    """As a joined one who left: the mark does not outlive the Member."""
    assert [item.duid for item in unseen_hub(left=True).members] == [3]


def test_a_response_may_name_only_unseen_members():
    """Everybody the page showed has left. The Family did answer the census, so
    the tab does not say that it has not."""
    census = unseen_hub(members={"8": member("Hal", "Baker")})
    assert [item.mark for item in census.members] == ["joined", "joined"]


def test_a_member_the_family_added_itself_is_not_unseen():
    """The page showed the person as a New Member, whom staff entered meanwhile."""
    assert [item.mark for item in unseen_hub(entered={ZED: 8}).members] == ["", ""]


def test_an_added_member_taken_back_keeps_a_tab_for_its_change():
    """#3292: the response no longer names Zed, whom staff had entered, so the
    tab holds only the change to decide, named from the Family's last answer."""
    answers = {
        "family": ANSWERS["family"],
        "members": {"3": member("Ann", "Adams")},
        "proposed_members": {},
    }
    back = change("proposed_member", ZED, "new_member", None)
    back["person"] = member("Zed", "Adams")
    census = shape(answers, NAMES, [back])
    zed = census.members[1]
    assert (zed.label, zed.mark, zed.entity) == (
        "Adams, Zed",
        "removed",
        ("proposed_member", ZED),
    )
    assert zed.addition.stage_label == "To review" and not zed.rows
    panel = render("member-2", census).split('id="family-tabs-panel-member-2"')[1]
    assert "Removing this Member:" in panel and "Adding this Member:" not in panel
    assert "then removed them from its form" in panel
    assert "answers for this Member" not in panel and "No changes:" not in panel
    # ParishSoft lists the person staff added, until staff remove them: that is no
    # Member who joined after the Family answered.
    roster = [("77", "Zed", "Adams", "Child", None)]
    listed = shape(answers, NAMES, [back], roster, {ZED: 77})
    assert [item.mark for item in listed.members] == ["", "removed"]
    other = shape(answers, NAMES, [back], roster, {ZED: 78})
    assert [item.mark for item in other.members] == ["", "joined", "removed"]
    # Withdrawn before anyone entered them, they have no tab, as before.
    gone = back | {"submitted_value": member("Zed", "Adams"), "execution": "cancelled"}
    assert len(shape(answers, NAMES, [gone]).members) == 1


def test_an_ignored_new_member_is_not_one_the_family_removed():
    """#3307: the form leaves out a New Member whom Staff ignored, and so does the
    response, but the Family never took them back. The tab stays what it was."""
    answers = {
        "family": ANSWERS["family"],
        "members": {"3": member("Ann", "Adams")},
        "proposed_members": {},
    }
    ignored = change(
        "proposed_member",
        ZED,
        "new_member",
        member("Zed", "Adams"),
        decision="ignored",
    )
    census = shape(answers, NAMES, [ignored])
    _, zed = census.members
    assert (zed.label, zed.mark, zed.entity) == (
        "Adams, Zed",
        "new",
        ("proposed_member", ZED),
    )
    assert zed.addition.stage_label == "Ignored" and zed.rows
    panel = render("member-2", census).split('id="family-tabs-panel-member-2"')[1]
    assert "Adding this Member:" in panel and "removed them" not in panel
    # As the tab reads while the response still names them.
    named = answers | {"proposed_members": {ZED: member("Zed", "Adams")}}
    assert shape(named, NAMES, [ignored]) == census


def test_with_no_response_the_roster_tabs_are_unchanged(monkeypatch):
    """#2319 leaves the hub of a Family with no response, and of a response
    from before census, as it was: the read reads the response then the
    roster, and every Member is marked No submission yet; a pre-census
    response's Members stay No census answers yet, not Joined."""
    from parishkit.stewardship.reports import hub_census

    statements = []

    class Cursor:
        """A cursor that answers the response read with ``found``, the
        roster read with two Members and the change rows with none."""

        def __init__(self, found):
            self.found = found

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, parameters):
            statements.append(sql)

        def fetchone(self):
            return self.found

        def __iter__(self):
            if statements[-1] != hub_census.ROSTER:
                return iter(())
            return iter([("3", "Anne", "Adams"), ("5", "Bo", "Adams")])

    monkeypatch.setattr(hub_census.connection, "cursor", lambda: Cursor(None))
    campaign = UUID(int=3)
    census = hub_census.read_hub_census(campaign, "f", census=True)
    assert statements == [hub_census.SUBMISSION, hub_census.ROSTER]
    assert [(item.key, item.mark) for item in census.members] == [
        ("member-1", "unsubmitted"),
        ("member-2", "unsubmitted"),
    ]
    # A response from before census: no census answers, so no Joined tab;
    # its roster comes in the response's own statement.
    early = {"family": {}, "members": {"3": {}}, "proposed_members": {}}
    found = ("s", json.dumps(early), "{}", json.dumps([["3", "Anne", "Adams"]]), "{}")
    statements.clear()
    monkeypatch.setattr(hub_census.connection, "cursor", lambda: Cursor(found))
    census = hub_census.read_hub_census(campaign, "f", census=True)
    assert len(statements) == 2
    assert [(item.key, item.mark) for item in census.members] == [
        ("member-1", "unanswered")
    ]
