"""The time a PDF drawn on request may take (#3977).

The drawing stops between pages once its time is up, or at once when the pages left
plainly don't fit in it; a PDF that is done in time is unchanged, and one drawn by a
background worker has no deadline. Each report's real download turns the stop into the
one shared refusal and audits it as denied.
"""

import io
import json
from contextlib import nullcontext
from datetime import UTC, datetime
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from django.test import RequestFactory
from django.urls import reverse

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.campaigns.read_guards import ReadUnavailable
from parishkit.stewardship.reports import (
    census_change_views,
    charts,
    limitation_views,
    ministry_followup_exports,
    pledge_review_views,
    question_views,
    questions,
    renewal_views,
)
from parishkit.stewardship.reports.information_rendering import render_information
from parishkit.stewardship.reports.pdf_design import PdfFrame
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.web import pdf_deadline
from parishkit.stewardship.web.responses import _Content

from . import test_census_worklist as census
from . import test_limitations_report as limitations
from . import test_ministry_followup_exports as ministry
from . import test_questions_report as answers
from . import test_renewals as renewal
from .family_pages_cases import tick
from .pledge_samples import pledge_row

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
LIMIT = 60 - pdf_deadline.SPARE_SECONDS

# Each report by its page's name, with its view module.
REPORTS = {
    "census_changes": census_change_views,
    "limitations_report": limitation_views,
    "memberships_to_renew": renewal_views,
    "pledges_to_enter": pledge_review_views,
    "question_answers": question_views,
    "ministry_report": ministry_followup_exports,
}


class Clock:
    """A clock that only drawing moves, by the seconds each page takes."""

    def __init__(self, monkeypatch, reading, paces):
        """Start ``reading`` seconds into the guard's time; ``paces(page)`` seconds
        go by while a page, numbered from 1, is drawn."""
        self.now, self.paces, self.drawn = reading, paces, 0
        monkeypatch.setattr(pdf_deadline, "monotonic", lambda: self.now)

    def draw(self, canvas, page):
        """Draw nothing, and take the page's time."""
        self.drawn += 1
        self.now += self.paces(self.drawn)


def lent():
    """The deadline of a request whose guard started at 0."""
    return pdf_deadline.drawing_within(SimpleNamespace(deadline=60))


def written(count, draw, deadline):
    """A real PDF of ``count`` pages, drawn by ``draw`` under ``deadline``."""
    output = io.BytesIO()
    with deadline:
        frame = PdfFrame("Report")
        frame.write(output, iter(range(count)), count, draw, requested_at=NOW)
    return output.getvalue()


@pytest.mark.parametrize(
    ("reading", "paces", "count", "drawn"),
    [
        # Out of time before the first page: the reading counts too.
        (LIMIT, lambda page: 1, 3, 0),
        # Too few pages to know the pace: the deadline itself stops it.
        (0, lambda page: 10, 9, 5),
        # Hopeless at once after the sample: 100 pages at 1 s, 45 s to draw them.
        (0, lambda page: 1, 100, 10),
        # The same pages hopeless only because reading took most of the time.
        (30, lambda page: 0.5, 100, 11),
        # Slow later on: it stops when the pages left no longer fit, not at the end.
        (0, lambda page: 0.1 if page <= 20 else 4, 60, 25),
    ],
)
def test_drawing_stops_between_pages(monkeypatch, reading, paces, count, drawn):
    """No page is begun once it can't help, and the lent deadline ends with it."""
    clock = Clock(monkeypatch, reading, paces)
    with pytest.raises(pdf_deadline.PdfTooLong):
        written(count, clock.draw, lent())
    assert clock.drawn == drawn and clock.now < 60
    assert pdf_deadline.in_time(clock, 1) is clock


@pytest.mark.parametrize(
    ("paces", "count"),
    [
        # A slow first page, which loads the fonts, says nothing about the others.
        (lambda page: 8 if page == 1 else 0.3, 100),
        # Dense pages first: a little over at the pace so far isn't hopeless.
        (lambda page: 0.5 if page <= 12 else 0.3, 100),
        (lambda page: 0.4, 100),
        # A short stall among the first pages of a long list.
        (lambda page: 1.1 if page == 3 else 0.115, 267),
    ],
)
def test_a_pdf_that_fits_is_drawn_whole_and_unchanged(monkeypatch, paces, count):
    """Byte for byte the PDF drawn without a deadline."""
    clock = Clock(monkeypatch, 0, paces)
    timed = written(count, clock.draw, lent())
    assert clock.drawn == count and clock.now <= LIMIT
    assert timed == written(count, lambda canvas, page: None, nullcontext())


@pytest.mark.parametrize(
    ("wait", "answer"),
    [
        (pdf_deadline.FAIR_WAIT_SECONDS, pdf_deadline.PdfTooLong),
        (30, ReadUnavailable),
        # The lock never comes: the wait ends at the deadline.
        (None, ReadUnavailable),
    ],
)
def test_time_lost_waiting_for_another_pdf_says_retry(monkeypatch, wait, answer):
    """Behind a PDF drawn on another thread, a hopeless list is only called too long
    after a short wait."""
    clock = Clock(monkeypatch, 0 if wait else LIMIT - 0.05, lambda page: 5)
    held, asked, finished = Event(), Event(), Event()

    def other():
        """Hold the drawing lock for ``wait`` seconds of the fake clock."""
        with charts.rendering_style():
            held.set()
            (asked if wait else finished).wait(20)
            clock.now += wait or 0

    def reading():
        """The clock; the first reading is the one just before the wait."""
        now = clock.now
        asked.set()
        return now

    thread = Thread(target=other)
    thread.start()
    try:
        assert held.wait(20)
        monkeypatch.setattr(pdf_deadline, "monotonic", reading)
        with pytest.raises(answer):
            written(100, clock.draw, lent())
        assert bool(clock.drawn) is bool(wait)
    finally:
        finished.set()
        thread.join(20)
    # The lock is free again, and a worker waits for it as ever.
    assert written(1, lambda canvas, page: None, nullcontext())


