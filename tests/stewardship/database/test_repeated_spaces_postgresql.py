"""Repeated spaces that a Family or Staff type, up to the refresh (#3717), the
curly apostrophes that phones type (#4391), and the characters nobody sees in an
email address (#4365). And a telephone number's spelling (#4448).

A second space can't be seen on the lists that Staff type from, so they type one.
Every step is a real one, with the database's guards: submits and decisions on the
web login, refreshes on the worker login.
"""

from datetime import date
from uuid import uuid4

import pytest

from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses import (
    census_review,
    member_census,
    submission,
)
from parishkit.stewardship.responses.census_review import KeyRebound
from parishkit.stewardship.responses.models import ProposedChange, Submission

from ..census_factory import address
from . import test_census_taken_back_postgresql as taken_back
from .census_decisions import decide, fresh
from .household_reports import add_person
from .response_builders import form_asking_for_mailing, ministry_source
from .source_builders import prepare
from .test_census_additions_postgresql import add
from .test_census_taken_back_postgresql import Case, begin, noted
from .test_refresh_checks_postgresql import (
    checks,
    started,  # noqa: F401 (a fixture)
)
from .test_reviewed_form_postgresql import again
from .test_stale_submit_postgresql import Device

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("started"),
]

NO_BREAK = "\N{NO-BREAK SPACE}"
HOME = {"postal_code": "40000"}
PREFIX = ("prefix", "Mr.", "Rev. Dr.", "Dr.")
ADDRESS = (
    "home_address",
    address(line1="1 Elm St", **HOME),
    address(line1="2 Elm St", **HOME),
    address(line1="3 Elm St", **HOME),
)


def with_spaces(value, run="  "):
    """``value`` with ``run`` for its first space."""
    if isinstance(value, dict):
        return value | {"line1": value["line1"].replace(" ", run, 1)}
    return value.replace(" ", run, 1)


def latest():
    """The newest response's answers."""
    return Submission.objects.order_by("-family_version").first().answers


def nicknamed(answers):
    """The Family changes another field of Member 3's card."""
    answers["members"]["3"]["nickname"] = "Al"


@pytest.fixture
def earlier(monkeypatch):
    """What is stored inside keeps its spaces, as in the earlier releases."""

    def submit(act):
        with monkeypatch.context() as before:
            before.setattr(
                submission, "typed_single_spaced", lambda answers, _: answers
            )
            before.setattr(
                census_review, "staff_single_spaced", lambda name, value, *_: value
            )
            return act()

    return submit


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
@pytest.mark.parametrize("run", ["  ", NO_BREAK, f" {NO_BREAK} "], ids=ascii)
@pytest.mark.parametrize("name", [PREFIX, ADDRESS], ids=["prefix", "address"])
def test_a_right_entry_is_confirmed(response_service, name, run, live):
    """Staff type what the page shows, and the refresh finds it."""
    case = Case(response_service, *name)
    begin(response_service, case, live=live)
    change = case.answer(with_spaces(case.new, run))
    assert change.submitted_value == case.new
    # Typed again with the same spaces, it is the answer already given.
    assert case.answer(with_spaces(case.new, run)) == change
    case.enter(change)
    case.refresh(case.new)
    assert checks(proposal=change) == ["confirmed"]
    assert case.row(change)["stage"] == Stage.CONFIRMED


@pytest.mark.parametrize("run", ["  ", NO_BREAK], ids=ascii)
def test_what_parishsoft_holds_is_no_change(response_service, run):
    """Its own spaces, left as drawn, make no change, alone or beside an edit of
    the same card, and the refresh goes through."""
    held = with_spaces("Rev. Dr.", run)
    case = Case(response_service, "prefix", held, "Dr.", None)
    begin(response_service, case)
    assert case.leave()["value"] == held
    assert not ProposedChange.objects.exists()
    again(case.harness, nicknamed)
    assert [row.field for row in ProposedChange.objects.all()] == ["nickname"]
    assert latest()["members"]["3"]["prefix"] == held
    case.refresh(held)
    case.leave()
    assert case.changes() == []


def test_parishsofts_two_spaces_typed_as_one_make_one_change(response_service):
    """The Family retypes the value with one space, then leaves the form as drawn:
    the first is a change, and the second keeps it."""
    case = Case(response_service, "prefix", "Rev.  Dr.", "Rev. Dr.", None)
    begin(response_service, case)
    change = case.answer("Rev. Dr.")
    assert change.submitted_value == "Rev. Dr."
    assert case.leave()["value"] == "Rev. Dr."
    assert case.changes() == [change]
    assert fresh(change).version == change.version


