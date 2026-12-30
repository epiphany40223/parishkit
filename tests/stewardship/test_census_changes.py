"""Census changes worklist wording, status and filters (#528), without a database."""

import csv
import io
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.reports import pdf_design
from parishkit.stewardship.reports.census_change_views import SORTING
from parishkit.stewardship.reports.census_changes import (
    BLANK,
    HEADINGS,
    PDF_LINES,
    PRIVACY,
    REMOVE,
    REMOVE_ANY,
    CensusQuery,
    census_csv,
    census_pdf,
    census_xlsx,
    display,
    export_rows,
    family_answer,
    filter_words,
    select,
    status,
)
from parishkit.stewardship.reports.census_worklist import notice_name, worklist_rows
from parishkit.stewardship.reports.file_filters import NARROWED
from parishkit.stewardship.responses.refresh_checks import CheckState

from .census_factory import SUBMITTED, address, row, shape
from .spreadsheet_rows import assert_same_rows

# Two email addresses as they are stored, and as Staff must type them.
STORED = "a@example.org, b@example.org"
TYPED = "a@example.org; b@example.org"


def workbook(result, zone):
    """The Census changes XLSX of ``result``, downloaded at ``SUBMITTED``."""
    body = census_xlsx(
        result,
        zone,
        parish="Example Parish",
        campaign="Stewardship 2055",
        as_of=SUBMITTED,
    )
    return load_workbook(io.BytesIO(body))


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        # A terminal execution is the outcome, whatever the decision says.
        ({"execution": "published", "decision": "ignored"}, "published"),
        ({"execution": "resolved_upstream"}, "already"),
        ({"execution": "resolved_external", "handling": "manual"}, "entered"),
        ({"execution": "superseded"}, "superseded"),
        ({"execution": "cancelled"}, "cancelled"),
        # Then an ignored decision, then the execution.
        ({"decision": "ignored", "execution": "conflict"}, "ignored"),
        ({"decision": "approved", "execution": "queued"}, "being_published"),
        ({"execution": "conflict"}, "conflict"),
        ({"decision": "approved", "execution": "failed"}, "to_do"),
        # A pending automatic change waits for an Administrator's decision.
        ({}, "to_review"),
        ({"decision": "approved"}, "to_do"),
        ({"handling": "manual", "field": "suffix"}, "to_do"),
        # A Family address is worked by hand: no verified address read exists.
        ({"entity_kind": "family", "field": "home_address"}, "to_do"),
    ],
)
def test_status_follows_the_spec_mapping(values, expected):
    """The status comes from decision and execution in the spec's order."""
    assert status(row(**values)) == expected


def test_display_words_each_value_shape():
    """Addresses, Members, phones, choices and nothing read as plain text."""
    address = {
        "line1": "1 Main St",
        "line2": "",
        "city": "Springfield",
        "region": "IL",
        "postal_code": "62701",
        "country": "US",
    }
    street = "1 Main St, Springfield, IL, 62701"
    assert display(address) == f"{street}, United States"
    # A country by its name, since "CA" reads as California (#3587); a code
    # no list has stays, and ParishSoft's address has no country.
    assert display(address | {"country": "CA"}) == f"{street}, Canada"
    assert display(address | {"country": "XX"}) == f"{street}, XX"
    assert display(address | {"country": ""}) == street
    assert display({"display": "(555) 010-0199", "normalized": "+15550100199"}) == (
        "(555) 010-0199"
    )
    assert display(True) == "Yes" and display(False) == "No"
    assert display(None) == ""
    member = {"first_name": "Lee", "last_name": "Sample", "email": "lee@example.org"}
    assert display(member) == "Lee Sample; Email address: lee@example.org"
    # Several addresses as ParishSoft takes them (#3717).
    member["email"] = STORED
    assert display(member) == f"Lee Sample; Email address: {TYPED}"


def test_several_email_addresses_read_as_parishsoft_takes_them():
    """Stored with commas, shown and downloaded with ";" (#3717): typed with
    commas, ParishSoft would hold one address that is not valid. Text with a
    comma in any other field is left alone."""
    values = {
        "field": "email",
        "baseline_value": STORED,
        "submitted_value": STORED,
        "current_value": STORED,
        "admin_value_set": True,
        "admin_value": STORED,
    }
    shown = shape(row(**values))
    for name in ("baseline", "family_answer", "parishsoft_now", "edited"):
        assert shown[name] == TYPED
    # Only what is shown changes.
    assert shown["submitted_value"] == shown["admin_value"] == STORED
    (exported,) = export_rows({"rows": [shown]}, UTC)
    for heading in ("ParishSoft now", "Family's answer", "Reviewer's value"):
        assert exported[HEADINGS.index(heading)] == TYPED
    checked = CheckState("entered_incorrectly", {"available": True, "value": STORED})
    assert shape(row(**values, check=checked))["parishsoft_now"] == TYPED
    taken = shape(
        row(
            field="email",
            taken_change="0",
            taken_value=STORED,
            refreshed_since=False,
        )
    )
    assert f": {TYPED}." in taken["entry_note"]
    assert family_answer({"field": "suffix", "submitted_value": "Jr., Esq."}) == (
        "Jr., Esq."
    )


@pytest.mark.parametrize("held", [STORED, "a@example.org,b@example.org"])
def test_a_comma_parishsoft_holds_between_two_addresses_is_shown(held):
    """It makes them one address that is not valid (#4364). The Family's answer
    and the Reviewer's value keep the ";" that must be typed."""
    values = {
        "field": "email",
        "baseline_value": held,
        "submitted_value": STORED,
        "current_value": held,
        "admin_value_set": True,
        "admin_value": STORED,
        "stored_emails": [held],
        "baseline_emails": [held],
    }
    checked = CheckState("confirmed", {"available": True, "value": held})
    for check in (None, checked):
        shown = shape(row(**values, check=check))
        assert (shown["baseline"], shown["parishsoft_now"]) == (held, held)
        assert (shown["family_answer"], shown["edited"]) == (TYPED, TYPED)
        (exported,) = export_rows({"rows": [shown]}, UTC)
        assert exported[HEADINGS.index("ParishSoft now")] == held


def test_a_corrected_comma_is_shown_as_parishsoft_has_it_now():
    """The value reads the same as before, so no refresh stores it again: the
    current record is asked first, and one with another value says nothing."""
    values = {"field": "email", "current_value": STORED, "stored_emails": [STORED]}
    two = ["b@example.org", "a@example.org"]
    for now, expected in ((two, TYPED), (["c@example.org"], STORED), (None, STORED)):
        shown = shape(row(**values, now_emails=now))
        assert shown["parishsoft_now"] == expected
    mixed = [STORED, "c@example.org"]
    values = {"field": "email", "current_value": ", ".join(mixed), "now_emails": mixed}
    assert shape(row(**values))["parishsoft_now"] == f"{STORED}; c@example.org"


