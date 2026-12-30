"""The Family timeline's infographic PDF (#926 slice 2), with synthetic data.

The text drawn on each page is collected (``test_file_design.frames``), so
these tests check what the sheet says: the shared frame and the Family's
line on every page, every Summary line and the code, one tile per kind of
line, and every timeline line's day, time, words and detail.
"""

import io
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from parishkit.stewardship.reports import pdf_design, timeline_pdf
from parishkit.stewardship.reports.timeline_documents import timeline_document
from parishkit.stewardship.reports.timeline_reviews import ASKED
from parishkit.stewardship.reports.timeline_reviews import WORDS as review_words
from parishkit.stewardship.reports.timelines import (
    Email,
    Engagement,
    Submitted,
    email_name,
    events,
)
from parishkit.stewardship.web import dates

from .test_file_design import Recorder, assert_framed, assert_inside, frames
from .test_timeline_exports import CAMPAIGN, PAYLOAD, REQUESTED

START = datetime(2054, 10, 1, 13, 0, tzinfo=UTC)
LINES = (
    ("Invitation", "Delivered"),
    ("Signed in", "or a mail scanner checked the link"),
    ("Opened the form", ""),
    ("Got past the first step", ""),
    ("Reminder 1", "Delivery unknown"),
    ("Reached the furthest step so far", "Census"),
    ("Submitted a response", "No receipt: no email address"),
    ("Reminder not sent", "in the ParishSoft No-reminders WorkGroup"),
)
PRIVACY = "Sensitive parish information. Share only with authorized recipients."


def document(count=8, *, step=timedelta(hours=7), code="ABCD-EFGH", **more):
    """A synthetic Family's timeline with ``count`` lines ``step`` apart."""
    lines = [
        {
            "at": (START + step * index).isoformat(),
            "what": LINES[index % len(LINES)][0],
            "detail": LINES[index % len(LINES)][1],
        }
        for index in range(count)
    ]
    return timeline_document(
        PAYLOAD | {"events": lines} | more,
        code=code,
        parish_name="Sample Parish",
        campaign_name=CAMPAIGN,
        requested_at=REQUESTED,
        timezone="America/New_York",
    )


def drawn_pages(monkeypatch, report):
    """The text drawn on each page of ``report``'s PDF."""
    return frames(monkeypatch, lambda output: timeline_pdf.timeline_pdf(report, output))


def test_every_page_carries_the_frame_the_family_and_the_columns(monkeypatch):
    """A loose page still says whose timeline it is and what its columns are."""
    report = document(60)
    pages = drawn_pages(monkeypatch, report)
    assert len(pages) > 1
    assert_framed(pages, "Timeline", PRIVACY)
    identity = "Family DUID 42 · Envelope number 7"
    for drawn in pages:
        assert "Example" in drawn and identity in drawn
        assert "Sample Parish · Stewardship 2055".upper() in drawn
        assert {"When", "What happened", "Details"} <= set(drawn)
        assert any(value.startswith("Requested ") for value in drawn)


def test_a_missing_family_s_identity_line_says_not_in_parishsoft(monkeypatch):
    """The line under the title reads the shared words in place of the
    blank name, as the page's heading shows its badge (#1216)."""
    report = document(family=PAYLOAD["family"] | {"name": None})
    assert timeline_pdf.family_heading(report.metadata) == "Not in ParishSoft"
    identity = "Family DUID 42 · Envelope number 7"
    assert timeline_pdf.identity_line(report.metadata) == identity
    # It is part of the identity line, never a summary card of its own.
    assert "ParishSoft status" in timeline_pdf.NOT_CARDS


def test_every_summary_line_the_code_and_every_timeline_line_are_drawn(
    monkeypatch,
):
    """Nothing in the report information or the table is left out."""
    with dates.using("us_long"):
        report = document()
        pages = drawn_pages(monkeypatch, report)
    drawn = [value for page in pages for value in page]
    text = "\n".join(drawn)
    # Each Summary line, wrapped into its card, rejoins to its value.
    for label in ("Counted at", "Submitted", "Last email", "Last seen"):
        value = pdf_design.safe(dict(report.metadata)[label])
        assert label in drawn
        assert "".join(timeline_pdf.card(label, value).values) == value
        for line in timeline_pdf.card(label, value).values:
            assert line in drawn
    assert "ABCD-EFGH" in drawn and "Family code" in drawn
    assert "Timeline · 8, oldest first" in drawn
    for at, what, detail in report.rows:
        with dates.using("us_long"):
            assert dates.format_date(at.date()) in text
            assert f"{dates.format_time(at)} {at.tzname()}" in drawn
        assert what in drawn
        assert not detail or detail in drawn
    # One tile per kind, with its words and count.
    for label, count in (
        ("Sign-ins and form opens", "2"),
        ("Emails", "2"),
        ("Emails not sent", "1"),
        ("Form progress", "2"),
        ("Submissions", "1"),
    ):
        index = drawn.index(label)
        assert drawn[index - 1] == count, label
    assert "Other lines" not in drawn


