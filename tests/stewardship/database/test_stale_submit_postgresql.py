"""A Submit from a form that changed while open (#3371): the last page wins.

The Administrator's cases of 2026-12-18 and what they leave open, over the real
form, Staff's services and the database's guards. ``test_stale_submit`` has every
pair of changes for each kind of answer, without a database.
"""

from dataclasses import asdict, dataclass, replace
from uuid import uuid4

import pytest
from django.db import transaction

from parishkit.stewardship.reports.pledge_review import placement, read_items
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.timelines import read_timeline
from parishkit.stewardship.responses.models import (
    FamilyFormBaseline,
    ProposedChange,
    Submission,
)
from parishkit.stewardship.workflows.models import MinistryRequest

from ..census_factory import address, member
from ..financial_factory import record
from ..test_financial_answers import CHECK, OPTIONS, OTHER
from .campaign_builders import change
from .census_decisions import decide, mark
from .household_reports import ADDED, Household, add_person, remove_person
from .rebase_notes import rebase_notes
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    load_form,
    login,
    post,
    response_source,
    start,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .test_card_answers_postgresql import BOTH, refresh
from .test_financial_source_postgresql import financial_source
from .test_ministry_submit_postgresql import MEMBER, Home, added, joins, renamed
from .test_pledge_review_postgresql import admin
from .test_pledge_review_postgresql import decide as decide_pledge

pytestmark = pytest.mark.django_db(transaction=True)

CHOIR, PANTRY, USHERS = 4, 9, 11
OK, EDIT = "ok", "edit"
GROUPS = ("members", "proposed_members")


@dataclass
class Device:
    """One of the Family's devices: its session, its open form and its answers.

    ``notes`` is what its last Submit's rebase left out (``rebase_notes``), or
    None when that Submit was not put onto a newer form.
    """

    harness: object
    form: dict
    answers: dict
    notes: list | None = None

    @classmethod
    def open(cls, harness):
        """Sign in on another device and open the form."""
        client, response = login(harness.code)
        assert response.status_code == 302
        mine = replace(harness, client=client, request=response.wsgi_request)
        with web_login():
            form = load_form(mine)
        return cls(mine, form, answers_for(form))

    def tab(self):
        """Open the form again in another tab of this browser: the same session."""
        with web_login():
            form = load_form(self.harness)
        return Device(self.harness, form, answers_for(form))

    def post(self, **cards):
        """Press Submit; the reply as it is, and ``notes`` of its rebase."""
        with web_login(), rebase_notes() as seen:
            result = post(
                self.harness.client,
                "/family/submit",
                {"baseline": self.form["baseline"], "answers": self.answers} | cards,
            )
        self.notes = seen[-1] if seen else None
        return result

    def submit(self, **cards):
        """Press Submit, which must be accepted: the response and the reply.

        The reply never recaps the response, even one put onto a newer form
        (#3627), but it carries, for the Thank You page, exactly the lines the
        rebase could not keep (#3371), and nothing when there are none.
        """
        result = self.post(**cards)
        assert result.status_code == 200, result.content
        assert result.json()["accepted"] is True
        assert "recap" not in result.json()
        assert result.json().get("notes", []) == (self.notes or [])
        return Submission.objects.order_by("-family_version").first(), result.json()


def lines(device):
    """What the Thank You page says ``device``'s last Submit could not keep,
    which must have been put onto a newer form (``Device.submit`` checks the
    reply carries the same lines)."""
    assert device.notes is not None, "the Submit was not put onto a newer form"
    return device.notes


def changes():
    """Every census change as (field, value, execution), oldest first."""
    return list(
        ProposedChange.objects.order_by(
            "submission__family_version", "field"
        ).values_list("field", "submitted_value", "execution")
    )


def pledge(amount, frequency="weekly", shares=(CHECK,)):
    """A pledge answer."""
    return {
        "annual_pledge": amount,
        "frequency": frequency,
        "shares": dict.fromkeys(shares, ""),
        "cannot_give": False,
    }


@pytest.fixture
def pledging(response_service):
    """A live campaign with the census and the pledge, $100 weekly so far."""
    financial_source(
        response_service, modules=["census", "financial"], options=map(asdict, OPTIONS)
    )
    harness = activate_response_service(response_service)
    device = Device.open(harness)
    device.answers["financial"] = pledge("100.00")
    device.submit()
    return harness


# --- The Administrator's cases -----------------------------------------------


def test_the_pledge_is_the_last_pages(pledging):
    """The phone raises it from $100 to $1,200; then the laptop, opened earlier,
    changes only the frequency to monthly: $100 monthly, and nothing left out."""
    laptop, phone = Device.open(pledging), Device.open(pledging)
    phone.answers["financial"] = pledge("1200.00")
    phone.submit()
    laptop.answers["financial"]["frequency"] = "monthly"
    row, _ = laptop.submit()
    assert row.answers["financial"] == pledge("100.00", "monthly")
    assert row.annual_pledge == 100
    assert lines(laptop) == []


def test_ministries_are_the_last_pages(response_service):
    """The phone joins one Ministry, then the laptop another: only the laptop's."""
    home = Home(response_service)
    laptop, phone = Device.open(home.harness), Device.open(home.harness)
    joins(MEMBER, PANTRY)(phone.answers)
    phone.submit()
    joins(MEMBER, USHERS)(laptop.answers)
    row, _ = laptop.submit()
    assert row.answers["ministries"]["members"][MEMBER] == {
        "join": [USHERS],
        "leave": [],
    }
    assert home.states(MEMBER) == [(PANTRY, "cancelled"), (USHERS, "new")]
    assert lines(laptop) == []


def test_the_card_answer_is_the_last_pages(live_response_service):
    """The phone answers All correct, then the laptop picks Change details."""
    harness = live_response_service
    laptop, phone = Device.open(harness), Device.open(harness)
    nothing = {"ministries": {}}
    phone.submit(card_answers={"members": {MEMBER: OK}} | nothing)
    row, _ = laptop.submit(card_answers={"members": {MEMBER: EDIT}} | nothing)
    assert row.card_answers == {"members": {MEMBER: EDIT}} | nothing
    assert Device.open(harness).form["card_answers"]["members"] == {MEMBER: EDIT}


