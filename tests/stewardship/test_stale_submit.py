"""A stale Submit put onto the current form (``responses.stale``, #3371).

Pure: each case gives the form the page drew, the form there is now, and what the
page sends. ``database/test_stale_submit_postgresql.py`` has the Administrator's cases
over the real form and the database's guards.
"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from parishkit.stewardship.pipeline import Placement, Shown, Stage
from parishkit.stewardship.responses.answers import InvalidAnswers
from parishkit.stewardship.responses.financial import (
    InvalidFinancialAnswers,
    ShareOption,
    validate_financial_answers,
)
from parishkit.stewardship.responses.questions import validate_question_answers
from parishkit.stewardship.responses.reviewed import SubmittedPage, page_entry
from parishkit.stewardship.responses.stale import (
    _name,
    as_sent,
    check_page,
    rebased,
    with_page_values,
)

from .family_pages_cases import choice, tick, written

CHOIR, PANTRY, ALTAR, USHERS = 4, 9, 11, 12
NAMES = {
    CHOIR: "Choir",
    PANTRY: "Food pantry",
    ALTAR: "Altar servers",
    USHERS: "Ushers",
}
ALEX, NEW = "3", "01890000-0000-7000-8000-000000000001"
KEPT_OUT = "so your changes for this person aren't in your response."
GONE = f"Alex Sample is no longer listed in this household, {KEPT_OUT}"
REPORTED = "Another form from your household says that Alex Sample {}, " + KEPT_OUT
DETAILS = (
    "This form no longer asks about your household's details, so your changes to "
    "them aren't in your response."
)
MOVED = {"moved_household": True, "confirmed": True}
DIED = {"deceased_status": True, "death_date": "", "confirmed": True}


def fields(**values):
    """A person's drawn fields."""
    drawn = {"first_name": "Alex", "last_name": "Sample", "mobile_phone": "555-0000"}
    return [{"name": name, "value": value} for name, value in (drawn | values).items()]


def pledge(amount="100.00", frequency="annual", shares=("plate",), cannot=False):
    """A pledge answer."""
    return {
        "annual_pledge": amount,
        "frequency": frequency,
        "shares": dict.fromkeys(shares, ""),
        "cannot_give": cannot,
    }


def form(
    *,
    address="1 Main",
    opt_out=False,
    member=None,
    request=None,
    gone=False,
    added=None,
    join=(),
    leave=(),
    current=(),
    unable=False,
    offered=tuple(NAMES),
    ministries=True,
    given=None,
    ways=("plate", "online"),
    notes_on=(),
    financial=True,
    attend=False,
    more="",
    more_on=True,
    census=True,
    count=1,
    questions=(),
):
    """A ``form_presentation`` of Family 1: Alex, and ``added``, a New Member.

    Without the ``census``, ``gone`` leaves him out of the Ministry page alone: a
    report that he moved or died is open.
    """
    people = [] if gone and census else [ALEX]
    new = {} if added is None else {NEW: added}
    return {
        "household": {
            "fields": [
                {"name": "home_address", "kind": "text", "value": address},
                {"name": "email_opt_out", "kind": "boolean", "value": opt_out},
            ]
        }
        if census
        else None,
        "members": [
            {
                "id": key,
                "request": request,
                "fields": fields(**(member or {})) if census else [],
                "display_name": "Alex Sample",
            }
            for key in people
        ],
        "proposed_members": [
            {"id": key, "fields": fields(first_name="Ann", **values)}
            for key, values in new.items()
        ],
        "ministries": {
            "options": [{"id": duid, "name": NAMES[duid]} for duid in offered],
            "members": {
                key: {
                    "current": list(current),
                    "join": sorted(join),
                    "leave": sorted(leave),
                }
                for key in ([] if gone else people)
            },
            "proposed_members": {key: {"current": [], "join": []} for key in new},
        }
        if ministries
        else None,
        "service": {
            "members": {
                key: {"cannot_serve": unable} for key in ([] if gone else people)
            },
            "proposed_members": {key: {"cannot_serve": False} for key in new},
        }
        if ministries
        else None,
        "financial": {
            "answers": given or pledge(),
            "options": [
                {
                    "id": way,
                    "free_text": way in notes_on,
                    "labels": {
                        "none": f"{way.title()} (nobody)",
                        "one": way.title(),
                        "many": f"{way.title()} (we)",
                    },
                }
                for way in ways
            ],
        }
        if financial
        else None,
        "effective_member_count": count,
        "cannot_attend": attend,
        "additional_enabled": more_on,
        "additional_information": more,
        **({"questions": list(questions)} if questions else {}),
    }


def sent(drawn):
    """What family-v1.js sends for a form left as drawn."""
    ministries = drawn["ministries"]
    requests = {row["id"]: row["request"] for row in drawn["members"]}

    def choices(group, key, entry):
        """One person's choices, with the box's own leaves while it is checked."""
        unable = drawn["service"][group][key]["cannot_serve"]
        result = {"join": [] if unable else list(entry["join"])}
        if group == "members":
            result["leave"] = list(entry["current"] if unable else entry["leave"])
        return result

    def listed(group):
        """The people of a group who have a Ministry page."""
        return {
            key: entry
            for key, entry in (ministries or {}).get(group, {}).items()
            if not requests.get(key)
        }

    result = {
        "family": {
            field["name"]: field["value"]
            for field in (drawn["household"] or {"fields": ()})["fields"]
        },
        "members": {
            row["id"]: row["request"]
            or {field["name"]: field["value"] for field in row["fields"]}
            for row in drawn["members"]
        },
        "proposed_members": {
            row["id"]: {field["name"]: field["value"] for field in row["fields"]}
            for row in drawn["proposed_members"]
        },
        "ministries": {
            group: {
                key: choices(group, key, entry) for key, entry in listed(group).items()
            }
            for group in ("members", "proposed_members")
        }
        if ministries
        else {},
        "service": {
            group: {key: dict(drawn["service"][group][key]) for key in listed(group)}
            for group in ("members", "proposed_members")
        }
        if ministries
        else {},
        "cannot_attend": drawn["cannot_attend"],
        "additional_information": drawn["additional_information"],
    }
    if drawn["financial"]:
        answer = drawn["financial"]["answers"]
        result["financial"] = deepcopy(
            pledge("", "", (), True) if answer["cannot_give"] else answer
        )
    if "questions" in drawn:
        result["questions"] = {
            str(question["id"]): question["answer"]
            for question in drawn["questions"]
            if "answer" in question
        }
    return result


def submit(page, now, edit=None, *, cards=None, entered=(), rosters=None):
    """The page left as drawn but for ``edit``, put onto the form ``now``."""
    answers = sent(page)
    if edit:
        edit(answers)
    check_page(answers, page)
    return rebased(
        answers, page, now, card_answers=cards, entered=entered, rosters=rosters
    )


def into(*path, value):
    """An edit that sets one answer, by its path."""

    def apply(answers):
        """Walk to the answer and replace it."""
        for part in path[:-1]:
            answers = answers[part]
        answers[path[-1]] = value

    return apply


def ticks(*joins, leave=()):
    """An edit that sets Alex's Ministry choices."""
    return into(
        "ministries",
        "members",
        ALEX,
        value={"join": sorted(joins), "leave": sorted(leave)},
    )