def test_an_entered_gender_shows_parishsofts_value():
    """As every other field does: the value stored at the mark, until a refresh
    check reads another (#3717). It is ParishSoft's own code (#1621)."""
    gender = {
        "field": "gender",
        "handling": "manual",
        "baseline_value": "M",
        "current_value": "M",
        "submitted_value": "Female",
        "decision": "approved",
    }
    entered = gender | {"execution": "resolved_external"}
    earlier = CheckState("entered_incorrectly", {"available": True, "value": "F"})
    rows = [
        shape(row(**values))
        for values in (
            entered,
            entered | {"check": CheckState()},
            entered | {"check": earlier},
            entered | {"field": "suffix"},
            gender,
        )
    ]
    now = HEADINGS.index("ParishSoft now")
    lines = list(export_rows({"rows": rows}, UTC))
    assert [line[now] for line in lines] == ["M", "M", "F", "M", "M"]
    assert all(shown["parishsoft_read"] for shown in rows)


def test_family_answer_words_an_unknown_birth_date():
    """A birth date of Unknown reads Unknown; any other removal stays blank."""
    assert family_answer({"field": "birth_date", "submitted_value": None}) == (
        "Unknown"
    )
    assert family_answer({"field": "email", "submitted_value": ""}) == ""
    assert family_answer({"field": "nickname", "submitted_value": None}) == ""
    assert family_answer({"field": "birth_date", "submitted_value": "2001-02-03"}) == (
        "2001-02-03"
    )


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        ({"birth_date": None}, "Ari Sample; Birth date: Unknown; Gender: Female"),
        (
            {"birth_date": "2001-02-03"},
            "Ari Sample; Birth date: 2001-02-03; Gender: Female",
        ),
        # Not an answer of Unknown: none was given.
        ({}, "Ari Sample; Gender: Female"),
    ],
)
def test_a_new_members_unknown_birth_date_is_said(answer, words):
    """#4033: in the row and its file; a detail left blank is still not."""
    given = {"first_name": "Ari", "last_name": "Sample", "nickname": None}
    shown = shape(
        row(
            entity_kind="proposed_member",
            entity_key="p1",
            field="new_member",
            handling="manual",
            current_available=False,
            submitted_value=given | answer | {"gender": "Female", "email": ""},
        )
    )
    assert shown["family_answer"] == words
    (line,) = export_rows({"rows": [shown]}, UTC)
    assert line[HEADINGS.index("Family's answer")] == words


@pytest.mark.parametrize(
    ("old", "new", "names"),
    [
        ("CA", "US", ("Canada", "United States")),
        ("US", "CA", ("United States", "Canada")),
    ],
)
def test_a_change_of_country_alone_is_seen(old, new, names):
    """#3587: United States is always named, so Staff see a change that differs
    only in the country."""
    found = shape(
        row(
            entity_kind="family",
            field="home_address",
            handling="manual",
            baseline_available=True,
            baseline_value=address(country=old),
            submitted_value=address(country=new),
        )
    )
    line = "123 Sample Street, Louisville, KY, 40223, "
    assert (found["baseline"], found["family_answer"]) == tuple(
        line + name for name in names
    )


def test_a_home_address_shows_parishsofts_beside_the_answer():
    """The old address names no country, since ParishSoft gives none (#3257);
    once ParishSoft holds the answer, the row says so."""
    old = address(country="")
    values = dict(
        entity_kind="family",
        field="home_address",
        handling="manual",
        baseline_available=True,
        baseline_value=old,
        submitted_value=address(line1="9 Elm St"),
        current_available=True,
    )
    found = shape(row(**values, current_value=old))
    assert (
        found["baseline"]
        == found["parishsoft_now"]
        == ("123 Sample Street, Louisville, KY, 40223")
    )
    assert found["family_answer"] == "9 Elm St, Louisville, KY, 40223, United States"
    assert found["parishsoft_read"] and not found["already_held"]
    held = address(line1="9 ELM ST", country="")
    assert shape(row(**values, current_value=held))["already_held"]
    # As ParishSoft holds what Staff typed: with a ZIP+4 of its own.
    plus = held | {"postal_code": "40223-1234"}
    assert shape(row(**values, current_value=plus))["already_held"]
    assert not shape(row(**values, current_value=old | {"postal_code": "40223-1234"}))[
        "already_held"
    ]
    ignored = shape(row(**values, current_value=plus, decision="ignored"))
    assert ignored["now_matches"] and not ignored["already_held"]


@pytest.mark.parametrize(("old", "asked"), [(False, True), (True, False)])
def test_an_opt_out_shows_parishsofts_beside_the_answer(old, asked):
    """ParishSoft's flag is the Baseline, either way round (#3273); a No is a
    value, never a blank, and once ParishSoft holds the answer its row says so."""
    words = {True: "Yes", False: "No"}
    values = dict(
        entity_kind="family",
        field="email_opt_out",
        handling="manual",
        baseline_available=True,
        baseline_value=old,
        submitted_value=asked,
        current_available=True,
    )
    found = shape(row(**values, current_value=old))
    assert found["baseline"] == found["parishsoft_now"] == words[old]
    assert found["family_answer"] == words[asked]
    assert found["parishsoft_read"] and not found["already_held"]
    assert shape(row(**values, current_value=asked))["already_held"]
    ignored = shape(row(**values, current_value=asked, decision="ignored"))
    assert ignored["now_matches"] and not ignored["already_held"]


TAKEN = {
    "entity_kind": "family",
    "field": "email_opt_out",
    "handling": "manual",
    "baseline_available": True,
    "baseline_value": False,
    "submitted_value": False,
    "current_available": True,
    "current_value": False,
    "taken_change": "c",
    "taken_addition": None,
    "taken_value": True,
    "refreshed_since": False,
}
WITHDRAWN = "Withdrawn by the Family after it was entered"
CHANGE = "Check ParishSoft and correct it if needed."
BIRTH_DATES = ("baseline_value", "submitted_value", "current_value")