@pytest.mark.parametrize(
    ("name", "old"),
    [("prefix", "Rev. Dr."), ("home_address", ADDRESS[1])],
    ids=["prefix", "address"],
)
def test_a_typed_run_that_is_parishsofts_value_is_no_change(
    response_service, name, old
):
    """One space is what ParishSoft has."""
    case = Case(response_service, name, old, None, None)
    begin(response_service, case)
    again(case.harness, case.answering(with_spaces(old)))
    assert case.changes() == []
    answers = latest()
    stored = answers["members"]["3"] if case.member else answers["family"]
    assert stored[name] == old


def test_an_earlier_mailing_address_same_as_home(response_service, earlier):
    """Both stored with two spaces. They stay the same while the Family leaves
    the home address as drawn, and an edit of it leaves the mailing change."""
    case = Case(response_service, *ADDRESS)
    begin(response_service, case)
    typed = with_spaces(case.new)

    def both(answers):
        answers["family"] |= {
            "home_address": typed,
            "mailing_address": typed,
            "mailing_same_as_home": True,
        }

    with form_asking_for_mailing():
        earlier(lambda: again(case.harness, both))
    mailing = ProposedChange.objects.get(field="mailing_address")
    assert mailing.submitted_value == typed
    for change, home, same in (
        (None, typed, True),
        (case.answering(with_spaces(case.third)), case.third, False),
    ):
        again(case.harness, change)
        family = latest()["family"]
        assert family["home_address"] == home
        assert family["mailing_address"] == typed
        assert family["mailing_same_as_home"] is same
        assert ProposedChange.objects.get(field="mailing_address") == mailing
        assert fresh(mailing).version == mailing.version


@pytest.mark.parametrize("name", [PREFIX, ADDRESS], ids=["prefix", "address"])
def test_an_earlier_answer_with_two_spaces_stays(response_service, earlier, name):
    """Left as drawn, the change keeps its value, version and decision, and an
    edit beside it does not touch it. Only an edit of it is a new change."""
    case = Case(response_service, *name)
    begin(response_service, case)
    typed = with_spaces(case.new)
    change = earlier(lambda: case.answer(typed))
    assert change.submitted_value == typed
    decide(case.harness, case.staff, [change], "accept")
    accepted = fresh(change)
    case.leave()
    again(case.harness, nicknamed)
    case.refresh(case.old)
    assert case.changes() == [change]
    now = fresh(change)
    assert (now.submitted_value, now.version, now.decision, now.execution) == (
        typed,
        accepted.version,
        "approved",
        "pending",
    )
    edited = case.answer(with_spaces(case.third))
    assert edited.submitted_value == case.third
    assert fresh(change).superseded_by_id == edited.pk


def test_an_entry_set_back_with_two_spaces_is_taken_back(response_service):
    """The old value typed with two spaces, before a refresh: the database's
    reading of an entry taken back gets ParishSoft's own value."""
    case = Case(response_service, "prefix", "Rev. Dr.", "Mr.", None)
    begin(response_service, case)
    case.enter(case.answer("Mr."))
    back = case.answer("Rev.  Dr.")
    assert back.submitted_value == "Rev. Dr."
    assert noted(case.row(back), case)
    case.enter(back)
    case.refresh("Rev. Dr.")
    assert checks(proposal=back) == ["confirmed"]


def added(case, value, key=None):
    """Staff add a suffix for Member 3."""
    family = ProposedChange.objects.first().submission.family
    fields = {
        "value_field": ["suffix"],
        "value_member": ["3"],
        "value_family": [str(family.family_duid)],
        "value_in_place_of": [""],
        "value_suffix": [value],
    }
    campaign = case.harness.campaign.pk
    return add(case.harness, case.staff, campaign, fields, key=key)[0]