def unable(answers):
    """An edit that checks "Cannot participate" for Alex."""
    ticks()(answers)
    into("service", "members", ALEX, "cannot_serve", value=True)(answers)


def alex(result):
    """Alex's Ministry choices, and whether he cannot participate."""
    choices = result.answers["ministries"]["members"][ALEX]
    limit = result.answers["service"]["members"][ALEX]["cannot_serve"]
    return choices["join"], choices["leave"], limit


# --- Records: the newer value, unless this page changed it -------------------

RECORDS = {
    "address": ("address", lambda value: value, ("family", "home_address")),
    "phone": (
        "member",
        lambda value: {"mobile_phone": value},
        ("members", ALEX, "mobile_phone"),
    ),
    "first name": (
        "member",
        lambda value: {"first_name": value},
        ("members", ALEX, "first_name"),
    ),
    "a New Member's last name": (
        "added",
        lambda value: {"last_name": value},
        ("proposed_members", NEW, "last_name"),
    ),
}
PAIRS = pytest.mark.parametrize(
    ("here", "there", "stored"),
    [
        (False, False, "old"),
        (True, False, "here"),
        (False, True, "there"),
        (True, True, "here"),
    ],
    ids=["neither", "here", "there", "both"],
)


@pytest.mark.parametrize("kind", RECORDS)
@PAIRS
def test_a_record_keeps_its_newer_value(kind, here, there, stored):
    """Each field by itself, whoever changed it there."""
    name, wrap, path = RECORDS[kind]
    page = form(**{name: wrap("old")})
    now = form(**{name: wrap("there" if there else "old")})
    result = submit(page, now, into(*path, value="here") if here else None)
    value = result.answers
    for part in path:
        value = value[part]
    assert value == stored
    assert result.notes == ()


def test_two_fields_of_one_person_are_two_records():
    """One device the phone, the other the name: both."""
    for group, key, name in (
        ("members", ALEX, "member"),
        ("proposed_members", NEW, "added"),
    ):
        page = form(**{name: {}})
        now = form(**{name: {"mobile_phone": "555-1111"}})
        result = submit(page, now, into(group, key, "last_name", value="Leigh"))
        assert result.answers[group][key]["mobile_phone"] == "555-1111"
        assert result.answers[group][key]["last_name"] == "Leigh"


# --- Answers: the last page, whole -------------------------------------------


@PAIRS
@pytest.mark.parametrize(
    ("name", "path", "values"),
    [
        ("attend", ("cannot_attend",), (False, True, False)),
        ("more", ("additional_information",), ("old", "here", "there")),
    ],
)
def test_the_pages_own_answer_counts(name, path, values, here, there, stored):
    """Also where the page did not change it: nothing of the other device's."""
    old, mine, theirs = values
    page, now = form(**{name: old}), form(**{name: theirs if there else old})
    result = submit(page, now, into(*path, value=mine) if here else None)
    assert result.answers[path[0]] == (mine if here else old)


def test_the_pledge_is_the_last_pages_whole():
    """The phone raises it to $1,200; the laptop, opened earlier, changes only the
    frequency: $100 monthly."""
    page, now = form(), form(given=pledge("1200.00", "weekly", ("online",)))
    monthly = into("financial", "frequency", value="monthly")
    assert submit(page, now, monthly).answers["financial"] == pledge(
        frequency="monthly"
    )
    assert submit(page, now).answers["financial"] == pledge()


@pytest.mark.parametrize(
    ("mine", "theirs"),
    [
        (pledge("", "", (), True), pledge("1200.00")),
        (pledge("1200.00"), pledge("0.00", "", (), True)),
        (pledge("0", "", ()), pledge("1200.00")),
        (pledge(shares=("online",)), pledge(shares=("plate", "online"))),
    ],
    ids=["cannot here", "cannot there", "zero here", "ways"],
)
def test_every_part_of_the_pledge_follows_the_last_page(mine, theirs):
    """ "Cannot contribute", zero and the ways to give."""
    now = form(given=theirs)
    result = submit(form(), now, into("financial", value=mine))
    assert result.answers["financial"] == mine


def test_the_pledge_is_never_staffs_figure():
    """Staff corrected it while the form was open: the response holds the page's,
    and their decision stays in the review pipeline."""
    now = form(given=pledge("130.00", "monthly"))
    assert submit(form(), now).answers["financial"] == pledge()


# what the page showed, what is drawn now (and what the other device said),
# what the page sends, and what is stored
MINISTRIES = {
    "neither": ((), (), (), ()),
    "here": ((), (), (ALTAR,), (ALTAR,)),
    "there only": ((), (PANTRY,), (), ()),
    "each another": ((), (PANTRY,), (ALTAR,), (ALTAR,)),
    "the same": ((), (PANTRY,), (PANTRY,), (PANTRY,)),
    "taken back there": ((PANTRY,), (), (PANTRY,), (PANTRY,)),
    "taken back here": ((PANTRY,), (PANTRY, ALTAR), (), ()),
}


@pytest.mark.parametrize("case", MINISTRIES)
def test_ministries_are_the_last_pages_whole(case):
    """Each person's, never joined with another device's."""
    shown, there, send, stored = MINISTRIES[case]
    page, now = form(join=shown), form(join=there)
    assert alex(submit(page, now, ticks(*send))) == ([*stored], [], False)


def test_a_stop_asked_elsewhere_is_not_on_the_last_page():
    """The phone stops Choir; the laptop joins the Altar servers."""
    page = form(current=(CHOIR,))
    now = form(current=(CHOIR,), leave=(CHOIR,))
    assert alex(submit(page, now, ticks(ALTAR))) == ([ALTAR], [], False)


def test_cannot_participate_follows_the_last_page():
    """Checked on one device only; the last page's says it."""
    page = form(current=(CHOIR,))
    other = form(current=(CHOIR,), unable=True, leave=(CHOIR,))
    assert alex(submit(page, other, ticks(ALTAR))) == ([ALTAR], [], False)
    assert alex(submit(page, other)) == ([], [], False)
    now = form(current=(CHOIR, USHERS), join=(PANTRY,))

    def check(answers):
        """Check the box: the page stops what it knows of."""
        unable(answers)
        ticks(leave=(CHOIR,))(answers)

    # It stops what the parish has the person in now, and joins nothing.
    assert alex(submit(page, now, check)) == ([], [CHOIR, USHERS], True)


def test_cannot_participate_unchecked_here():
    """Taken back, the leaves it stood for go, whatever joined since."""
    page = form(current=(CHOIR,), unable=True, leave=(CHOIR,))
    now = form(current=(CHOIR, USHERS), unable=True, leave=(CHOIR,))

    def uncheck(answers):
        """Uncheck the box, which brings back no choice."""
        ticks()(answers)
        into("service", "members", ALEX, "cannot_serve", value=False)(answers)

    assert alex(submit(page, now, uncheck)) == ([], [], False)


def test_ministries_are_never_staffs():
    """Staff ignored Food pantry and edited Ushers into Choir: the response holds
    what the page has, and takes back what it unticks."""
    page, now = form(join=(PANTRY, USHERS)), form(join=(CHOIR,))
    assert alex(submit(page, now)) == ([PANTRY, USHERS], [], False)
    assert alex(submit(page, now, ticks(PANTRY))) == ([PANTRY], [], False)
    assert submit(page, now, ticks()).notes == ()