def test_a_change_that_takes_back_an_entry_names_the_entered_value():
    """Before a refresh, ParishSoft's stored value says nothing about it (#3281);
    after one, the row shows that value and says when it is the answer."""
    waiting = shape(row(**TAKEN))
    assert waiting["entry_note"] == f"{WITHDRAWN}: Yes. {CHANGE}"
    assert not waiting["already_held"] and not waiting["now_in_question"]
    assert (waiting["parishsoft_read"], waiting["parishsoft_now"]) == (False, "")
    read = TAKEN | {"refreshed_since": True}
    held = shape(row(**read))
    assert held["already_held"] and held["now_in_question"]
    assert (held["entry_note"], held["parishsoft_now"]) == (f"{WITHDRAWN}: Yes.", "No")
    # A refresh that started before the answer but read the entered value
    # (``refreshed_since`` False) shows it too.
    for since in (False, True):
        kept = shape(row(**TAKEN | {"refreshed_since": since, "current_value": True}))
        assert not kept["already_held"] and kept["now_in_question"]
        assert (kept["parishsoft_now"], kept["family_answer"]) == ("Yes", "No")
        assert kept["entry_note"] == f"{WITHDRAWN}: Yes. {CHANGE}"


def test_an_ignored_one_waits_for_a_refresh_to_say_parishsoft_matches():
    """Ignore keeps the entered value, which ParishSoft's stored one is not."""
    ignored = TAKEN | {"decision": "ignored"}
    assert not shape(row(**ignored))["now_matches"]
    assert shape(row(**ignored | {"refreshed_since": True}))["now_matches"]
    # Ignore leaves the entered value, so the line asks for nothing.
    assert shape(row(**ignored))["entry_note"] == f"{WITHDRAWN}: Yes."


def test_what_ignore_leaves_in_parishsoft():
    """Said for the Ignore dialog unless ParishSoft already holds the answer."""
    keeps = "If ParishSoft still shows Yes, it stays there."
    assert shape(row(**TAKEN))["ignore_note"] == keeps
    assert shape(row(**TAKEN | {"refreshed_since": True}))["ignore_note"] == ""
    assert shape(row())["ignore_note"] == ""


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({"taken_value": None}, f"{WITHDRAWN}: (blank). {CHANGE}"),
        ({"taken_value": "Dr."}, f"{WITHDRAWN}: Dr. {CHANGE}"),
        # A birth date given as Unknown is stored as None.
        (
            {"entity_kind": "member", "field": "birth_date", "taken_value": None}
            | dict.fromkeys(BIRTH_DATES, "1980-01-02"),
            f"{WITHDRAWN}: Unknown. {CHANGE}",
        ),
        (
            {"taken_change": None, "taken_addition": "a"},
            f"Turned down by the Family after it was entered: Yes. {CHANGE}",
        ),
        ({"decision": "approved"}, f"{WITHDRAWN}: Yes. {CHANGE}"),
        # A reviewer who gave the entered value again wants it left there.
        (
            {"decision": "approved", "admin_value_set": True, "admin_value": True},
            f"{WITHDRAWN}: Yes.",
        ),
        # After its own step the words would seem to be about that step.
        ({"decision": "approved", "execution": "resolved_external"}, ""),
        ({"execution": "superseded"}, ""),
        ({"taken_change": None}, ""),
        ({"taken_change": None, "withdrawn_entered": True}, f"{WITHDRAWN}."),
    ],
)
def test_the_line_about_a_withdrawn_entry(values, expected):
    """On the change To review, and on the entered change itself."""
    assert shape(row(**TAKEN | values))["entry_note"] == expected


def test_the_downloads_add_the_line_to_the_stage():
    """Every format shares these rows; a row with no line keeps its bare stage."""
    rows = [shape(row(**TAKEN)), shape(row())]
    lines = list(export_rows({"rows": rows}, ZoneInfo("UTC")))
    stages = [line[HEADINGS.index("Stage")] for line in lines]
    assert stages == [f"To review. {WITHDRAWN}: Yes. {CHANGE}", "To review"]


def test_the_downloads_leave_parishsoft_now_blank_until_it_is_read_again():
    """ParishSoft's stored value is from before the entry (#3281), so someone
    typing from the printed list must not read it as ParishSoft's now. On the
    entered change too, whose stored value never moves again."""
    read = TAKEN | {"refreshed_since": True}
    withdrawn = {"taken_change": None, "withdrawn_entered": True}
    rows = [
        TAKEN | {"decision": "approved"},
        TAKEN | withdrawn | {"submitted_value": True},
        read,
        TAKEN | {"current_value": True},
        TAKEN | {"taken_change": None},
    ]
    lines = export_rows(
        {"rows": [shape(row(**values)) for values in rows]}, ZoneInfo("UTC")
    )
    assert [line[7] for line in lines] == ["", "", "No", "Yes", "No"]


REPORT = {
    "entity_kind": "member",
    "entity_key": "5",
    "handling": "manual",
    "baseline_available": True,
    "current_available": True,
    "member_status": "current",
    "taken_change": "c",
    "taken_addition": None,
    "refreshed_since": False,
}


def report(field, **values):
    """A change that takes back an entered report (#3292), as its row reads it."""
    nothing = None if field == "death_date" else False
    stored = dict.fromkeys(BIRTH_DATES, nothing)
    entered = "2026-08-01" if field == "death_date" else True
    return shape(
        row(**REPORT | stored | {"field": field, "taken_value": entered} | values)
    )


@pytest.mark.parametrize(
    ("field", "status", "now"),
    [
        ("moved_household", "current", "No"),
        ("moved_household", "inactive", "Yes"),
        ("moved_household", "moved", "Yes"),
        ("moved_household", "missing", "Yes"),
        # A death is not a move, and a Member of another Family says nothing.
        ("moved_household", "deceased", ""),
        ("deceased_status", "current", "No"),
        ("deceased_status", "inactive", "No"),
        ("deceased_status", "deceased", "Yes"),
        ("deceased_status", "moved", ""),
        ("deceased_status", None, ""),
    ],
)
def test_a_report_taken_back_reads_parishsoft_from_the_members_status(
    field, status, now
):
    """Nothing is stored for a move or a death, whose stored value is always No.
    Before a refresh, No may be old; Yes can only have been read since."""
    read = report(field, member_status=status, refreshed_since=True)
    assert (read["parishsoft_now"], read["now_in_question"]) == (now, bool(now))
    assert read["already_held"] is (now == "No")
    assert read["entry_note"].endswith(CHANGE) is (now != "No")
    waiting = report(field, member_status=status)
    assert waiting["parishsoft_now"] == ("Yes" if now == "Yes" else "")
    assert not waiting["already_held"]


