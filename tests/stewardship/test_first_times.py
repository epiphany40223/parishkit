"""The readable first text of a page's times, before its script runs (#3840)."""

import time
from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.test import RequestFactory

from parishkit.stewardship.accounts import branding_context
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.first_times import rewrite

NEW_YORK = ZoneInfo("America/New_York")
AT = "2027-01-05T20:04:09.123456+00:00"
NOW = datetime(2027, 1, 5, 21, tzinfo=UTC)


def element(marks="", at=AT, text=None):
    """One <time> as the templates write it, its text the raw instant."""
    text = at if text is None else text
    return f'<time datetime="{at}" data-local-instant {marks}>{text}</time>'


def shown(marks="", at=AT, zone=NEW_YORK, style="us_long", now=NOW):
    """The element's first text, its opening tag checked to be unchanged."""
    html = rewrite(element(marks, at).encode(), zone, style, now).decode()
    opening = element(marks, at, "").removesuffix("</time>")
    assert html.startswith(opening) and html.endswith("</time>")
    return html.removeprefix(opening).removesuffix("</time>")


@pytest.mark.parametrize(
    ("marks", "us", "eu", "unset"),
    [
        (
            "",
            "January 5, 2027 at 3:04 PM EST",
            "05.01.2027 15:04 EST",
            "January 5, 2027 at 8:04 PM UTC",
        ),
        (
            "data-compact",
            "Jan 5, 2027 3:04 PM",
            "05.01.27 15:04",
            "Jan 5, 2027 8:04 PM UTC",
        ),
        (
            "data-compact data-precise",
            "Jan 5, 2027 3:04:09 PM EST",
            "05.01.27 15:04:09 EST",
            "Jan 5, 2027 8:04:09 PM UTC",
        ),
        (
            "data-compact data-precise data-stacked",
            "<span>Jan 5, 2027</span> <span>3:04:09 PM EST</span>",
            "<span>05.01.27</span> <span>15:04:09 EST</span>",
            "<span>Jan 5, 2027</span> <span>8:04:09 PM UTC</span>",
        ),
        ("data-day-only", "January 5, 2027", "05.01.2027", "January 5, 2027"),
        ("data-compact data-day-only", "Jan 5, 2027", "05.01.27", "Jan 5, 2027"),
        (
            "data-day-time",
            "Tuesday, January 5, 2027, 3:04 PM",
            "Tuesday, 05.01.2027, 15:04",
            "Tuesday, January 5, 2027, 8:04 PM UTC",
        ),
        ("data-time-only", "3:04 PM", "15:04", "8:04 PM UTC"),
        ("data-time-only data-time-day", "3:04 PM", "15:04", "8:04 PM UTC"),
    ],
)
def test_each_form_in_the_parishs_zone_or_named_utc(marks, us, eu, unset):
    """Both clocks, and UTC by name when the parish has no zone yet."""
    assert shown(marks) == us
    assert shown(marks, style="eu_dot") == eu
    assert shown(marks, zone=None) == unset


@pytest.mark.parametrize("style", dates.FORMATS)
def test_every_format_a_parish_can_choose(style):
    """The full and compact forms are the shared formatter's own."""
    moment = datetime.fromisoformat(AT)
    for marks, compact in (("", False), ("data-compact", True)):
        assert shown(marks, style=style) == dates.format_instant(
            moment, NEW_YORK, style, compact=compact
        )


def test_a_coming_time_names_tomorrow_by_the_parishs_day():
    """Today alone, tomorrow in words, any other day in full."""
    marks = "data-time-only data-time-day"
    # 11:30 PM on January 5 in New York, already January 6 in UTC.
    late = "2027-01-06T04:30:00+00:00"
    assert shown(marks, at=late) == "11:30 PM"
    assert shown(marks, at=late, zone=None) == "4:30 AM UTC tomorrow"
    assert shown(marks, at="2027-01-06T14:00:00+00:00") == "9:00 AM tomorrow"
    assert (
        shown(marks, at="2027-01-08T14:00:00+00:00") == "January 8, 2027 at 9:00 AM EST"
    )


