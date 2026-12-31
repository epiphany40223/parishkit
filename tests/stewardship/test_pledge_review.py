"""Pledges without a database (#1686).

The financial stream's stage mapping, the Edit value's checks, how a row's
cells and files word a pledge, and which actions each stage offers on the
shared worklist. The decisions, the guard and the page against PostgreSQL
are in ``database/test_pledge_review_postgresql.py``.
"""

import io
from decimal import Decimal
from html import unescape
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.http import QueryDict
from django.utils.html import strip_tags

from parishkit.stewardship.accounts.templatetags.stewardship import clamped_value
from parishkit.stewardship.pipeline import (
    Decision,
    Placement,
    Stage,
    Stream,
    financial_placement,
)
from parishkit.stewardship.reports import pledge_review_views as views
from parishkit.stewardship.reports.financial import frequency_words
from parishkit.stewardship.reports.money import MoneyAmount
from parishkit.stewardship.reports.pledge_review import (
    DETAILS_HINT,
    SHARES_HINT,
    EditRefusal,
    PledgeDecisions,
    edited_shares,
    edited_value,
    in_force_shares,
    moved,
    placement,
)
from parishkit.stewardship.responses.financial import ShareOption
from parishkit.stewardship.responses.reviewed import pledge_shown
from parishkit.stewardship.web.review_worklist import (
    ANSWERED_AGAIN,
    TYPED_TWICE,
    build,
    counted_under,
)

from .pledge_samples import ONLINE, OTHER, SUBMITTED, item, pledge_row, review
from .test_empty_worklist_exports import stub_reads

STAFF = frozenset({"staff"})


@pytest.mark.parametrize(
    "decision,entered,expected",
    [
        (None, False, Placement(Stage.TO_REVIEW)),
        ("ignored", False, Placement(Stage.IGNORED, Decision.IGNORED)),
        ("accepted", False, Placement(Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED)),
        (
            "accepted_edited",
            False,
            Placement(Stage.TO_ENTER_BY_HAND, Decision.ACCEPTED_EDITED),
        ),
        ("accepted", True, Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED)),
        (
            "accepted_edited",
            True,
            Placement(Stage.ENTERED_BY_HAND, Decision.ACCEPTED_EDITED),
        ),
    ],
)
def test_financial_placement_maps_every_stored_state(decision, entered, expected):
    """The spec's Financial stream mapping, one stored state per row."""
    assert financial_placement(decision=decision, entered=entered) == expected


def test_financial_placement_without_arguments_is_to_review():
    """Callers that predate stored decisions (My review work) still read To review."""
    assert financial_placement() == Placement(Stage.TO_REVIEW)


@pytest.mark.parametrize(
    "decision,entered", [("approved", False), (None, True), ("ignored", True)]
)
def test_financial_placement_refuses_states_the_guard_never_stores(decision, entered):
    """An unknown decision, or a mark without an acceptance, is refused."""
    with pytest.raises(ValueError):
        financial_placement(decision=decision, entered=entered)


def test_a_changed_pledge_is_to_review_whatever_its_last_decision():
    """A decision no longer in force places nothing (rule 2)."""
    found = item("to_review", review("accepted", entered=True), in_force=False)
    assert placement(found) == Placement(Stage.TO_REVIEW)


def test_placement_must_agree_with_the_shared_selection():
    """SQL and Python derive the stage alike; a disagreement is a defect."""
    with pytest.raises(ValueError):
        placement(item("ignored", review("accepted")))


def fields(amount, frequency):
    """An Edit's posted editor fields."""
    return {"value_amount": [amount], "value_frequency": [frequency]}


@pytest.mark.parametrize(
    "amount,frequency,expected",
    [
        ("1200", "monthly", (Decimal("1200.00"), "monthly")),
        ("1,250.5", "annual", (Decimal("1250.50"), "annual")),
        ("0", "", (Decimal("0.00"), None)),
        ("0.00", "weekly", (Decimal("0.00"), "weekly")),
        ("999,999,999.99", "quarterly", (Decimal("999999999.99"), "quarterly")),
    ],
)
def test_an_edit_takes_the_family_forms_amounts(amount, frequency, expected):
    """The Family form's format and limit; a zero pledge may have no frequency."""
    assert edited_value(fields(amount, frequency)) == expected