@pytest.mark.parametrize("stale", [False, True])
def test_a_hidden_ministry_card_needs_no_answer(response_service, stale):
    """A checked "cannot participate" hides the Ministry card's question, so the
    page sends no answer for it (#3459). The Submit is accepted, also from a form
    that changed while open, and the next form opens checked and unanswered."""
    home = Home(response_service)
    device = Device.open(home.harness)
    if stale:
        other = Device.open(home.harness)
        joins(MEMBER, PANTRY)(other.answers)
        other.submit(card_answers={"members": {}, "ministries": {MEMBER: EDIT}})
    current = device.form["ministries"]["members"][MEMBER]["current"]
    assert current
    device.answers["ministries"]["members"][MEMBER] = {"join": [], "leave": current}
    device.answers["service"] = {
        "members": {MEMBER: {"cannot_serve": True}},
        "proposed_members": {},
    }
    cards = {"members": {MEMBER: OK}, "ministries": {}}
    row, _ = device.submit(card_answers=cards)
    assert row.card_answers == cards
    assert row.answers["service"]["members"][MEMBER]["cannot_serve"] is True
    assert row.answers["ministries"]["members"][MEMBER] == {
        "join": [],
        "leave": current,
    }
    form = Device.open(home.harness).form
    assert form["service"]["members"][MEMBER] == {"cannot_serve": True}
    assert form["card_answers"] == cards


def test_a_record_is_kept_beside_the_last_pages_pledge(pledging):
    """The phone changes the address; then the laptop changes only the pledge: the
    phone's address and the laptop's pledge, with one change row for the address."""
    laptop, phone = Device.open(pledging), Device.open(pledging)
    phone.answers["family"]["home_address"] = address(line1="9 Phone Way")
    first, _ = phone.submit()
    laptop.answers["financial"] = pledge("240.00", "monthly")
    row, _ = laptop.submit()
    assert row.answers["family"]["home_address"]["line1"] == "9 Phone Way"
    assert row.answers["financial"] == pledge("240.00", "monthly")
    change = ProposedChange.objects.get()
    assert (change.submission_id, change.execution) == (first.pk, "pending")
    assert lines(laptop) == []


@pytest.mark.parametrize("edited", [False, True])
def test_a_refresh_and_a_staff_correction_while_open(live_response_service, edited):
    """One device. What the Family left alone keeps ParishSoft's and Staff's newer
    value and decision; what it changed is theirs."""
    harness, staff = live_response_service, admin()
    first = Device.open(harness)
    first.answers["members"][MEMBER].update(first_name="Family", nickname="Fam")
    first.submit()
    device = Device.open(harness)
    correction = ProposedChange.objects.get(field="first_name")
    decide(harness, staff, [correction], "edit", value="Corrected")
    data = response_source()
    data.members[3]["lastName"] = "Refreshed"
    data.members[3]["maidenName"] = "Newer"
    promote(*prepare(data), harness.campaign, harness.rings)
    if edited:
        device.answers["members"][MEMBER].update(first_name="Again", last_name="Mine")
    row, _ = device.submit()
    member = row.answers["members"][MEMBER]
    assert member["nickname"] == "Fam"
    correction.refresh_from_db()
    rows = {
        change.field: change.submitted_value
        for change in ProposedChange.objects.filter(submission=row)
    }
    if edited:
        assert (member["first_name"], member["last_name"]) == ("Again", "Mine")
        assert correction.execution == "superseded"
        assert rows == {"first_name": "Again", "last_name": "Mine"}
    else:
        assert member["last_name"] == "Refreshed"
        assert (correction.execution, correction.admin_value) == (
            "pending",
            "Corrected",
        )
        assert rows == {}


def test_the_timeline_shows_each_opening_once(live_response_service):
    """The form a Submit is put onto is nobody's opening."""
    harness = live_response_service
    laptop, phone = Device.open(harness), Device.open(harness)
    phone.submit()

    def openings():
        """The Timeline's lines that say the Family opened the form."""
        scope = ResponseScope(harness.campaign.pk, "production", None)
        family = Submission.objects.first().family_id
        with transaction.atomic():
            events = read_timeline(scope, family, full=True).events
        return sum(str(line.what) == "Opened the form" for line in events)

    before, forms = openings(), FamilyFormBaseline.objects.count()
    laptop.answers["additional_information"] = "Please call"
    laptop.submit()
    assert FamilyFormBaseline.objects.count() == forms + 1
    assert openings() == before > 0


def form_state(device):
    """The state of the form a device has open now."""
    return FamilyFormBaseline.objects.get(pk=device.form["baseline"]).state


@pytest.mark.parametrize("first", ["older", "newer"])
def test_two_tabs_the_first_accepted_submit_signs_the_browser_out(
    live_response_service, first
):
    """Administrator, 2026-12-19, with sign-out on every accepted Submit kept:
    two tabs of one browser share one session. Whichever submits first is
    accepted, the older tab too, also when a refresh came between (its Submit
    is then put onto the current form, which replaces its own). The other tab's
    form is cancelled with the session, not replaced (the stale path ends only
    its own form), and its Submit is refused: its answers are not saved."""
    harness = live_response_service
    older = Device.open(harness)
    newer = older.tab()
    data = response_source()
    data.members[3]["lastName"] = "Refreshed"
    promote(*prepare(data), harness.campaign, harness.rings)
    older.answers["additional_information"] = "From the older tab"
    newer.answers["additional_information"] = "From the newer tab"
    winner, loser = (older, newer) if first == "older" else (newer, older)
    row, _ = winner.submit()
    assert (
        row.answers["additional_information"]
        == winner.answers["additional_information"]
    )
    assert row.answers["members"][MEMBER]["last_name"] == "Refreshed"
    assert str(row.baseline_id) not in {older.form["baseline"], newer.form["baseline"]}
    assert (form_state(winner), form_state(loser)) == ("replaced", "cancelled")
    refused = loser.post()
    assert refused.status_code == 403
    assert Submission.objects.count() == 1


def test_a_refusal_leaves_another_tabs_form_open(response_service):
    """#3371: a refused Submit ends only the page's own form and the one its
    Submit was put onto, which nobody saw (both ``replaced``). The current
    form it sends back is open, and so is another tab's form in the session,
    which can then be submitted as it is. Testing turns the pledge on, so the
    older page must be refused."""
    device = Device.open(response_service)
    financial_source(
        response_service, modules=["census", "financial"], options=map(asdict, OPTIONS)
    )
    other = device.tab()
    refused = device.post()
    assert (refused.status_code, refused.json()["error"]) == (409, "review_required")
    page, tab = device.form["baseline"], other.form["baseline"]
    current = refused.json()["form"]["baseline"]
    session = FamilyFormBaseline.objects.get(pk=page).family_session_id
    states = {
        str(pk): state
        for pk, state in FamilyFormBaseline.objects.filter(
            family_session_id=session
        ).values_list("pk", "state")
    }
    unseen = set(states) - {page, tab, current}
    assert len(unseen) == 1
    assert states == {
        page: "replaced",
        unseen.pop(): "replaced",
        tab: "open",
        current: "open",
    }
    other.answers["financial"] = pledge("100.00")
    row, _ = other.submit()
    assert str(row.baseline_id) == tab
    assert row.answers["financial"] == pledge("100.00")


# --- Staff's decisions on an answer ------------------------------------------


