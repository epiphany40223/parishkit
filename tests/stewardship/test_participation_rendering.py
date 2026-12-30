"""Exact chart/table parity and deterministic files without a database/provider."""

import csv
import io
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from itertools import pairwise
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from matplotlib.text import Text
from PIL import Image

from parishkit.stewardship.reports import charts
from parishkit.stewardship.reports.charts import (
    RENDERER_VERSION,
    axis_top,
    daily_pdf_rows,
    participation_figure,
    pdf_cell,
    render_participation,
)
from parishkit.stewardship.reports.participation import (
    participation_columns,
    participation_csv,
    participation_table,
)
from parishkit.stewardship.reports.participation_summary import ParticipationSummary

from .participation_samples import document

# The CSV's header block (R59 on #2324): its Report, Families counted and
# Source as of rows, then a blank row, before the table.
HEADER_LINES = 4


def csv_table(data):
    """A participation CSV's text after its header block: the table."""
    lines = data.decode("utf-8-sig").split("\r\n")
    assert [line.split(",")[0] for line in lines[:3]] == [
        "Report",
        "Families counted",
        "Source as of",
    ]
    assert lines[3] == ""
    return "\r\n".join(lines[HEADER_LINES:])


def summary():
    """A captured Response dashboard Summary, as the request stores it (#1557).

    Built from the capture's own JSON shape, so the renderers read exactly
    what the worker loads: five Population figures (one unknown, with its
    reason, and one with a breakdown note) and the five funnel stages with
    Link followed's note.
    """
    return ParticipationSummary.from_document(
        {
            "observed_at": "2026-11-02T05:30:00+00:00",
            "population": [
                {"label": "Campaign Families", "value": 1234, "note": ""},
                {"label": "Active Members", "value": 3456, "note": ""},
                {
                    "label": "Annual pledges",
                    "value": {"money": "123456.78"},
                    "note": "",
                },
                {
                    "label": "Last year's pledges (all Families)",
                    "value": None,
                    "note": "The total is not added up.",
                },
                # Its line (#2922), with the breakdown as its note.
                {
                    "label": "Not attached to a current Family",
                    "value": {"money": "1500.50"},
                    "note": "Anonymous: $1,200.00; Not in ParishSoft: $300.50",
                },
            ],
            "stages": [
                {"label": "Invited", "count": 1000, "note": ""},
                {
                    "label": "Link followed",
                    "count": 600,
                    "note": "By link or Family code, mail scanners too.",
                },
                {"label": "Form opened", "count": 500, "note": ""},
                {"label": "Progressed past the first step", "count": 450, "note": ""},
                {"label": "Submitted", "count": 409, "note": ""},
            ],
        }
    )


def encoded(value, format):
    """Return artifact bytes while confirming ownership of the output stream."""
    stream = io.BytesIO()
    render_participation(value, stream, format=format)
    assert not stream.closed
    return stream.getvalue()