@pytest.mark.parametrize(
    ("at", "expected"),
    [
        # Clocks go back: 1:30 AM twice, told apart by the zone's name.
        ("2026-11-01T05:30:00+00:00", "Nov 1, 2026 1:30:00 AM EDT"),
        ("2026-11-01T06:30:00+00:00", "Nov 1, 2026 1:30:00 AM EST"),
        # Clocks go forward: 1:59 AM, then 3:00 AM.
        ("2027-03-14T06:59:59+00:00", "Mar 14, 2027 1:59:59 AM EST"),
        ("2027-03-14T07:00:00+00:00", "Mar 14, 2027 3:00:00 AM EDT"),
    ],
)
def test_clock_changes(at, expected):
    """The zone's rules of that day apply, not today's offset."""
    assert shown("data-compact data-precise", at=at) == expected


def test_the_attributes_may_come_in_any_order():
    """Some templates write datetime last, or a class first."""
    for opening in (
        f'<time data-local-instant datetime="{AT}">',
        f'<time class="nowrap" datetime="{AT}" data-local-instant>',
    ):
        html = rewrite(f"{opening}{AT}</time>".encode(), NEW_YORK, "iso", NOW)
        assert html.decode() == f"{opening}2027-01-05 15:04 EST</time>"


@pytest.mark.parametrize(
    "html",
    [
        # Already readable, empty, or not this instant.
        element(text="3:04 PM"),
        element(text=""),
        element(text="2027-01-05T20:04:10+00:00"),
        # Not an instant, or one no zone can show.
        element(at="soon"),
        element(at="2027-01-05"),
        element(at="2027-01-05T20:04:00"),
        element(at="0001-01-01T00:00:00+00:00"),
        # Not marked: only the word in another attribute.
        f'<time datetime="{AT}" title="data-local-instant">{AT}</time>',
        # Hostile text stays as escaped as it came.
        element(at="&lt;script&gt;alert(1)&lt;/script&gt;"),
        element(at="é"),
        f"<p>&lt;time datetime=&quot;{AT}&quot; data-local-instant&gt;{AT}</p>",
        # Never shown as markup; a poll compares a template's own markup.
        f'<template data-live-mirror="a"><p>{element()}</p></template>',
        f"<script>const x = '{element()}';</script>",
        f"<textarea>{element()}</textarea>",
        f"<!-- {element()} -->",
    ],
)
def test_anything_else_keeps_its_bytes(html):
    """The rewrite changes a raw instant's text and nothing else."""
    assert rewrite(html.encode(), NEW_YORK, "us_long", NOW) == html.encode()


def test_a_big_page_is_quick():
    """A page of 1,000 rows (about 700 KB) takes about 20 ms of computing. A
    pattern that read to the page's end from every tag takes over a minute. Not
    real time, which a busy machine lengthens."""
    filler = "<td><span>word</span></td>" * 20
    row = f"<tr><td>{element('data-compact')}</td>{filler}</tr>"
    page = (row * 1000).encode()
    start = time.thread_time()
    html = rewrite(page, NEW_YORK, "us_long", NOW)
    assert time.thread_time() - start < 2
    assert html.count(b">Jan 5, 2027 3:04 PM</time>") == 1000


def whole(*parts):
    """A complete HTML page, as a report's one piece is."""
    return f"\n<!doctype html>\n<html>{''.join(parts)}</html>\n".encode()


def through(monkeypatch, response, dest="document", parish=True, pinned=None):
    """``response`` after the middleware, for a page drawn as every template
    is: it asks for the date format once, inside ``dates.using`` when
    ``pinned``. A parish once found is never read again, not even while a
    streamed page is sent."""
    reads = []

    def display_parish(request):
        assert not (parish and reads), "read again after the page was drawn"
        reads.append(request)
        values = {"timezone": "America/New_York", "date_format": "iso"}
        return SimpleNamespace(**values) if parish else None

    def view(request):
        with dates.using(pinned) if pinned else nullcontext():
            dates.current()
        return response

    monkeypatch.setattr(branding_context, "display_parish", display_parish)
    headers = {"Sec-Fetch-Dest": dest} if dest else {}
    request = RequestFactory().get("/admin/", headers=headers)
    return branding_context.DateFormatMiddleware(view)(request)


def test_an_opened_page_uses_the_parishs_zone_and_format(monkeypatch):
    """The middleware lends both; before setup it is UTC in the default."""
    response = through(monkeypatch, HttpResponse(element()))
    assert b">2027-01-05 15:04 EST</time>" in response.content
    response = through(monkeypatch, HttpResponse(element()), parish=False)
    assert b">January 5, 2027 at 8:04 PM UTC</time>" in response.content