PLEDGE_STAGES = {"edit": "to_enter_by_hand", "ignore": "ignored"}


def giving(harness):
    """A refresh that brings a gift, which a form with the pledge shows."""
    financial_source(
        harness,
        modules=["census", "financial"],
        options=map(asdict, OPTIONS),
        extra_contributions={"99": record("5.00")},
    )


def pledge_stage(harness, response):
    """Where the review pipeline has the Family's pledge now."""
    return placement(read_items(harness.campaign.pk)[response.pk]).stage.value


@pytest.mark.parametrize("edited", [False, True], ids=["left alone", "changed"])
@pytest.mark.parametrize("between", ["nothing", "device", "refresh"])
@pytest.mark.parametrize("decision", ["edit", "ignore"])
def test_the_pledge_stored_is_the_pages_never_staffs(
    pledging, decision, between, edited
):
    """Staff decide on the pledge while the form is open. The response has the
    page's own, whatever else came between; the decision stands while that is
    the pledge Staff decided on. But an Edit that the newer form shows, when another
    device or a refresh came between, gets one needless look (#4371)."""
    laptop, phone = Device.open(pledging), Device.open(pledging)
    row = Submission.objects.get()
    if between == "device":
        phone.answers["family"]["home_address"] = address(line1="9 Phone Way")
        row, _ = phone.submit()
    value = {"value_amount": "130", "value_frequency": "weekly"}
    decide_pledge(
        pledging, admin(), decision, [row], **(value if decision == "edit" else {})
    )
    if between == "refresh":
        giving(pledging)
    if edited:
        laptop.answers["financial"]["frequency"] = "monthly"
    stored, _ = laptop.submit()
    frequency = "monthly" if edited else "weekly"
    assert stored.answers["financial"] == pledge("100.00", frequency)
    looked_at = edited or (decision == "edit" and between != "nothing")
    assert pledge_stage(pledging, stored) == (
        "to_review" if looked_at else PLEDGE_STAGES[decision]
    )
    if between != "nothing":
        assert lines(laptop) == []


def test_the_familys_own_pledge_after_the_edit_was_sent_back(pledging):
    """The phone, opened after the Edit, sends Staff's $130 back as shown; then the
    laptop its own $100: the last page wins, so Staff look again (#4371)."""
    laptop = Device.open(pledging)
    decide_pledge(
        pledging,
        admin(),
        "edit",
        [Submission.objects.get()],
        value_amount="130",
        value_frequency="weekly",
    )
    phone = Device.open(pledging)
    assert phone.answers["financial"]["annual_pledge"] == "130.00"
    phone.submit()
    stored, _ = laptop.submit()
    assert stored.answers["financial"] == pledge("100.00")
    assert pledge_stage(pledging, stored) == "to_review"


def test_an_edit_left_alone_after_another_devices_pledge_was_accepted(pledging):
    """The laptop shows Staff's $130. The phone sends $150, which Staff accept; then
    the laptop sends the $130 it showed. That is the Family's pledge now, so the
    Accept of $150 doesn't stand (#4371)."""
    value = {"value_amount": "130", "value_frequency": "weekly"}
    decide_pledge(pledging, admin(), "edit", [Submission.objects.get()], **value)
    laptop, phone = Device.open(pledging), Device.open(pledging)
    phone.answers["financial"] = pledge("150.00")
    newer, _ = phone.submit()
    decide_pledge(pledging, admin(), "accept", [newer])
    stored, _ = laptop.submit()
    assert stored.answers["financial"] == pledge("130.00")
    assert pledge_stage(pledging, stored) == "to_review"


BETWEEN = pytest.mark.parametrize("between", ["device", "refresh"])


def more(home, between, *, phone=None):
    """What puts an open form out of date: another device's Submit of something
    else, from ``phone`` or a form opened now, or a refresh."""
    if between == "refresh":
        home.refresh()
        return
    phone = phone or Device.open(home.harness)
    phone.answers["additional_information"] = "Please call"
    phone.submit()


def chosen(response, who=MEMBER):
    """The Ministries a stored response asks to join for somebody."""
    group = "members" if who.isdecimal() else "proposed_members"
    return response.answers["ministries"][group][who]["join"]


@BETWEEN
def test_staffs_ministry_decisions_stand(response_service, between):
    """One request Ignored and one edited while the form was open: a page that
    leaves both alone undoes neither, and the response has the page's choices."""
    home = Home(response_service)
    home.submit(joins(MEMBER, PANTRY, USHERS))
    device = Device.open(home.harness)
    home.decide_request(home.request(MEMBER, PANTRY), "ignore")
    home.decide_request(home.request(MEMBER, USHERS), "edit", value="12")
    more(home, between)
    row, _ = device.submit()
    assert chosen(row) == [PANTRY, USHERS]
    assert home.states(MEMBER) == [(PANTRY, "resolved"), (USHERS, "resolved")]
    assert MinistryRequest.objects.count() == 2
    assert lines(device) == []
    # The next form shows what is in force.
    assert Device.open(home.harness).answers["ministries"]["members"][MEMBER] == {
        "join": [12],
        "leave": [],
    }


@pytest.mark.parametrize("between", ["nothing", "tab", "device", "refresh"])
def test_a_request_staff_ignored_stays_ignored(response_service, between):
    """Administrator, 2026-12-19: a page opened before Staff ignored a Ministry
    request, with that choice left as it was, is submitted afterwards: Staff's
    decision stands, and the request does not come back To review. The same
    whether nothing else changed, the form was opened again in another tab
    (which shows the choice gone), another device submitted, or a refresh came.
    """
    home = Home(response_service)
    home.submit(joins(MEMBER, PANTRY))
    device = Device.open(home.harness)
    assert chosen_on(device) == [PANTRY]
    asked = home.request(MEMBER, PANTRY)
    home.decide_request(asked, "ignore")
    assert home.stages()[str(asked.pk)] == "ignored"
    if between == "tab":
        assert chosen_on(device.tab()) == []
    elif between != "nothing":
        more(home, between)
    row, _ = device.submit()
    assert chosen(row) == [PANTRY]
    assert home.states(MEMBER) == [(PANTRY, "resolved")]
    assert MinistryRequest.objects.count() == 1
    assert home.stages() == {str(asked.pk): "ignored"}
    # The next form still shows what is in force: no Food pantry.
    assert chosen_on(Device.open(home.harness)) == []


def chosen_on(device):
    """The Ministries a device's open form has ticked for the Member."""
    return device.answers["ministries"]["members"][MEMBER]["join"]