def test_a_death_date_taken_back_has_parishsofts_own():
    """A refresh stores the date on an open change, as before."""
    waiting = report("death_date")
    assert waiting["entry_note"] == f"{WITHDRAWN}: 2026-08-01. {CHANGE}"
    assert (waiting["family_answer"], waiting["parishsoft_now"]) == ("", "")
    read = report("death_date", current_value="2026-08-01")
    assert (read["parishsoft_now"], read["already_held"]) == ("2026-08-01", False)
    assert report("death_date", refreshed_since=True)["already_held"]


@pytest.mark.parametrize(
    ("field", "name"),
    [
        (
            "moved_household",
            "No longer in this household (taken back by the Family) for Smith, Anne",
        ),
        ("deceased_status", "Deceased (taken back by the Family) for Smith, Anne"),
        ("death_date", "Death date (taken back by the Family) for Smith, Anne"),
        ("new_member", "New Member (removed by the Family): Anne Example"),
    ],
)
def test_a_report_taken_back_is_named_for_that(field, name):
    """Buttons, dialogs and notices name the row, and "Ignore Deceased?" would
    read as the opposite of what it does. The report itself keeps its name."""
    new = field == "new_member"
    person = {"first_name": "Anne", "last_name": "Example"}
    about = {"member_name": "Smith, Anne"}
    if new:
        about |= {"entity_kind": "proposed_member", "taken_value": person}
        about |= {"submitted_value": None}
    (back,) = worklist_rows([report(field, **about)])
    assert back["what"] == name.split(")")[0] + ")"
    assert back["name"] == f"{name} (Family DUID {back['family_duid']})"
    about |= {"submitted_value": person if new else True, "taken_change": None}
    (given,) = worklist_rows([report(field, **about)])
    assert given["what"] == name.split(" (")[0]
    assert given["name"].startswith(f"{given['what']} for ")


def test_a_notice_names_a_report_taken_back_for_that():
    """The notice after a decision, or of a row somebody else changed."""
    family = SimpleNamespace(family=SimpleNamespace(family_duid=1001))
    about = {"entity_kind": "member", "entity_key": "5", "field": "deceased_status"}
    for answer, words in (
        (True, "Deceased"),
        (False, "Deceased (taken back by the Family)"),
    ):
        change = SimpleNamespace(**about, submitted_value=answer, submission=family)
        assert notice_name(change) == (f"{words} for Member DUID 5 in Family DUID 1001")


def test_what_ignore_leaves_of_a_report():
    """In words for the Member, not "Yes"."""
    keeps = report("deceased_status")["ignore_note"]
    assert keeps == "If ParishSoft still shows this Member as deceased, that stays."
    assert (
        "no longer in the household, that" in report("moved_household")["ignore_note"]
    )
    assert report("death_date")["ignore_note"] == (
        "If ParishSoft still shows 2026-08-01, it stays there."
    )


def test_a_new_member_taken_back_is_named_as_it_was_entered():
    """Its change holds no answer, and nothing says whether ParishSoft lists it."""
    unknown = {"baseline_available": False, "current_available": False}
    nobody = dict.fromkeys(BIRTH_DATES)
    person = {"first_name": "Anne", "last_name": "Example", "suffix": "Jr."}
    for since in (False, True):
        shown = shape(
            row(
                **REPORT
                | unknown
                | nobody
                | {
                    "entity_kind": "proposed_member",
                    "field": "new_member",
                    "member_status": None,
                    "taken_value": person,
                    "refreshed_since": since,
                }
            )
        )
        assert shown["who"] == "New Member: Anne Example"
        assert shown["family_answer"] == "Removed by the Family"
        assert shown["entry_note"] == f"{WITHDRAWN}: Anne Example. {CHANGE}"
        assert not shown["already_held"] and not shown["now_in_question"]


def test_ignoring_a_new_member_sets_their_ministry_requests_aside():
    """The dialog says what happens to them, and how they come back (#3307)."""
    person = {"first_name": "Anne", "last_name": "Example"}
    shown = report(
        "new_member",
        entity_kind="proposed_member",
        member_status=None,
        taken_change=None,
        taken_value=None,
        submitted_value=person,
    )
    assert shown["ignore_note"] == (
        "Any Ministry requests from this person are set aside too: nobody can"
        " accept them. Undo this, and they come back as they were. A request"
        " already marked Entered by hand stays."
    )


def test_an_ordinary_report_says_nothing_new():
    """A death date ParishSoft has keeps its row as it was."""
    reported = report(
        "death_date",
        taken_change=None,
        taken_value=None,
        submitted_value="2026-08-01",
        current_value="2026-08-01",
    )
    assert reported["entry_note"] == reported["ignore_note"] == ""
    assert not reported["already_held"]


def test_shape_names_who_and_hides_unread_family_values():
    """An opt-out ParishSoft has no flag for has no value; a new Member is
    named."""
    family = shape(
        row(
            entity_kind="family",
            field="email_opt_out",
            handling="manual",
            submitted_value=True,
        )
    )
    assert family["who"] == "Family" and family["parishsoft_now"] == ""
    assert family["parishsoft_read"] is False
    assert family["label"] == "Opt out of regular parish emails"
    assert family["route_label"] == "By hand"
    new = shape(
        row(
            entity_kind="proposed_member",
            entity_key="p1",
            field="new_member",
            handling="manual",
            current_available=False,
            submitted_value={"first_name": "Ari", "last_name": "Sample"},
        )
    )
    assert new["who"] == "New Member: Ari Sample" and new["kind"] == "new_member"
    edited = shape(row(admin_value_set=True, admin_value="555-0123"))
    assert edited["edited"] == "555-0123" and edited["route_label"] == "Automatic"


def test_with_the_update_off_every_change_is_entered_by_hand():
    """A Member's contact change then reads By hand and, once accepted, waits To
    enter by hand (#3713). Undecided it stays To review, in the stage and in the
    status its filter and label use, as with the update on."""
    waiting = shape(row(), updates_on=False)
    assert (waiting["stage"], waiting["route_label"]) == ("to_review", "By hand")
    assert (waiting["status"], waiting["status_label"]) == ("to_review", "To review")
    for updates_on in (False, True):
        shown = [shape(row(), updates_on=updates_on)]
        for status_key, kept in (("to_review", 1), ("to_do", 0)):
            query = CensusQuery(stage="", status=status_key)
            assert len(select(shown, query, administrator=False)["rows"]) == kept
    accepted = shape(row(decision="approved"), updates_on=False)
    assert (accepted["stage"], accepted["route_label"], accepted["status"]) == (
        "to_enter_by_hand",
        "By hand",
        "to_do",
    )
    assert shape(row(decision="approved"))["stage"] == "ready_to_update"
    # How it reaches ParishSoft follows, as the list is filtered by it.
    for route, kept in (("by_hand", 1), ("automatic", 0)):
        query = CensusQuery(stage="all", route=route)
        assert len(select([accepted], query, administrator=False)["rows"]) == kept


