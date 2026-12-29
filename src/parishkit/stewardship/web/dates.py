"""The one parish-selected date format shared by pages, email, PDFs and exports.

An Admin picks one ``date_format`` code in Parish settings. Every server-side
date and timestamp goes through :func:`format_date` / :func:`format_instant`;
``date-format-v1.js`` mirrors the same table for ``data-local-instant``
elements, reading the code from ``<body data-date-format>``. Keep the two in
step: ``tests/stewardship/test_date_format.py`` pins the Python table and the
browser tests pin the JS one against the same examples.

US styles pair with a 12-hour clock; European and ISO styles with a 24-hour
clock. Each style has a compact variant for Admin table cells
(ui-conventions#date-format): long month names shorten and numeric years
drop to two digits, while ISO stays ISO.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, time
from typing import NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from parishkit.stewardship.campaigns.intervals import resolve_local
from parishkit.stewardship.schema_primitives import timezone_names

DEFAULT = "us_long"
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

# code: (Admin label, full date pattern, compact date pattern). Patterns use
# {month} (full name), {mon} (abbreviation), {day}, {dd}, {mm}, {yyyy} and {yy}.
# The clock and the date/time separator follow from the code: see _clock().
_STYLES = {
    "us_long": ("January 1, 2027", "{month} {day}, {yyyy}", "{mon} {day}, {yyyy}"),
    "us_medium": ("Jan 1, 2027", "{mon} {day}, {yyyy}", "{mon} {day}, {yyyy}"),
    "us_numeric": ("01/01/2027 (month first)", "{mm}/{dd}/{yyyy}", "{mm}/{dd}/{yy}"),
    "eu_long": ("1 January 2027", "{day} {month} {yyyy}", "{day} {mon} {yyyy}"),
    "eu_medium": ("1 Jan 2027", "{day} {mon} {yyyy}", "{day} {mon} {yyyy}"),
    "eu_numeric": ("01/01/2027 (day first)", "{dd}/{mm}/{yyyy}", "{dd}/{mm}/{yy}"),
    "eu_dot": ("01.01.2027", "{dd}.{mm}.{yyyy}", "{dd}.{mm}.{yy}"),
    "iso": ("2027-01-01 (ISO 8601)", "{yyyy}-{mm}-{dd}", "{yyyy}-{mm}-{dd}"),
}
FORMATS = tuple(_STYLES)
CHOICES = tuple((code, style[0]) for code, style in _STYLES.items())

# A request (or worker job) may lend a zero-argument callable that returns
# the active code; it is only called when something actually formats a date,
# so JSON endpoints and redirects never pay for a configuration lookup.
_resolver = ContextVar("stewardship_date_format", default=None)


def use(resolver):
    """Install a lazy format resolver for this context; returns a reset token."""
    return _resolver.set(resolver)


def reset(token):
    """Undo :func:`use` so one request's choice never leaks into the next."""
    _resolver.reset(token)


# The parish's time zone, lent the same way, for the one time in a file that
# isn't in its reader's zone: the footer of a printed spreadsheet.
_zone_resolver = ContextVar("stewardship_parish_zone", default=None)


def use_zone(resolver):
    """Lend a lazy resolver of the parish's zone name; returns a reset token."""
    return _zone_resolver.set(resolver)


def reset_zone(token):
    """Undo :func:`use_zone`."""
    _zone_resolver.reset(token)


@contextmanager
def using_zone(name):
    """Lend the parish zone ``name`` for the duration of a block."""
    token = use_zone(lambda: name)
    try:
        yield
    finally:
        reset_zone(token)


def lent_zone():
    """The lent parish zone's name, or UTC when none is known."""
    resolver = _zone_resolver.get()
    return (resolver() if resolver is not None else None) or "UTC"


def current():
    """The active format code, falling back to the default when none is known."""
    resolver = _resolver.get()
    return normalized(resolver() if resolver is not None else None)


def normalized(style):
    """Unset or unknown codes (older snapshots, bootstrap pages) mean the default."""
    return style if style in _STYLES else DEFAULT


def format_date(value, style=None, *, compact=False):
    """Render a calendar date in the chosen style, e.g. "January 5, 2027"."""
    if type(value) is not date:
        raise ValueError("Date formatting requires a calendar date.")
    entry = _STYLES[normalized(style) if style is not None else current()]
    return entry[2 if compact else 1].format(
        month=MONTHS[value.month - 1],
        mon=MONTHS[value.month - 1][:3],
        day=value.day,
        dd=f"{value.day:02d}",
        mm=f"{value.month:02d}",
        yyyy=f"{value.year:04d}",
        yy=f"{value.year % 100:02d}",
    )


