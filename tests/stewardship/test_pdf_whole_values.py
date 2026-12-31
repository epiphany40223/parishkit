"""No list's PDF breaks an amount, DUID, phone, date or email over two lines (#4042).

Staff type from these files into ParishSoft, so half a number reads as another
number. Each list is drawn from made-up rows as long as real ones, and every value
must be found whole in one drawn line, whether the list is a table or cards.
"""

import io
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from html import unescape
from zoneinfo import ZoneInfo

import pytest

from parishkit.stewardship.reports import (
    census_changes,
    limitations,
    pdf_design,
    pledge_review_views,
    questions,
    renewals,
)
from parishkit.stewardship.reports.directory_rendering import directory_pdf
from parishkit.stewardship.reports.information_rendering import (
    information_pdf,
    information_records,
)
from parishkit.stewardship.reports.money import MoneyAmount
from parishkit.stewardship.web import dates

from . import pledge_samples
from .census_factory import row as census_row
from .census_factory import shape
from .test_directory_rendering import document as directory
from .test_directory_rendering import item as family
from .test_export_columns import NO_PDF_TABLE, PAGE_CASES
from .test_limitations_report import result as limitations_result
from .test_ministry_followup_exports import document as requests
from .test_renewals import row as renewal_row

ZONE = ZoneInfo("America/Chicago")
WHEN = datetime(2026, 12, 30, 18, 58, tzinfo=UTC)
CONTEXT = dict(parish="P", campaign="C", as_of=WHEN)
NAME = "Featherstonehaugh, Maximiliana and Christopher"
EMAIL = "maximiliana.featherstone@mail.example.org"
PHONE = "+1 (555) 555-0100 ext. 1234"
SENTENCE = f"Call {PHONE} or write {EMAIL} before December 30, 2026: $125,000.00"
IDS = {"family_name": NAME, "family_duid": 123456}
DAY, TIME = "Dec 30, 2026", "12:58 PM"


def pledges():
    """Pledges: an edited one to enter, and one entered."""
    edited = pledge_samples.review(
        "accepted_edited", amount=Decimal("125000.00"), frequency="quarterly"
    )
    entered = pledge_samples.review(entered=True)
    rows = [
        pledge_samples.pledge_row(
            pledge_samples.item("to_enter_by_hand", edited),
            annual=MoneyAmount(1250000),
            submitted_at=WHEN,
            **IDS,
        ),
        pledge_samples.pledge_row(
            pledge_samples.item("entered_by_hand", entered), frequency="monthly"
        ),
    ]
    body = pledge_review_views.pledges_pdf(rows, ZONE, **CONTEXT)
    amounts = ("$125,000.00", "$12,500.00", "$1,200.00")
    return body, (*amounts, "123456", "Quarterly", DAY, TIME, "staff@example.org")


def census():
    """Census changes: a phone, and an email with its decision."""
    common = dict(IDS, entity_key="654321", submitted_at=WHEN)
    rows = [
        shape(census_row(**common, submitted_value=PHONE)),
        shape(census_row(**common, field="email", submitted_value=EMAIL)),
    ]
    body = census_changes.census_pdf({"rows": rows}, ZONE, **CONTEXT)
    return body, (PHONE, EMAIL, "123456", "654321", DAY, TIME)


def renewal():
    """Memberships to renew."""
    ids = dict(IDS, member_duid=654321, member_name="Featherstonehaugh, Maximiliana")
    row = renewal_row(**ids, submitted_at=WHEN, end_date=date(2027, 9, 30))
    body = renewals.renewals_pdf([row], ZONE, filters="F", **CONTEXT)
    whole = ("123456", "654321", "Sep 30, 2027", DAY, TIME, "Featherstonehaugh,")
    return body, whole


def answers():
    """Answers to your questions: a written answer with every kind of value."""
    row = dict(IDS, question_words="Q?", answer_words=SENTENCE, submitted_at=WHEN)
    body = questions.answers_pdf([row], ZONE, filters="F", **CONTEXT)
    return body, (PHONE, EMAIL, "December 30, 2026:", "$125,000.00", "123456", DAY)