@pytest.mark.parametrize(
    "amount,frequency,field",
    [
        ("12.345", "monthly", "value_amount"),
        ("-5", "monthly", "value_amount"),
        ("1000000000", "monthly", "value_amount"),
        ("", "monthly", "value_amount"),
        ("100", "", "value_frequency"),
    ],
)
def test_an_edit_value_is_refused_at_its_field(amount, frequency, field):
    """A correctable value names the field it is shown at."""
    with pytest.raises(EditRefusal) as refused:
        edited_value(fields(amount, frequency))
    assert refused.value.fields == (field,)


@pytest.mark.parametrize(
    "posted",
    [
        {"value_amount": ["1"]},
        {"value_amount": ["1", "2"], "value_frequency": [""]},
        {"value_amount": ["1"], "value_frequency": ["fortnightly"]},
    ],
)
def test_a_malformed_edit_is_a_plain_value_error(posted):
    """A missing, repeated or unknown field is a malformed form, not a field error."""
    with pytest.raises(ValueError) as refused:
        edited_value(posted)
    assert not isinstance(refused.value, EditRefusal)


# --- Share methods on an Edit (#2177) --------------------------------------

SHARE_OPTIONS = (
    ShareOption(ONLINE, "Online giving", False),
    ShareOption(OTHER, "Other", True),
)
RETIRED = "33333333-3333-4333-8333-333333333333"


def shares_posted(**fields):
    """The editor's posted share-method fields, each once, with the marker."""
    return {"value_shares": ["1"]} | {
        name.replace("ONLINE", ONLINE).replace("OTHER", OTHER): [value]
        for name, value in fields.items()
    }


def test_an_edits_share_methods_are_read_as_the_family_form_stores_them():
    """Ticked methods, with details for Other; a retired method in force may
    stay ticked with its text; a zero pledge has none; no marker leaves the
    share methods alone."""
    posted = shares_posted(
        value_share_ONLINE="on", value_share_OTHER="on", value_share_text_OTHER=" Gift "
    )
    kept = {RETIRED: "Old"}
    assert edited_shares(posted, SHARE_OPTIONS, kept, Decimal("10"), "weekly") == {
        ONLINE: "",
        OTHER: "Gift",
    }
    posted = shares_posted(value_share_ONLINE="on") | {f"value_share_{RETIRED}": ["on"]}
    assert edited_shares(posted, SHARE_OPTIONS, kept, Decimal("10"), "weekly") == {
        ONLINE: "",
        RETIRED: "Old",
    }
    # A kept retired method alone is the one chosen, as the dialog counts it.
    posted = {"value_shares": ["1"], f"value_share_{RETIRED}": ["on"]}
    assert edited_shares(posted, SHARE_OPTIONS, kept, Decimal("10"), "weekly") == {
        RETIRED: "Old"
    }
    assert edited_shares(shares_posted(), SHARE_OPTIONS, {}, Decimal("0"), "") is None
    assert edited_shares({}, SHARE_OPTIONS, {}, Decimal("10"), "weekly") is None


@pytest.mark.parametrize(
    ("posted", "field", "message"),
    [
        ({}, f"value_share_{ONLINE}", SHARES_HINT),
        ({"value_share_OTHER": "on"}, f"value_share_text_{OTHER}", DETAILS_HINT),
    ],
)
def test_share_methods_the_family_form_refuses_are_refused_at_their_field(
    posted, field, message
):
    """None ticked above zero, or Other without details, at its field."""
    with pytest.raises(EditRefusal) as refused:
        edited_shares(
            shares_posted(**posted), SHARE_OPTIONS, {}, Decimal("10"), "weekly"
        )
    assert (refused.value.fields, refused.value.message) == ((field,), message)