@BETWEEN
def test_one_of_two_decided_choices_taken_back(response_service, between):
    """Each choice by its own request: the Edit of the one unticked goes with it,
    and the Ignored one left ticked stays Ignored."""
    home = Home(response_service)
    home.submit(joins(MEMBER, PANTRY, USHERS))
    device = Device.open(home.harness)
    home.decide_request(home.request(MEMBER, PANTRY), "edit", value="12")
    home.decide_request(home.request(MEMBER, USHERS), "ignore")
    more(home, between)
    joins(MEMBER, USHERS)(device.answers)
    row, _ = device.submit()
    assert chosen(row) == [USHERS]
    assert home.states(MEMBER) == [(PANTRY, "cancelled"), (USHERS, "resolved")]


def test_a_ministry_the_parish_added_unticked(response_service):
    """Shown on this page and not on the other device's: the page's answer is
    stored, and the parish's own request stays."""
    home = Home(response_service)
    home.submit()
    phone = Device.open(home.harness)
    home.add_request(PANTRY)
    laptop = Device.open(home.harness)
    more(home, "device", phone=phone)
    assert laptop.answers["ministries"]["members"][MEMBER]["join"] == [PANTRY]
    joins(MEMBER)(laptop.answers)
    row, _ = laptop.submit()
    assert chosen(row) == []
    assert lines(laptop) == []
    assert home.states(MEMBER) == [(PANTRY, "resolved")]


def test_a_ministry_the_parish_added_since(response_service):
    """The page never showed it, so the response doesn't say it."""
    home = Home(response_service)
    home.submit()
    device = Device.open(home.harness)
    home.add_request(PANTRY)
    home.refresh()
    row, _ = device.submit()
    assert chosen(row) == []
    assert home.states(MEMBER) == [(PANTRY, "resolved")]


@pytest.mark.parametrize("decision", ["edit", "ignore", "enter"])
def test_one_wish_made_on_both_devices(response_service, decision):
    """Both tick Food pantry. Staff decide on the phone's request, and the laptop
    only repeats it: one request, as decided."""
    home = Home(response_service)
    laptop, phone = Device.open(home.harness), Device.open(home.harness)
    joins(MEMBER, PANTRY)(phone.answers)
    phone.submit()
    asked = home.request(MEMBER, PANTRY)
    if decision == "edit":
        home.decide_request(asked, "edit", value="12")
    elif decision == "ignore":
        home.decide_request(asked, "ignore")
    else:
        home.decide_request(asked, "accept")
        home.decide_request(asked, "entered_by_hand")
    before = home.stages()
    joins(MEMBER, PANTRY)(laptop.answers)
    row, _ = laptop.submit()
    assert chosen(row) == [PANTRY]
    assert MinistryRequest.objects.count() == 1
    assert home.stages() == before


def test_a_choice_changed_to_what_the_other_device_said(response_service):
    """The page stops being asked to join Ushers for Food pantry, as the phone
    did; Staff had edited the phone's. It is still one wish."""
    home = Home(response_service)
    home.submit(joins(MEMBER, USHERS))
    laptop, phone = Device.open(home.harness), Device.open(home.harness)
    joins(MEMBER, PANTRY)(phone.answers)
    phone.submit()
    home.decide_request(home.request(MEMBER, PANTRY), "edit", value="12")
    joins(MEMBER, PANTRY)(laptop.answers)
    row, _ = laptop.submit()
    assert chosen(row) == [PANTRY]
    assert home.states(MEMBER) == [(PANTRY, "resolved"), (USHERS, "cancelled")]


def test_asking_again_for_what_staff_ignored_before(response_service):
    """The page was opened after the Ignore, and its Family ticks the Ministry:
    that asks for something, so it is To review."""
    home = Home(response_service)
    home.submit(joins(MEMBER, PANTRY))
    home.decide_request(home.request(MEMBER, PANTRY), "ignore")
    device = Device.open(home.harness)
    more(home, "refresh")
    joins(MEMBER, PANTRY)(device.answers)
    row, _ = device.submit()
    assert chosen(row) == [PANTRY]
    assert home.states(MEMBER) == [(PANTRY, "superseded"), (PANTRY, "new")]


def test_an_ignored_new_members_unticked_ministry(response_service):
    """Staff ignore the person and another device submits; then the page changes
    their Ministry. The person is proposed again, with the new wish alone."""
    home = Home(response_service)
    key = home.add(PANTRY)
    laptop = Device.open(home.harness)
    home.decide_person(key, "ignore")
    more(home, "device")
    joins(key, USHERS)(laptop.answers)
    row, _ = laptop.submit()
    assert chosen(row, key) == [USHERS]
    assert home.states(key) == [(PANTRY, "cancelled"), (USHERS, "new")]


@BETWEEN
def test_an_ignored_new_member_left_alone(response_service, between):
    """Stays ignored, and so do their requests, to come back if Staff undo it."""
    home = Home(response_service)
    key = home.add(PANTRY)
    laptop = Device.open(home.harness)
    home.decide_person(key, "ignore")
    more(home, between)
    laptop.submit()
    assert home.person(key).decision == "ignored"
    assert home.states(key) == [(PANTRY, "new")]


# --- What can't be answered any more -----------------------------------------


def test_a_ministry_withdrawn_while_open(response_service):
    """The rest is stored, and the page says what is not."""
    home = Home(response_service, live=False)
    device = Device.open(home.harness)
    joins(MEMBER, PANTRY, USHERS)(device.answers)
    configure(home.harness, selected=(CHOIR, USHERS, 12))
    row, _ = device.submit()
    assert row.answers["ministries"]["members"][MEMBER]["join"] == [USHERS]
    assert lines(device) == [
        "Food pantry is no longer offered, so it isn't in your response."
    ]


def test_cannot_participate_unchecked_after_a_ministry_is_removed(response_service):
    """The stop asked for before stays with Staff as it is, so the Family is told
    (#3777); one of a Ministry still on the form is taken back, without a line."""
    home = Home(response_service)
    home.refresh({MEMBER: [PANTRY]})
    first = Device.open(home.harness)
    current = first.form["ministries"]["members"][MEMBER]["current"]
    assert current == [CHOIR, PANTRY]
    first.answers["ministries"]["members"][MEMBER] = {"join": [], "leave": current}
    first.answers["service"] = {
        "members": {MEMBER: {"cannot_serve": True}},
        "proposed_members": {},
    }
    first.submit()
    device = Device.open(home.harness)
    assert device.form["ministries"]["members"][MEMBER]["leave"] == current
    configure(home.harness, selected=(PANTRY, USHERS, 12))
    device.answers["ministries"]["members"][MEMBER] = {"join": [], "leave": []}
    device.answers["service"] = {
        "members": {MEMBER: {"cannot_serve": False}},
        "proposed_members": {},
    }
    row, _ = device.submit()
    assert row.answers["ministries"]["members"][MEMBER] == {"join": [], "leave": []}
    assert row.answers["service"]["members"][MEMBER]["cannot_serve"] is False
    assert lines(device) == [
        "Choir is no longer on this form, so taking back your request about it isn't "
        "in your response."
    ]
    assert home.states(MEMBER) == [(CHOIR, "new"), (PANTRY, "cancelled")]