def rows():
    """One row of each status the default view weighs."""
    return [
        shape(row(id="review")),
        shape(row(id="todo", handling="manual", field="suffix")),
        shape(row(id="conflict", execution="conflict")),
        shape(row(id="done", execution="published", decision="approved")),
        shape(row(id="old", execution="superseded")),
        shape(row(id="moved", field="moved_household", handling="manual")),
    ]


def ids(result):
    """The kept rows' ids."""
    return [item["id"] for item in result["rows"]]


def test_default_view_shows_open_work_and_to_review_only_to_administrators():
    """Staff see To do and Conflict; an Administrator also sees To review."""
    query = CensusQuery()
    assert ids(select(rows(), query, administrator=False)) == [
        "todo",
        "conflict",
        "moved",
    ]
    assert ids(select(rows(), query, administrator=True)) == [
        "review",
        "todo",
        "conflict",
        "moved",
    ]


def test_filters_narrow_the_rows():
    """History, route, kind and search each narrow the list."""
    every = CensusQuery(status="all")
    assert "old" not in ids(select(rows(), every, administrator=True))
    history = CensusQuery(status="all", history="yes")
    assert "old" in ids(select(rows(), history, administrator=True))
    by_hand = CensusQuery(status="all", route="by_hand")
    assert ids(select(rows(), by_hand, administrator=True)) == ["todo", "moved"]
    moved = CensusQuery(status="all", kind="moved")
    assert ids(select(rows(), moved, administrator=True)) == ["moved"]
    found = CensusQuery(status="all", search="7001")
    assert len(ids(select(rows(), found, administrator=True))) == 5
    assert ids(select(rows(), CensusQuery(search="nobody"), administrator=True)) == []


@pytest.mark.parametrize("name", ["family_name", "who"])
@pytest.mark.parametrize("stored", ["O'Brien, Pat", "O’Brien, Pat", "O‘Brien, Pat"])
@pytest.mark.parametrize("typed", ["o'brien", "O’Brien", "O‘BRIEN"])
def test_the_search_takes_every_apostrophe_for_the_same(name, stored, typed):
    """A name is found however it and the search have the sign (#4395), and the
    Stage's count is of the same rows."""
    given = [
        shape(row(id="other")) | {"family_name": None, "who": "Obrien, Sam"},
        shape(row(id="found")) | {name: stored},
    ]
    query = CensusQuery(stage="all", search=typed)
    result = select(given, query, administrator=False)
    assert ids(result) == ["found"]
    assert sum(result["stage_counts"].values()) == 1


def test_stage_counts_count_what_each_stage_choice_lists():
    """Each Stage choice's count is the rows choosing it lists (#2331).

    The other filters (route, kind, search) narrow the counts as they
    narrow the table, as on every other review worklist; with none of them
    the counts are every row's, the number the menu's badge and Home show.
    """
    every = select(rows(), CensusQuery(stage="all"), administrator=True)
    assert sum(every["stage_counts"].values()) == len(rows())
    for query in (
        CensusQuery(stage="all", route="by_hand"),
        CensusQuery(stage="all", kind="moved"),
        CensusQuery(stage="all", search="nobody"),
    ):
        counts = select(rows(), query, administrator=True)["stage_counts"]
        for stage in {item["stage"] for item in rows()}:
            chosen = select(rows(), replace(query, stage=stage), administrator=True)
            assert counts.get(stage, 0) == len(chosen["rows"]), (query, stage)
    narrowed = select(rows(), CensusQuery(route="by_hand"), administrator=True)
    assert sum(narrowed["stage_counts"].values()) == 2


@pytest.mark.parametrize(
    "values",
    [
        {"status": "superseded"},
        {"route": "api"},
        {"kind": "pledge"},
        {"history": "1"},
        # The retired submitted-date filter is no filter now (#1888, #2780):
        # the view drops a stale one's fields before parsing.
        {"start": "2054-10-05"},
        {"zone": "UTC"},
        {"unknown": "x"},
    ],
)
def test_parse_refuses_values_outside_the_closed_choices(values):
    """Only the offered choices are accepted, as single values."""
    with pytest.raises(ValueError):
        CensusQuery.parse(values)


def test_csv_follows_the_page_column_order_in_the_chosen_zone():
    """The download has the page's columns in the page's order (#932):
    the Member's ParishSoft status (#1752) and Member DUID right after Who,
    then Submitted and the latest resolution's three columns (#528), times
    in the chosen zone."""
    result = select(rows(), CensusQuery(), administrator=False)
    text = census_csv(result, ZoneInfo("America/Chicago")).decode("utf-8-sig")
    table = list(csv.reader(io.StringIO(text)))
    assert tuple(table[0]) == HEADINGS
    assert HEADINGS[:2] == ("Family", "ParishSoft status")
    assert HEADINGS[3:6] == ("Who", "Member's ParishSoft status", "Member DUID")
    assert HEADINGS[7:10] == ("ParishSoft now", "Baseline", "Family's answer")
    assert HEADINGS[13:] == ("Submitted", "Recorded by", "Recorded at", "Note")
    assert table[1][3] == "Pat Sample" and table[1][13] == "2054-10-05T09:30:00-05:00"
    # A current Family and Member have no status; no resolution yet: its
    # three columns are blank.
    assert table[1][1] == table[1][4] == ""
    assert table[1][14:] == ["", "", ""]
    assert len(table) == 4


def test_the_stage_of_a_late_change_says_so():
    """After the stage and what the page says under it (#4329); Submitted stays a
    time, and a change that isn't late reads as before."""
    zone, at = ZoneInfo("UTC"), HEADINGS.index
    own = shape(row(id="done", execution="published", decision="approved"))
    late = own | {"late": True}
    lines = export_rows({"rows": [own, late]}, zone, time_text=None)
    plain, said = (line[at("Stage")] for line in lines)
    assert said.startswith(plain) and said.endswith("Late: after the campaign closed.")
    assert "Late" not in plain
    assert lines[0][at("Submitted")] == lines[1][at("Submitted")]
    assert lines[1][at("Submitted")].tzinfo is zone