@pytest.mark.parametrize(
    ("code", "hidden", "words"),
    [(None, False, "Unavailable for this campaign"), (None, True, "Not shown")],
)
def test_no_code_reads_as_words_without_the_notice(monkeypatch, code, hidden, words):
    """Without a code the card says why, as the page does, and needs no notice."""
    report = timeline_document(
        PAYLOAD,
        code=code,
        code_hidden=hidden,
        parish_name="Sample Parish",
        requested_at=REQUESTED,
        timezone="UTC",
    )
    drawn = [value for page in drawn_pages(monkeypatch, report) for value in page]
    assert words in drawn
    assert not any(value.startswith("Sensitive: this code") for value in drawn)
    card = timeline_pdf.code_card("Family code", "ABCD-EFGH")
    assert card.face == "mono" and card.notice and card.code


def test_a_page_that_starts_mid_day_repeats_the_day_heading(monkeypatch):
    """Lines of one day split across pages keep their day in view."""
    with dates.using("us_long"):
        report = document(60, step=timedelta(minutes=1))
        pages = drawn_pages(monkeypatch, report)
        day = dates.format_date(report.rows[0][0].date())
    assert len(pages) > 1
    assert day in pages[0]
    for drawn in pages[1:]:
        assert f"{day} (continued)" in drawn


def test_an_empty_timeline_says_so(monkeypatch):
    """A Family with no lines still gets its summary and a plain statement."""
    report = document(0)
    pages = drawn_pages(monkeypatch, report)
    assert len(pages) == 1
    assert "No timeline lines." in pages[0] and "When" not in pages[0]


def test_escape_note_appears_only_when_a_value_needs_one(monkeypatch):
    """Characters the fonts cannot draw are escaped, and the note says how."""
    plain = [value for page in drawn_pages(monkeypatch, document()) for value in page]
    assert not any(value.startswith(pdf_design.FORMAT_LABEL) for value in plain)
    odd = document(family=PAYLOAD["family"] | {"name": "Example 中"})
    drawn = [value for page in drawn_pages(monkeypatch, odd) for value in page]
    assert any(value.startswith(pdf_design.FORMAT_LABEL) for value in drawn)
    assert any("Example \\u4e2d" in value for value in drawn)


class MarkerRecorder(Recorder):
    """The shared recorder, also recording markers by their size."""

    def marker(self, x, y, shape, color, size, **kwargs):
        """A marker spans half its size above and below its centre."""
        self.extents.append((y - size / 2, y + size / 2))


@pytest.mark.parametrize("count", [0, 3, 40, 200])
def test_the_body_stays_between_the_header_and_the_footer(count):
    """Cards, tiles, headings and lines never draw past body_bottom."""
    report = document(count, step=timedelta(hours=5))
    frame = timeline_pdf.timeline_frame(report)
    recorder = MarkerRecorder()
    blocks = timeline_pdf.timeline_blocks(report)
    for page in timeline_pdf.timeline_pages(blocks, frame):
        timeline_pdf.draw_page(recorder, page, frame)
    assert_inside(frame, recorder.extents)


@pytest.mark.parametrize("before", [0, 1, 25])
def test_a_line_taller_than_a_page_goes_on_over_pages(monkeypatch, before):
    """A long note once ran over the footer and off the paper (#4340)."""
    words = [f"word{number}" for number in range(1500)]
    lines = [
        {"at": START.isoformat(), "what": "Signed in", "detail": ""}
        for _ in range(before)
    ]
    at = START + timedelta(hours=1)
    note = {"at": at.isoformat(), "what": "Back to review", "detail": " ".join(words)}
    after = {"at": at.isoformat(), "what": "Withdrawn", "detail": "After it"}
    report = document(events=[*lines, note, after])
    pages = drawn_pages(monkeypatch, report)
    drawn = [text for page in pages for text in page]
    # Every word once and in order, and the line after it still follows.
    found = " ".join(drawn).split()
    assert [text for text in found if text.startswith("word")] == words
    assert drawn.index("After it") > drawn.index("Back to review")
    # One time and marker; each later page says what goes on, and its day.
    assert drawn.count("Back to review") == 1
    parts = [page for page in pages if "Back to review (continued)" in page]
    assert len(parts) >= 2
    assert all(any(t.endswith("2054 (continued)") for t in page) for page in parts)
    frame = timeline_pdf.timeline_frame(report)
    recorder = MarkerRecorder()
    blocks = timeline_pdf.timeline_blocks(report)
    for page in timeline_pdf.timeline_pages(blocks, frame):
        timeline_pdf.draw_page(recorder, page, frame)
    assert_inside(frame, recorder.extents)