def _clock(style):
    """(12-hour clock?, date/time separator) paired with a style code.

    Worded dates read as prose ("January 5, 2027 at 3:04 PM", "5 January
    2027, 15:04"); numeric dates are followed directly by the time.
    """
    worded = style.endswith(("_long", "_medium"))
    separator = (" at " if style.startswith("us_") else ", ") if worded else " "
    return style.startswith("us_"), separator


def format_time(value, style=None):
    """Render a wall-clock time with the style's paired 12- or 24-hour clock."""
    style = normalized(style) if style is not None else current()
    if _clock(style)[0]:
        meridiem = "AM" if value.hour < 12 else "PM"
        return f"{value.hour % 12 or 12}:{value.minute:02d} {meridiem}"
    return f"{value.hour:02d}:{value.minute:02d}"


def format_instant(value, timezone, style=None, *, compact=False):
    """Render an aware instant in ``timezone``, e.g. "January 5, 2027 at 3:04 PM EST".

    Compact timestamps (Admin table cells, ui-conventions#date-format) drop the
    time-zone abbreviation.
    """
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Timestamp formatting requires a timezone-aware instant.")
    style = normalized(style) if style is not None else current()
    zone = ZoneInfo(timezone) if isinstance(timezone, str) else timezone
    local = value.astimezone(zone)
    text = format_date(local.date(), style, compact=compact)
    if compact:
        return f"{text} {format_time(local, style)}"
    return f"{text}{_clock(style)[1]}{format_time(local, style)} {local.tzname()}"


# The exact values native date and time controls submit. fromisoformat()
# alone also takes "20261004", "2026-W40-7", "0915", "T09:15", fractions and
# (Python 3.14) "24:00", none of which a control sends.
# ASCII digits only, and hours 00-23 so no Python version reads "24:00".
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_CLOCK = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9])?")


class UnknownZone(ValueError):
    """The browser sent no time zone, or one outside the IANA catalog."""


def browser_zone(zone):
    """The browser's IANA ``zone`` as a ``ZoneInfo``, or :class:`UnknownZone`.

    Only names in the frozen IANA catalog (aliases included, e.g.
    "Asia/Calcutta") reach zoneinfo, which keeps paths and directory names
    away from it; a catalog name this host's tzdata lacks is unknown too.
    """
    if zone not in timezone_names():
        raise UnknownZone("Unknown time zone.")
    try:
        return ZoneInfo(zone)
    except ZoneInfoNotFoundError:
        raise UnknownZone("Unknown time zone.") from None


def unasked_zone(zone, fallback):
    """The zone a download that asks for none uses: the browser's, else ``fallback``.

    Downloads never ask for a time zone except System logs (#1679,
    ui-conventions "Downloaded files", Time zones); the form posts the
    browser's zone silently (``data-browser-zone``) for the frame times. The
    choice was never the reader's, so nothing is refused for it: a missing,
    empty or unknown name (no Intl, "Etc/Unknown", a tab from before the
    change) falls back to ``fallback``, which the file names. The export
    views pass the parish's zone (:func:`parish_zone`); the Participation
    page's own address parsing passes UTC.
    """
    return zone if type(zone) is str and zone in timezone_names() else fallback


def download_zone(chosen, browser):
    """The zone a page download writes its times in (#1679).

    No download asks for a zone (ui-conventions "Downloaded files", Time
    zones): the export row posts the browser's, ``browser`` (the
    ``browser_timezone`` field), taken as :func:`unasked_zone` takes it, so
    a missing or unknown one falls back to the parish's zone. ``chosen`` is
    an explicit ``timezone`` field, None when absent: System logs' "Times
    in" choice, or a tab opened before #1679 whose form still asked. It
    wins, unchanged, and the caller checks it as strictly as it always has.
    """
    if chosen is not None:
        return chosen
    # The parish's zone is a database read, made only when it is needed.
    return unasked_zone(browser, None) or parish_zone()


def parish_zone():
    """The active configuration's parish time zone, or UTC before setup.

    The fallback for a download that asks for no zone when the browser sent
    none it knows (:func:`unasked_zone`), and for a host command, which has
    no browser. Imported lazily: the web helpers load before the models.
    """
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    zone = SystemConfiguration.objects.values_list(
        "active_configuration__parish__timezone", flat=True
    ).first()
    return zone or "UTC"


def refuse_zoneless_dates(parameters, expected, dates=("start", "end")):
    """Refuse an export form from a page loaded before its dates had a zone.

    Such a form (a tab opened before #558's release) sends every expected
    field except ``zone``. With any of its ``dates`` fields filled,
    :class:`UnknownZone` lets the view say to reload the page rather than
    call the fields invalid.
    """
    if (
        "zone" not in parameters
        and expected - {"zone"} <= set(parameters)
        and any(parameters.get(name) for name in dates)
    ):
        raise UnknownZone("The export form came from a page without zones.")