def test_an_earlier_value_staff_edited_or_added_stays(response_service, earlier):
    """Two spaces that Staff typed are drawn, and left so they make no change."""
    case = Case(response_service, *PREFIX)
    begin(response_service, case)
    change = case.answer("Dr.")
    earlier(
        lambda: decide(case.harness, case.staff, [change], "edit", value="Rev.  Dr.")
    )
    assert case.leave()["value"] == "Rev.  Dr."
    again(case.harness, nicknamed)
    assert case.changes() == [change]
    assert fresh(change).admin_value == "Rev.  Dr."
    earlier(lambda: added(case, "Jr.  II"))
    case.leave()
    assert latest()["members"]["3"]["suffix"] == "Jr.  II"
    assert not ProposedChange.objects.filter(field="suffix").exists()


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
@pytest.mark.parametrize("name", [PREFIX, ADDRESS], ids=["prefix", "address"])
def test_a_right_entry_of_an_edit_is_confirmed(response_service, name, live):
    """Staff edit the value with two spaces, type what the row shows, and the
    refresh finds it."""
    case = Case(response_service, *name)
    begin(response_service, case, live=live)
    change = case.answer(case.third)
    typed = with_spaces(case.new, f" {NO_BREAK}")
    decide(case.harness, case.staff, [change], "edit", value=typed)
    now = fresh(change)
    assert (now.admin_value, now.decision) == (case.new, "approved")
    assert now.submitted_value == case.third
    case.enter(now)
    case.refresh(case.new)
    assert checks(proposal=change) == ["confirmed"]
    assert case.row(change)["stage"] == Stage.CONFIRMED


def test_an_earlier_add_sent_again_is_the_first_one(response_service, earlier):
    """Stored with two spaces before the upgrade, and sent again after it."""
    case = begin(response_service, Case(response_service, *PREFIX))
    case.answer("Dr.")
    key = uuid4()
    addition = earlier(lambda: added(case, "Jr.  II", key))
    assert addition.value == "Jr.  II"
    assert added(case, "Jr.  II", key) == addition
    with pytest.raises(KeyRebound):
        added(case, "Jr. II", key)


def test_an_added_value_has_single_spaces(response_service):
    """The database takes it, and the same Add sent again is the first one."""
    case = begin(response_service, Case(response_service, *PREFIX))
    case.answer("Dr.")
    key = uuid4()
    addition = added(case, "Jr.  II", key)
    assert addition.value == "Jr. II"
    assert added(case, "Jr.  II", key) == addition
    case.leave()
    assert latest()["members"]["3"]["suffix"] == "Jr. II"
    assert not ProposedChange.objects.filter(field="suffix").exists()


@pytest.mark.parametrize("name", [PREFIX, ADDRESS], ids=["prefix", "address"])
def test_an_edit_that_is_a_known_value_once_tidied(response_service, name):
    """The Family's answer: no Reviewer's value, a plain Accept. The Reviewer's own:
    it stays. ParishSoft's: stored, and the row says there is nothing to type."""
    case = Case(response_service, name[0], name[2], name[1], name[3])
    begin(response_service, case)
    change = case.answer(name[3])

    def edit(value):
        decide(case.harness, case.staff, [fresh(change)], "edit", value=value)
        now = fresh(change)
        decide(case.harness, case.staff, [now], "back_to_review")
        return now.decision, now.admin_value_set, now.admin_value

    family = with_spaces(name[3]) if name is ADDRESS else f" {name[3]} "
    assert edit(family) == ("approved", False, None)
    assert not case.row(change)["already_held"]
    held = with_spaces(name[2])
    assert edit(held) == ("approved", True, name[2])
    assert edit(held) == ("approved", True, name[2])
    assert case.row(change)["already_held"]


@pytest.mark.parametrize("name", [PREFIX, ADDRESS], ids=["prefix", "address"])
def test_an_edit_of_an_earlier_answer_with_two_spaces(response_service, earlier, name):
    """Saved as the dialog drew it, it is a plain Accept. Typed with one space it
    is a Reviewer's value, which cures a right entry called wrong."""
    case = Case(response_service, *name)
    begin(response_service, case)
    typed = with_spaces(case.new)
    change = earlier(lambda: case.answer(typed))
    decide(case.harness, case.staff, [change], "edit", value=typed)
    now = fresh(change)
    assert (now.decision, now.admin_value_set) == ("approved", False)
    assert now.submitted_value == typed
    decide(case.harness, case.staff, [now], "back_to_review")
    decide(case.harness, case.staff, [fresh(change)], "edit", value=case.new)
    now = fresh(change)
    assert (now.admin_value_set, now.admin_value) == (True, case.new)
    case.enter(now)
    case.refresh(case.new)
    assert checks(proposal=change) == ["confirmed"]