def test_pledges_turned_off_while_open(response_service):
    """Testing only: a live campaign's questions are locked."""
    options = list(map(asdict, OPTIONS))
    financial_source(response_service, modules=["census", "financial"], options=options)
    device = Device.open(response_service)
    device.answers["financial"] = pledge("100.00")
    off = {"modules": ["census"], "ministry_duids": [], "financial": None}
    store = response_service.service.store
    receipt = change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(response_service.campaign.pk),
                "values": off | {"share_options": []},
            }
        ],
    )
    assert receipt.state == "applied"
    response_service.campaign.refresh_from_db()
    row, _ = device.submit()
    assert "financial" not in row.answers
    assert lines(device) == [
        "This form no longer asks about a pledge, so your answer about it isn't in "
        "your response."
    ]


def test_pledges_turned_on_while_open(response_service):
    """Testing only. The page did not ask, so the Family must answer: nothing is
    saved and the page shows the current form, which is then accepted."""
    device = Device.open(response_service)
    assert device.form["financial"] is None
    financial_source(
        response_service, modules=["census", "financial"], options=map(asdict, OPTIONS)
    )
    refused = device.post()
    assert (refused.status_code, refused.json()["error"]) == (409, "review_required")
    assert refused.json()["form"]["financial"] is not None
    assert not Submission.objects.exists()
    device.form = refused.json()["form"]
    device.answers = answers_for(device.form) | {"financial": pledge("100.00")}
    row, _ = device.submit()
    assert row.answers["financial"] == pledge("100.00")


def test_a_way_to_give_taken_away_while_open(response_service):
    """The other way stays; with none left, the Family must choose, so the page
    shows the current form and nothing is saved."""
    options = list(map(asdict, OPTIONS))
    modules = ["census", "financial"]
    financial_source(response_service, modules=modules, options=options)
    device, second = Device.open(response_service), Device.open(response_service)
    device.answers["financial"] = pledge("100.00", shares=(CHECK, OTHER))
    device.answers["financial"]["shares"][OTHER] = "From my bank"
    second.answers["financial"] = pledge("100.00")
    financial_source(response_service, modules=modules, options=options[1:])
    row, _ = device.submit()
    assert row.answers["financial"]["shares"] == {OTHER: "From my bank"}
    assert lines(device) == [
        "“Bank check” is no longer offered, so it isn't in your response."
    ]
    refused = second.post()
    assert (refused.status_code, refused.json()["error"]) == (409, "review_required")
    assert Submission.objects.count() == 1
    # The current form is a second opening; the one the Submit was put onto, which
    # nobody saw, has the first one's time, so the Timeline does not list it.
    openings = FamilyFormBaseline.objects.filter(
        family_session_id=FamilyFormBaseline.objects.get(
            pk=second.form["baseline"]
        ).family_session_id
    )
    assert openings.count() == 3
    assert openings.values("created_at").distinct().count() == 2
    # The form that came back is the one to submit now.
    second.form = refused.json()["form"]
    second.answers = answers_for(second.form)
    second.submit()


def test_a_way_to_give_that_needs_a_note_while_open(response_service):
    """The page has no field for the note, so it is never refused for one (#3501).

    Testing only. The other way stays and the page says what was left out; with
    none left, the page shows the current form. There the note is needed.
    """
    modules = ["census", "financial"]
    way, other = (asdict(option) for option in OPTIONS)
    before, after = [way, other | {"free_text": False}], [way, other]
    financial_source(response_service, modules=modules, options=before)
    device, second = Device.open(response_service), Device.open(response_service)
    device.answers["financial"] = pledge("100.00", shares=(CHECK, OTHER))
    second.answers["financial"] = pledge("100.00", shares=(OTHER,))
    financial_source(response_service, modules=modules, options=after)
    row, _ = device.submit()
    assert row.answers["financial"] == pledge("100.00")
    assert lines(device) == [
        "“Other” now needs a note, so it isn't in your response. To add it, open "
        "the form again."
    ]
    refused = second.post()
    assert (refused.status_code, refused.json()["error"]) == (409, "review_required")
    assert Submission.objects.count() == 1
    # Opened after the change, also when it is out of date for another reason.
    second.form = refused.json()["form"]
    second.answers = answers_for(second.form)
    second.answers["financial"] = pledge("100.00", shares=(OTHER,))
    phone = Device.open(response_service)
    phone.submit()
    blank = second.post()
    assert blank.status_code == 422
    assert blank.json()["fields"] == {
        f"financial.shares.{OTHER}": (
            "Provide the requested text within the displayed length limit."
        )
    }
    second.answers["financial"]["shares"][OTHER] = "From my bank"
    row, _ = second.submit()
    assert row.answers["financial"]["shares"] == {OTHER: "From my bank"}
    assert lines(second) == []


def test_the_first_way_to_give_added_while_open(response_service):
    """The page offered none, so it is never refused for choosing none (#3503).

    Testing only. Nothing is saved and the page shows the current form, where one
    must be chosen. A pledge of zero needs none and is accepted.
    """
    modules = ["census", "financial"]
    financial_source(response_service, modules=modules)
    device, zero = Device.open(response_service), Device.open(response_service)
    mixed = Device.open(response_service)
    assert device.form["financial"]["options"] == []
    device.answers["financial"] = pledge("100.00", shares=())
    zero.answers["financial"] = pledge("0.00", "", shares=())
    mixed.answers["financial"] = pledge("100.00", "", shares=())
    financial_source(response_service, modules=modules, options=map(asdict, OPTIONS))
    refused = device.post()
    assert (refused.status_code, refused.json()["error"]) == (409, "review_required")
    # Also beside an error of the page's own, the missing frequency: correcting
    # that would not make the page complete.
    both = mixed.post()
    assert (both.status_code, both.json()["error"]) == (409, "review_required")
    # The form the first was sent from is used up, and still nothing is saved.
    again = device.post()
    assert (again.status_code, again.json()["error"]) == (409, "reload_required")
    assert not Submission.objects.exists()
    row, _ = zero.submit()
    assert row.answers["financial"] == pledge("0.00", "", shares=())
    assert lines(zero) == []
    # Opened after the change, and out of date by now for another reason: the
    # error is shown at its field, and the form stays open.
    device.form = refused.json()["form"]
    assert {way["id"] for way in device.form["financial"]["options"]} == {CHECK, OTHER}
    device.answers = answers_for(device.form)
    device.answers["financial"] = pledge("100.00", shares=())
    blank = device.post()
    assert blank.status_code == 422
    assert blank.json()["fields"] == {
        "financial.shares": (
            "Choose at least one way you would like to share your pledge."
        )
    }
    assert Submission.objects.count() == 1
    device.answers["financial"] = pledge("100.00")
    row, _ = device.submit()
    assert row.answers["financial"] == pledge("100.00")