@pytest.mark.parametrize(
    "posted",
    [
        {f"value_share_{RETIRED}": ["on"]},
        {f"value_share_{ONLINE}": ["1"]},
        {f"value_share_text_{ONLINE}": ["x"]},
        {"value_share": ["on"]},
        {"value_shares": ["yes"]},
        {"value_shares": None, f"value_share_{ONLINE}": ["on"]},
    ],
)
def test_a_forged_share_method_field_is_a_plain_value_error(posted):
    """A method neither offered nor in force, another checkbox value, details
    for a method without them, or an unknown field: a malformed form."""
    posted = {
        name: value
        for name, value in ({"value_shares": ["1"]} | posted).items()
        if value is not None
    }
    with pytest.raises(ValueError) as refused:
        edited_shares(
            posted,
            SHARE_OPTIONS,
            {},
            Decimal("10"),
            "weekly",
        )
    assert not isinstance(refused.value, EditRefusal)


def test_the_share_methods_in_force_are_an_edits_else_the_familys():
    """An Edit's share methods count only while it is in force."""
    family = {ONLINE: ""}
    edited = review("accepted_edited", amount=Decimal("5"), frequency="weekly")
    assert in_force_shares(item("to_enter_by_hand", edited), family) == family
    edited.reviewed_shares = {OTHER: "Gift"}
    assert in_force_shares(item("to_enter_by_hand", edited), family) == {OTHER: "Gift"}
    changed = item("to_review", edited, in_force=False)
    assert in_force_shares(changed, family) == family


def edited_row(shares, amount="1300.00"):
    """A row whose Edit in force has ``shares``."""
    return pledge_row(
        item(
            "to_enter_by_hand",
            review(
                "accepted_edited",
                amount=Decimal(amount),
                frequency="monthly" if Decimal(amount) else None,
                shares=shares,
            ),
        )
    )


def test_an_edits_share_methods_show_beside_the_familys_and_are_to_enter():
    """The Reviewer's value has them under its amount, the files and the
    editor carry them; a method neither offered nor in the Family's answer
    reads as an unavailable one."""
    row = edited_row({OTHER: "Bonds", RETIRED: ""})
    assert str(views.reviewer_value(row)) == (
        '$1,300.00 a year, <br><span class="nowrap">Monthly ($108.33 each)</span>'
        '<br><span class="help">Other: Bonds, '
        "Unavailable share method</span>"
    )
    assert views.to_enter(row)[2] == "Other: Bonds, Unavailable share method"
    # A method with a short label is named by it in the cell (#2198), in
    # full in the files and the editor's choices.
    online = edited_row({ONLINE: ""})
    assert 'aria-hidden="true">Online</span>' in str(views.reviewer_value(online))
    assert views.to_enter(online)[2] == "Online giving"
    assert views.edit_choices(online)[0]["label"] == "Online giving"
    choices = views.edit_choices(row)
    assert [(c["id"], c["checked"], c["text"], c["retired"]) for c in choices] == [
        (ONLINE, False, "", False),
        (OTHER, True, "Bonds", False),
        (RETIRED, True, "", True),
    ]
    # An edited zero pledge has no share methods to enter.
    zero = edited_row(None, amount="0.00")
    assert views.to_enter(zero) == ("$0.00", "No frequency", "")
    assert views.reviewed_shares(zero) is None


def test_the_reviewed_form_draws_an_edits_share_methods():
    """The reviewer's share methods when the Edit changed them, else the
    Family's; an edited zero pledge none."""
    entry = {"shown": "reviewer"}
    answer = {
        "annual_pledge": "1200.00",
        "frequency": "weekly",
        "shares": {ONLINE: ""},
        "cannot_give": False,
    }
    edited = review("accepted_edited", amount=Decimal("1300.00"), frequency="monthly")
    assert pledge_shown(entry, answer, edited)["shares"] == {ONLINE: ""}
    edited.reviewed_shares = {OTHER: "Gift"}
    assert pledge_shown(entry, answer, edited)["shares"] == {OTHER: "Gift"}
    edited.reviewed_annual_pledge = Decimal("0.00")
    assert pledge_shown(entry, answer, edited)["shares"] == {}


