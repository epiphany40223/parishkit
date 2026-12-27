"""The readable first text of a page's times, before its script runs (#3840)."""

import time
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
    """A page of 1,000 rows (about 700 KB) takes a fraction of a second; the
    bound is generous, for a busy machine."""
    filler = "<td><span>word</span></td>" * 20
    row = f"<tr><td>{element('data-compact')}</td>{filler}</tr>"
    page = (row * 1000).encode()
    start = time.perf_counter()
    html = rewrite(page, NEW_YORK, "us_long", NOW)
    assert time.perf_counter() - start < 2
    assert html.count(b">Jan 5, 2027 3:04 PM</time>") == 1000


def through(monkeypatch, response, dest="document", parish=True):
    """``response`` after the middleware, and how often it read the parish."""
    reads = []

    def display_parish(request):
        reads.append(request)
        values = {"timezone": "America/New_York", "date_format": "iso"}
        return SimpleNamespace(**values) if parish else None

    monkeypatch.setattr(branding_context, "display_parish", display_parish)
    headers = {"Sec-Fetch-Dest": dest} if dest else {}
    request = RequestFactory().get("/admin/", headers=headers)
    middleware = branding_context.DateFormatMiddleware(lambda _: response)
    return middleware(request), len(reads)


def test_an_opened_page_uses_the_parishs_zone_and_format(monkeypatch):
    """The middleware lends both; before setup it is UTC in the default."""
    response, _ = through(monkeypatch, HttpResponse(element()))
    assert b">2027-01-05 15:04 EST</time>" in response.content
    response, _ = through(monkeypatch, HttpResponse(element()), parish=False)
    assert b">January 5, 2027 at 8:04 PM UTC</time>" in response.content


@pytest.mark.parametrize("dest", ["empty", "iframe", None])
def test_a_fetched_answer_keeps_its_bytes(monkeypatch, dest):
    """A poll, an in-place answer and pk-admin (no such header) read nothing."""
    response, reads = through(monkeypatch, HttpResponse(element()), dest)
    assert response.content == element().encode() and reads == 0


@pytest.mark.parametrize(
    "response",
    [
        HttpResponse("<p>A Family page</p>"),
        HttpResponse(element(), content_type="text/plain"),
        JsonResponse({"html": element()}),
        HttpResponse(element(), headers={"Content-Encoding": "gzip"}),
        HttpResponse(element(), headers={"Content-Disposition": "attachment"}),
        HttpResponse(element(), headers={"ETag": '"a"'}),
        HttpResponse(element(), headers={"Content-Length": str(len(element()))}),
    ],
    ids=["family", "text", "json", "compressed", "download", "etag", "length"],
)
def test_other_answers_keep_their_bytes(monkeypatch, response):
    """Nothing is read or changed for an answer that is no Admin page."""
    before = response.content
    after, reads = through(monkeypatch, response)
    assert after.content == before and reads == 0


def test_a_streamed_answer_is_never_read(monkeypatch):
    """Its producer still holds its guard, so it must not be consumed here."""
    response, reads = through(monkeypatch, StreamingHttpResponse(iter([element()])))
    assert reads == 0
    assert b"".join(response.streaming_content) == element().encode()