def test_an_error_on_the_page_is_shown_at_its_field(live_response_service):
    """A value the Family typed is refused as on any form, and the page's own
    form stays open: the corrected one is accepted."""
    harness = live_response_service
    laptop, phone = Device.open(harness), Device.open(harness)
    phone.answers["members"][MEMBER]["nickname"] = "Phone"
    phone.submit()
    laptop.answers["members"][MEMBER]["first_name"] = ""
    refused = laptop.post()
    assert refused.status_code == 422
    assert set(refused.json()["fields"]) == {f"members.{MEMBER}.first_name"}
    laptop.answers["members"][MEMBER]["first_name"] = "Laptop"
    row, _ = laptop.submit()
    member = row.answers["members"][MEMBER]
    assert (member["first_name"], member["nickname"]) == ("Laptop", "Phone")


def parish_changes(**values):
    """ParishSoft's data with other values for Member 3, by its own names."""
    data = response_source()
    data.members[3].update(values)
    return data


def test_a_record_left_alone_never_refuses_the_submit(live_response_service):
    """ParishSoft's newer address is only a part, the last name blank, the email
    address not valid and the birth date gone. A response can hold the last two as
    they are. For the others it keeps what the page showed, as a change To review."""
    harness = live_response_service
    device = Device.open(harness)
    shown = device.answers["members"][MEMBER]["last_name"]
    home = device.answers["family"]["home_address"]
    data = parish_changes(lastName="", emailAddress="not an address", birthdate=None)
    data.families[1].update(primaryAddress1="7 Part Street", primaryCity="")
    promote(*prepare(data), harness.campaign, harness.rings)
    device.answers["members"][MEMBER]["nickname"] = "Mine"
    row, _ = device.submit()
    member = row.answers["members"][MEMBER]
    assert (member["nickname"], member["last_name"]) == ("Mine", shown)
    assert (member["email"], member["birth_date"]) == ("not an address", None)
    assert row.answers["family"]["home_address"] == home
    assert {field for field, _value, _execution in changes()} == {
        "home_address",
        "last_name",
        "nickname",
    }
    assert lines(device) == []


def test_a_blank_household_address_that_is_now_a_part(response_service):
    """The page showed no address and ParishSoft now has a part of one: the page's
    own city is blank as well, but it is not the Family's error."""
    harness = response_service
    data = response_source()
    parts = [name for name in data.families[1] if name.startswith("primary")]
    data.families[1].update(dict.fromkeys(parts))
    promote(*prepare(data), harness.campaign, harness.rings)
    device = Device.open(activate_response_service(harness))
    data.families[1].update(primaryAddress1="7 Part Street")
    promote(*prepare(data), harness.campaign, harness.rings)
    row, _ = device.submit()
    assert row.answers["family"]["home_address"] is None


def test_a_member_new_in_parishsoft(live_response_service):
    """Listed while the form is open: stored as ParishSoft has them.
    ``test_nameless_new_member_postgresql`` has the blank names and gender."""
    harness = live_response_service
    device = Device.open(harness)
    data = two_members()
    data.members[4].update(birthdate=None, emailAddress="not an address")
    promote(*prepare(data), harness.campaign, harness.rings)
    row, _ = device.submit()
    answers = row.answers["members"]["4"]
    assert (answers["birth_date"], answers["email"]) == (None, "not an address")
    assert changes() == []


def test_the_familys_own_error_beside_a_record_nobody_touched(live_response_service):
    """Only its own is marked, and its form stays open."""
    harness = live_response_service
    device = Device.open(harness)
    data = parish_changes(lastName="")
    promote(*prepare(data), harness.campaign, harness.rings)
    device.answers["members"][MEMBER]["first_name"] = ""
    refused = device.post()
    assert refused.status_code == 422
    assert set(refused.json()["fields"]) == {f"members.{MEMBER}.first_name"}
    device.answers["members"][MEMBER]["first_name"] = "Mine"
    device.submit()


def test_an_amount_nobody_can_type(pledging):
    """On a form that is out of date too, it is the Family's error, not ours."""
    laptop, phone = Device.open(pledging), Device.open(pledging)
    phone.answers["additional_information"] = "Please call"
    phone.submit()
    laptop.answers["financial"]["annual_pledge"] = "sNaN"
    refused = laptop.post()
    assert refused.status_code == 422
    assert set(refused.json()["fields"]) == {"financial.annual_pledge"}


@pytest.mark.parametrize("edited", [False, True])
def test_the_census_turned_off_while_open(response_service, edited):
    """Testing only. The household's details go, named in one line; the Ministries
    are still the page's."""
    home = Home(response_service, live=False)
    device = Device.open(home.harness)
    joins(MEMBER, PANTRY)(device.answers)
    if edited:
        device.answers["family"]["home_address"] = address(line1="9 New Way")
        device.answers["members"][MEMBER]["first_name"] = "Al"
        added("01890000-0000-7000-8000-000000000001", USHERS)(device.answers)
    configure(home.harness, census=False, selected=(CHOIR, PANTRY, USHERS, 12))
    row, _ = device.submit()
    assert row.answers["family"] == row.answers["proposed_members"] == {}
    assert chosen(row) == [PANTRY]
    assert changes() == []
    line = (
        "This form no longer asks about your household's details, so your changes "
        "to them aren't in your response."
    )
    assert lines(device) == [line] * edited


# --- People ------------------------------------------------------------------


def two_members():
    """The response fixture with a second Member, Second Example (DUID 4)."""
    data = response_source()
    data.members[4] = data.members[3] | {"memberDUID": 4, "firstName": "Second"}
    return data


REMOVED = (
    "The parish has already added Added Example to its records, so taking this "
    "person off isn't in your response."
)


@pytest.mark.parametrize("between", ["nothing", "device", "refresh", "listed"])
def test_a_new_member_taken_off_after_staff_entered_them(response_service, between):
    """Staff see that the Family took them back, as on a form that is not out of
    date. Once ParishSoft lists the person the form shows a Member instead, so a
    line tells the Family to call."""
    home = Household(response_service).begin()
    home.answer(add_person)
    device = Device.open(home.harness)
    (key,) = device.answers["proposed_members"]
    home.enter("new_member", member=ADDED)
    if between == "device":
        phone = Device.open(home.harness)
        assert phone.answers["proposed_members"] == {}
        phone.answers["additional_information"] = "Please call"
        phone.submit()
    elif between != "nothing":
        home.refresh(listed=between == "listed", values={"nickName": "Newer"})
    remove_person(device.form, device.answers)
    row, _ = device.submit()
    assert key not in row.answers["proposed_members"]
    found = [(one.submitted_value, one.execution) for one in home.changes("new_member")]
    if between == "listed":
        assert [execution for _, execution in found] == ["resolved_external"]
        assert lines(device) == [REMOVED]
        return
    assert found[1:] == [(None, "pending")]
    if between != "nothing":
        assert lines(device) == []