def limitation():
    """Limitations: both parts, with the Family's phones and emails (#4386)."""
    raw = limitations_result()
    decided = {"decision": "accepted", "in_force": True, "note": "Called"}
    decided |= {"decided_by": EMAIL, "decided_at": str(WHEN)}
    common = IDS | decided | {"submitted_at": str(WHEN)}
    common |= {"phones": f"Maximiliana (Mobile): {PHONE}"}
    common |= {"emails": f"Maximiliana: {EMAIL}"}
    raw["members"][0] |= common | {"member_duid": 654321}
    raw["families"][0] |= common
    shaped = limitations.shape_result(raw)
    body = limitations.limitations_pdf(shaped, ZONE, **CONTEXT)
    return body, ("123456", "654321", DAY, TIME, PHONE, EMAIL)


def ministry():
    """Ministry requests, with a contact's longest details."""
    document = requests(roster=True)
    at = document.headings.index
    row = list(document.rows[0])
    row[at("Email")], row[at("Phones")] = EMAIL, f"mobile: {PHONE}"
    row[at("Family DUID")], row[at("Submitted")] = "123456", WHEN
    output = io.BytesIO()
    information_pdf(replace(document, rows=(tuple(row),)), output)
    return output.getvalue(), (
        PHONE,
        EMAIL,
        "123456",
        "DUID 12345",
        "December 30, 2026",
    )


def codes(*, dated=False):
    """The Family-code directory with phones; ``dated`` adds response dates."""
    head = {"name": "Maximiliana Featherstonehaugh", "first": "M", "last": "F"}
    document = directory(
        [
            family(
                family_duid=123456,
                heads=[head | {"emails": [{"value": EMAIL, "valid": True}]}],
                phones=[dict(owner=head["name"], kind="mobile", value=PHONE)],
            )
        ],
        reach="neither",
    )
    if dated:
        headings = ("Form opened", "First submitted", "Last submitted")
        document = replace(
            document,
            headings=(*document.headings, *headings),
            rows=tuple((*row, *[WHEN.astimezone(ZONE)] * 3) for row in document.rows),
        )
    output = io.BytesIO()
    directory_pdf(document, output)
    whole = (PHONE, EMAIL, "123456", "ABCDEFGH")
    return output.getvalue(), (*whole, DAY, TIME) if dated else whole


LISTS = {
    "pledges_to_enter": pledges,
    "census_changes": census,
    "memberships_to_renew": renewal,
    "question_answers": answers,
    "limitations": limitation,
    "ministry_followup": ministry,
    "family_directory": codes,
    "family_directory with dates": lambda: codes(dated=True),
}


@pytest.fixture
def drawn(monkeypatch):
    """Every string the PDFs of a test draw."""
    lines, text = [], pdf_design.Canvas.text

    def keep(canvas, x, y, value, *args, **options):
        """Keep the string, then draw it."""
        lines.append(value)
        return text(canvas, x, y, value, *args, **options)

    monkeypatch.setattr(pdf_design.Canvas, "text", keep)
    return lines


def test_every_page_download_with_a_pdf_is_measured():
    """A new list's PDF must join ``LISTS``."""
    assert set(PAGE_CASES) - NO_PDF_TABLE <= set(LISTS)


@pytest.mark.parametrize("name", LISTS)
def test_no_list_breaks_a_value(drawn, monkeypatch, name):
    """Each value is whole in one drawn line."""
    monkeypatch.setattr(
        "parishkit.stewardship.reports.limitation_worklist.address_actors",
        lambda addresses: {},
    )
    body, whole = LISTS[name]()
    assert body.startswith(b"%PDF")
    for value in whole:
        assert any(value in line for line in drawn), (value, drawn)


@pytest.mark.parametrize("style", dates.FORMATS)
def test_a_date_or_time_with_spaces_wraps_as_one_word(style):
    """In every parish date format, however narrow the column."""
    text = dates.format_instant(WHEN, ZONE, style, compact=True)
    day = dates.format_date(date(2026, 12, 30), style, compact=True)
    clock = dates.format_time(WHEN.astimezone(ZONE), style)
    width = max(pdf_design.text_width(part, 9) for part in (day, clock)) + 1
    lines = pdf_design.wrap_text(text, width, 9)
    assert [line.strip() for line in lines] == [day, clock]