def test_table_and_csv_keep_exact_money_counts_without_internal_ids():
    """CSV exports all dates, not a page, and never recomputes or rounds a pledge.

    Its columns are the shared plain-named list, with no repeated metadata
    or internal UUID, generation or watermark columns (#966).
    """
    value = document()
    with localcontext(prec=2):
        rows = participation_table(value)
        stream = io.BytesIO()
        participation_csv(value, stream)
    assert rows[0]["pledge_usd"] == "1234.56"
    assert rows[0]["participation"] == "1 out of 1,234 (0.1%)"
    assert rows[-1]["date"] == "2026-11-02"
    data = stream.getvalue()
    table = csv_table(data)
    assert table.count("\r\n") == 4
    reader = csv.DictReader(io.StringIO(table))
    exported = list(reader)
    # The Section column and the Summary's columns lead (#1557); this
    # document has no captured Summary, so every row is a daily one.
    assert reader.fieldnames == [
        "Section",
        "Group",
        "Figure",
        "Value",
        "Share compared with Invited",
        "Note",
        "Campaign date",
        "Population",
        "First submissions",
        "Families that have responded",
        "Families in population",
        "Cumulative participation",
        "Source as of",
        "Cumulative annual pledges (USD)",
    ]
    assert len(exported) == 3
    assert {row["Section"] for row in exported} == {"Daily participation"}
    assert {row["Group"] for row in exported} == {""}
    for raw, row in zip(rows, exported, strict=True):
        assert row["Cumulative annual pledges (USD)"] == raw["pledge_usd"]
        assert row["Cumulative participation"] == raw["participation"]
        assert row["Campaign date"] == raw["date"]
    # ISO 8601 in the stated browser_timezone (Los Angeles), per #221.
    assert exported[-1]["Source as of"].endswith("-08:00")
    assert str(value.fact_set_id).encode() not in data
    assert "November 1, 2026 at 9:00 PM PST" in value.as_of_label
    assert "cutoff" not in value.as_of_label and "#" not in value.as_of_label


def test_a_file_shows_when_each_refresh_started():
    """Source as of, in the header, each daily row and the original request, is
    the start of the refresh that read the data, not its end (#4248); without
    the starts (a report email's chart) it stays the promotion time."""
    ended = document()
    starts = {
        day.source_generation: day.source_as_of - timedelta(minutes=7)
        for day in ended.days
    }
    value = replace(ended, refresh_starts=starts)
    zone = ZoneInfo(value.browser_timezone)
    stream = io.BytesIO()
    participation_csv(value, stream)
    data = stream.getvalue()
    header = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))[2]
    assert header == ["Source as of", starts[3].astimezone(zone).isoformat(sep=" ")]
    exported = csv.DictReader(io.StringIO(csv_table(data)))
    assert [datetime.fromisoformat(row["Source as of"]) for row in exported] == [
        starts[1],
        starts[2],
        starts[3],
    ]
    column = [heading for _, heading in participation_columns(value)].index(
        "Source as of"
    )
    assert [row[column] for row in daily_pdf_rows(value)] == [
        pdf_cell(starts[generation].astimezone(zone)) for generation in (1, 2, 3)
    ]
    assert "November 1, 2026 at 8:53 PM PST" in value.as_of_label
    assert "November 1, 2026 at 9:00 PM PST" in ended.as_of_label


def test_figure_coordinates_match_table_and_do_not_mix_units():
    """Only plot coordinates use floats; financial table values stay exact.

    Each series is its own panel on the shared date axis, never a second
    y-axis (#720): the daily bars, the cumulative Families and the pledges.
    """
    value = document()
    with participation_figure(value) as figure:
        daily, cumulative, dollars = figure.axes
        assert [patch.get_height() for patch in daily.patches] == [1, 1, 1]
        assert list(cumulative.lines[0].get_ydata()) == [1, 2, 3]
        assert list(dollars.lines[0].get_ydata()) == [1234.56, 2234.56, 3234.56]
        assert [axes.get_title(loc="left") for axes in figure.axes] == [
            "First submissions that day",
            "Cumulative participating Families",
            "Effective annual pledges",
        ]
        assert [axes.get_ylabel() for axes in figure.axes] == [
            "Families",
            "Families",
            "USD",
        ]
        assert dollars.lines[0].get_linestyle() == "--"
        assert daily.patches[0].get_hatch() == "//"
        # One date axis: shared limits, labelled once under the last panel.
        assert daily.get_shared_x_axes().joined(daily, dollars)
        assert "America/New_York" in dollars.get_xlabel()
        assert daily.get_xlabel() == cumulative.get_xlabel() == ""
        assert not any(label.get_visible() for label in daily.get_xticklabels())
        assert cumulative.yaxis.get_major_formatter()(1234, 0) == "1,234"
        assert dollars.yaxis.get_major_formatter()(1234, 0) == "$1.2K"
        # Panel titles name the series, so there is no legend.
        assert not figure.legends and all(not axes.get_legend() for axes in figure.axes)
    assert not figure.axes