def test_every_line_the_page_builds_has_a_known_marker():
    """Each kind of line ``timelines.events`` makes maps to a marker.

    A line this module did not know would get the neutral "other" marker;
    this keeps the page's words and the PDF's kinds in step.
    """
    minute = timedelta(minutes=1)
    emails = [
        Email(UUID(int=1), "initial", email_name("initial"), "delivered", START),
        Email(UUID(int=2), "reminder", email_name("reminder", 2), "sent", START),
        Email(UUID(int=3), "reminder", email_name("reminder"), "sent", START),
        Email(UUID(int=4), "receipt", email_name("receipt"), "delivered", START),
        Email(UUID(int=5), "test", email_name("test"), "delivered", START),
    ]
    lines = events(
        emails,
        [Submitted(UUID(int=9), START + minute, by_staff=True, no_receipt=True)],
        skips=[(START, UUID(int=20))],
        workgroup_skips=[(START, UUID(int=21))],
        sign_ins=[START, (START + minute, True)],
        forms=[START],
        engagement=Engagement(START, "census", START + minute, START + minute),
        # Every word a review line can carry (#1774).
        reviews=[(START, word, "") for word in sorted(review_words)],
        # And every request line's (#2023).
        requests=[(START, word, "") for word in ASKED.values()],
    )
    kinds = {str(line.what): timeline_pdf.kind_of(line.what) for line in lines}
    assert "other" not in kinds.values(), kinds
    assert set(kinds.values()) == set(timeline_pdf.KINDS) - {"other"}
    assert timeline_pdf.kind_of("Something new") == "other"


def test_an_unknown_line_gets_the_neutral_marker_and_its_tile(monkeypatch):
    """A line of words this module does not know still prints, marked "other"."""
    report = document()
    report = type(report)(
        report.metadata,
        (*report.rows, (report.rows[-1][0], "Something new", "")),
        report.item_count + 1,
        report.requested_at,
    )
    drawn = [value for page in drawn_pages(monkeypatch, report) for value in page]
    assert "Something new" in drawn and "Other lines" in drawn
    # Every kind has its own marker shape: never color or fill alone.
    shapes = [kind.shape for kind in timeline_pdf.KINDS.values()]
    assert len(set(shapes)) == len(shapes)


def test_the_export_renders_csv_and_xlsx_through_the_shared_renderer():
    """Only the PDF is the infographic; CSV and XLSX are the shared files."""
    import io

    output = io.BytesIO()
    timeline_pdf.render_timeline(document(), output, format="csv")
    opening = output.getvalue().decode("utf-8-sig")
    assert opening.startswith("When,What happened,Details")
    output = io.BytesIO()
    timeline_pdf.render_timeline(document(), output, format="xlsx")
    assert output.getvalue().startswith(b"PK")
    with pytest.raises(ValueError):
        timeline_pdf.render_timeline(document(), io.BytesIO(), format="html")


def drawn_styles(monkeypatch, report):
    """Every string drawn in ``report``'s PDF, with its type size and face."""
    drawn = []
    text = pdf_design.Canvas.text

    def record(canvas, x, y, value, size, face="regular", *args, **kwargs):
        """Collect each drawn string with its style."""
        drawn.append((value, size, face))
        return text(canvas, x, y, value, size, face, *args, **kwargs)

    monkeypatch.setattr(pdf_design.Canvas, "text", record)
    timeline_pdf.timeline_pdf(report, io.BytesIO())
    return drawn


def test_the_family_name_is_a_heading_on_every_page(monkeypatch):
    """The Family's name is the page's subject heading: bold, larger than
    the detail lines and the body, smaller only than the title (#1841)."""
    report = document(60)
    count = len(drawn_pages(monkeypatch, report))
    styles = drawn_styles(monkeypatch, report)
    headings = [style for style in styles if style[0] == "Example"]
    assert len(headings) == count > 1
    assert set(headings) == {("Example", pdf_design.SUBJECT_SIZE, "bold")}
    assert pdf_design.DETAIL_SIZE < pdf_design.SUBJECT_SIZE < pdf_design.TITLE_SIZE
    assert pdf_design.BODY_SIZE < pdf_design.SUBJECT_SIZE
    identity = [size for value, size, _ in styles if value.startswith("Family DUID")]
    assert set(identity) == {pdf_design.DETAIL_SIZE}


@pytest.mark.parametrize(
    ("mode", "word"), [("production", None), ("testing", "Testing rehearsal")]
)
def test_only_a_testing_pdf_names_its_mode(monkeypatch, mode, word):
    """No page of a Production file says "Production"; a Testing capture's
    line under the heading still says it is a rehearsal (#1841)."""
    report = document(mode=mode)
    drawn = [value for page in drawn_pages(monkeypatch, report) for value in page]
    assert not any("Production" in value for value in drawn)
    line = timeline_pdf.identity_line(report.metadata)
    assert line == " · ".join(
        filter(None, ("Family DUID 42 · Envelope number 7", word))
    )
    assert line in drawn


def test_the_subject_heading_moves_the_body_down():
    """The frame's body starts below the Family heading, never under it."""
    report = document()
    frame = timeline_pdf.timeline_frame(report)
    bare = pdf_design.PdfFrame.for_document(report, details=frame.details)
    assert frame.subject_lines == ["Example"]
    assert frame.body_top == bare.body_top + pdf_design.SUBJECT_PITCH


def test_the_request_kind_knows_every_request_word():
    """The PDF's Requests words are the request lines' own (#2023)."""
    assert {str(word) for word in ASKED.values()} == timeline_pdf.REQUESTS