def test_cells_show_the_familys_answer_and_the_reviewers_value():
    """Family's answer keeps the Family's pledge; the edit is beside it.

    The cell names each share method by its short label, the full label its
    tooltip and what a screen reader hears (#2198); the files keep the full
    labels (``to_enter``).
    """
    row = pledge_row()
    assert str(views.family_answer(row)) == (
        '$1,200.00 a year, <br><span class="nowrap">Weekly ($23.08 each)</span>'
        '<br><span class="help"><span title="Online giving">'
        '<span aria-hidden="true">Online</span><span class="visually-hidden">'
        "Online giving</span></span>, Other: Stock gift</span>"
    )
    assert views.reviewer_value(row) == (
        '$1,300.00 a year, <br><span class="nowrap">Monthly ($108.33 each)</span>'
    )
    assert views.to_enter(row) == (
        "$1,300.00",
        "Monthly",
        "Online giving, Other: Stock gift",
    )


@pytest.mark.parametrize(
    "cents,frequency,said",
    [
        (240000, "monthly", "$2,400.00 a year, Monthly ($200.00 each)"),
        (100000, "quarterly", "$1,000.00 a year, Quarterly ($250.00 each)"),
        # Not divided evenly: rounded as the Family form rounds it.
        (50000, "weekly", "$500.00 a year, Weekly ($9.62 each)"),
        # One payment is the year's amount, so it isn't said twice.
        (72000, "annual", "$720.00 a year, Annual"),
        (0, "monthly", "$0.00 a year, Monthly"),
        (0, None, "$0.00, No frequency"),
    ],
)
def test_the_amount_says_it_is_for_the_whole_year(cents, frequency, said):
    """The Family's answer and an Edit's value read alike (#4460), and as the
    Family's page and Review one at a time word the frequency."""
    own = pledge_row(
        item("to_review"), annual=MoneyAmount(cents), frequency=frequency, shares=[]
    )
    assert strip_tags(views.family_answer(own)) == said
    edit = review("accepted_edited", amount=Decimal(cents) / 100, frequency=frequency)
    edited = pledge_row(item("to_enter_by_hand", edit))
    assert strip_tags(views.reviewer_value(edited)) == said
    (row,) = views.decorate([edited])
    _amount, label, payment = row["reviewer_parts"]
    assert said.endswith(frequency_words(label, payment))
    # The files keep the bare amount and frequency under their headings.
    assert views.to_enter(edited)[:2] == (MoneyAmount(cents).display, label)


def test_a_pledge_takes_three_lines_and_needs_no_show_all():
    """Its amount, payment and share methods each start a line (#4460), so
    only one with a line that wraps gets Show all, whose room is kept; what
    a Family typed never counts as such lines."""
    online = {"id": ONLINE, "label": "Online giving", "short": "Online", "text": ""}
    drawn = clamped_value(views.family_answer(pledge_row(shares=[online])), "tip")
    assert (drawn["lined"], drawn["long"]) == (True, False)
    talk = [{"id": OTHER, "label": "Other", "short": "Other", "text": "Stock " * 9}]
    drawn = clamped_value(views.family_answer(pledge_row(shares=talk)), "tip")
    assert (drawn["lined"], drawn["long"]) == (True, True)
    # "Online, Other: Stock gift" is wider than "Weekly ($23.08 each)", which
    # is what the narrow column fits.
    drawn = clamped_value(views.family_answer(pledge_row()), "tip")
    assert (drawn["lined"], drawn["long"]) == (True, True)
    drawn = clamped_value("Ann<br>" * 5, "tip")
    assert (drawn["lined"], drawn["long"]) == (False, False)
    assert clamped_value("x" * 29, "tip")["long"] is True