def test_each_panel_fits_its_series_without_drawing_provenance():
    """Each panel tops out near its own data, not the eligible total (#575).

    The fixture's eligible cohort is 1,234 Families but its largest count is 3,
    so an axis at the cohort made the bars and line nearly flat. All axes
    stay linear.
    """
    with participation_figure(document()) as figure:
        daily, cumulative, dollars = figure.axes
        assert daily.get_ylim() == pytest.approx((0, 1.1))
        assert cumulative.get_ylim() == pytest.approx((0, 3.3))
        assert all(tick == int(tick) for tick in cumulative.get_yticks())
        assert {axes.get_yscale() for axes in figure.axes} == {"linear"}
        assert dollars.get_ylim() == pytest.approx((0, 3234.56 * 1.1))
        texts = [text.get_text() for text in figure.texts]
        assert f"{RENDERER_VERSION} · Page 1" in texts
        assert "Family participation — Including Families that left" in texts
        # Neither the eligible total nor the source/request provenance is drawn.
        assert not any(
            word in text
            for text in texts
            for word in ("Eligible", "Source #", "Requested")
        )
    assert RENDERER_VERSION == "participation-v3"


@pytest.mark.parametrize("email", [False, True])
def test_png_plot_box_is_the_hit_test_layout(email):
    """The panels together fill the plot box the pages hit-test (#720).

    The page and email PNGs draw their panels from the top of
    ``PLOT_LAYOUT`` or ``EMAIL_PLOT_LAYOUT`` to its bottom, at 1440 x 840
    pixels, so the hover and date slider map the box's edges to the dates.
    """
    layout = charts.EMAIL_PLOT_LAYOUT if email else charts.PLOT_LAYOUT
    with participation_figure(document(), email=email) as figure:
        boxes = [axes.get_position() for axes in figure.axes]
        assert (
            boxes[0].x0,
            boxes[0].x1,
            boxes[-1].y0,
            boxes[0].y1,
        ) == pytest.approx(
            (layout["left"], layout["right"], layout["bottom"], layout["top"])
        )
        assert all(box.x0 == boxes[0].x0 and box.x1 == boxes[0].x1 for box in boxes)
        assert tuple(figure.get_size_inches() * figure.dpi) == (1440, 840)
        [title] = [
            text
            for text in figure.axes[0].findobj(Text)
            if text.get_text() == "First submissions that day"
        ]
        assert title.get_fontsize() == (11 if email else 10)
        note = figure.texts[-2 if not email else -1]
        assert note.get_position() == pytest.approx((0.09, 0.055))
        texts = [text.get_text() for text in figure.texts]
        assert (f"{RENDERER_VERSION} · Page 1" in texts) is not email


@pytest.mark.parametrize(
    ("value", "label"),
    [
        (0, "$0"),
        (800, "$800"),
        (1000, "$1K"),
        (1500, "$1.5K"),
        (250_000, "$250K"),
        (1_600_000, "$1.6M"),
        (10_000_000, "$10M"),
        # The unit is chosen after rounding, so a value is promoted.
        (999.6, "$1K"),
        (960_000, "$960K"),
        (999_949, "$999.9K"),
        (999_999, "$1M"),
        (999_999_999, "$1B"),
        (1_000_000_000, "$1B"),
        (2_500_000_000_000, "$2,500B"),
        (-250_000, "-$250K"),
        (-800, "-$800"),
    ],
)
def test_dollar_ticks_are_short(value, label):
    """Pledge ticks read in thousands or millions, so the axis title fits."""
    assert charts.short_dollars(value) == label


