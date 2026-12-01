"""Times in the browser's time zone (UI-R-018).

``{% local_time value %}`` renders ``<time datetime="…Z" data-local-time>``
holding a server fallback; ``sync.js`` rewrites the text with the browser's
``Intl.DateTimeFormat``, in its own zone and locale, on load and after every
in-place swap. Times are stored in UTC and never labelled "UTC". The
fallback has the same shape as the browser's text (month, day, 12-hour
clock), so replacing it barely moves anything (UI-R-011).
"""

from datetime import UTC, datetime

from django import template
from django.utils import timezone
from django.utils.html import format_html

register = template.Library()

# "compact" for table cells (the year only when it is not this year);
# "full" with the year, for a sentence; "seconds" is "compact" with the
# seconds, for log records a second apart (the Logs and Audit pages).
STYLES = ("compact", "full", "seconds")


def fallback(value: datetime, style: str, now: datetime) -> str:
    """The server's text for ``value`` (UTC), shaped like the browser's."""
    hour = value.hour % 12 or 12
    seconds = f":{value:%S}" if style == "seconds" else ""
    clock = f"{hour}:{value:%M}{seconds} {'AM' if value.hour < 12 else 'PM'}"
    day = f"{value:%b} {value.day}"
    if style == "full" or value.year != now.year:
        day += f", {value.year}"
    return f"{day}, {clock}"


@register.simple_tag
def local_time(value: datetime | None, style: str = "compact") -> str:
    """A ``<time>`` element for ``value``, or nothing when there is none
    (``None``, or a missing variable, which templates render as "")."""
    if not value:
        return ""
    if style not in STYLES:
        raise ValueError(f"local_time style must be one of {STYLES}")
    utc = value.astimezone(UTC)
    return format_html(
        '<time datetime="{}" data-local-time="{}">{}</time>',
        utc.isoformat().replace("+00:00", "Z"),
        style,
        fallback(utc, style, timezone.now().astimezone(UTC)),
    )