def request(version=2, *, join=PANTRY, parish=False):
    """A Ministry request of Alex's, and the fresh form's bare entry for it."""
    row = SimpleNamespace(
        family_version=version,
        action="join",
        ministry_duid=join,
        parish_added=parish,
        entity_kind="member",
        entity_key=ALEX,
    )
    return row, {"item": "r"}


@pytest.mark.parametrize("stage", [Stage.TO_REVIEW, Stage.IGNORED])
def test_what_the_page_showed_for_a_request(stage):
    """Its own entry, whatever Staff decided since; a request made on another
    device since is the Family's own choice; any other was not on the page."""
    asks = {("member", ALEX): {("join", PANTRY)}}
    page = SubmittedPage({"r": {"item": "r", "shown": "reviewer"}}, 1, asks, ())
    placed = Placement(stage)
    row, entry = request(1)
    assert page_entry(page, row, entry, placed) == page.shown["r"]
    page = page._replace(shown={})
    assert page_entry(page, row, entry, placed) is None
    row, entry = request(2)
    own = {"item": "r", "decision": None, "shown": Shown.FAMILY.value}
    assert page_entry(page, row, entry, placed) == own
    assert page_entry(page, request(2, parish=True)[0], entry, placed) is None
    # Not sent here too: the last page takes it back, unless Staff ignored it.
    other, _ = request(2, join=ALTAR)
    ignored = stage is Stage.IGNORED
    assert page_entry(page, other, entry, placed) == (None if ignored else own)


# --- What can't be answered any more -----------------------------------------


def test_a_ministry_no_longer_offered():
    """What the page asks goes with one line; what the Family had asked before
    stays as its request is, without one."""
    here = (CHOIR, ALTAR, USHERS)
    page = form(current=(CHOIR,), join=(PANTRY,))
    now = form(current=(CHOIR,), offered=here)
    result = submit(page, now)
    assert (alex(result), result.notes) == (([], [], False), ())
    # Taken back, the Family cannot say so here any more.
    assert submit(page, now, ticks(ALTAR)).notes == (
        GONE_BACK.replace("Choir", "Food pantry"),
    )
    page = form(current=(CHOIR,))
    result = submit(page, now, ticks(PANTRY, ALTAR))
    assert alex(result) == ([ALTAR], [], False)
    assert result.notes == (
        "Food pantry is no longer offered, so it isn't in your response.",
    )
    now = form(offered=(PANTRY, ALTAR, USHERS))
    assert submit(page, now, ticks(leave=(CHOIR,))).notes == (STOP,)
    assert submit(page, now).notes == ()


STOP = (
    "Choir is no longer on this form, so your request to stop it isn't in your "
    "response. Please call the parish office."
)
GONE_BACK = (
    "Choir is no longer on this form, so taking back your request about it isn't in "
    "your response. Please call the parish office."
)


def test_cannot_participate_and_a_ministry_no_longer_offered():
    """Checked on this page, the stop it asks for is named. Left checked, it asks
    for nothing new, and it never names a join."""

    def check(answers):
        """Check the box: the page stops what it knows of."""
        unable(answers)
        ticks(leave=(CHOIR,))(answers)

    now = form(offered=(ALTAR, USHERS))
    result = submit(form(current=(CHOIR,), join=(PANTRY,)), now, check)
    assert (alex(result), result.notes) == (([], [], True), (STOP,))
    left = form(current=(CHOIR,), unable=True)
    assert submit(left, form(offered=(ALTAR,), unable=True)).notes == ()


def test_one_line_for_one_ministry():
    """However many people chose it."""

    def both(answers):
        """Alex and Ann join the same Ministry."""
        ticks(PANTRY)(answers)
        into("ministries", "proposed_members", NEW, "join", value=[PANTRY])(answers)

    result = submit(form(added={}), form(added={}, offered=(ALTAR,)), both)
    assert result.notes == (
        "Food pantry is no longer offered, so it isn't in your response.",
    )


def test_a_choice_the_parish_has_already_made():
    """Staff entered the join or the stop: nothing is left to ask, nor to say."""
    now = form(current=(PANTRY,))
    for page, edit in (
        (form(join=(PANTRY,)), None),
        (form(), ticks(PANTRY)),
        (form(current=(PANTRY, CHOIR)), ticks(leave=(CHOIR,))),
    ):
        result = submit(page, now, edit)
        assert alex(result) == ([], [], False)
        assert result.notes == ()


CALL = " Please call the parish office."
OUT = "Choir is no longer one of Alex Sample's ministries on this form, so "
IN = "The parish already lists Alex Sample in Food pantry, so "
BACK = "taking back your request about it isn't in your response." + CALL
SET_STOP = OUT + "your request to stop it isn't in your response." + CALL


def uncheck(answers):
    """An edit that unchecks "Cannot participate", which brings back no choice."""
    ticks()(answers)
    into("service", "members", ALEX, "cannot_serve", value=False)(answers)


def check_choir(answers):
    """An edit that checks "Cannot participate" while the page has Alex in Choir."""
    unable(answers)
    ticks(leave=(CHOIR,))(answers)


# The setting of which roles count took Alex out of Choir, or put him in Food
# pantry: what the page drew, what the Family did, and what it is told.
SET_CASES = {
    "a stop": ({}, ticks(leave=(CHOIR,)), (SET_STOP,)),
    "a stop asked before": ({"leave": (CHOIR,)}, None, ()),
    "a stop taken back": ({"leave": (CHOIR,)}, ticks(), (OUT + BACK,)),
    "cannot participate": ({}, check_choir, (SET_STOP,)),
    "cannot participate before": ({"unable": True}, None, ()),
    "cannot participate taken back": (
        {"unable": True, "leave": (CHOIR,)},
        uncheck,
        (OUT + BACK,),
    ),
    "a join": (
        {},
        ticks(PANTRY),
        (IN + "your request to join it isn't in your response." + CALL,),
    ),
    "a join asked before": ({"join": (PANTRY,)}, None, ()),
    "a join hidden by cannot participate": (
        {"unable": True, "join": (PANTRY,)},
        uncheck,
        (),
    ),
    "a join taken back": ({"join": (PANTRY,)}, ticks(), (IN + BACK,)),
    "another Ministry": ({}, ticks(ALTAR), ()),
    "nothing": ({}, None, ()),
}


@pytest.mark.parametrize("case", SET_CASES)
def test_a_choice_that_only_the_setting_of_roles_settled(case):
    """ParishSoft lists Alex as before, so a new choice left out is named, and so is
    a request taken back (#3771). The same change made in ParishSoft leaves nothing
    to say."""
    drawn, edit, notes = SET_CASES[case]
    page = form(current=(CHOIR,), **drawn)
    now = form(current=(PANTRY,), unable=drawn.get("unable", False))
    result = submit(page, now, edit, rosters={ALEX: (CHOIR,)})
    assert result.notes == notes
    # The answers are the same either way: only what the Family is told differs.
    for rosters in (None, {ALEX: (PANTRY,)}):
        quiet = submit(page, now, edit, rosters=rosters)
        assert (quiet.answers, quiet.notes) == (result.answers, ())


def test_a_ministry_both_changes_touch():
    """Taken out of Choir by ParishSoft and out of Ushers by the setting: only the
    stop of Ushers is named."""
    page = form(current=(CHOIR, USHERS))
    stops = ticks(leave=(CHOIR, USHERS))
    result = submit(page, form(), stops, rosters={ALEX: (USHERS,)})
    assert result.notes == (SET_STOP.replace("Choir", "Ushers"),)