def test_a_value_too_wide_for_its_column_breaks_between_its_words():
    """And still loses nothing."""
    lines = pdf_design.wrap_text(PHONE, pdf_design.text_width("555-0100", 9) + 1, 9)
    assert "555-0100" in [line.strip() for line in lines]
    assert "".join(lines) == PHONE


def test_columns_get_what_they_need_then_share_by_weight():
    """A light column is as wide as its longest word; the rest goes by weight."""
    table = pdf_design.Table.fitted(
        ("A", "B", "C"), [("$125,000.00", "x", "y")], (0, 1, 3)
    )
    need, second, third = table.widths
    assert table.whole and sum(table.widths) == pytest.approx(pdf_design.BODY_WIDTH)
    assert third == pytest.approx(3 * second)
    size = pdf_design.BODY_SIZE
    assert 0 < need - pdf_design.text_width("$125,000.00", size) < 12
    assert table.cells(("$125,000.00", "x", "y"))[0] == ["$125,000.00"]


def test_only_the_widest_columns_give_way_on_a_full_page():
    """Two endless words share what the amount leaves, and nothing overflows."""
    row = ("$125,000.00", "x" * 200, "y" * 300, "z" * 400)
    table = pdf_design.Table.fitted(("A", "B", "C", "D"), [row], (1, 1, 1, 1))
    assert not table.whole
    assert sum(table.widths) == pytest.approx(pdf_design.BODY_WIDTH)
    first, *others = table.widths
    assert len(set(others)) == 1 and others[0] > first
    assert table.cells(row)[0] == ["$125,000.00"]


def test_one_endless_word_leaves_the_other_columns_their_width():
    """It takes a third of the page, and the rest is shared by weight as ever."""
    row = ("$125,000.00", "A question", "x" * 200)
    table = pdf_design.Table.fitted(("A", "B", "C"), [row], (1, 3, 1))
    assert not table.whole
    assert sum(table.widths) == pytest.approx(pdf_design.BODY_WIDTH)
    assert table.widths[2] == pytest.approx(pdf_design.BODY_WIDTH / 3)
    assert table.widths[1] == pytest.approx(3 * table.widths[0])


@pytest.mark.parametrize("value", [DAY, PHONE, TIME])
@pytest.mark.parametrize("marks", ["()", "[]", '""', "''"])
def test_a_value_in_brackets_or_quotes_is_still_one_word(value, marks):
    """And so are its marks."""
    marked = f"{marks[0]}{value}{marks[1]}"
    width = pdf_design.text_width(marked, 9) + 1
    lines = pdf_design.wrap_text(f"Call by {marked}", width, 9)
    assert lines[-1] == marked


@pytest.mark.parametrize("roster", [True, False])
def test_ministry_cards_are_titled_by_the_member(roster):
    """In Staff's file and a leader's, whose Family is blank; a New Member by name."""
    _, *cards = information_records(requests(roster=roster, lean=not roster))
    assert [card.title for card in cards] == [
        "Example, Pat (DUID 12345)",
        "Sample, Lee (DUID 23456)",
        "Gone, Old (DUID 34567)",
        "New, Kid (New Member)",
    ]


def test_a_blank_name_gives_way_to_the_next():
    """A card is titled by whatever names its record."""
    titles = {
        (("Family", ""), ("Family DUID", ""), ("Member", "Lee, Bo")): "Lee, Bo",
        (("Family", ""), ("Family DUID", "7"), ("Member", "Lee, Bo")): "DUID 7",
    }
    for pairs, title in titles.items():
        assert pdf_design.detail_record(pairs).title == title


def pledge_card(monkeypatch, row):
    """The one card of ``row``'s PDF, and its lines as (label or heading, text,
    the label beside it)."""
    cards, write = [], pdf_design.write_records

    def keep(output, frame, records, **options):
        """Keep the cards, then write them."""
        cards.extend(records())
        return write(output, frame, records, **options)

    monkeypatch.setattr(pdf_design, "write_records", keep)
    pledge_review_views.pledges_pdf([row], ZONE, **CONTEXT)
    [card] = cards
    return card, [
        (line.label or line.kind, line.text, line.right and line.right[0])
        for line in pdf_design.record_body(card)
    ]