def test_a_new_member_taken_off_takes_their_ministries(response_service):
    """As on a form that is not out of date: their open request ends too."""
    home = Home(response_service)
    key = home.add(PANTRY)
    device = Device.open(home.harness)
    home.decide_person(key, "enter")
    home.refresh()
    del device.answers["proposed_members"][key]
    del device.answers["ministries"]["proposed_members"][key]
    device.submit()
    assert home.states(key) == [(PANTRY, "cancelled")]


def gone(name):
    """The line for a person's changes that could not be kept."""
    return (
        f"{name} is no longer listed in this household, so your changes for this "
        "person aren't in your response."
    )


@pytest.mark.parametrize("edited", [False, True])
def test_a_member_gone_from_the_household(response_service, edited):
    """A Member ParishSoft no longer lists: the Submit is accepted without them,
    and says so when the Family had changed them."""
    harness = response_service
    promote(*prepare(two_members()), harness.campaign, harness.rings)
    device = Device.open(harness)
    device.answers["members"]["3"]["first_name"] = "Family edit"
    if edited:
        device.answers["members"]["4"]["first_name"] = "Gone edit"
    promote(*prepare(response_source()), harness.campaign, harness.rings)
    row, _ = device.submit()
    assert set(row.answers["members"]) == {"3"}
    assert row.answers["members"]["3"]["first_name"] == "Family edit"
    assert lines(device) == ([gone("Second Example")] if edited else [])


def test_a_member_listed_again_who_cannot_participate(response_service):
    """A Member who cannot participate, whom the parish asked to join a Ministry,
    is not on the page: ParishSoft stopped listing them before it was drawn and
    lists them again since. The current form draws the box and the parish's join
    together; the Submit is accepted with the box's answer, which joins none, and
    the parish's request stays as it was (#3529, a random walk's refusal)."""
    other, rosters = "100", {"100": (USHERS,)}
    home = Home(response_service, members=[other])
    home.refresh(rosters)

    def cannot_participate(answers):
        """Check the box for the other Member, as the page sends it."""
        answers["ministries"]["members"][other] = {"join": [], "leave": [USHERS]}
        service = answers.setdefault("service", {"members": {}, "proposed_members": {}})
        service["members"][other] = {"cannot_serve": True}

    home.submit(cannot_participate)
    asked = home.add_request(PANTRY, member=other)
    home.refresh(rosters, missing=[other])
    device = Device.open(home.harness)
    assert other not in device.answers["members"]
    home.refresh(rosters)
    now = Device.open(home.harness).form
    assert now["service"]["members"][other]["cannot_serve"] is True
    assert now["ministries"]["members"][other]["join"] == [PANTRY]
    before = home.states(other), home.stages()
    row, _ = device.submit()
    assert row.answers["ministries"]["members"][other] == {
        "join": [],
        "leave": [USHERS],
    }
    assert row.answers["service"]["members"][other]["cannot_serve"] is True
    assert (home.states(other), home.stages()) == before
    asked.refresh_from_db()
    assert asked.superseded_by_id is None
    assert lines(device) == []


@pytest.mark.parametrize("edited", [False, True])
def test_a_member_reported_moved_on_the_other_device(response_service, edited):
    """The report stands; the page's changes for them are named."""
    harness = response_service
    promote(*prepare(two_members()), harness.campaign, harness.rings)
    laptop, phone = Device.open(harness), Device.open(harness)
    moved = {"moved_household": True, "confirmed": True}
    phone.answers["members"]["4"] = moved
    phone.submit()
    if edited:
        laptop.answers["members"]["4"]["first_name"] = "Too late"
    row, _ = laptop.submit()
    assert row.answers["members"]["4"] == moved
    assert changes() == [("moved_household", True, "pending")]
    said = (
        "Another form from your household says that Second Example has moved away, "
        "so your changes for this person aren't in your response."
    )
    assert lines(laptop) == [said] * edited


def test_a_member_whose_report_staff_ignored(live_response_service):
    """The page says the Member moved. With another device's response since, the
    current form asks about them again, also for the gender ParishSoft does not
    have, which nobody gave: nothing is saved and the page shows that form."""
    harness = live_response_service
    data = two_members()
    data.members[4]["sex"] = ""
    promote(*prepare(data), harness.campaign, harness.rings)
    moved = {"moved_household": True, "confirmed": True}
    first = Device.open(harness)
    first.answers["members"]["4"] = moved
    first.submit()
    laptop, phone = Device.open(harness), Device.open(harness)
    assert laptop.answers["members"]["4"] == moved
    phone.submit()
    decide(harness, admin(), [ProposedChange.objects.get()], "ignore")
    refused = laptop.post()
    assert (refused.status_code, refused.json()["error"]) == (409, "review_required")
    people = {person["id"]: person for person in refused.json()["form"]["members"]}
    assert people["4"]["request"] is None
    (gender,) = (one for one in people["4"]["fields"] if one["name"] == "gender")
    assert gender["required"] and gender["value"] == ""
    assert Submission.objects.count() == 2


def test_a_new_member_the_other_device_added(response_service):
    """Stays, with their Ministries, though the last page never had them."""
    home = Home(response_service)
    laptop, phone = Device.open(home.harness), Device.open(home.harness)
    key = "01890000-0000-7000-8000-000000000001"
    added(key, PANTRY)(phone.answers)
    phone.submit()
    row, _ = laptop.submit()
    assert row.answers["proposed_members"][key]["first_name"] == "New"
    assert row.answers["ministries"]["proposed_members"][key] == {"join": [PANTRY]}
    assert home.states(key) == [(PANTRY, "new")]
    assert home.person(key).execution == "pending"


@pytest.mark.parametrize("edited", [False, True])
def test_a_new_member_the_other_device_removed(response_service, edited):
    """Gone when the last page left them alone; the Family's again, with the
    page's Ministries, when it changed them."""
    home = Home(response_service)
    key = home.add(PANTRY)
    laptop, phone = Device.open(home.harness), Device.open(home.harness)
    del phone.answers["proposed_members"][key]
    del phone.answers["ministries"]["proposed_members"][key]
    phone.submit()
    assert home.states(key) == [(PANTRY, "cancelled")]
    if edited:
        renamed(key)(laptop.answers)
    row, _ = laptop.submit()
    assert (key in row.answers["proposed_members"]) is edited
    assert home.states(key) == [(PANTRY, "cancelled")] + [(PANTRY, "new")] * edited
    if edited:
        assert home.person(key).submitted_value["first_name"] == "Renamed"