def test_a_join_that_still_stands_is_not_named():
    """ParishSoft lists Alex in Food pantry since, with a role that the setting no
    longer counts: the join is stored."""
    result = submit(form(), form(), ticks(PANTRY), rosters={ALEX: (PANTRY,)})
    assert (alex(result), result.notes) == (([PANTRY], [], False), ())


def test_the_setting_beside_a_new_member():
    """A New Member is in no Ministry, so their join is stored beside the line for
    the Member; without a name, the line says "this person"."""

    def both(answers):
        """Alex stops Choir, and Ann joins it."""
        ticks(leave=(CHOIR,))(answers)
        into("ministries", "proposed_members", NEW, "join", value=[CHOIR])(answers)

    page = form(added={}, current=(CHOIR,))
    result = submit(page, form(added={}), both, rosters={ALEX: (CHOIR,)})
    assert result.answers["ministries"]["proposed_members"][NEW]["join"] == [CHOIR]
    assert result.notes == (SET_STOP,)
    page = form(current=(CHOIR,), census=False)
    page["members"][0]["display_name"] = ""
    now = form(census=False)
    result = submit(page, now, ticks(leave=(CHOIR,)), rosters={ALEX: (CHOIR,)})
    assert result.notes == (SET_STOP.replace("Alex Sample", "this person"),)


def test_the_ministry_question_gone():
    """Testing turned it off: one line, if the page had an answer."""
    now = form(ministries=False)
    assert submit(form(), now).notes == ()
    result = submit(form(), now, ticks(PANTRY))
    assert (result.answers["ministries"], result.answers["service"]) == ({}, {})
    line = (
        "This form no longer asks about ministries, so your ministry choices aren't "
        "in your response.",
    )
    assert result.notes == line
    assert submit(form(), now, unable).notes == line


def test_the_pledge_and_the_ways_to_give_gone():
    """Testing turned pledges off, took a way to give away, or its note."""
    result = submit(form(), form(financial=False))
    assert "financial" not in result.answers
    line = (
        "This form no longer asks about a pledge, so your answer about it isn't in "
        "your response.",
    )
    assert result.notes == line
    cannot = into("financial", value=pledge("", "", (), True))
    assert submit(form(), form(financial=False), cannot).notes == line
    blank = form(given=pledge("", "", ()))
    assert submit(blank, form(financial=False)).notes == ()
    assert submit(form(financial=False), form(financial=False)).notes == ()
    both = into("financial", "shares", value={"plate": "", "online": ""})
    result = submit(form(), form(ways=("plate",)), both)
    assert result.answers["financial"]["shares"] == {"plate": ""}
    assert result.notes == (
        "“Online” is no longer offered, so it isn't in your response.",
    )
    noted = into("financial", "shares", value={"plate": "From my bank"})
    result = submit(form(notes_on=("plate",)), form(), noted)
    assert result.answers["financial"]["shares"] == {"plate": ""}
    kept = submit(form(notes_on=("plate",)), form(notes_on=("plate",)), noted)
    assert kept.answers["financial"]["shares"] == {"plate": "From my bank"}
    assert kept.notes == ()
    assert result.notes == (
        "“Plate” no longer takes a note, so yours isn't in your response.",
    )
    # The way to give is named as the page named it.
    for count, label in ((0, "Online (nobody)"), (2, "Online (we)")):
        result = submit(form(count=count), form(ways=("plate",)), both)
        assert result.notes[0].startswith(f"“{label}”")


def refused(page, now, edit=None):
    """The errors of the pledge put onto ``now``, each with whether the page can
    show it at its own field; none when it is accepted."""
    answers = sent(page)
    if edit:
        edit(answers)
    result = submit(page, now, edit).answers
    options = tuple(
        ShareOption(way["id"], way["labels"]["one"], way["free_text"])
        for way in now["financial"]["options"]
    )
    try:
        validate_financial_answers(result["financial"], options)
    except InvalidFinancialAnswers as error:
        return {path: as_sent(path, answers, result, page) for path in error.fields}
    return {}


def test_a_way_to_give_that_now_needs_a_note():
    """A page without a field for the note is never refused for it (#3501): that
    way is left out and named. A page that had the field must fill it in."""
    both = into("financial", "shares", value={"plate": "", "online": ""})
    needs = form(notes_on=("online",))
    result = submit(form(), needs, both)
    assert result.answers["financial"] == pledge()
    assert result.notes == (
        "“Online” now needs a note, so it isn't in your response. To add it, open "
        "the form again.",
    )
    # Renamed in the same change: it is named as the page named it.
    renamed = deepcopy(needs)
    renamed["financial"]["options"][1]["labels"]["one"] = "Through the website"
    assert submit(form(), renamed, both).notes == result.notes
    assert refused(form(), needs, both) == {}
    # With no other way, the Family must choose again, on the current form.
    online = into("financial", "shares", value={"online": ""})
    assert refused(form(), needs, online) == {"financial.shares": False}
    # One the Family did not choose changes nothing.
    assert submit(form(), needs).notes == ()
    # Opened after the change: out of date for another reason only.
    moved = form(notes_on=("online",), address="2 Oak")
    assert submit(needs, moved, both).notes == ()
    assert refused(needs, moved, both) == {"financial.shares.online": True}
    noted = into("financial", "shares", value={"online": "From my bank"})
    assert refused(needs, moved, noted) == {}


def test_the_first_way_to_give_added():
    """A page that offered no way to give is never refused for choosing none
    (#3503): the Family gets the current form. One that offered some is."""
    none = form(ways=(), given=pledge(shares=()))
    assert refused(none, form()) == {"financial.shares": False}
    # Nor beside an error of the page's own (the PostgreSQL test has the reply).
    blank = into("financial", "frequency", value="")
    assert refused(none, form(), blank) == {
        "financial.frequency": True,
        "financial.shares": False,
    }
    # No pledge needs no way to give.
    for answer in (pledge("0.00", "", ()), pledge("", "", (), True)):
        assert refused(none, form(), into("financial", value=answer)) == {}
    # Nor does any pledge while there are still none.
    assert refused(none, form(ways=(), address="2 Oak")) == {}
    # Opened after the change: out of date for another reason only.
    unchosen = into("financial", "shares", value={})
    moved = form(address="2 Oak")
    assert refused(form(), moved, unchosen) == {"financial.shares": True}
    assert refused(form(), moved) == {}


CENSUS_OFF = {
    "nothing": (None, ()),
    "the address": (into("family", "home_address", value="2 Oak"), (DETAILS,)),
    "a name": (into("members", ALEX, "first_name", value="Al"), (DETAILS,)),
    "a report": (
        lambda answers: (
            into("members", ALEX, value=DIED)(answers),
            answers["ministries"]["members"].pop(ALEX),
        ),
        (DETAILS,),
    ),
    "a New Member": (
        lambda answers: (
            into("proposed_members", NEW, value={"first_name": "Ann"})(answers),
            into("ministries", "proposed_members", NEW, value={"join": []})(answers),
        ),
        (DETAILS,),
    ),
    "a Ministry": (ticks(PANTRY), ()),
}