def test_a_page_drawn_in_a_pinned_format_uses_the_parishs_zone(monkeypatch):
    """A report email's saved copy never asks the middleware for the format,
    yet its times are the parish's, not UTC."""
    response = through(monkeypatch, HttpResponse(element()), pinned="iso")
    assert b">2027-01-05 15:04 EST</time>" in response.content


@pytest.mark.parametrize("dest", ["empty", "iframe", None])
def test_a_fetched_answer_keeps_its_bytes(monkeypatch, dest):
    """A poll, an in-place answer and pk-admin (no such header), streamed or not."""
    response = through(monkeypatch, HttpResponse(element()), dest)
    assert response.content == element().encode()
    page = whole(element())
    response = through(monkeypatch, StreamingHttpResponse(iter([page])), dest)
    assert response.getvalue() == page


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize(
    "headers",
    [
        {"Content-Type": "text/plain"},
        {"Content-Encoding": "gzip"},
        {"Content-Disposition": "attachment"},
        {"ETag": '"a"'},
        {"Content-Length": "9"},
    ],
    ids=["text", "compressed", "download", "etag", "length"],
)
def test_other_answers_keep_their_bytes(monkeypatch, headers, streamed):
    """A download or export keeps every byte, whichever way it is sent."""
    page = whole(element())
    kind = StreamingHttpResponse if streamed else HttpResponse
    response = through(monkeypatch, kind([page], headers=headers))
    assert response.getvalue() == page


@pytest.mark.parametrize(
    "response",
    [HttpResponse("<p>A Family page</p>"), JsonResponse({"html": element()})],
    ids=["family", "json"],
)
def test_an_answer_without_the_element_is_unchanged(monkeypatch, response):
    """A page with no such time, and JSON that holds one."""
    before = response.content
    assert through(monkeypatch, response).content == before


class Pieces:
    """A guarded stream's outline: counts its steps, may refuse, and closes."""

    def __init__(self, pieces, refuse_at=None):
        self.pieces, self.refuse_at = list(pieces), refuse_at
        self.steps = self.closes = 0

    def __iter__(self):
        return self

    def __next__(self):
        self.steps += 1
        if self.steps == self.refuse_at:
            raise PermissionError("refused")
        if not self.pieces:
            raise StopIteration
        return self.pieces.pop(0)

    def close(self):
        self.closes += 1


def test_a_streamed_page_is_readable_and_its_stream_untouched(monkeypatch):
    """Nothing is taken from the stream before the server asks for it, and
    the response still closes it exactly once (#3994)."""
    content = Pieces([whole(element())])
    response = through(monkeypatch, StreamingHttpResponse(content))
    assert response.streaming and content.steps == 0
    closers = list(response._resource_closers)
    assert closers == [content.close]
    assert list(response) == [
        whole(element(text="2027-01-05 15:04 EST")),
    ]
    assert content.steps == 2 and content.closes == 0
    response.close()
    assert content.closes == 1


def test_a_guard_that_refuses_in_the_middle_still_refuses(monkeypatch):
    """Its own error comes through, after the pieces it let pass."""
    content = Pieces([whole(element()), b"never sent"], refuse_at=2)
    stream = iter(through(monkeypatch, StreamingHttpResponse(content)))
    assert b">2027-01-05 15:04 EST</time>" in next(stream)
    with pytest.raises(PermissionError, match="refused"):
        next(stream)
    assert content.steps == 2


@pytest.mark.parametrize("pieces", [[], [b""]])
def test_an_empty_stream_stays_empty(monkeypatch, pieces):
    """An unchanged poll's answer is one empty piece."""
    response = through(monkeypatch, StreamingHttpResponse(iter(pieces)))
    assert list(response) == pieces


def test_a_page_in_parts_keeps_its_bytes_wherever_it_is_cut(monkeypatch):
    """Only a whole page is rewritten: a part could begin inside a script, a
    comment or the element itself."""
    page = whole(f"<script>'{element()}'</script>", element())
    for cut in range(1, len(page) - 1):
        parts = [page[:cut], page[cut:]]
        # The page's outer line breaks may be cut off without harm.
        if any(part.strip() == page.strip() for part in parts):
            continue
        response = through(monkeypatch, StreamingHttpResponse(iter(parts)))
        assert list(response) == parts