def test_an_edit_sent_again_is_the_first_one(response_service, earlier):
    """A lost answer, sent again after another edit, still gets its own review,
    whether the value was left as drawn or tidied."""
    case = begin(response_service, Case(response_service, *PREFIX))
    change = earlier(lambda: case.answer("Rev.  Dr."))

    def edit(change, value, key):
        (review,) = decide(
            case.harness, case.staff, [change], "edit", value=value, key=key
        )
        return review

    posts = [("Rev.  Dr.", uuid4()), ("Mr.  Dr.", uuid4()), ("Prof.", uuid4())]
    first = []
    for value, key in posts:
        change = fresh(change)
        first.append((change, edit(change, value, key)))
        decide(case.harness, case.staff, [fresh(change)], "back_to_review")
    assert [review.admin_value for _, review in first] == [None, "Mr. Dr.", "Prof."]
    for (value, key), (change, review) in zip(posts, first, strict=True):
        assert edit(change, value, key) == review
        with pytest.raises(KeyRebound):
            edit(change, "Sr.", key)


def test_a_new_member(response_service, earlier):
    """Typed with two spaces it is stored with one; an earlier one stays until
    the Family edits that person."""
    case = begin(response_service, Case(response_service, *PREFIX))

    def named(answers):
        (person,) = answers["proposed_members"].values()
        person["first_name"] = "Mary  Ann"
        person["email"] = "mary@example.org\N{ZERO WIDTH SPACE}"

    def person():
        return ProposedChange.objects.get(
            entity_kind="proposed_member", execution="pending"
        )

    device = Device.open(case.harness)
    add_person(device.form, device.answers)
    named(device.answers)
    device.submit()
    first = person()
    assert first.submitted_value["first_name"] == "Mary Ann"
    assert first.submitted_value["email"] == "mary@example.org"
    earlier(lambda: again(case.harness, named))
    old = person()
    assert old.submitted_value["first_name"] == "Mary  Ann"
    again(case.harness)
    again(case.harness, nicknamed)
    assert person() == old and person().version == old.version

    def edited(answers):
        (one,) = answers["proposed_members"].values()
        one["nickname"] = "May"

    again(case.harness, edited)
    assert person() != old
    assert person().submitted_value["first_name"] == "Mary Ann"


def test_a_form_that_is_out_of_date(live_response_service):
    """A refresh came while it was open. ParishSoft's newer value keeps its two
    spaces where the page left the field alone; what was typed has one, and a
    straight apostrophe (#4391)."""
    harness = live_response_service
    device = Device.open(harness)
    data = ministry_source()
    data.members[3].update(middleName="Mary  Ann", birthdate=date(1961, 1, 1))
    case = Case(harness, *PREFIX)
    case.finish(prepare(data))
    device.answers["members"]["3"]["nickname"] = "Al  O\N{RIGHT SINGLE QUOTATION MARK}B"
    device.answers["family"]["home_address"] = with_spaces(ADDRESS[2])
    row, _ = device.submit()
    member = row.answers["members"]["3"]
    assert (member["middle_name"], member["nickname"]) == ("Mary  Ann", "Al O'B")
    assert row.answers["family"]["home_address"] == ADDRESS[2]
    assert set(ProposedChange.objects.values_list("field", flat=True)) == {
        "nickname",
        "home_address",
    }


# --- A curly apostrophe (#4391) ------------------------------------------------

NAME = ("prefix", "Mr.", "D'Arcy", "O'Neil")
LANE = (
    "home_address",
    address(line1="1 Elm St", **HOME),
    address(line1="2 St. Mary's Lane", **HOME),
    address(line1="3 King's Road", **HOME),
)
both = pytest.mark.parametrize("name", [NAME, LANE], ids=["prefix", "address"])


def curly(value, sign="\N{RIGHT SINGLE QUOTATION MARK}"):
    """``value`` as a phone types it."""
    if isinstance(value, dict):
        return value | {"line1": value["line1"].replace("'", sign)}
    return value.replace("'", sign)


def given(case):
    """What the newest response holds for the case's field."""
    answers = latest()
    return (answers["members"]["3"] if case.member else answers["family"])[case.field]


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
@both
def test_a_curly_apostrophe_typed_straight_is_confirmed(response_service, name, live):
    """Submitted twice it is one change, also once the form draws it straight."""
    case = Case(response_service, *name)
    begin(response_service, case, live=live)
    change = case.answer(curly(case.new))
    assert change.submitted_value == case.new
    assert case.answer(curly(case.new)) == change
    case.leave()
    assert case.changes() == [change]
    case.enter(change)
    case.refresh(case.new)
    assert checks(proposal=change) == ["confirmed"]
    case.answer(curly(case.new))
    assert case.changes() == [change]