@pytest.mark.parametrize("case", CENSUS_OFF)
def test_the_census_gone(case):
    """Testing turned it off: one line for whatever the page changed, and the
    Ministries are still asked about."""
    edit, notes = CENSUS_OFF[case]
    result = submit(form(), form(census=False), edit)
    assert result.answers["family"] == result.answers["proposed_members"] == {}
    assert result.answers["members"] == {ALEX: {}}
    assert list(result.answers["ministries"]["members"]) == [ALEX]
    assert alex(result)[0] == ([PANTRY] if case == "a Ministry" else [])
    assert result.notes == notes


def test_a_new_member_removed_there_whose_ministry_changed_here():
    """The Ministry alone is enough to keep the person."""
    joins = into("ministries", "proposed_members", NEW, "join", value=[PANTRY])
    result = submit(form(added={}), form(), joins)
    assert list(result.answers["proposed_members"]) == [NEW]
    assert result.answers["ministries"]["proposed_members"][NEW]["join"] == [PANTRY]


def test_the_same_new_member_from_two_forms():
    """The current form has one under the id this page made: the page's counts."""
    page = form()
    answers = sent(page)
    answers["proposed_members"][NEW] = {"first_name": "Mine"}
    answers["ministries"]["proposed_members"][NEW] = {"join": []}
    check_page(answers, page)
    result = rebased(answers, page, form(added={}))
    assert result.answers["proposed_members"] == {NEW: {"first_name": "Mine"}}


def test_a_note_taken_off_the_form():
    """Named when there is one, and another device's is nobody's loss here."""
    off = form(more_on=False)
    line = (
        "This form no longer takes additional information, so your note isn't in "
        "your response.",
    )
    note = into("additional_information", value="Please call")
    assert submit(form(), off, note).notes == line
    assert submit(form(), off).notes == ()
    assert submit(off, off).notes == ()


def test_cannot_participate_left_checked_is_no_change():
    """Its stops are more than the form drew; the person is reported elsewhere."""

    def stops(answers):
        """What a page with the box checked sends."""
        ticks(leave=(CHOIR,))(answers)

    page = form(current=(CHOIR,), unable=True)
    assert submit(page, form(current=(CHOIR,), request=DIED), stops).notes == ()


def test_cannot_participate_unchecked():
    """The stops and joins the page now asks for are its own, each named once."""

    def uncheck(answers):
        """Clear the box and ask for other things, two no longer offered."""
        into("service", "members", ALEX, "cannot_serve", value=False)(answers)
        ticks(USHERS, PANTRY, ALTAR, leave=(CHOIR,))(answers)

    page = form(current=(CHOIR,), unable=True)
    result = submit(page, form(current=(CHOIR,), offered=(ALTAR,)), uncheck)
    assert result.notes == (
        "Food pantry is no longer offered, so it isn't in your response.",
        "Ushers is no longer offered, so it isn't in your response.",
        STOP,
    )


# "Cannot participate" was checked before, and the Family unchecks it: what the page
# drew under it, the Ministries still offered, and what the Family is told.
UNCHECK_CASES = {
    "its stop": ({"leave": (CHOIR,)}, (ALTAR, USHERS), (GONE_BACK,)),
    "its stop, still offered": ({"leave": (CHOIR,)}, tuple(NAMES), ()),
    "one of its two stops": (
        {"leave": (CHOIR, USHERS), "current": (CHOIR, USHERS)},
        (ALTAR, USHERS),
        (GONE_BACK,),
    ),
    # Put in Choir since the Family checked the box: nobody has a request about it.
    "no request yet": ({}, (ALTAR, USHERS), ()),
    # The parish's join under a checked box: the page hides it.
    "a hidden join": ({"join": (PANTRY,)}, (ALTAR, CHOIR), ()),
}


@pytest.mark.parametrize("case", UNCHECK_CASES)
def test_cannot_participate_unchecked_and_a_ministry_gone(case):
    """The stop asked for before stays with Staff, so the Family is told (#3777).
    Left checked, it says the same as before."""
    drawn, offered, notes = UNCHECK_CASES[case]
    drawn = {"current": (CHOIR,)} | drawn
    roster = [duid for duid in drawn["current"] if duid in offered]
    page = form(unable=True, **drawn)
    now = form(current=roster, offered=offered, unable=True)
    result = submit(page, now, uncheck)
    assert (alex(result), result.notes) == (([], [], False), notes)
    result = submit(page, now)
    assert (alex(result), result.notes) == (([], roster, True), ())


def test_one_line_for_one_stop_taken_back():
    """Two Members uncheck it: the line names the Ministry, so it is said once."""

    def both(entry, offered):
        """That form with a second Member beside Alex, answered as Alex is."""
        drawn = form(offered=offered, unable=True, **entry)
        drawn["members"].append(drawn["members"][0] | {"id": "77"})
        for part in ("ministries", "service"):
            drawn[part]["members"]["77"] = drawn[part]["members"][ALEX]
        return drawn

    def clear(answers):
        """Uncheck both."""
        for key in (ALEX, "77"):
            answers["ministries"]["members"][key] = {"join": [], "leave": []}
            answers["service"]["members"][key] = {"cannot_serve": False}

    page = both({"current": (CHOIR,), "leave": (CHOIR,)}, tuple(NAMES))
    assert submit(page, both({}, (ALTAR,)), clear).notes == (GONE_BACK,)


def test_a_page_without_a_service_section():
    """One opened before that question has no answer to it: can participate."""
    page = form(current=(CHOIR,))
    for service in ({}, None):
        answers = sent(page) | {"service": service}
        check_page(answers, page)
        assert alex(rebased(answers, page, page)) == ([], [], False)


def test_several_requests_taken_back():
    """A line for each, in the order of the Ministries' numbers."""
    page = form(join=(PANTRY, ALTAR, USHERS))
    notes = submit(page, form(offered=(CHOIR,)), ticks()).notes
    names = [note.split(" is no longer")[0] for note in notes]
    assert names == ["Food pantry", "Altar servers", "Ushers"]


def test_every_ministry_chosen():
    """All that the form offers is a possible answer."""
    every = [option["id"] for option in form()["ministries"]["options"]]
    assert sorted(alex(submit(form(), form(), ticks(*every)))[0]) == sorted(every)


def test_a_person_without_a_name():
    """ParishSoft can have none: the line still reads."""
    page = form(member={"first_name": "", "last_name": ""})
    page["members"][0]["display_name"] = ""
    edit = into("members", ALEX, "nickname", value="Al")
    (line,) = submit(page, form(gone=True), edit).notes
    assert line.startswith("This person is no longer listed in this household")


def test_ways_to_give_no_page_sent():
    """An unknown way is left to the validation, and a note still taken is kept."""
    shares = {"nothing": "x", "online": ""}
    result = submit(form(), form(), into("financial", "shares", value=shares))
    assert (result.answers["financial"]["shares"], result.notes) == (shares, ())


@pytest.mark.parametrize("answers", [{"other": {"3": "ok"}}, {"members": 3}, "x"])
def test_card_answers_no_page_sends(answers):
    """Left as they are, for the validation."""
    assert submit(form(), form(), cards=answers).card_answers == answers


def test_the_census_gone_with_a_new_member():
    """One the page showed goes without a line, unless it changed or removed them."""
    page, now = form(added={}), form(census=False)

    def remove(answers):
        """Take the person off, with their Ministry answers."""
        for part in (answers, answers["ministries"], answers["service"]):
            del part["proposed_members"][NEW]

    assert submit(page, now).notes == ()
    joins = into("ministries", "proposed_members", NEW, "join", value=[PANTRY])
    assert submit(page, now, joins).notes == ()
    for edit in (into("proposed_members", NEW, "first_name", value="Anna"), remove):
        assert submit(page, now, edit, entered={NEW}).notes == (DETAILS,)