def test_axis_top_uses_the_series_maximum_and_skips_gaps():
    """A panel's top is its largest value plus 10%; NaN gaps are ignored."""
    nan = float("nan")
    assert axis_top([40, 3]) == pytest.approx(44)
    assert axis_top([1, 2, 3]) == pytest.approx(3.3)
    assert axis_top([nan, 2.5]) == pytest.approx(2.75)
    assert axis_top([nan]) == pytest.approx(1.1)
    assert axis_top([]) == pytest.approx(1.1)


def test_round_family_ticks_for_a_realistic_campaign():
    """A few hundred Families get round 50-step ticks, not 30 or 25."""
    value = document()
    days = tuple(
        replace(day, first_responses=90, cumulative_responses=90 * (index + 1))
        for index, day in enumerate(value.days)
    )
    with participation_figure(replace(value, days=days)) as figure:
        counts = figure.axes[1]
        top = counts.get_ylim()[1]
        assert top == pytest.approx(270 * 1.1)
        # Only the ticks inside the axis are drawn; the locator may add one past it.
        ticks = [tick for tick in counts.get_yticks() if tick <= top]
        assert ticks == [0, 50, 100, 150, 200, 250]


@pytest.mark.parametrize("format", ["png", "pdf"])
def test_provenance_is_file_metadata_not_drawn(format):
    """Source snapshot and request time travel in the file, not the picture.

    PNG carries them in a Description text chunk and PDF in its Info Subject,
    so a downloaded chart still says where its numbers came from (#575).
    """
    value = document()
    data = encoded(value, format)
    expected = value.as_of_label.replace("\n", " ")
    assert expected.startswith("Source as of ") and "Requested" in expected
    if format == "png":
        with Image.open(io.BytesIO(data)) as image:
            assert image.text["Description"] == expected
    else:
        assert b"/Subject (Source as of " in data


@pytest.mark.parametrize("format", ["png", "pdf"])
def test_render_is_byte_reproducible_and_valid(format):
    """No wall-clock timestamp, random PDF identity or pyplot registry leaks in."""
    value = document()
    first = encoded(value, format)
    assert first == encoded(value, format)
    if format == "png":
        with Image.open(io.BytesIO(first)) as image:
            assert image.format == "PNG"
            assert image.size == (1440, 840)
            image.verify()
    else:
        assert first.startswith(b"%PDF-")
        assert first.rstrip().endswith(b"%%EOF")
        assert b"/CreationDate (D:20261102050000Z)" in first


def test_serialized_thread_rendering_is_deterministic():
    """The actual renderer serializes its process-global plotting dependency."""
    value = document()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: encoded(value, "png"), range(4)))
    assert all(result == results[0] for result in results)


def record_table_pages(monkeypatch, drawn=None):
    """Record each PDF table page's row indices as ``participation_pdf`` draws it.

    ``drawn``, when given, is the row indices whose pages get their table
    drawn; every other table page keeps its frame (title, section and page
    number) and is still saved into the file, but its table (heading row,
    rows and rules) is not drawn. Laying out the text of every row of a
    ten-year PDF (306 pages) was nearly all of this file's run time (#2794).
    The skipped pages' cells differ from the drawn ones only in their dates
    and counts, which ``daily_pdf_rows`` and ``table_pages`` still format,
    wrap and paginate for every row; only a ``drawn`` of None (the annual
    case) draws the table on every page in sequence. The returned list
    fills during the render.
    """
    from parishkit.stewardship.reports import pdf_design

    real = pdf_design.draw_table
    pages = []

    def draw_table(table, frame):
        """Wrap one section's real drawing: record every page, draw some."""
        draw = real(table, frame)

        def recorded(canvas, page):
            """Record ``page``'s rows; draw them unless it is skipped."""
            rows = [index for index, _ in page]
            pages.append(rows)
            if drawn is None or drawn.intersection(rows):
                draw(canvas, page)

        return recorded

    monkeypatch.setattr(pdf_design, "draw_table", draw_table)
    return pages