def test_a_pledge_card_opens_with_what_is_typed(monkeypatch):
    """The pledge to enter first, then the Family's answer under its heading."""
    card, lines = pledge_card(monkeypatch, pledge_samples.pledge_row(**IDS))
    assert (card.title, card.tag) == (f"{NAME} (DUID 123456)", "To enter by hand")
    shares = "Online giving, Other: Stock gift"
    assert lines[:5] == [
        ("Annual pledge to enter", "$1,300.00", "Frequency to enter"),
        ("Share methods to enter", shares, None),
        ("sub", pledge_review_views.PDF_ANSWER, None),
        ("Annual pledge", "$1,200.00", "Frequency"),
        ("Share methods", shares, "Submitted"),
    ]


@pytest.mark.parametrize(
    ("stage", "words"),
    [
        ("to_review", "None yet: To review"),
        ("conflict", "None yet: Conflict"),
        ("ignored", "None: Ignored"),
    ],
)
def test_a_pledge_with_nothing_to_enter_says_so_first(monkeypatch, stage, words):
    """The Family's amount never stands where the one to enter does; the CSV's
    cell stays blank."""
    decision = pledge_samples.review("ignored") if stage == "ignored" else None
    check = "conflict" if stage == "conflict" else None
    found = pledge_samples.item(stage, decision, check=check)
    row = pledge_samples.pledge_row(found)
    _, lines = pledge_card(monkeypatch, row)
    assert lines[:3] == [
        ("Annual pledge to enter", words, None),
        ("sub", pledge_review_views.PDF_ANSWER, None),
        ("Annual pledge", "$1,200.00", "Frequency"),
    ]
    [cells] = pledge_review_views.export_rows([row], ZONE)
    assert cells[pledge_review_views.HEADINGS.index("Annual pledge to enter")] == ""


@pytest.mark.parametrize(
    ("stage", "observed", "words"),
    [
        (
            "to_enter_by_hand",
            "1200.00",
            "$1,200.00. ParishSoft already holds this amount. Check the frequency.",
        ),
        (
            "to_review",
            "1200.00",
            "$1,200.00. ParishSoft already holds this amount. Check the frequency.",
        ),
        (
            "to_review",
            "0",
            "Nothing to enter: ParishSoft has nothing on the campaign's funds and "
            "dates.",
        ),
        ("ignored", "1200.00", "$1,200.00. ParishSoft now holds the Family's amount."),
    ],
)
def test_a_card_says_what_parishsoft_already_holds(monkeypatch, stage, observed, words):
    """In the page's own words, above the Family's answer (#4030)."""
    decision = {"to_enter_by_hand": "accepted", "ignored": "ignored"}.get(stage)
    row = pledge_samples.pledge_row(
        pledge_samples.item(
            stage,
            decision and pledge_samples.review(decision),
            check="ignored_now_matches" if stage == "ignored" else "confirmed",
            observed=observed,
        )
    )
    _, lines = pledge_card(monkeypatch, row)
    top = lines[: [line[0] for line in lines].index("sub")]
    assert top[-1] == ("ParishSoft annual pledge", words, None)
    assert words.endswith(unescape(str(pledge_review_views._stage_line(row, ""))))


def test_two_changes_of_one_family_never_share_a_card():
    """Not even when the Family typed what a report's own continued rows start with."""
    layout = pdf_design.CardLayout(title="Family", lines=(("Answer",),))
    rows = [("Lee", "7", "one"), ("Lee", "7", "(continued) hello")]
    cards = list(
        pdf_design.row_records(("Family", "Family DUID", "Answer"), rows, layout)
    )
    assert [dict(card.fields) for card in cards] == [
        {"Answer": "one"},
        {"Answer": "(continued) hello"},
    ]


def test_a_column_the_layout_leaves_out_still_prints():
    """Last, so that no format has a column the PDF lacks."""
    layout = pdf_design.CardLayout(title="Family", lines=(("B",),))
    pairs = (("Family", "Lee"), ("A", "1"), ("B", "2"))
    card = pdf_design.detail_record(pairs, layout=layout)
    assert card.fields == (("B", "2"), ("A", "1"))