@pytest.mark.parametrize("edited", [False, True])
def test_a_new_member_staff_have_entered(response_service, edited):
    """Never proposed a second time: Staff's entry and the requests stay, and the
    page's changes for them are named."""
    home = Home(response_service)
    key = home.add(PANTRY)
    device = Device.open(home.harness)
    home.decide_person(key, "enter")
    home.refresh()
    if edited:
        renamed(key)(device.answers)
    row, _ = device.submit()
    assert row.answers["proposed_members"] == {}
    (change,) = ProposedChange.objects.filter(entity_key=key)
    assert change.execution == "resolved_external"
    assert home.states(key) == [(PANTRY, "new")]
    assert lines(device) == (
        [
            "The parish has already added New Person to its records, so your "
            "changes for this person aren't in your response."
        ]
        if edited
        else []
    )


def test_the_changes_marked_entered_stay(live_response_service):
    """Staff entered the change the open form shows; left alone there, another
    device's response between them does not make it again."""
    harness, staff = live_response_service, admin()
    first = Device.open(harness)
    first.answers["members"][MEMBER]["gender"] = "Female"
    first.submit()
    laptop, phone = Device.open(harness), Device.open(harness)
    mark(harness, staff, [ProposedChange.objects.get()])
    phone.answers["members"][MEMBER]["nickname"] = "Phone"
    phone.submit()
    laptop.submit()
    assert changes() == [
        ("gender", "Female", "resolved_external"),
        ("nickname", "Phone", "pending"),
    ]


def test_a_report_marked_entered_stays(live_response_service):
    """The open form shows the Member's report; Staff enter it, and the other
    device answers. Left alone, the report is neither made again nor undone."""
    harness, staff = live_response_service, admin()
    moved = {"moved_household": True, "confirmed": True}
    first = Device.open(harness)
    first.answers["members"][MEMBER] = moved
    first.submit()
    laptop, phone = Device.open(harness), Device.open(harness)
    assert laptop.answers["members"][MEMBER] == moved
    mark(harness, staff, [ProposedChange.objects.get()])
    phone.answers["additional_information"] = "Please call"
    phone.submit()
    row, _ = laptop.submit()
    assert row.answers["members"][MEMBER] == moved
    assert changes() == [("moved_household", True, "resolved_external")]
    assert lines(laptop) == []


# --- All correct -------------------------------------------------------------


def test_all_correct_over_other_facts_is_asked_again(response_service):
    """It confirmed facts that are not the ones stored."""
    harness = response_service
    start(harness)
    device = Device.open(harness)
    refresh(harness, firstName="Refreshed")
    row, _ = device.submit(card_answers=BOTH)
    assert row.card_answers == {"members": {}, "ministries": {MEMBER: OK}}
    assert Device.open(harness).form["card_answers"] == row.card_answers


@pytest.mark.parametrize("answer", [OK, EDIT])
def test_the_households_card_answer_goes_round(response_service, answer):
    """The household's card (#3376) as a Member's. The phone changes the address
    under the laptop, whose All correct confirmed another one, so the next form
    asks. Answered over that address, it is kept, also once ParishSoft holds it
    with its ZIP+4, until ParishSoft changes the address or the opt-out. Change
    details stays."""
    harness = response_service
    start(harness)
    nothing = {"members": {}, "ministries": {}}
    cards = nothing | {"household": answer}
    asked = nothing if answer == OK else cards
    laptop, phone = Device.open(harness), Device.open(harness)
    moved = address(line1="9 Phone Way")
    phone.answers["family"]["home_address"] = moved
    row, _ = phone.submit(card_answers=cards)
    assert row.card_answers == cards
    row, _ = laptop.submit(card_answers=cards)
    assert row.answers["family"]["home_address"] == moved
    assert row.card_answers == asked
    again = Device.open(harness)
    assert again.form["card_answers"] == asked
    row, _ = again.submit(card_answers=cards)
    assert row.card_answers == cards
    assert Device.open(harness).form["card_answers"] == cards
    parish = {
        "primaryAddress1": moved["line1"],
        "primaryCity": moved["city"],
        "primaryState": moved["region"],
        "primaryPostalCode": moved["postal_code"],
        "primaryZipPlus": "1234",
    }
    refresh(harness, family=parish)
    assert Device.open(harness).form["card_answers"] == cards
    refresh(harness, family=parish | {"sendNoMail": True})
    assert Device.open(harness).form["card_answers"] == asked


PERSON = member(birth_date="1960-01-01")


def drawn(form):
    """Every value a form draws that its Submit sends back or is compared with."""
    return {
        "family": {
            field["name"]: field["value"] for field in form["household"]["fields"]
        },
        "people": {
            person["id"]: {field["name"]: field["value"] for field in person["fields"]}
            for person in form["members"] + form["proposed_members"]
        },
        "requests": [person["request"] for person in form["members"]],
        "ministries": form["ministries"]
        and {group: form["ministries"][group] for group in GROUPS},
        "service": form["service"],
        "cards": form["card_answers"],
        "attend": form["cannot_attend"],
        "financial": form["financial"] and form["financial"]["answers"],
        "additional": form["additional_information"],
    }


def test_what_a_form_draws_is_pinned(response_service):
    """A Submit across a release is compared with its old form drawn again by the
    new code. So a value drawn another way needs a raised PROJECTION_VERSION: else
    what nobody touched counts as the Family's change, over newer records. A field
    that is only no longer drawn, and that no open page sends, needs none (#3285).
    """
    home = Home(response_service)
    key = home.add(PANTRY)
    home.submit(joins(MEMBER, USHERS))
    values = drawn(Device.open(home.harness).form)
    for people in (
        values["people"],
        values["ministries"]["proposed_members"],
        values["service"]["proposed_members"],
    ):
        people["new"] = people.pop(key)
    assert values == {
        "family": {
            "home_address": {
                "line1": "1 Example Street",
                "line2": "",
                "city": "Town",
                "region": "KY",
                "postal_code": "40000",
                "country": "US",
            },
            "email_opt_out": None,
        },
        "people": {
            MEMBER: PERSON
            | {
                "first_name": "Pat",
                "middle_name": "Middle",
                "last_name": "Example",
                "email": "valid@example.org",
                "home_phone": "202-555-0123",
            },
            "new": PERSON | {"first_name": "New", "last_name": "Person"},
        },
        "requests": [None],
        "ministries": {
            "members": {MEMBER: {"current": [CHOIR], "join": [USHERS], "leave": []}},
            "proposed_members": {"new": {"current": [], "join": [PANTRY]}},
        },
        "service": {
            "talent_options": [],
            "members": {MEMBER: {"cannot_serve": False}},
            "proposed_members": {"new": {"cannot_serve": False}},
        },
        "cards": {"members": {}, "ministries": {}},
        "attend": False,
        "financial": None,
        "additional": "",
    }, "Raise PROJECTION_VERSION, then record the new values here."