def test_the_census_turned_on():
    """The page had no details: they are the current form's."""
    result = submit(form(census=False), form(member={"first_name": "Al"}))
    assert result.answers["family"]["home_address"] == "1 Main"
    assert result.answers["members"][ALEX]["first_name"] == "Al"
    assert result.notes == ()


@pytest.mark.parametrize("edited", [False, True])
def test_a_form_without_the_census_that_leaves_a_member_out(edited):
    """A report that he moved or died is open again: his Ministries are not asked."""
    page, now = form(census=False), form(census=False, gone=True)
    result = submit(page, now, ticks(PANTRY) if edited else None)
    assert result.answers["ministries"]["members"] == {}
    line = REPORTED.format("has moved or passed away")
    assert result.notes == ((line,) if edited else ())


def test_questions_the_page_did_not_have():
    """Testing turned them on: they start as the current form does."""
    page = form(ministries=False, financial=False, more_on=False)
    now = form(join=(PANTRY,), more="From the phone")
    result = submit(page, now)
    assert alex(result) == ([PANTRY], [], False)
    assert result.answers["financial"] == pledge()
    assert result.answers["additional_information"] == "From the phone"
    result = submit(form(more="Mine"), form(more_on=False))
    assert result.answers["additional_information"] == ""
    assert len(result.notes) == 1 and "your note" in result.notes[0]


# --- People ------------------------------------------------------------------

EDITS = {
    "untouched": (None, ()),
    "a field": (into("members", ALEX, "mobile_phone", value="555-1111"), (GONE,)),
    "a Ministry": (ticks(PANTRY), (GONE,)),
    "cannot participate": (unable, (GONE,)),
}


@pytest.mark.parametrize("edit", EDITS)
def test_a_member_gone_from_the_household(edit):
    """They go; changes the Family made for them are named in one line."""
    change, notes = EDITS[edit]
    result = submit(form(), form(gone=True), change)
    assert result.answers["members"] == {}
    assert result.answers["ministries"]["members"] == {}
    assert result.answers["service"]["members"] == {}
    assert result.notes == notes


@pytest.mark.parametrize("report", [MOVED, DIED], ids=["moved", "deceased"])
@pytest.mark.parametrize("edit", EDITS)
def test_a_member_reported_on_another_device(report, edit):
    """The report stands, as this page left that question alone."""
    change, notes = EDITS[edit]
    said = "has moved away" if report is MOVED else "has passed away"
    notes = (REPORTED.format(said),) if notes else ()
    now = form(request=report)
    result = submit(form(), now, change)
    assert result.answers["members"] == {ALEX: report}
    assert result.answers["ministries"]["members"] == {}
    assert result.notes == notes


def test_the_pages_own_report_counts():
    """Over another device's report, its taking one back, or its edits."""
    reports = into("members", ALEX, value=DIED)

    def report(answers):
        """Report the death, which takes the Ministry answers away."""
        reports(answers)
        del answers["ministries"]["members"][ALEX], answers["service"]["members"][ALEX]

    for now in (form(request=MOVED), form(member={"first_name": "Al"})):
        result = submit(form(), now, report)
        assert result.answers["members"] == {ALEX: DIED}
        assert result.notes == ()


def test_a_report_of_a_member_gone_meanwhile():
    """This page says they died; ParishSoft stopped listing them: named."""

    def report(answers):
        """Report the death, which takes the Ministry answers away."""
        into("members", ALEX, value=DIED)(answers)
        del answers["ministries"]["members"][ALEX], answers["service"]["members"][ALEX]

    assert submit(form(), form(gone=True), report).notes == (GONE,)
    # One the page only showed is nothing it did.
    assert submit(form(request=DIED), form(gone=True)).notes == ()


def test_a_field_the_page_did_not_have():
    """And one the current form has no more."""
    page, now = form(), form(member={"nickname": "Al"})
    page["members"][0]["fields"].append({"name": "title", "value": "Dr."})
    values = submit(page, now).answers["members"][ALEX]
    assert values["nickname"] == "Al" and "title" not in values


def test_an_unknown_birth_date_is_no_question():
    """ParishSoft has none any more, or none for a new Member; one the page gives
    counts."""
    now = form(member={"birth_date": ""})
    for page in (form(member={"birth_date": "1950-01-02"}), form(gone=True)):
        values = submit(page, now).answers["members"][ALEX]
        assert values["birth_date"] == "unknown"
    given = into("members", ALEX, "birth_date", value="1950-01-02")
    values = submit(form(member={"birth_date": ""}), now, given).answers["members"]
    assert values[ALEX]["birth_date"] == "1950-01-02"


def test_a_report_taken_back():
    """On the other device, the person is as it left them; on this page, the
    fields it did not change have their newer value."""
    page = form(request=MOVED)
    now = form(member={"mobile_phone": "555-1111"}, join=(PANTRY,))
    result = submit(page, now)
    assert result.answers["members"][ALEX]["mobile_phone"] == "555-1111"
    assert alex(result) == ([PANTRY], [], False)

    def back(answers):
        """Answer "still here", with another name and a Ministry."""
        answers["members"][ALEX] = {
            field["name"]: field["value"] for field in fields(first_name="Al")
        }
        answers["ministries"]["members"][ALEX] = {"join": [ALTAR], "leave": []}
        answers["service"]["members"][ALEX] = {"cannot_serve": False}

    now = form(request=MOVED, member={"mobile_phone": "555-1111"})
    result = submit(page, now, back)
    assert result.answers["members"][ALEX]["first_name"] == "Al"
    assert result.answers["members"][ALEX]["mobile_phone"] == "555-1111"
    assert alex(result) == ([ALTAR], [], False)


def test_a_member_the_page_did_not_have():
    """New in ParishSoft, or back: as the current form has them."""
    now = form(join=(PANTRY,))
    result = submit(form(gone=True), now)
    assert result.answers["members"][ALEX]["first_name"] == "Alex"
    assert alex(result) == ([PANTRY], [], False)


def test_a_member_the_page_did_not_have_cannot_participate():
    """The current form draws a join (a request the parish added) beside "Cannot
    participate": the answer joins none, as a page sends it, so the Submit is not
    refused for a person it never had (#3371, a random walk's refusal)."""
    now = form(join=(PANTRY,), current=(CHOIR,), unable=True)
    result = submit(form(gone=True), now)
    assert alex(result) == ([], [CHOIR], True)


def test_a_new_member_added_on_either_device():
    """Each device's is kept: the other page never had the person."""
    now = form(added={})
    assert NEW in submit(form(), now).answers["proposed_members"]

    def add(answers):
        """Add a person who joins a Ministry."""
        answers["proposed_members"][NEW] = {"first_name": "Ann"}
        answers["ministries"]["proposed_members"][NEW] = {"join": [PANTRY]}
        answers["service"]["proposed_members"][NEW] = {"cannot_serve": False}

    result = submit(form(), form(), add)
    assert result.answers["proposed_members"] == {NEW: {"first_name": "Ann"}}
    assert result.answers["ministries"]["proposed_members"] == {NEW: {"join": [PANTRY]}}