def test_downloads_put_a_missing_family_s_status_in_its_own_column():
    """A Family the data no longer has: a blank Family cell and the shared
    words in ParishSoft status, never the words in place of a name (#1216)."""
    result = {"rows": [shape(row(family_name=None)), shape(row(id="2"))]}
    zone = ZoneInfo("UTC")
    table = list(csv.reader(io.StringIO(census_csv(result, zone).decode("utf-8-sig"))))
    assert [line[:3] for line in table] == [
        ["Family", "ParishSoft status", "Family DUID"],
        ["", "Not in ParishSoft", "7001"],
        ["Sample", "", "7001"],
    ]
    sheet = workbook(result, zone)["Census changes"]
    assert [sheet.cell(2, column).value for column in (1, 2)] == [
        None,
        "Not in ParishSoft",
    ]


@pytest.mark.parametrize(
    ("status", "words"),
    [
        ("moved", "Not in ParishSoft"),
        ("missing", "Not in ParishSoft"),
        ("inactive", "Inactive in ParishSoft"),
        ("deceased", "Deceased in ParishSoft"),
    ],
)
def test_downloads_put_a_member_s_status_beside_who(status, words):
    """The Who cell's badge (rule 4, #1738) is the shared words in Member's
    ParishSoft status, right after Who, in every format (#1752); Who keeps
    the name, and a current Member or a household change leaves it blank."""
    left = shape(row(member_status=status))
    family = shape(
        row(id="2", entity_kind="family", entity_key="7001", field="home_address")
    )
    result = {"rows": [left, shape(row(id="3", member_status="current")), family]}
    zone = ZoneInfo("UTC")
    table = list(csv.reader(io.StringIO(census_csv(result, zone).decode("utf-8-sig"))))
    assert [line[3:6] for line in table] == [
        ["Who", "Member's ParishSoft status", "Member DUID"],
        ["Pat Sample", words, "41"],
        ["Pat Sample", "", "41"],
        ["Family", "", ""],
    ]
    sheet = workbook(result, zone)["Census changes"]
    assert [sheet.cell(line, 5).value for line in (1, 2)] == [
        "Member's ParishSoft status",
        words,
    ]


HOME = {
    "entity_kind": "family",
    "entity_key": "7001",
    "field": "email_opt_out",
    "handling": "manual",
    "baseline_available": True,
    "baseline_value": False,
    "submitted_value": True,
    "current_available": True,
    "current_value": True,
}


@pytest.mark.parametrize(
    ("values", "gone"),
    [
        ({"member_status": "missing"}, True),
        ({"member_status": "moved"}, True),
        ({"member_status": "current"}, False),
        ({"member_status": "inactive"}, False),
        (HOME | {"family_name": None}, True),
        (HOME, False),
    ],
)
def test_a_row_not_in_parishsoft_never_says_what_parishsoft_holds(values, gone):
    """The stored value is from before the Member or Family left (#4428)."""
    values = {"current_value": "555-0199"} | values
    held, ignored = (
        shape(row(**values, decision=decision)) for decision in ("approved", "ignored")
    )
    assert held["already_held"] is ignored["now_matches"] is not gone
    lines = export_rows({"rows": [held, ignored]}, UTC)
    column = HEADINGS.index("ParishSoft now")
    assert [line[column] == "" for line in lines] == [gone, gone]
    assert ["ParishSoft" in line[HEADINGS.index("Stage")] for line in lines] == [
        not gone,
        not gone,
    ]
    # Nor the value that a refresh check found before.
    observed = {"available": True, "value": values["current_value"]}
    wrong = shape(
        row(
            **values | {"handling": "manual"},
            decision="approved",
            execution="resolved_external",
            check=CheckState("entered_incorrectly", observed),
        )
    )
    assert (wrong["parishsoft_now"] == "") is gone
    assert wrong["parishsoft_read"] is not gone


def test_a_move_keeps_what_parishsoft_shows_of_it():
    """That the Member is gone is what confirms a move (#4428)."""
    moved = shape(
        row(
            field="moved_household",
            handling="manual",
            submitted_value=True,
            decision="approved",
            execution="resolved_external",
            member_status="moved",
            check=CheckState("confirmed", {"available": True, "value": True}),
        )
    )
    assert (moved["stage"], moved["parishsoft_now"]) == ("confirmed", "Yes")


def test_downloads_word_member_duid_as_the_page_does():
    """CSV and XLSX give Member DUID right after Who: the DUID, "New Member"
    for a Member added on the form, and blank for a household change (#932)."""

    proposed = row(
        id="2",
        entity_kind="proposed_member",
        entity_key="p-1",
        field="new_member",
        submitted_value={"first_name": "Lee", "last_name": "Sample"},
        member_name=None,
    )
    family = row(id="3", entity_kind="family", entity_key="7001", field="home_address")
    result = {"rows": [shape(item) for item in (row(), proposed, family)]}
    zone = ZoneInfo("UTC")
    table = list(csv.reader(io.StringIO(census_csv(result, zone).decode("utf-8-sig"))))
    assert [line[5] for line in table] == ["Member DUID", "41", "New Member", ""]
    sheet = workbook(result, zone)["Census changes"]
    assert sheet.max_column == len(HEADINGS)
    column = HEADINGS.index("Member DUID") + 1
    assert [sheet.cell(line, column).value for line in range(1, 4)] == [
        "Member DUID",
        "41",
        "New Member",
    ]
    assert sheet.cell(4, column).value in (None, "")


def test_family_duid_column_sorts_both_ways():
    """Family DUID has its own column, and it sorts both ways (#932)."""
    shaped = [shape(row(id=str(duid), family_duid=duid)) for duid in (7002, 13, 7001)]
    assert SORTING.tokens["duid"] == ("duid", False)
    up = SORTING.sort_rows(shaped, "duid")
    assert [item["family_duid"] for item in up] == [13, 7001, 7002]
    down = SORTING.sort_rows(shaped, "-duid")
    assert [item["family_duid"] for item in down] == [7002, 7001, 13]


def test_member_duid_comes_from_a_member_rows_key():
    """A Member change shows its DUID; New Members and the Family have none."""
    assert shape(row())["member_duid"] == 41
    proposed = row(
        entity_kind="proposed_member",
        entity_key="p-1",
        field="new_member",
        submitted_value={"first_name": "Lee", "last_name": "Sample"},
        member_name=None,
    )
    assert shape(proposed)["member_duid"] is None
    family = row(entity_kind="family", entity_key="7001", field="home_address")
    assert shape(family)["member_duid"] is None
    # A key that is not a plain integer is left blank, never a broken page.
    assert shape(row(entity_key="x41"))["member_duid"] is None


