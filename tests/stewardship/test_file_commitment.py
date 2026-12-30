"""The commitment period in the files that people type from (#4334).

Where it stands, and that it moves nothing else: the PDF's pages are compared text by
text with those of the same file without it. The restricted login's own downloads are
in ``database/test_download_order_postgresql.py``.
"""

import io
from zoneinfo import ZoneInfo

import pytest
from openpyxl import load_workbook

from parishkit.stewardship.reports import pdf_design, pledge_review_views
from parishkit.stewardship.reports.file_commitment import (
    COMMITMENT_PERIOD,
    commitment_period,
    with_period,
)
from parishkit.stewardship.reports.information_rendering import render_information
from parishkit.stewardship.reports.ministry_followup_exports import queue_document
from parishkit.stewardship.reports.ministry_worklist import WorklistQuery

from .financial_factory import configuration
from .pledge_samples import SUBMITTED, pledge_row
from .test_ministry_followup_exports import JOIN, result, row

ZONE = ZoneInfo("America/Chicago")
PERIOD = "January 1, 2055 – December 31, 2055"
WORDS = f"Commitment period: {PERIOD}."


LONG = "Ministry of Hospitality, Welcome and Coffee after Every Mass"


def requests(fmt, period, *, lean=False, **filters):
    """Ministry requests' file of nine requests; ``lean`` is a Ministry leader's
    and ``filters`` are more than the Stage. Ministry 7 has a long name."""
    named = {"ministries": [{"duid": 7, "name": LONG}]}
    document = queue_document(
        result([row(JOIN)] * 9) | named,
        {},
        WorklistQuery(stage="to_enter_by_hand", **filters),
        parish_name="P",
        requested_at=SUBMITTED,
        zone=ZONE,
        roster=not lean,
        lean=lean,
        period=period,
    )
    output = io.BytesIO()
    render_information(document, output, format=fmt)
    return output.getvalue()


def leaders(fmt, period):
    """The same requests in a Ministry leader's file."""
    return requests(fmt, period, lean=True)


def pledges(fmt, period):
    """Pledges' file of nine pledges."""
    write = getattr(pledge_review_views, f"pledges_{fmt}")
    given = dict(parish="P", campaign="C", as_of=SUBMITTED)
    filters = "Stage: To enter by hand."
    return write([pledge_row()] * 9, ZONE, filters=filters, period=period, **given)


def drawn(monkeypatch, make):
    """Each page's texts with their places, as ``make`` draws the PDF."""
    pages, texts, draw = [], [], pdf_design.Canvas.text

    def keep(canvas, x, y, value, *args, **kwargs):
        """Note one text by its page, then draw it."""
        if not pages or pages[-1][0] is not canvas:
            texts.append([])
            pages.append((canvas, texts[-1]))
        texts[-1].append((x, y, str(value)))
        return draw(canvas, x, y, value, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pdf_design.Canvas, "text", keep)
        make()
    return texts


def test_the_words_are_of_the_configuration():
    """Its first and last day in the parish's date format, a leap day's too, and
    nothing without a period."""
    values = configuration()
    assert commitment_period(values, "us_long") == PERIOD
    assert commitment_period(values, "iso") == "2055-01-01 – 2055-12-31"
    leap = {"financial": values["financial"] | {"start": "2056-02-29"}}
    assert commitment_period(leap, "us_long") == "February 29, 2056 – February 27, 2057"
    assert commitment_period({"financial": None}) == commitment_period({}) == ""
    assert with_period("Stage: History.", "") == "Stage: History."


@pytest.mark.parametrize("make", [requests, pledges])
def test_every_page_says_it_and_nothing_else_moves(monkeypatch, make):
    """On the line under the title, so each page breaks where it did."""
    before = drawn(monkeypatch, lambda: make("pdf", ""))
    after = drawn(monkeypatch, lambda: make("pdf", PERIOD))
    assert len(before) == len(after) > 1
    for old, new in zip(before, after, strict=True):
        changed = [pair for pair in zip(old, new, strict=True) if pair[0] != pair[1]]
        ((was, now),) = changed
        assert now[:2] == was[:2] == (pdf_design.MARGIN, 74.0)
        assert now[2] == f"{was[2]} {WORDS}"


def test_a_line_too_long_takes_a_second_one_on_every_page(monkeypatch):
    """Nothing is cut, and every page starts its cards below both lines."""

    def pages(period):
        """Each page's lines under the title, and the rest's places."""
        found = []
        for texts in drawn(
            monkeypatch,
            lambda: requests("pdf", period, ministry="7", search="x"),
        ):
            # Only the title and these start at the margin itself.
            under = [t for t in texts if t[0] == pdf_design.MARGIN and t[1] >= 74]
            body = [y for x, y, _ in texts if x > pdf_design.MARGIN and y >= 74]
            found.append((under, min(body)))
        return found

    before, after = pages(""), pages(PERIOD)
    assert len(after) > 2
    assert {len(under) for under, _ in before} == {1}
    for under, top in after:
        assert [y for _, y, _ in under] == [74.0, 74.0 + pdf_design.SMALL_PITCH]
        words = " ".join(" ".join(text for _, _, text in under).split())
        assert LONG in words and words.endswith(WORDS)
        assert top > under[-1][1] + pdf_design.SMALL_PITCH
    # The first page starts with the report's own card, the others with a
    # request's, each one line lower than without the period.
    lower = [top + pdf_design.SMALL_PITCH for _, top in before]
    assert after[0][1] == pytest.approx(lower[0])
    assert [top for _, top in after[1:]] == pytest.approx([lower[1]] * (len(after) - 1))


@pytest.mark.parametrize("make", [requests, pledges])
def test_the_workbook_says_it_below_the_campaign(make):
    """One more row on the information sheet, and the table's sheet as it was."""
    old, new = (load_workbook(io.BytesIO(make("xlsx", p))) for p in ("", PERIOD))
    name = "Report information"
    lines = list(new[name].iter_rows(values_only=True))
    at = [label for label, _ in lines].index("Campaign") + 1
    assert lines.pop(at) == (COMMITMENT_PERIOD, PERIOD)
    assert lines == list(old[name].iter_rows(values_only=True))
    tables = [book.worksheets[0] for book in (old, new)]
    rows, widths = zip(
        *(
            (
                list(sheet.iter_rows(values_only=True)),
                {key: each.width for key, each in sheet.column_dimensions.items()},
            )
            for sheet in tables
        ),
        strict=True,
    )
    assert rows[0] == rows[1] and widths[0] == widths[1]


def test_a_ministry_leaders_file_stays_as_it_was(monkeypatch):
    """A leader enters nothing in ParishSoft (#1160), so no date to type."""
    pages = [
        drawn(monkeypatch, lambda period=period: leaders("pdf", period))
        for period in ("", PERIOD)
    ]
    assert pages[0] == pages[1]
    book = load_workbook(io.BytesIO(leaders("xlsx", PERIOD)))
    assert COMMITMENT_PERIOD not in dict(
        book["Report information"].iter_rows(values_only=True)
    )