@pytest.mark.parametrize("edited", [False, True])
def test_a_new_member_removed_on_another_device(edited):
    """Left alone, they go. Changed here, they are the Family's latest word."""
    rename = into("proposed_members", NEW, "first_name", value="Anna")
    result = submit(form(added={}), form(), rename if edited else None)
    assert list(result.answers["proposed_members"]) == ([NEW] if edited else [])
    assert list(result.answers["ministries"]["proposed_members"]) == (
        [NEW] if edited else []
    )
    assert result.notes == ()


def test_a_new_member_removed_here():
    """Gone, whatever the other device changed."""

    def remove(answers):
        """Take the person off, with their Ministry answers."""
        for part in (answers, answers["ministries"], answers["service"]):
            del part["proposed_members"][NEW]

    now = form(added={"last_name": "Leigh"})
    result = submit(form(added={}), now, remove)
    assert result.answers["proposed_members"] == {}
    assert result.notes == ()
    # Staff entered them meanwhile. While the fresh form has them, taking them off
    # reaches Staff; once ParishSoft lists them, a line says what to do.
    assert submit(form(added={}), now, remove, entered={NEW}).notes == ()
    assert submit(form(added={}), form(), remove).notes == ()
    result = submit(form(added={}), form(), remove, entered={NEW})
    assert result.answers["proposed_members"] == {}
    assert result.notes == (
        "The parish has already added Ann Sample to its records, so taking this "
        "person off isn't in your response. Please call the parish office.",
    )


@pytest.mark.parametrize("edited", [False, True])
def test_a_new_member_staff_have_entered(edited):
    """Never proposed a second time; a change made here is named in a line."""
    rename = into("proposed_members", NEW, "first_name", value="Anna")
    result = submit(form(added={}), form(), rename if edited else None, entered={NEW})
    assert result.answers["proposed_members"] == {}
    assert result.notes == (
        (f"The parish has already added Ann Sample to its records, {KEPT_OUT}",)
        if edited
        else ()
    )


# --- The cards ---------------------------------------------------------------


def cards(member, ministry):
    """Alex's two card answers."""
    return {"members": {ALEX: member}, "ministries": {ALEX: ministry}}


def test_the_pages_card_answers_count():
    """The last page's, whole."""
    now = form()
    result = submit(form(), now, cards=cards("edit", "ok"))
    assert result.card_answers == cards("edit", "ok")


def test_a_hidden_ministry_card_has_no_answer():
    """A checked "cannot participate" hides the question (#3459), so the page
    sends no answer for it, and none is added, whatever the parish changed."""

    def check(answers):
        """Check the box on this page."""
        unable(answers)
        ticks(leave=(CHOIR,))(answers)

    page, now = form(current=(CHOIR,)), form(current=(CHOIR, USHERS))
    sends = {"members": {ALEX: "ok"}, "ministries": {}}
    result = submit(page, now, check, cards=sends)
    assert result.card_answers == sends
    assert alex(result) == ([], [CHOIR, USHERS], True)


def test_all_correct_is_not_kept_for_other_facts():
    """The facts it confirmed are not the ones stored, so the next form asks."""
    now = form(member={"mobile_phone": "555-1111"})
    assert submit(form(), now, cards=cards("ok", "ok")).card_answers == {
        "members": {},
        "ministries": {ALEX: "ok"},
    }
    now = form(current=(CHOIR,))
    assert submit(form(), now, cards=cards("ok", "ok")).card_answers == {
        "members": {ALEX: "ok"},
        "ministries": {},
    }
    # A choice of the page's that could not be stored.
    for now, edit in (
        (form(offered=(CHOIR, ALTAR, USHERS)), ticks(PANTRY)),
        (form(current=(CHOIR,)), None),
    ):
        stored = submit(form(), now, edit, cards=cards("ok", "ok")).card_answers
        assert stored == {"members": {ALEX: "ok"}, "ministries": {}}
    # Change details confirmed nothing.
    both = form(member={"mobile_phone": "555-1111"}, current=(CHOIR,))
    kept = submit(form(), both, cards=cards("edit", "edit")).card_answers
    assert kept == cards("edit", "edit")
    # Nor has a card one who is gone or reported.
    for now in (form(gone=True), form(request=MOVED)):
        result = submit(form(), now, cards=cards("edit", "ok"))
        assert result.card_answers == {"members": {}, "ministries": {}}
    assert submit(form(), form(), cards=None).card_answers is None


HOUSE = {"members": {}, "ministries": {}}


@pytest.mark.parametrize("answer", ["ok", "edit"])
def test_the_households_card_answer(answer):
    """It follows a Member's rule (#3376): All correct goes when the address or
    the opt-out the page showed is not the one stored, and Change details always
    stays."""
    sends = HOUSE | {"household": answer}
    moved = form(address="9 Oak")
    assert submit(form(), form(), cards=sends).card_answers == sends
    kept = HOUSE if answer == "ok" else sends
    for now in (moved, form(opt_out=True)):
        assert submit(form(), now, cards=sends).card_answers == kept
    # The page's own change is stored, so the page showed it.
    edit = into("family", "home_address", value="5 Elm")
    assert submit(form(), moved, edit, cards=sends).card_answers == sends
    # A form without the census has no such card.
    assert submit(form(), form(census=False), cards=sends).card_answers == HOUSE


def test_a_missing_or_malformed_household_answer():
    """One is never added, and the validation refuses the other."""
    assert submit(form(), form(), cards=HOUSE).card_answers == HOUSE
    forged = HOUSE | {"household": ["ok"]}
    assert submit(form(), form(), cards=forged).card_answers == forged


# --- What no page sends ------------------------------------------------------


@pytest.mark.parametrize(
    "spoil",
    [
        into("members", value=[]),
        into("members", "99", value={}),
        into("members", ALEX, value="moved"),
        into("proposed_members", value=None),
        into("family", value=[]),
        into("ministries", value={"members": {}}),
        into("ministries", "members", value={}),
        into("ministries", "members", ALEX, "join", value="9"),
        into("ministries", "members", ALEX, "join", value=[{}]),
        into("ministries", "members", ALEX, "join", value=[99]),
        into("service", "members", ALEX, value=True),
        into("service", "members", ALEX, "cannot_serve", value="yes"),
        into("financial", value=None),
        into("financial", "shares", value=[]),
        lambda answers: answers.pop("members"),
    ],
)
def test_a_payload_no_page_sends_is_refused(spoil):
    """As an answer for the page's own form is, never as a fault of ours."""
    with pytest.raises(InvalidAnswers):
        submit(form(), form(address="2 Oak"), spoil)
    for answers in (None, {}, sent(form()) | {"ministries": {}}):
        with pytest.raises(InvalidAnswers):
            check_page(answers, form())
    with pytest.raises(InvalidAnswers):
        check_page(sent(form()), form(ministries=False))


def test_an_amount_nobody_can_type():
    """It is left to the validation, as on any form."""
    for amount in ("sNaN", [], None, {"a": 1}):
        answer = pledge() | {"annual_pledge": amount}
        result = submit(form(), form(), into("financial", value=answer))
        assert result.answers["financial"]["annual_pledge"] == amount
        submit(form(), form(financial=False), into("financial", value=answer))