def test_a_confirmed_pledge_whose_amount_changed_counts_at_its_flag_too():
    """So a check that finds the change moves that Stage choice's count."""
    changed, plain = views.decorate(
        [pledge_row(amount_now=Decimal("2400.00")), pledge_row()]
    )
    assert counted_under(changed)[1:] == ["amount_changed", "all"]
    assert counted_under(plain)[1:] == ["all"]


def test_the_pledge_to_enter_is_the_familys_without_an_edit():
    """An accepted pledge carries the Family's answer forward."""
    row = pledge_row(item("to_enter_by_hand", review("accepted")))
    assert views.reviewer_value(row) == ""
    assert views.to_enter(row) == (
        "$1,200.00",
        "Weekly",
        "Online giving, Other: Stock gift",
    )


def test_a_family_that_cannot_contribute_enters_a_zero_pledge():
    """Cannot contribute is its own answer, entered as no pledge."""
    row = pledge_row(
        item("to_review"), cannot_give=True, annual=MoneyAmount(0), frequency=None
    )
    assert views.family_answer(row) == "Cannot contribute"
    assert views.to_enter(row) == ("$0.00", "No frequency", "")


def test_a_changed_pledge_shows_no_edit_or_last_decision():
    """An Edit not in force is not the Reviewer's value, and the row says why."""
    found = item(
        "to_review",
        review("accepted_edited", amount=Decimal("5.00"), frequency="annual"),
        in_force=False,
    )
    row = pledge_row(found)
    assert views.reviewer_value(row) == ""
    (decorated,) = views.decorate([row])
    assert decorated["decided_by"] == "" and decorated["note"] == ""
    assert views.CHANGED in str(views._stage_line(row, ""))
    # The files say it too: beside the Stage, or on a card, whose Stage is its chip,
    # at Decision. No file gives the decision that no longer counts (#4322).
    (line,) = views.export_rows([row], ZoneInfo("UTC"))
    cells = dict(zip(views.HEADINGS, line, strict=True))
    label = row["placement"].stage.label
    assert (cells["Stage"], cells["Decision"]) == (f"{label}. {views.CHANGED}", "")
    assert cells["Last decision"] == cells["Note"] == ""
    (card,) = views.card_cells([row], [line])
    cells = dict(zip(views.HEADINGS, card, strict=True))
    assert (cells["Stage"], cells["Decision"]) == (label, views.CHANGED)


@pytest.mark.parametrize("in_force", [False, True], ids=["changed", "accepted"])
def test_a_pledge_changed_after_its_mark_says_not_to_add_a_second(in_force):
    """On the row and in every file, and still once the new answer is accepted, when
    somebody types it (#4358)."""
    stage = "to_enter_by_hand" if in_force else "to_review"
    row = pledge_row(item(stage, review(), in_force=in_force), changed_entered=True)
    words = views.CHANGED_ENTERED
    assert words in unescape(str(views._stage_line(row, "")))
    (line,) = views.export_rows([row], ZoneInfo("UTC"))
    cells = dict(zip(views.HEADINGS, line, strict=True))
    assert cells["Stage"] == f"{row['placement'].stage.label}. {words}"
    (card,) = views.card_cells([row], [line])
    cells = dict(zip(views.HEADINGS, card, strict=True))
    assert cells["Decision"] == (f"Accepted. {words}" if in_force else words)


def test_only_a_pledge_that_holds_the_mark_is_marked():
    """For its live tag: not one whose answer changed since (#4358)."""
    held = item("entered_by_hand", review(entered=True))
    changed = item("to_review", review(entered=True), in_force=False)
    rows = [pledge_row(found) for found in (held, changed, item("to_review"))]
    assert [row["marked"] for row in views.decorate(rows)] == [True, False, False]