def test_member_duid_column_sorts_with_blank_rows_after_members():
    """Member DUID sorts in place both ways (#932); rows without one follow
    the Members on the first click."""
    shaped = [
        shape(row(id="a", entity_key="900")),
        shape(row(id="b", entity_kind="family", entity_key="7001")),
        shape(row(id="c", entity_key="41")),
    ]
    assert SORTING.tokens["member_duid"] == ("member_duid", False)
    up = SORTING.sort_rows(shaped, "member_duid")
    assert [item["id"] for item in up] == ["c", "a", "b"]
    down = SORTING.sort_rows(shaped, "-member_duid")
    assert [item["id"] for item in down] == ["b", "a", "c"]


def test_xlsx_report_information_states_what_the_pdf_frame_states():
    """The workbook's "Report information" sheet (#926) names the download.

    As the Limitations workbook's does, it states the parish, campaign,
    download time in the chosen zone, the row count and the privacy line
    the PDF's page frame shows, and no internal id (#956); the CSV stays
    the table alone.
    """
    zone = ZoneInfo("America/Chicago")
    result = select(rows(), CensusQuery(), administrator=False)
    book = workbook(result, zone)
    assert book.sheetnames == ["Census changes", "Report information"]
    sheet = book["Report information"]
    assert list(sheet.iter_rows(values_only=True)) == [
        ("Report", "Census changes"),
        ("Parish", "Example Parish"),
        ("Campaign", "Stewardship 2055"),
        # A native date-time cell, in the download's zone (9:30 AM Chicago).
        ("Downloaded at", datetime(2054, 10, 5, 9, 30)),
        ("Display time zone", "America/Chicago"),
        ("Changes in this file", f"{len(result['rows']):,}"),
        ("Privacy", PRIVACY),
    ]
    assert sheet["B4"].is_date
    assert sheet["A1"].font.b and sheet.page_setup.orientation == "portrait"
    assert book.properties.title == "Census changes"
    assert book.properties.created == datetime(2054, 10, 5, 14, 30)
    assert b"Report information" not in census_csv(result, zone)


CLEAR, CLEAR_ANY = f"{BLANK}: {REMOVE}", f"{BLANK}: {REMOVE_ANY}"
CLEARED = {"submitted_value": None, "handling": "manual", "decision": "approved"}
NEVER = dict.fromkeys(("baseline_value", "current_value"))
UNREAD = {"current_available": False, "current_value": None}
DEATH_DATE = {
    "field": "death_date",
    "baseline_value": None,
    "taken_change": "0",
    "taken_value": "2026-08-01",
    "member_status": "deceased",
}


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        # What ParishSoft has now is what must go.
        ({}, CLEAR),
        ({"field": "email", "submitted_value": ""}, CLEAR),
        # It never had a value, or no longer has one: nothing to do.
        (NEVER, BLANK),
        ({"current_value": None}, BLANK),
        # Not read now: what it had before the answer.
        (UNREAD, CLEAR),
        (UNREAD | NEVER, BLANK),
        # Never read at all.
        (UNREAD | NEVER | {"baseline_available": False}, CLEAR_ANY),
        # The Family took back a value that Staff had typed.
        (
            NEVER
            | {
                "current_value": None,
                "taken_change": "0",
                "taken_value": "555-0100",
                "refreshed_since": False,
            },
            CLEAR,
        ),
        # Nobody types it now: not decided, declined, sent by itself, or typed.
        ({"decision": "unreviewed"}, BLANK),
        ({"decision": "ignored"}, BLANK),
        ({"handling": "api"}, BLANK),
        ({"execution": "resolved_external"}, BLANK),
        # Typed, but ParishSoft still has it.
        (
            {
                "execution": "resolved_external",
                "check": CheckState(
                    "entered_incorrectly", {"available": True, "value": "555-0100"}
                ),
            },
            CLEAR,
        ),
        # The reviewer's value is the one to type.
        ({"admin_value_set": True, "admin_value": "555-0123"}, BLANK),
        # A death date taken back is one to remove, read since it was entered or not.
        (DEATH_DATE | {"current_value": "2026-08-01", "refreshed_since": True}, CLEAR),
        (DEATH_DATE | {"current_value": None, "refreshed_since": False}, CLEAR),
        (DEATH_DATE | {"current_value": None, "refreshed_since": True}, BLANK),
    ],
)
def test_a_cleared_value_is_said(values, expected):
    """Every format says that the Family's answer is blank, and to remove the value
    where someone must (#4277)."""
    shown = shape(row(**CLEARED | values))
    assert shown["family_answer"] == ""
    (line,) = export_rows({"rows": [shown]}, UTC)
    assert line[HEADINGS.index("Family's answer")] == expected


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, f"Unknown: {REMOVE}"),
        ({"current_value": None}, "Unknown"),
        ({"decision": "unreviewed"}, "Unknown"),
        ({"admin_value_set": True, "admin_value": "1961-01-01"}, "Unknown"),
        ({"submitted_value": "1961-01-01"}, "1961-01-01"),
    ],
)
def test_an_unknown_birth_date_is_one_to_remove(values, expected):
    """Nobody can type Unknown into a date, so it says what to do as a blank does."""
    given = CLEARED | {"field": "birth_date", "current_value": "1960-01-01"} | values
    (line,) = export_rows({"rows": [shape(row(**given))]}, UTC)
    assert line[HEADINGS.index("Family's answer")] == expected


def test_a_change_the_parish_added_has_no_familys_answer():
    """Nor is it one that the Family cleared."""
    added = shape(row(**CLEARED, admin_value_set=True, admin_value="555-0123"))
    (line,) = export_rows({"rows": [added | {"added": True}]}, UTC)
    assert line[HEADINGS.index("Family's answer")] == ""


def test_the_downloads_say_what_parishsoft_already_holds():
    """As the page does beside the stage (#4277), and with the Not seen flag."""
    held = {"decision": "approved", "handling": "manual", "current_value": "555-0199"}
    ignored = {"decision": "ignored", "current_value": "555-0199"}
    rows = [
        shape(row(**held)),
        shape(row(**ignored)),
        shape(row()) | {"not_seen": True},
    ]
    lines = export_rows({"rows": rows}, UTC)
    assert [line[HEADINGS.index("Stage")] for line in lines] == [
        "To enter by hand. Accepted. ParishSoft already holds this value.",
        "Ignored. ParishSoft now matches the Family's answer.",
        "To review, Not seen in ParishSoft",
    ]