@pytest.mark.parametrize("count", [366, 3653])
def test_annual_and_multi_year_documents_render_all_observations(count, monkeypatch):
    """Exercise full-size inputs; do not hide scale problems with three-row fixtures.

    Every day is a table row, a bar and a point of the chart, and a row of
    the PDF's daily table, on exactly one page that the file holds. The
    annual PDF lays out every page's rows; the ten-year one lays out the
    pages of its first, middle and last days (``record_table_pages``).
    """
    value = document()
    first = date(2026, 1, 1)
    source = datetime(2037, 1, 1, tzinfo=UTC)
    value = replace(
        value,
        source_as_of=source,
        requested_at=source,
        first_date=first,
        last_date=first + timedelta(days=count - 1),
        days=tuple(
            replace(
                value.days[0],
                local_date=first + timedelta(days=index),
                cumulative_responses=index + 1,
                cohort_denominator=5000,
            )
            for index in range(count)
        ),
    )
    assert len(participation_table(value)) == count
    with participation_figure(value) as figure:
        assert len(figure.axes[0].patches) == count
        assert len(figure.axes[1].lines[0].get_xdata()) == count
    assert encoded(value, "png").startswith(b"\x89PNG")
    drawn = None if count == 366 else {0, count // 2, count - 1}
    # Summary pages are tables too; without one, every recorded row is daily.
    assert value.summary is None
    pages = record_table_pages(monkeypatch, drawn)
    data = encoded(value, "pdf")
    assert data.startswith(b"%PDF")
    assert [index for page in pages for index in page] == list(range(count))
    # The chart's page, then every table page.
    assert len(re.findall(rb"/Type /Page(?!s)", data)) == 1 + len(pages)


def test_no_financial_column_axis_or_hidden_value_when_disabled():
    """An accidental populated input cannot add financial information to output."""
    value = replace(document(), financial_enabled=False)
    assert all("pledge_usd" not in row for row in participation_table(value))
    stream = io.BytesIO()
    participation_csv(value, stream)
    assert b"pledge" not in stream.getvalue()
    with participation_figure(value) as figure:
        assert [axes.get_title(loc="left") for axes in figure.axes] == [
            "First submissions that day",
            "Cumulative participating Families",
        ]


def test_unavailable_is_gap_but_observed_zero_and_empty_are_distinct():
    """A missing source day never masquerades as a zero-population observation."""
    value = document()
    missing = replace(
        value.days[0],
        first_responses=0,
        cumulative_responses=0,
        cohort_denominator=0,
        source_generation=None,
        source_as_of=None,
        population_available=False,
        pledge_available=False,
        pledge_total=None,
    )
    zero = replace(
        value.days[1],
        first_responses=0,
        cumulative_responses=0,
        cohort_denominator=0,
        pledge_total=Decimal("0.00"),
    )
    value = replace(value, days=(missing, zero, value.days[2]))
    rows = participation_table(value)
    assert rows[0]["first_responses"] is None
    assert rows[0]["participation"] == "Unavailable"
    assert rows[0]["pledge_usd"] is None
    assert rows[1]["participation"] == "0 out of 0 (—)"
    assert rows[1]["pledge_usd"] == "0.00"
    with participation_figure(value) as figure:
        cumulative = figure.axes[1].lines[0].get_ydata()
        assert math.isnan(cumulative[0])
        assert cumulative[1] == 0
        assert math.isnan(figure.axes[0].patches[0].get_height())
        assert any("Missing observations" in text.get_text() for text in figure.texts)
    empty = replace(value, days=(), first_date=None, last_date=None)
    with participation_figure(empty) as figure:
        assert "No campaign days" in figure.axes[0].texts[0].get_text()
    stream = io.BytesIO()
    participation_csv(empty, stream)
    assert csv_table(stream.getvalue()).count("\r\n") == 1


@pytest.mark.parametrize(
    "change",
    [
        {"first_responses": 5},
        {"cohort_denominator": 0},
        {"source_generation": None},
        {"source_as_of": None},
        {"population_available": False},
        {"pledge_available": False},
        {"pledge_total": None},
        {"pledge_total": Decimal("NaN")},
    ],
)
def test_invalid_day_is_rejected_before_rendering(change):
    """The detached boundary does not rely on the caller having used the ORM."""
    with pytest.raises(ValueError):
        replace(document().days[0], **change)


@pytest.mark.parametrize(
    "change",
    [
        {"campaign_id": "1"},
        {"fact_set_id": None},
        {"parish_name": ""},
        {"campaign_name": "bad\nlabel"},
        {"parish_name": "x" * 255},
        {"population_scope": "other"},
        {"population_scope": []},
        {"campaign_timezone": "bad/zone"},
        {"browser_timezone": None},
        {"source_generation": True},
        {"submission_watermark": -1},
        {"financial_enabled": 1},
        {"source_as_of": datetime(2026, 1, 1)},
        {"requested_at": None},
        {"first_date": None},
        {"last_date": date(2025, 1, 1)},
        {"days": []},
        {"days": (None,)},
        {"days": ()},
        {"source_generation": 1},
    ],
)
def test_invalid_document_is_rejected(change):
    """Malformed or incomplete generation identity cannot be silently repaired."""
    with pytest.raises(ValueError):
        replace(document(), **change)


def test_reordered_dates_and_future_daily_cutoffs_are_rejected():
    """A chart cannot combine shuffled or newer inputs with its pinned generation."""
    value = document()
    with pytest.raises(ValueError):
        replace(value, days=tuple(reversed(value.days)))
    with pytest.raises(ValueError):
        replace(value, source_as_of=value.source_as_of - timedelta(seconds=1))
    with pytest.raises(ValueError):
        replace(value, days=(), first_date=None)


def test_invalid_render_contract_is_rejected_and_style_restored():
    """Caller styles and external TeX cannot affect an authorized artifact."""
    import matplotlib as mpl

    with pytest.raises(ValueError):
        render_participation(document(), io.BytesIO(), format="svg")
    with pytest.raises(TypeError):
        participation_table(None)
    with pytest.raises(TypeError), participation_figure(None):
        pass
    with mpl.rc_context({"text.usetex": True, "font.family": "Comic Sans MS"}):
        with participation_figure(document()):
            assert not mpl.rcParams["text.usetex"]
            assert mpl.rcParams["font.family"] == ["DejaVu Sans"]
        assert mpl.rcParams["text.usetex"]


@pytest.mark.parametrize(
    "chosen",
    [
        (charts.FIRST_SUBMISSIONS,),
        (charts.PLEDGES,),
        (charts.FIRST_SUBMISSIONS, charts.PLEDGES),
        (charts.CUMULATIVE_FAMILIES, charts.PLEDGES),
    ],
)
def test_a_chosen_subset_of_panels_shares_one_date_axis(chosen):
    """Only the chosen panels are drawn, in their order, dates under the last.

    The report emails' "which charts" option (#1956) draws a subset; the
    panels keep the graph's top-to-bottom order whatever the choice.
    """
    titles = {
        charts.FIRST_SUBMISSIONS: "First submissions that day",
        charts.CUMULATIVE_FAMILIES: "Cumulative participating Families",
        charts.PLEDGES: "Effective annual pledges",
    }
    with participation_figure(document(), email=True, charts=chosen) as figure:
        assert [axes.get_title(loc="left") for axes in figure.axes] == [
            titles[key] for key in chosen
        ]
        assert figure.axes[-1].get_xlabel() == "Campaign date"
        assert all(not axes.get_xlabel() for axes in figure.axes[:-1])


def test_every_chart_chosen_draws_todays_bytes():
    """Choosing all three panels draws the default image byte for byte."""
    default, chosen = io.BytesIO(), io.BytesIO()
    render_participation(document(), default, format="png", email=True)
    render_participation(
        document(), chosen, format="png", email=True, charts=list(charts.CHARTS)
    )
    assert chosen.getvalue() == default.getvalue()
    subset = io.BytesIO()
    render_participation(
        document(), subset, format="png", email=True, charts=[charts.PLEDGES]
    )
    assert subset.getvalue() != default.getvalue()


def test_no_panel_left_is_refused():
    """Pledges alone without financial stewardship leave nothing to draw."""
    value = replace(document(), financial_enabled=False)
    with pytest.raises(ValueError, match="at least one panel"):
        render_participation(
            value, io.BytesIO(), format="png", email=True, charts=[charts.PLEDGES]
        )


def test_the_gaps_note_speaks_only_for_the_panels_drawn():
    """A pledge gap notes gaps only in a chart that draws the pledges panel."""
    value = document()
    days = (replace(value.days[0], pledge_available=False, pledge_total=None),)
    value = replace(value, days=days + value.days[1:])
    note = "Missing observations are gaps, not zero."
    with participation_figure(value, email=True) as figure:
        assert note in [text.get_text() for text in figure.texts]
    families = (charts.FIRST_SUBMISSIONS, charts.CUMULATIVE_FAMILIES)
    with participation_figure(value, email=True, charts=families) as figure:
        assert note not in [text.get_text() for text in figure.texts]


def figure_text(figure):
    """Every text the figure draws, in its axes and on the figure itself."""
    return [text.get_text() for text in figure.findobj(Text)]


def closed_lines(axes):
    """The x positions of an axes' dashed vertical Campaign closed lines."""
    return [
        line.get_xdata()[0]
        for line in axes.get_lines()
        if line.get_linestyle() == "--" and len(set(line.get_xdata())) == 1
    ]


@pytest.mark.parametrize("pdf", [False, True])
def test_the_static_chart_marks_the_campaign_closed(pdf):
    """A series past the end date draws the dashed line in every panel,
    between the end date's column and the next, and names it once on the
    top panel (#2298); the PDF page draws the same."""
    value = replace(document(), end_date=date(2026, 11, 1))
    assert value.closed_after == 2
    with participation_figure(value, pdf=pdf) as figure:
        panels = [axes for axes in figure.axes if axes.get_title(loc="left")]
        assert len(panels) == 3
        assert all(closed_lines(axes) == [1.5] for axes in panels)
        assert [text.strip() for text in figure_text(figure)].count(
            charts.CLOSED_LABEL
        ) == 1


def test_the_static_chart_marks_nothing_up_to_the_end_date():
    """A series that stops at the end date draws no line or label."""
    for value in (document(), replace(document(), end_date=date(2026, 11, 2))):
        assert value.closed_after is None
        with participation_figure(value) as figure:
            assert all(closed_lines(axes) == [] for axes in figure.axes)
            assert not any(charts.CLOSED_LABEL in text for text in figure_text(figure))


def drawn_corners(label, renderer):
    """A rotated label's four corners as drawn, in pixels."""
    box, angle = label.get_window_extent(renderer), math.radians(label.get_rotation())
    label.set_rotation(0)
    flat = label.get_window_extent(renderer)
    label.set_rotation(math.degrees(angle))
    cos, sin = math.cos(angle), math.sin(angle)
    x, y = box.x0 + flat.height * sin, box.y0
    return [
        (x + right * cos - up * sin, y + right * sin + up * cos)
        for right in (0, flat.width)
        for up in (0, flat.height)
    ]


def apart(one, two, degrees=30):
    """The pixels between two labels at the same angle; negative if they overlap."""
    gaps = []
    for angle in (math.radians(degrees), math.radians(degrees + 90)):
        first, second = (
            [x * math.cos(angle) + y * math.sin(angle) for x, y in corners]
            for corners in (one, two)
        )
        gaps += [min(second) - max(first), min(first) - max(second)]
    return max(gaps)


@pytest.mark.parametrize("target", [{"email": True}, {}, {"pdf": True}])
# The lengths whose last two dates overlapped, and the tightest one left.
@pytest.mark.parametrize("count", [1, 2, 22, 34, 38, 58, 67, 75, 83, 90])
def test_no_two_date_labels_overlap(target, count):
    """The first and last days are always labelled, and every label is apart
    from the next, in the email's picture, the page PNG and the PDF (#4087)."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    value = document()
    days = tuple(
        replace(value.days[0], local_date=date(2026, 9, 20) + timedelta(days=index))
        for index in range(count)
    )
    value = replace(
        value, days=days, first_date=days[0].local_date, last_date=days[-1].local_date
    )
    with participation_figure(value, **target) as figure:
        renderer = FigureCanvasAgg(figure).get_renderer()
        labels = figure.axes[-1].get_xticklabels()
        texts = [label.get_text() for label in labels]
        corners = [drawn_corners(label, renderer) for label in labels]
    assert texts[0] == "Sep 20, 2026"
    assert texts[-1] == charts.format_date(days[-1].local_date, compact=True)
    assert all(apart(one, two) > 0 for one, two in pairwise(corners))


def test_date_labels_keep_even_steps_and_the_last_day():
    """Only a regular label nearer than half a step to the last day goes."""
    assert charts.date_ticks(1) == [0]
    assert charts.date_ticks(3) == [0, 1, 2]
    assert charts.date_ticks(34) == [0, 4, 8, 12, 16, 20, 24, 28, 33]
    assert charts.date_ticks(58) == [0, 7, 14, 21, 28, 35, 42, 49, 57]
    # 61 days: day 56 is far enough from day 60.
    assert charts.date_ticks(61) == [0, 7, 14, 21, 28, 35, 42, 49, 56, 60]


def render_export_page(parameters):
    """The export status page of a queued archive export with ``parameters``."""
    from types import SimpleNamespace

    from django.template.loader import render_to_string

    job = SimpleNamespace(
        pk=UUID(int=20),
        format="zip",
        requester_id=UUID(int=21),
        parameters=parameters,
        created_at=datetime(2026, 9, 29, 22, tzinfo=UTC),
        browser_timezone="UTC",
        report="campaign_archive",
    )
    return render_to_string(
        "stewardship/report-export.html",
        {
            "job": job,
            "status": {"state": "queued"},
            "mutable": True,
            "can_cancel": True,
            "report_url": "/archive",
        },
    )


@pytest.mark.parametrize(
    "parameters,expected",
    [
        ({"population_scope": "historical"}, "Including Families that left"),
        ({"population_scope": "current"}, "In this campaign today"),
    ],
)
def test_export_page_names_its_population_in_the_shared_words(parameters, expected):
    """The export page's Families counted row uses the shared words (#2324)."""
    from parishkit.stewardship.accounts.templatetags.stewardship import scope_label

    html = render_export_page(parameters)
    assert f"<dt>Families counted</dt><dd>{expected}</dd>" in html
    assert "<dt>Population</dt>" not in html
    assert scope_label(parameters["population_scope"]) == expected


@pytest.mark.parametrize("parameters", [{}, {"population_scope": ""}])
def test_export_page_without_a_scope_has_no_population_row(parameters):
    """A campaign archive counts no population, so its parameters carry no
    scope: its page renders without failing and shows no Families counted row,
    since "In this campaign today" is wrong for a closed campaign (#2324)."""
    from parishkit.stewardship.accounts.templatetags.stewardship import scope_label

    html = render_export_page(parameters)
    assert "<dt>Requested at</dt>" in html
    assert "<dt>Families counted</dt>" not in html
    # The tag itself still never fails on an empty scope.
    assert scope_label("") == "In this campaign today"