def test_several_marked_pledges_are_counted():
    """Marked ones before one that the Family changed and one that only changed."""
    service = PledgeDecisions(None, None, namer=str)
    whys = {"a": None, "b": ANSWERED_AGAIN, "c": TYPED_TWICE, "d": TYPED_TWICE}
    service._why = lambda action, response, version, items: whys[response]

    def stale(*sent, items=()):
        """The refusal's name, reason, count and whether a row is left."""
        ids = dict.fromkeys(sent, 1)
        found = service._stale(None, ids, {i: i for i in ids}, dict(items), {})
        return found.name, found.because, found.count, found.left

    assert stale(*"abcd") == ("c", TYPED_TWICE, 2, False)
    assert stale(*"ab") == ("b", ANSWERED_AGAIN, 1, False)
    assert stale("a") == ("a", None, 1, False)
    kept = SimpleNamespace(sequence=1, checks=0)
    assert stale("c", "e", items={"e": kept}) == ("c", TYPED_TWICE, 1, True)


def test_a_late_pledges_file_says_so():
    """In the Stage, whose words may say more, or on a card, whose Stage is its
    chip, after the Submitted time (#4329)."""
    zone, late = ZoneInfo("UTC"), "Late: after the campaign closed."

    def said(row):
        """Stage and Submitted in the CSV's cells, then on the PDF's card."""
        lines = views.export_rows([row], zone)
        cells = (*lines, *views.card_cells([row], lines))
        return [
            tuple(line[views.HEADINGS.index(name)] for name in ("Stage", "Submitted"))
            for line in cells
        ]

    row = pledge_row(item("to_review"))
    label = row["placement"].stage.label
    ((stage, submitted), card) = said(row)
    assert stage == label and card == (label, submitted)
    assert said(row | {"late": True}) == [
        (f"{label}. {late}", submitted),
        (label, f"{submitted}. {late}"),
    ]
    changed = item(
        "to_review",
        review("accepted_edited", amount=Decimal("5.00"), frequency="annual"),
        in_force=False,
    )
    ((stage, _), _card) = said(pledge_row(changed) | {"late": True})
    assert stage == f"{label}. {views.CHANGED} {late}"


def test_an_item_moved_with_its_version_or_its_stage():
    """The stage counts only where the page sent one (#4406)."""
    found = item("to_review")
    assert moved(None, 0, None)
    assert moved(found, 1, "to_review")
    assert moved(found, 0, "to_enter_by_hand")
    assert not moved(found, 0, "to_review")
    assert not moved(found, 0, None)


def test_rows_post_their_response_version_and_stage():
    """The row's id is the Family's current response; its version the item's."""
    row = pledge_row()
    (decorated,) = views.decorate([row])
    assert decorated["id"] == str(row["item"].submission_id)
    assert decorated["version"] == 1
    assert decorated["seen_stage"] == row["placement"].stage.value
    assert (decorated["edit_amount"], decorated["edit_frequency"]) == (
        "1300.00",
        "monthly",
    )
    fresh = views.decorate([pledge_row(item())])[0]
    assert (fresh["version"], fresh["edit_amount"], fresh["edit_frequency"]) == (
        0,
        "1200.00",
        "weekly",
    )


@pytest.mark.parametrize(
    "stage,latest,offered",
    [
        ("to_review", None, ["accept", "edit", "ignore"]),
        ("ignored", review("ignored"), ["back_to_review"]),
        ("to_enter_by_hand", review("accepted"), ["back_to_review", "entered_by_hand"]),
        # Back to review undoes a terminal step (#1840); Entered by hand
        # again on Entered incorrectly waits for #1737.
        ("entered_by_hand", review("accepted", entered=True), ["back_to_review"]),
    ],
)
def test_each_stage_offers_its_role_tables_actions(stage, latest, offered):
    """Staff see the stream's actions at each stage; a selected one is drawn so."""
    row = views.decorate([pledge_row(item(stage, latest))])
    worklist = build(
        Stream.FINANCIAL,
        row,
        STAFF,
        prefix="pledges",
        action="/admin/reports/financial/pledges/",
        columns=views.COLUMNS,
        stage=stage,
        counts={stage: 1},
        stages=views.STAGES,
        baseline=False,
    )
    icons = worklist.rows[0]["icons"]
    assert [icon["decide"] for icon in icons if icon["active"]] == offered
    assert not worklist.add
    assert [choice["value"] for choice in worklist.bulk] == [
        "accept",
        "ignore",
        "back_to_review",
        "entered_by_hand",
    ]


