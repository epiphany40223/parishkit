"""A readable first text for the times ``date-format-v1.js`` writes (#3840).

A template draws ``<time datetime="X" data-local-instant>X</time>`` with the
exact UTC instant twice, and the page script replaces the text with the
reader's own local time. Until it has run, a slow page showed the long raw
instant, which wraps more, so what lies below moved once it was replaced.
:func:`readable` rewrites a finished page's text, never its ``datetime``, to
the same form in the parish's time zone, or in UTC, by name, before setup.

Only a page the browser opens is rewritten (``Sec-Fetch-Dest: document``).
What a script fetches (a poll, an in-place answer) is localized before it is
shown, and a caller that is no browser (pk-admin) sends no such header, so
both keep the exact bytes the view made.
"""

import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from parishkit.stewardship.wall_clock import WEEKDAYS

from . import dates

MARK = b"data-local-instant"
# A <time> with text alone, or a part whose contents are never shown as
# markup, matched whole so nothing in it is touched. A <template> matters:
# live-status-v1.js compares its markup with the next poll's, which is raw.
_PARTS = re.compile(
    rb"<(template|script|style|textarea)\b.*?</\1>|<!--.*?-->"
    rb"|(<time\b([^<>]*)>)([^<>]*)</time>",
    re.DOTALL,
)
_ATTRIBUTE = re.compile(rb'([a-z-]+)(?:="([^"]*)")?')


def first_text(moment, zone, marks, style, now):
    """``moment`` in the form its element's ``marks`` ask for, as markup.

    The forms and their precedence are ``localize``'s in date-format-v1.js.
    ``zone`` None means UTC, named after every clock time, including those
    whose form has no zone name, so it never passes for a local time.
    """
    local = moment.astimezone(zone or UTC)
    compact = b"data-compact" in marks
    unnamed = "" if zone else " UTC"
    clock = dates.format_time(local, style)
    day = dates.format_date(local.date(), style, compact=compact)
    time, space, meridiem = clock.partition(" ")
    precise = f"{time}:{local.second:02d}{space}{meridiem} {local.tzname()}"
    if b"data-stacked" in marks and b"data-precise" in marks:
        return f"<span>{day}</span> <span>{precise}</span>"
    if b"data-day-only" in marks:
        return day
    if b"data-day-time" in marks:
        full = dates.format_date(local.date(), style)
        return f"{WEEKDAYS[local.weekday()]}, {full}, {clock}{unnamed}"
    if b"data-time-only" in marks:
        ahead = (local.date() - now.astimezone(zone or UTC).date()).days
        if b"data-time-day" not in marks or ahead == 0:
            return clock + unnamed
        if ahead == 1:
            return f"{clock}{unnamed} tomorrow"
        return dates.format_instant(local, local.tzinfo, style)
    if b"data-precise" in marks:
        return f"{day} {precise}"
    text = dates.format_instant(local, local.tzinfo, style, compact=compact)
    return text + unnamed if compact else text


def rewrite(content, zone, style, now):
    """``content`` with each raw instant's text made readable.

    An element is left alone unless its text is exactly its ``datetime``, an
    ISO instant with an offset. Nothing of the page is copied into the new
    text: it is drawn from the parsed instant alone.
    """

    def replace(match):
        opening, inside, text = match.group(2, 3, 4)
        if opening is None or MARK not in inside:
            return match[0]
        marks = dict(_ATTRIBUTE.findall(inside))
        if MARK not in marks or marks.get(b"datetime") != text:
            return match[0]
        try:
            moment = datetime.fromisoformat(text.decode("ascii"))
            if moment.utcoffset() is None:
                return match[0]
            words = first_text(moment, zone, marks, style, now)
        except (ValueError, OverflowError):
            return match[0]
        return opening + words.encode() + b"</time>"

    return _PARTS.sub(replace, content)


def _zone(name):
    """The parish's zone, or None before setup or when this host lacks it."""
    try:
        return ZoneInfo(name) if name else None
    except (KeyError, ValueError, OSError):
        return None


def _whole(content):
    """Whether ``content`` is one complete HTML document, not a part of one."""
    return content.lstrip()[:14].lower() == b"<!doctype html" and (
        content.rstrip().endswith(b"</html>")
    )


def readable(request, response, parish):
    """Make a page's times readable in place, and return the response.

    ``parish`` gives the parish the page was drawn for, or None. It is called
    only for a page that holds such an element, and must read nothing for a
    streamed one, whose read guard still owns the connection. Every other
    answer keeps its bytes: fetched, compressed or downloaded ones, and any
    whose headers already describe its body (a length or an ETag).

    A report is streamed (``responses.campaign_response``) as one piece, a
    page drawn before its headers. That piece is rewritten once its guard has
    passed it, on its way out, so the guard, its checks and its close are
    untouched (#3994). A piece that is not a whole page keeps its bytes.
    """
    if (
        request.headers.get("Sec-Fetch-Dest") != "document"
        or not response.get("Content-Type", "").startswith("text/html")
        or any(
            response.has_header(name)
            for name in (
                "Content-Disposition",
                "Content-Encoding",
                "Content-Length",
                "ETag",
            )
        )
    ):
        return response

    def page(content):
        """``content`` with its times readable, in the drawn page's format."""
        drawn = parish()
        zone = _zone(getattr(drawn, "timezone", None))
        style = dates.normalized(getattr(drawn, "date_format", None))
        return rewrite(content, zone, style, datetime.now(UTC))

    if response.streaming:
        # ``map`` has no ``close``, so the response's own closers stay as is.
        response.streaming_content = map(
            lambda piece: page(piece) if MARK in piece and _whole(piece) else piece,
            response.streaming_content,
        )
    elif MARK in response.content:
        response.content = page(response.content)
    return response