@both
def test_only_the_sign_differs_from_parishsoft(response_service, name):
    """There is nothing to type, so it is no change."""
    case = Case(response_service, name[0], name[2], None, None)
    begin(response_service, case)
    again(case.harness, case.answering(curly(case.old)))
    assert case.changes() == []
    assert given(case) == case.old


@both
def test_parishsofts_own_curly_apostrophe(response_service, name):
    """Left as drawn, or typed the same, it is no change, alone or beside another
    edit. A straight one typed over it is a change, which Staff can enter."""
    case = Case(response_service, name[0], curly(name[2]), None, None)
    begin(response_service, case)
    case.leave()
    again(case.harness, nicknamed)
    again(case.harness, case.answering(case.old))
    assert [row.field for row in ProposedChange.objects.all()] == ["nickname"]
    assert given(case) == case.old
    change = case.answer(name[2])
    assert change.submitted_value == name[2]
    case.enter(change)
    case.refresh(name[2])
    assert checks(proposal=change) == ["confirmed"]


def test_another_part_of_an_address_that_parishsoft_writes_curly(response_service):
    """Staff type the new city alone: the street there looks right as it is."""
    case = Case(response_service, "home_address", curly(LANE[2]), None, None)
    begin(response_service, case)
    moved = case.old | {"city": "O\N{RIGHT SINGLE QUOTATION MARK}Fallon"}
    change = case.answer(moved)
    entered = case.old | {"city": "O'Fallon"}
    assert change.submitted_value == entered
    case.enter(change)
    case.refresh(entered)
    assert checks(proposal=change) == ["confirmed"]


@both
def test_an_earlier_answer_with_a_curly_apostrophe_stays(
    response_service, earlier, name
):
    """Left as drawn, the change keeps its value, version and decision."""
    case = Case(response_service, *name)
    begin(response_service, case)
    change = earlier(lambda: case.answer(curly(case.new)))
    decide(case.harness, case.staff, [change], "accept")
    accepted = fresh(change)
    case.leave()
    again(case.harness, nicknamed)
    assert case.changes() == [change]
    now = fresh(change)
    assert (now.submitted_value, now.version, now.decision) == (
        curly(case.new),
        accepted.version,
        "approved",
    )
    # Staff's Edit to the straight one cures it.
    decide(case.harness, case.staff, [now], "back_to_review")
    decide(case.harness, case.staff, [fresh(change)], "edit", value=case.new)
    case.enter(fresh(change))
    case.refresh(case.new)
    assert checks(proposal=change) == ["confirmed"]


@both
def test_a_curly_apostrophe_in_an_edit(response_service, name):
    """Straight as well, and one that is then the Family's answer is a plain
    Accept. The same post again is the first one."""
    case = Case(response_service, *name)
    begin(response_service, case)
    change, key = case.answer(case.third), uuid4()
    posts = [
        decide(
            case.harness, case.staff, [change], "edit", value=curly(case.new), key=key
        )
        for _ in range(2)
    ]
    assert posts[0] == posts[1]
    assert fresh(change).admin_value == case.new
    decide(case.harness, case.staff, [fresh(change)], "back_to_review")
    decide(case.harness, case.staff, [fresh(change)], "edit", value=curly(case.third))
    now = fresh(change)
    assert (now.decision, now.admin_value_set) == ("approved", False)


@both
def test_an_edit_can_keep_parishsofts_curly_apostrophe(response_service, name):
    """The help's steps for a value that ParishSoft spells its own way: undo the
    mark and the decision, and Edit the change to what ParishSoft has."""
    case = Case(response_service, *name)
    begin(response_service, case)
    change = case.answer(case.new)
    case.enter(change)
    case.refresh(curly(case.new))
    assert "confirmed" not in checks(proposal=change)
    for _ in range(2):
        decide(case.harness, case.staff, [fresh(change)], "back_to_review", note="Undo")
    decide(case.harness, case.staff, [fresh(change)], "edit", value=curly(case.new))
    assert fresh(change).admin_value == curly(case.new)
    case.enter(change)
    case.refresh(curly(case.new))
    assert checks(proposal=change)[-1] == "confirmed"


# --- What nobody sees in an email address (#4365) ------------------------------

HIDDEN = "\N{ZERO WIDTH SPACE}"
CLEAN = "new@example.org"
COPIED = [f"{HIDDEN}{CLEAN}", f"new@exam{HIDDEN}ple.org", f"{CLEAN}{HIDDEN}"]