def test_a_ministry_leader_is_offered_nothing():
    """No Ministry leader decides on a pledge (and the page denies them first)."""
    row = views.decorate([pledge_row(item())])
    worklist = build(
        Stream.FINANCIAL,
        row,
        frozenset({"ministry_leader"}),
        prefix="pledges",
        action="/x/",
        columns=views.COLUMNS,
        stage="to_review",
        counts={},
        stages=views.STAGES,
    )
    assert worklist.rows[0]["icons"] == [] and worklist.bulk == []


def test_the_search_never_travels_in_an_address():
    """A GET takes the Stage and table choices only; a name search is POST only."""
    assert (
        views._choices(
            QueryDict("stage=to_enter_by_hand"), export=False, private=False
        )[0]
        == "to_enter_by_hand"
    )
    with pytest.raises(ValueError):
        views._choices(QueryDict("search=Smith"), export=False, private=False)
    stage, extra = views._choices(
        QueryDict("search=Smith&stage=all"), export=False, private=True
    )
    assert (stage, extra["search"]) == ("all", "Smith")
    with pytest.raises(ValueError):
        views._choices(QueryDict("stage=updating"), export=False, private=True)


def test_the_files_put_parishsoft_status_right_after_the_family():
    """The status describes the name, so it follows it, before the DUID
    (UX conventions, "Members and Families no longer in ParishSoft", #2107)."""
    assert views.HEADINGS[:3] == ("Family", "ParishSoft status", "Family DUID")
    # The PDF's card names every column but those in its title and chip.
    ordered = [name for line in views.PDF_LINES for name in line]
    assert sorted((*ordered, "Family", "Family DUID", "Stage")) == sorted(
        views.HEADINGS
    )
    zone = ZoneInfo("America/Chicago")
    (line,) = views.export_rows([pledge_row(family_name=None)], zone)
    assert line[:3] == ("", "Not in ParishSoft", "101")


def test_the_files_name_every_column_once():
    """CSV rows hold the headings' values in order, cents kept."""
    zone = ZoneInfo("America/Chicago")
    (line,) = views.export_rows([pledge_row()], zone)
    assert dict(zip(views.HEADINGS, line, strict=True)) == {
        "Family": "Smith, Ann and Bob",
        "ParishSoft status": "",
        "Family DUID": "101",
        "Annual pledge": "$1,200.00",
        "Frequency": "Weekly",
        "Share methods": "Online giving, Other: Stock gift",
        "Reviewer's annual pledge": "$1,300.00",
        "Reviewer's frequency": "Monthly",
        # The Edit left the Family's share methods (#2177).
        "Reviewer's share methods": "",
        "Annual pledge to enter": "$1,300.00",
        "Frequency to enter": "Monthly",
        "Share methods to enter": "Online giving, Other: Stock gift",
        "ParishSoft annual pledge": "",
        "Stage": "To enter by hand",
        "Decision": "Accepted (edited)",
        "Entered by": "",
        "Entered at": "",
        "Submitted": "2054-10-06T10:30:00-05:00",
        "Last decision": "staff@example.org",
        "Last decision at": "2054-10-06T10:30:00-05:00",
        "Note": "Checked with the Family",
    }


@pytest.mark.parametrize(
    "amount,message",
    [
        ("", "Enter an annual pledge."),
        ("1000000000", "Enter an annual pledge under $1,000,000,000."),
        ("12.345", "Enter a dollar amount, like 1200 or 1200.50."),
    ],
)
def test_an_edit_amount_is_refused_in_the_family_forms_words(amount, message):
    """A blank amount, the limit and the format are each said as the form says."""
    with pytest.raises(EditRefusal) as refused:
        edited_value(fields(amount, "monthly"))
    assert refused.value.message == message