def browser_instant(day, clock, zone):
    """Convert a date and time typed in the browser's time zone to a UTC instant.

    ``day`` and ``clock`` are the native date and time controls' values
    ("2026-11-01", "01:30" or "01:30:00"); ``zone`` is the browser's IANA zone,
    which the page script puts in a hidden field (the Admin portal requires
    JavaScript, #565). The date and time are checked first: any other spelling
    (offsets included), or a date whose instant falls outside the
    representable years, raises ``ValueError``. Then a blank zone or one
    outside the IANA catalog raises :class:`UnknownZone`, a ``ValueError``
    the caller can tell apart.

    Daylight-saving edges never reject the form. They follow the one rule
    every schedule uses (ui-conventions#schedules, ``resolve_local``): a time
    that occurs twice (clocks fall back) is the first occurrence, and a time
    skipped when clocks spring forward is the first instant after the gap, so
    2:30 AM is stored as 3:00 AM daylight time (not ``zoneinfo``'s ``fold=0``
    reading, 3:30 AM).
    """
    if not (_DAY.fullmatch(day) and _CLOCK.fullmatch(clock)):
        raise ValueError("Use the date and time controls' own format.")
    browser_zone(zone)  # Refuses a blank or unknown zone before resolving.
    local = datetime.combine(date.fromisoformat(day), time.fromisoformat(clock))
    try:
        return resolve_local(local, zone)
    except ValueError:  # e.g. 0001-01-01 east of UTC, 9999-12-31 west
        raise ValueError("That date is out of range.") from None


def browser_day_start(day, zone):
    """The UTC instant at which calendar ``day`` begins in the browser's zone.

    A day filter covers ``[browser_day_start(day), browser_day_start(day + 1))``,
    so a daylight-saving day is 23 or 25 hours long. Where clocks spring
    forward at midnight, so the day has no 00:00, the day starts at the first
    instant after the gap (as :func:`browser_instant` reads it): the change
    itself, shown as 01:00.
    Raises :class:`UnknownZone` for a blank or unknown zone.
    """
    return browser_instant(day.isoformat(), "00:00", zone)


@contextmanager
def using(style):
    """Format with one known parish style for the duration of a block.

    Exports pin the style of the configuration they were requested under, so
    a render never depends on a later settings change.
    """
    token = use(lambda: style)
    try:
        yield
    finally:
        reset(token)


def format_local(value, style=None, *, compact=False):
    """Render an aware datetime already converted to its display time zone."""
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Timestamp formatting requires a timezone-aware instant.")
    return format_instant(value, value.tzinfo, style, compact=compact)


# Exports: CSV is ISO 8601 for every parish ("2027-01-31", and timestamps as
# "2027-01-31 14:05:00-05:00" in the export's stated display time zone, with
# the offset so the repeated hour at a daylight-saving change stays
# unambiguous), so files sort and import predictably. XLSX cells are native
# dates using Excel's built-in locale-aware formats, so each viewer's Excel
# shows its own regional style.
# PDFs, which people read rather than process, use the parish's choice.
XLSX_DATE = 14  # Excel's built-in short date
XLSX_DATETIME = 22  # Excel's built-in short date and time


def download_instant(value):
    """A download's instant ``value``, truncated to whole milliseconds (#2453).

    One instant names an XLSX download to the second
    (``%Y%m%d-%H%M%SZ``), fills its Report information sheet's date-time
    cell and sets the workbook's Created property (#926). The cell is an
    Excel serial number, which openpyxl reads back rounded to the nearest
    millisecond, while the name and Created drop the fraction of a second.
    An instant less than half a millisecond before a second boundary
    (01:08:51.9996) therefore read back as the next second (01:08:52.000)
    and no longer matched its own file name. Truncating the instant once,
    before any of the three uses it, leaves the cell nothing to round
    (and never changes the second), so all three agree.
    """
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


class Span(NamedTuple):
    """An inclusive calendar period shown as one value, e.g. a comparison year."""

    start: date
    end: date


def csv_text(value):
    """ISO text for a date or display-zone timestamp; other values unchanged."""
    if isinstance(value, Span):
        return f"{value.start.isoformat()} through {value.end.isoformat()}"
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    return value


def display_text(value, *, compact=False):
    """The parish's chosen format for a date or timestamp; others unchanged."""
    if isinstance(value, Span):
        return f"{format_date(value.start)} through {format_date(value.end)}"
    if isinstance(value, datetime):
        return format_local(value, compact=compact)
    if isinstance(value, date):
        return format_date(value, compact=compact)
    return value