@pytest.fixture
def email(response_service, monkeypatch):
    """Begin with ParishSoft's address for Member 3, the one given."""
    monkeypatch.setitem(taken_back.MEMBER_FIELDS, "email", "emailAddress")

    def start(old="old@example.org"):
        return begin(response_service, Case(response_service, "email", old, None, None))

    return start


@pytest.mark.parametrize("copied", COPIED, ids=ascii)
def test_an_answer_with_a_hidden_character_is_stored_clean(email, copied):
    """The change and the answer both. The same paste again, before or after
    ParishSoft has the address, is no other change."""
    case = email()
    change = case.answer(copied)
    assert change.submitted_value == CLEAN
    assert latest()["members"]["3"]["email"] == CLEAN
    assert case.answer(copied) == change
    decide(case.harness, case.staff, [change], "accept")
    case.refresh(CLEAN)
    case.leave()
    assert case.changes() == [change]
    # Pasted over the address that ParishSoft has now, it is no change.
    case.answer(copied)
    assert case.changes() == [change]


@pytest.mark.parametrize("copied", COPIED, ids=ascii)
def test_an_edit_with_a_hidden_character_is_stored_clean(email, copied):
    """And one that is then the Family's own answer is a plain Accept."""
    case = email()
    change = case.answer("other@example.org")
    decide(case.harness, case.staff, [change], "edit", value=copied)
    now = fresh(change)
    assert (now.decision, now.admin_value_set, now.admin_value) == (
        "approved",
        True,
        CLEAN,
    )
    decide(case.harness, case.staff, [now], "back_to_review")
    same = f"other@example.org{HIDDEN}"
    decide(case.harness, case.staff, [fresh(change)], "edit", value=same)
    now = fresh(change)
    assert (now.decision, now.admin_value_set) == ("approved", False)


def test_parishsofts_own_hidden_character_is_no_change(email):
    """Left as drawn, alone or beside an edit of the same card."""
    held = f"old@example.org{HIDDEN}"
    case = email(held)
    assert case.leave()["value"] == held
    again(case.harness, nicknamed)
    assert case.changes() == []
    assert latest()["members"]["3"]["email"] == held
    assert case.answer("old@example.org").submitted_value == "old@example.org"


def test_an_earlier_answer_with_a_hidden_character_is_cleaned(email, monkeypatch):
    """Stored before this rule and left as drawn, it is replaced by the clean one
    at the Family's next Submit. Until then it stays as it was stored."""
    case = email()
    with monkeypatch.context() as before:
        before.setattr(member_census, "without_invisible", lambda value: value)
        first = case.answer(COPIED[-1])
    assert first.submitted_value == COPIED[-1]
    case.leave()
    first, second = case.changes()
    assert second.submitted_value == CLEAN
    assert first.superseded_by_id == second.pk
    case.leave()
    assert case.changes() == [first, second]


# --- A telephone number, as the form sends it (#4448) --------------------------

SHOWN = "+1 (502) 555-0122"


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
def test_a_phone_reaches_staff_as_the_form_shows_it(
    response_service, monkeypatch, live
):
    """In the stored answer, on Staff's list and on the next visit. Sent again,
    also in another spelling, it is the change already made, and the refresh
    confirms it in ParishSoft's spelling."""
    monkeypatch.setitem(taken_back.MEMBER_FIELDS, "mobile_phone", "mobilePhone")
    case = Case(response_service, "mobile_phone", "502-555-0100", SHOWN, None)
    begin(response_service, case, live=live)
    change = case.answer(SHOWN)
    stored = {"display": SHOWN, "normalized": "+15025550122"}
    assert change.submitted_value == stored
    assert latest()["members"]["3"]["mobile_phone"] == stored
    assert case.row(change)["family_answer"] == SHOWN
    assert case.leave()["value"] == SHOWN
    for spelling in (SHOWN, "5025550122"):
        assert case.answer(spelling) == change
        assert case.changes() == [change]
    case.enter(change)
    case.refresh("502.555.0122")
    assert checks(proposal=change) == ["confirmed"]
    assert case.row(change)["stage"] == Stage.CONFIRMED


def test_parishsofts_own_spelling_of_a_phone_is_no_change(
    response_service, monkeypatch
):
    """Left as drawn, or sent as the form shows it."""
    monkeypatch.setitem(taken_back.MEMBER_FIELDS, "mobile_phone", "mobilePhone")
    case = Case(response_service, "mobile_phone", "502.555.0122", None, None)
    begin(response_service, case)
    assert case.leave()["value"] == "502.555.0122"
    again(case.harness, case.answering(SHOWN))
    assert case.changes() == []