def test_only_accepted_pledges_name_a_pledge_to_enter_in_the_files():
    """At To review and Ignored the files leave the "to enter" columns blank."""
    zone = ZoneInfo("America/Chicago")
    for found in (item(), item("ignored", review("ignored"))):
        (line,) = views.export_rows([pledge_row(found)], zone)
        cells = dict(zip(views.HEADINGS, line, strict=True))
        assert cells["Annual pledge to enter"] == cells["Frequency to enter"] == ""


@pytest.mark.parametrize(
    "found,body",
    [
        (
            item("entered_by_hand", review("accepted", entered=True)),
            "Entered by hand is undone: the item goes back to To enter by hand, "
            "with its decision kept. Say why.",
        ),
        (
            item(
                "entered_incorrectly",
                review("accepted", entered=True),
                base="entered_by_hand",
                check="entered_incorrectly",
            ),
            "Entered incorrectly is undone: the item goes back to To enter by "
            "hand, with its decision kept. Say why.",
        ),
        # Only a marked pledge is Confirmed (#1890), so no Confirmed pledge
        # goes back to To review any more.
        (
            item(
                "confirmed",
                review("accepted", entered=True),
                base="entered_by_hand",
                check="confirmed",
            ),
            "Confirmed is undone: the item goes back to To enter by hand, with "
            "its decision kept. Say why.",
        ),
    ],
)
def test_a_terminal_pledges_back_to_review_needs_a_note(found, body):
    """Back to review on a terminal pledge (#1840): the note is required (the
    reopen choice), the dialog says where it goes, and a bulk Back to review
    asks for the note while the row is ticked."""
    rows = views.decorate([pledge_row(found)])
    worklist = build(
        Stream.FINANCIAL,
        rows,
        STAFF,
        prefix="pledges",
        action="/admin/reports/financial/pledges/",
        columns=views.COLUMNS,
        stage=found.stage,
        counts={found.stage: 1},
        stages=views.STAGES,
        baseline=False,
    )
    row = worklist.rows[0]
    (back,) = [icon for icon in row["icons"] if icon["active"]]
    assert back["decide"] == "back_to_review"
    assert back["choice"] == "reopen" and back["body"] == body
    assert row["choice"] == "reopen"


@pytest.mark.parametrize("fmt", ["xlsx", "pdf"])
def test_a_download_is_given_the_commitment_period(monkeypatch, fmt):
    """The campaign's own, in the parish's date format (#4334)."""
    given = []
    stub_reads(monkeypatch, views, date_format="iso")
    monkeypatch.setattr(
        views,
        f"pledges_{fmt}",
        lambda rows, zone, **details: given.append(details),
    )
    views.export_body(uuid4(), [], fmt, ZoneInfo("UTC"))
    assert [each["period"] for each in given] == ["2055-01-01 – 2055-12-31"]


def test_the_files_say_which_stage_they_are(monkeypatch):
    """Under the PDF's title and on the XLSX's information sheet, never the search
    text, which may name a Family (#4277)."""
    from openpyxl import load_workbook

    from parishkit.stewardship.reports import pdf_design
    from parishkit.stewardship.reports.file_filters import NARROWED

    given = dict(parish="P", campaign="C", as_of=SUBMITTED)
    words = f"Stage: To enter by hand. {NARROWED}"
    zone, frames = ZoneInfo("America/Chicago"), []
    body = views.pledges_xlsx([pledge_row()], zone, filters=words, **given)
    sheet = load_workbook(io.BytesIO(body))["Report information"]
    assert dict(sheet.iter_rows(values_only=True))["Filters"] == words
    monkeypatch.setattr(
        pdf_design,
        "write_records",
        lambda output, frame, records, **options: frames.append(frame),
    )
    views.pledges_pdf([pledge_row()], zone, filters=words, **given)
    views.pledges_pdf([pledge_row()], zone, **given)
    assert [frame.details for frame in frames] == [
        (f"1 pledge in this file. {words}",),
        ("1 pledge in this file.",),
    ]