@pytest.mark.parametrize(
    ("values", "words"),
    [
        ({"stage": "to_enter_by_hand"}, "Stage: To enter by hand."),
        ({"stage": "to_review_conflict"}, "Stage: To review and Conflict."),
        ({"stage": "all", "search": "Sample"}, f"Stage: Every stage. {NARROWED}"),
        ({"stage": "history", "route": "by_hand"}, f"Stage: History. {NARROWED}"),
        (
            {"stage": "not_seen", "kind": "moved"},
            (f"Stage: Not seen in ParishSoft. {NARROWED}"),
        ),
        # A form without a Stage chose by its status.
        ({}, NARROWED),
    ],
)
def test_the_filters_in_words(values, words):
    """The Stage by its own name; a search text may name a Family, so it only says
    that there is one (#4277)."""
    assert filter_words(CensusQuery(**values)) == words


def test_files_say_how_old_their_parishsoft_data_is(monkeypatch):
    """ParishSoft now is as old as the data it comes from (#4239): the XLSX's
    information sheet and the PDF's header give that time in the file's zone."""
    zone, frames = ZoneInfo("America/Chicago"), []
    place = dict(parish="P", campaign="C", as_of=SUBMITTED)
    read = SUBMITTED - timedelta(hours=6)
    part = dict(data_as_of=read, filters="Stage: To review.")
    body = census_xlsx({"rows": []}, zone, **place, **part)
    sheet = load_workbook(io.BytesIO(body))["Report information"]
    values = dict(sheet.iter_rows(values_only=True))
    assert values["ParishSoft data as of"] == datetime(2054, 10, 5, 3, 30)
    # And which part of the list they are (#4277).
    assert values["Filters"] == "Stage: To review."
    original = pdf_design.write_records

    def capture(output, frame, records, **options):
        """Keep the page frame, then draw as usual."""
        frames.append(frame)
        return original(output, frame, records, **options)

    monkeypatch.setattr(pdf_design, "write_records", capture)
    census_pdf({"rows": []}, zone, **place, **part)
    assert frames[0].details == (
        "0 changes in this file. Stage: To review.",
        "ParishSoft data as of October 5, 2054 at 3:30 AM CDT.",
    )


def test_csv_xlsx_and_pdf_carry_the_same_columns_and_rows():
    """One column set in every format (#966): CSV, XLSX and the PDF cards.

    The XLSX cells are the CSV's, but for a time, a date cell (#4067); the
    PDF cards have the same headings and values, only its Submitted time worded
    in the parish's date format.
    """
    zone = ZoneInfo("America/Chicago")
    # A formula-like name: the CSV guards it with an apostrophe, the XLSX
    # stores it as literal text and the PDF shows it as typed.
    given = rows()
    given[1] = shape(
        row(id="todo", handling="manual", field="suffix", family_name="=1+2")
    )
    result = select(given, CensusQuery(), administrator=False)
    table = list(csv.reader(io.StringIO(census_csv(result, zone).decode("utf-8-sig"))))
    book = workbook(result, zone)
    assert "'=1+2" in [values[0] for values in table]
    table = [[cell.removeprefix("'") for cell in values] for values in table]
    assert_same_rows(book["Census changes"], table, zone)
    formula_like = [
        cell
        for values in book["Census changes"].iter_rows()
        for cell in values
        if cell.value == "=1+2"
    ]
    assert formula_like and all(cell.data_type == "s" for cell in formula_like)
    drawn = {}
    original = pdf_design.write_records

    def capture(output, frame, records, **options):
        """Keep the cards the PDF lays out, then lay them out."""
        drawn.update(cards=list(records()), frame=frame)
        return original(output, frame, records, **options)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(pdf_design, "write_records", capture)
        body = census_pdf(
            result,
            zone,
            parish="Example Parish",
            campaign="Stewardship 2055",
            as_of=SUBMITTED,
        )
    assert body.startswith(b"%PDF-")
    assert tuple(table[0]) == HEADINGS
    # One card for each row, titled by its Family, with every other cell as it
    # is except the times, which the PDF words as dates.
    assert len(drawn["cards"]) == len(table) - 1
    for card, values in zip(drawn["cards"], table[1:], strict=True):
        cells = dict(zip(HEADINGS, values, strict=True))
        family, duid = cells.pop("Family"), cells.pop("Family DUID")
        assert card.title == f"{family} (DUID {duid})"
        shown = dict(card.fields)
        assert shown.pop("Submitted") == "Oct 5, 2054 9:30 AM"
        del cells["Submitted"], shown["Recorded at"], cells["Recorded at"]
        assert shown == cells
    assert drawn["frame"].eyebrow == "Example Parish · Stewardship 2055"
    assert drawn["frame"].details == ("3 changes in this file.",)
    # The card's order names every column but those in its title.
    ordered = [name for line in PDF_LINES for name in line]
    assert sorted((*ordered, "Family", "Family DUID")) == sorted(HEADINGS)


def test_shape_reads_the_latest_resolution():
    """The latest resolution's who, when and note reach the page and files."""
    when = datetime(2054, 10, 6, 15, tzinfo=UTC)
    shown = shape(
        row(
            handling="manual",
            execution="resolved_external",
            resolution_action="entered",
            resolution_note="Typed it in",
            resolution_at=when.isoformat(),
            resolution_by="staff@example.org",
        )
    )
    assert shown["status_label"] == "Entered by hand"
    assert shown["resolution_at"] == when
    text = census_csv({"rows": [shown]}, ZoneInfo("UTC")).decode("utf-8-sig")
    line = list(csv.reader(io.StringIO(text)))[1]
    assert line[14:] == [
        "staff@example.org",
        "2054-10-06T15:00:00+00:00",
        "Typed it in",
    ]
    # A resolution whose portal user is gone still says someone made it.
    gone = shape(row(resolution_action="ignored", resolution_at=when))
    assert gone["resolution_by"] == "Former portal user"


def test_a_bulk_review_covers_one_campaign():
    """A batch whose changes span two campaigns is refused before anything
    is admitted or written (only a crafted post can mix them)."""
    from types import SimpleNamespace

    from parishkit.stewardship.responses.census_review import one_campaign

    def proposal(campaign):
        """A stand-in proposal of ``campaign``."""
        return SimpleNamespace(submission=SimpleNamespace(campaign_id=campaign))

    assert one_campaign([proposal("a"), proposal("a")]) == "a"
    with pytest.raises(ValueError):
        one_campaign([proposal("a"), proposal("b")])