def test_a_background_workers_pdf_has_no_deadline(monkeypatch):
    """The worker draws the same documents under its own guard, which lends none."""
    monkeypatch.setattr(
        pdf_deadline, "monotonic", Mock(side_effect=AssertionError("timed"))
    )
    output = io.BytesIO()
    render_information(ministry.document(), output, format="pdf")
    assert output.getvalue().startswith(b"%PDF-")


def test_every_guarded_web_response_lends_its_guards_deadline(monkeypatch):
    """Counted from the guard's start, only while the content is opened."""
    guard = SimpleNamespace(deadline=60)
    module = "parishkit.stewardship.web.responses."
    monkeypatch.setattr(module + "_socket_abort", Mock())
    monkeypatch.setattr(module + "CampaignReadGuard", lambda *a, **k: guard)
    monkeypatch.setattr(module + "GuardedResponse", lambda guard, opened: opened())
    seen = []

    def opened():
        """Note the deadline the file is drawn under."""
        seen.append(pdf_deadline._deadline.get())

    _Content(None, [uuid4()], None, opened, None, None)
    assert seen == [LIMIT] and pdf_deadline._deadline.get() is None


def stubbed(monkeypatch, name):
    """The report's view reading one row without a database, under a read guard whose
    time is up; the audit entries it writes. Shaping and drawing are the real ones."""
    views = REPORTS[name]
    patch = monkeypatch.setattr
    audits = []
    for attribute in ("runtime", "admit_report_read"):
        patch(views, attribute, Mock())
    staff = Principal(uuid4(), frozenset({"staff"}), frozenset())
    patch(views, "_principal", lambda *values, **more: staff)
    patch(views, "_audit", lambda *values, **more: audits.append(values))
    patch(views, "counted_now", ResponseScope)
    patch(views.drawn_answers, "check", Mock())

    def respond(request, campaigns, *, open_content, **options):
        """Open the content as ``campaign_response`` does, out of time."""
        with pdf_deadline.drawing_within(SimpleNamespace(deadline=monotonic())):
            return open_content()

    patch(views, "campaign_response", respond)
    if name == "ministry_report":

        def body(*values, **options):
            """Draw the queue's document, as ``export_body`` does once it has it."""
            render_information(ministry.document(), io.BytesIO(), format="pdf")

        patch(views, "export_body", body)
        return views, audits
    parish = SimpleNamespace(name="Parish", date_format="month_day_year")
    configuration = Mock()
    configuration.objects.select_related.return_value.get.return_value = (
        SimpleNamespace(active_configuration=SimpleNamespace(parish=parish))
    )
    patch(views, "SystemConfiguration", configuration)
    campaign = Mock()
    campaign.objects.get.return_value = SimpleNamespace(name="Renewal")
    found = campaign.objects.select_related.return_value.get.return_value
    found.active_configuration.values = {}
    for attribute, value in (
        ("Campaign", campaign),
        ("current_snapshot", lambda: None),
        ("database_now", lambda: NOW),
        ("link_families", Mock()),
        ("mark_late", Mock()),
        ("add_contacts", Mock()),
    ):
        patch(views, attribute, value, raising=False)
    if name == "census_changes":
        rows = {"rows": [census.shaped(id="1")]}
        patch(views, "census_changes", lambda *a, **k: rows)
        patch(views, "current_data_time", lambda: NOW)
    elif name == "limitations_report":
        found = limitations.shape_result(limitations.result())
        found["metadata"] = {"source_id": None}
        patch(views, "limitations_report", lambda *a, **k: found)
    elif name == "memberships_to_renew":
        patch(views, "read_rows", lambda *a: ([renewal.row()], [], None))
    elif name == "pledges_to_enter":
        patch(views, "pledge_rows", lambda *a, **k: ([pledge_row()], {}))
    else:
        asked = [tick(1)]
        rows = questions.answer_rows(asked, [answers.family()])
        patch(views, "read_answers", lambda *a: (asked, rows))
    return views, audits


@pytest.mark.parametrize("name", sorted(REPORTS))
def test_a_report_out_of_time_says_what_to_do_instead(monkeypatch, name):
    """The one refusal, with the way back; the attempt is audited once, as denied."""
    views, audits = stubbed(monkeypatch, name)
    form = {"format": "pdf", "browser_timezone": "UTC"}
    if name in ("pledges_to_enter", "ministry_report"):
        form |= {"stage": "all"}
    if name == "ministry_report":
        form |= {"search": ""}
    response = views.export(RequestFactory().post("/x", form), uuid4())
    assert response.status_code == 400, response.content
    refused = json.loads(response.content)["refusal"]
    assert refused["message"] == "This list is too long for a PDF."
    assert refused["fix"] in (
        "Choose XLSX or CSV, or narrow the filters.",
        "Choose CSV or XLSX, or narrow the filters.",
    )
    assert refused["link"]["url"] == reverse(f"admin:{name}")
    assert refused["link"]["label"].startswith("Return to ")
    assert len(audits) == 1 and "denied" in audits[0]