def test_whose_value_an_error_names():
    """The page's own, which it can show, or one of the current form's."""
    page = {"members": {"3": {"first_name": "", "last_name": "A"}}}
    stored = {"members": {"3": {"first_name": "", "last_name": ""}}}
    assert as_sent("members.3.first_name", page, stored, form())
    assert not as_sent("members.3.last_name", page, stored, form())
    assert as_sent("form", page, stored, form())
    # An address is one record: an empty city is ParishSoft's, not the page's.
    page = {"family": {"home_address": {"line1": "", "city": ""}}}
    stored = {"family": {"home_address": {"line1": "1 Main", "city": ""}}}
    assert not as_sent("family.home_address.city", page, stored, form())


def test_a_record_no_response_can_hold():
    """The page's value stands for an address in part and a blank name; not for an
    email address, which stays ParishSoft's, nor for what the page lacks."""
    whole = {"line1": "1 Main", "city": "Anytown"}
    page = {
        "family": {"home_address": whole},
        "members": {"3": {"last_name": "Sample", "email": "a@example.org"}},
        "financial": {"shares": {"plate": ""}},
    }
    answers = {
        "family": {"home_address": {"line1": "2 Oak", "city": ""}},
        "members": {
            "3": {"last_name": "", "email": "not one"},
            "4": {"last_name": ""},
        },
        "financial": {"shares": {}},
    }
    before = deepcopy(answers)
    paths = {
        "family.home_address.city",
        "members.3.last_name",
        "members.3.email",
        "members.4.last_name",
        "financial.shares",
    }
    result = with_page_values(paths, page, answers)
    assert result["family"] == page["family"]
    assert result["members"]["3"] == {"last_name": "Sample", "email": "not one"}
    assert result["members"]["4"] == {"last_name": ""}
    assert result["financial"] == {"shares": {}}
    assert answers == before


# --- The parish's own questions (#1063) ---------------------------------------

HAS, HOW, WHY = tick(1), choice(2, 1, 2), written(3)
MUST = {"mandatory": True}


def outcome(page, now, answers=None):
    """What a page with these answers to its questions comes to on the form ``now``:
    ``(the answers, the lines, the errors)``, each error with whether the page can
    show it at its own field."""
    result = submit(page, now, into("questions", value=answers) if answers else None)
    section = result.answers.get("questions")
    if section is None:
        return None, result.notes, {}
    stored, errors = validate_question_answers(section, now["questions"])
    said = sent(page) | ({"questions": answers} if answers else {})
    return (
        stored,
        result.notes,
        {path: as_sent(path, said, result.answers, page) for path in errors},
    )


def test_the_answers_to_the_questions_are_the_last_pages():
    """Each one that the page asked, also one it leaves unanswered."""
    page = form(questions=[HAS, HOW, WHY])
    now = form(questions=[HAS | {"answer": True}, HOW | {"answer": 1}, WHY])
    given = {"2": 2, "3": "Ann"}
    assert outcome(page, now, given) == (given, (), {})
    assert outcome(page, now) == ({}, (), {})
    # Reworded or moved, a question keeps its ID and so its answer.
    moved = form(questions=[WHY | {"words": "Who?", "page": "closing"}])
    assert outcome(form(questions=[WHY]), moved, {"3": "Ann"})[0] == {"3": "Ann"}


def test_a_question_the_page_did_not_have_keeps_the_answer_drawn_now():
    """Another device answered it; the page said nothing about it."""
    now = form(questions=[HAS, HOW | MUST | {"answer": 1}])
    assert outcome(form(questions=[HAS]), now, {"1": True}) == (
        {"1": True, "2": 1},
        (),
        {},
    )
    assert outcome(form(), now) == ({"2": 1}, (), {})


def test_an_answer_goes_with_its_question_or_its_choice():
    """One line for each, with the parish's words and nothing of the Family's."""
    page = form(questions=[HAS, HOW, WHY])
    given = {"1": True, "2": 2, "3": "Our secret"}
    gone = tuple(
        f"This form no longer asks “{one['words']}”, so your answer to it isn't in "
        "your response."
        for one in (HAS, HOW, WHY)
    )
    assert outcome(page, form(), given) == (None, gone, {})
    # What says nothing gets no line.
    assert outcome(page, form(), {"1": False, "3": " \n"}) == (None, (), {})
    fewer = form(questions=[HAS, choice(2, 1, 3), WHY])
    kept = {"1": True, "3": "Our secret"}
    line = (
        "“Way 2” is no longer a choice for “{}”, so your answer to it isn't in your "
        "response."
    ).format
    assert outcome(page, fewer, given) == (kept, (line(HOW["words"]),), {})
    # Two questions may have a choice of the same words, such as Yes.
    other = {"words": "And back?"}
    page = form(questions=[HOW, choice(4, 1, 2, **other)])
    fewer = form(questions=[choice(2, 1, 3), choice(4, 1, 3, **other)])
    lines = (line(HOW["words"]), line(other["words"]))
    assert outcome(page, fewer, {"2": 2, "4": 2}) == ({}, lines, {})


@pytest.mark.parametrize(
    ("before", "after", "given", "shows"),
    [
        # The page never had it, or let the Family leave it: it can't help.
        ([], [WHY | MUST], None, False),
        ([HAS], [HAS, HOW | MUST], {"1": True}, False),
        ([WHY], [WHY | MUST], None, False),
        ([WHY], [WHY | MUST], {"3": "  "}, False),
        ([HOW], [HOW | MUST], None, False),
        # Its choice is gone.
        ([HOW | MUST], [choice(2, 1, 3, mandatory=True)], {"2": 2}, False),
        # The page asked for it, or its own answer is too long: it can.
        ([WHY | MUST], [WHY | MUST], None, True),
        ([WHY | MUST], [WHY | MUST], {"3": "  "}, True),
        ([WHY], [WHY], {"3": "x" * 501}, True),
    ],
)
def test_whether_the_page_can_show_what_a_question_lacks(before, after, given, shows):
    """If not, the Submit is refused with the current form (``submit_family``)."""
    page, now = form(questions=before), form(questions=after)
    _, _, errors = outcome(page, now, given)
    assert errors == {f"questions.{after[-1]['id']}": shows}


@pytest.mark.parametrize(
    "answers",
    [
        {"9": True},
        {"1": 1},
        {"1": None},
        {"2": 3},
        {"2": True},
        {"2": "1"},
        {"2": [1]},
        {"3": 7},
        {"3": None},
        [],
        None,
        "x",
    ],
)
def test_a_page_cannot_have_sent_other_answers_to_its_questions(answers):
    """Forged ones are refused, without what they say."""
    page = form(questions=[HAS, HOW, WHY])
    with pytest.raises(InvalidAnswers) as caught:
        check_page(sent(page) | {"questions": answers}, page)
    assert caught.value.fields.keys() == {"form"}
    with pytest.raises(InvalidAnswers):
        check_page(sent(form()) | {"questions": {}}, form())


def test_a_note_names_the_member_as_the_page_did():
    """Of two Members with one name, the Family is told which one (#4180). A New
    Member has no such name and is called by the fields."""
    drawn = fields(first_name="Alex", last_name="Sample")
    person = {"id": "5", "fields": drawn, "display_name": "Alex Sample Jr."}
    assert _name(person) == "Alex Sample Jr."
    assert _name({"id": "new", "fields": drawn}) == "Alex Sample"
    assert _name({"id": "5", "fields": [], "display_name": ""}) == ""
