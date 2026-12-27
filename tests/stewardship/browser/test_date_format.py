"""The browser date formatter matches the server's, for every parish style (#221)."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from parishkit.stewardship.help import topics
from parishkit.stewardship.web import dates, first_times

from .home_overview_components import PATH as HOME
from .test_family_response import expect
from .waits import eventually, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
# The page fixture's browser zone; the server table is checked in that zone.
ZONE = "America/Los_Angeles"
INSTANTS = ("2027-01-05T20:04:00+00:00", "2026-07-04T07:30:00+00:00")
# The English help topics, where System logs' help says how its times read.
HELP = Path(topics.__file__).parent / "en"


def browser_text(page, style, value, *, compact=False):
    """ParishDates.instant() for one style, as a page with that style runs it."""
    return page.evaluate(
        """([style, value, compact]) => {
            document.body.dataset.dateFormat = style;
            return ParishDates.instant(new Date(value), {compact});
        }""",
        [style, value, compact],
    )


def precise(moment, style):
    """A System logs time: compact date, clock with seconds and the zone name.

    No "(UTC-07:00)" offset follows the zone name (#635).
    """
    local = moment.astimezone(ZoneInfo(ZONE))
    if style.startswith("us_"):
        clock = local.strftime(f"{local.hour % 12 or 12}:%M:%S %p")
    else:
        clock = local.strftime("%H:%M:%S")
    return (
        f"{dates.format_date(local.date(), style, compact=True)} {clock} "
        f"{local.tzname()}"
    )


def test_every_style_matches_the_python_formatter(page, component_origin):
    """Full and compact timestamps and calendar dates, style by style."""
    page.goto(component_origin + "/logs")
    for style in dates.FORMATS:
        for value in INSTANTS:
            moment = datetime.fromisoformat(value)
            assert browser_text(page, style, value) == dates.format_instant(
                moment, ZONE, style
            )
            assert browser_text(
                page, style, value, compact=True
            ) == dates.format_instant(moment, ZONE, style, compact=True)
        calendar = page.evaluate(
            """(style) => {
                document.body.dataset.dateFormat = style;
                return [ParishDates.date("2027-01-05"),
                    ParishDates.date("2027-01-05", {compact: true})];
            }""",
            style,
        )
        day = date(2027, 1, 5)
        assert calendar == [
            dates.format_date(day, style),
            dates.format_date(day, style, compact=True),
        ]


@pytest.mark.parametrize("value", INSTANTS, ids=["winter", "summer"])
def test_precise_instants_carry_seconds_and_zone(page, component_origin, value):
    """Standard and daylight time both show their own zone name, for each style."""
    page.goto(component_origin + "/logs")
    moment = datetime.fromisoformat(value).replace(second=7)
    for style in dates.FORMATS:
        text = page.evaluate(
            """([style, value]) => {
                document.body.dataset.dateFormat = style;
                const options = {compact: true, precise: true};
                return ParishDates.instant(new Date(value), options);
            }""",
            [style, moment.isoformat()],
        )
        assert text == precise(moment, style)
        assert "UTC" not in text


# The 2026 Los Angeles transitions: the repeated 1:30 AM in November (daylight,
# then standard) and the last standard second before the March jump to 3 AM.
TRANSITIONS = {
    "fall-back-first": ("2026-11-01T08:30:05+00:00", "1:30:05 AM PDT"),
    "fall-back-second": ("2026-11-01T09:30:05+00:00", "1:30:05 AM PST"),
    "spring-forward-before": ("2026-03-08T09:59:59+00:00", "1:59:59 AM PST"),
    "spring-forward-after": ("2026-03-08T10:00:00+00:00", "3:00:00 AM PDT"),
}


@pytest.mark.parametrize("moment", sorted(TRANSITIONS))
def test_precise_instants_across_daylight_saving_transitions(
    page, component_origin, moment
):
    """The ambiguous and skipped hours name their own zone."""
    value, clock = TRANSITIONS[moment]
    page.goto(component_origin + "/logs")
    text = page.evaluate(
        """(value) => {
            document.body.dataset.dateFormat = "us_long";
            return ParishDates.instant(new Date(value), {compact: true, precise: true});
        }""",
        value,
    )
    assert text.endswith(" " + clock)
    assert text == precise(datetime.fromisoformat(value), "us_long")


def test_pages_localize_with_the_body_style_and_compact_tables(page, component_origin):
    """The page's own style drives every <time>; dense log rows use compact."""
    page.goto(component_origin + "/logs")
    assert page.evaluate("document.body.dataset.dateFormat") == "us_long"
    cell = page.locator("time[data-local-instant][data-compact]").first
    moment = datetime.fromisoformat(cell.get_attribute("datetime"))
    # Log rows are also precise: seconds and zone name (#391 M3), and no
    # "(UTC-07:00)" offset after it (#635).
    assert cell.get_attribute("data-precise") is not None
    assert cell.text_content() == precise(moment, "us_long")
    assert "UTC" not in cell.text_content()
    # Stacked (#2280): the same text, its day shown above its clock time.
    day, clock = cell.inner_text().split("\n")
    assert f"{day} {clock}" == precise(moment, "us_long")
    assert ":" not in day and clock.endswith(" PDT")
    # The page's help topic describes the same form (#635; its About panel
    # did until #3196).
    help_text = " ".join((HELP / "system-logs.md").read_text().split())
    assert "with the zone's short name" in help_text
    assert "offset" not in help_text
    page.evaluate(
        """() => {
            document.body.dataset.dateFormat = "eu_dot";
            ParishDates.localize(document);
        }"""
    )
    assert cell.text_content() == precise(moment, "eu_dot")
    # Without data-precise, a compact cell keeps the short form.
    for style in ("us_long", "eu_dot"):
        assert browser_text(
            page, style, INSTANTS[0], compact=True
        ) == dates.format_instant(
            datetime.fromisoformat(INSTANTS[0]), ZONE, style, compact=True
        )
    # An unknown style falls back to the default rather than failing.
    assert browser_text(page, "fr_FR", INSTANTS[0]) == dates.format_instant(
        datetime.fromisoformat(INSTANTS[0]), ZONE, "us_long"
    )


@pytest.mark.parametrize("compact", [True, False], ids=["compact", "full"])
def test_day_only_instants_show_the_day_in_every_style(page, component_origin, compact):
    """data-day-only shows an instant's browser-zone day alone (#1544).

    Checked for every style, compact and full, on an instant whose UTC day
    differs from its Los Angeles day, and against the same element without
    the attribute, which keeps its clock time.
    """
    page.goto(component_origin + "/logs")
    for style in dates.FORMATS:
        for value in INSTANTS:
            moment = datetime.fromisoformat(value)
            local = moment.astimezone(ZoneInfo(ZONE))
            shown = page.evaluate(
                """([style, value, compact]) => {
                    document.body.dataset.dateFormat = style;
                    const make = (day) => {
                        const node = document.createElement("time");
                        node.setAttribute("data-local-instant", "");
                        if (compact) node.setAttribute("data-compact", "");
                        if (day) node.setAttribute("data-day-only", "");
                        node.dateTime = value;
                        document.body.append(node);
                        return node;
                    };
                    const [alone, whole] = [make(true), make(false)];
                    ParishDates.localize(document);
                    const texts = [alone.textContent, whole.textContent];
                    alone.remove(); whole.remove();
                    return texts;
                }""",
                [style, value, compact],
            )
            day = dates.format_date(local.date(), style, compact=compact)
            assert shown[0] == day
            # Without the attribute the same instant keeps its clock time.
            assert shown[1].startswith(day) and len(shown[1]) > len(day)


def test_day_time_instants_read_as_the_schedule_preview(page, component_origin):
    """data-day-time writes a send as the shared schedule preview does (#1949).

    Its weekday, full date and clock time in the browser's zone, with no
    "at" and no zone name, in every style, on instants whose UTC day
    differs from their Los Angeles day.
    """
    page.goto(component_origin + "/logs")
    for style in dates.FORMATS:
        for value in INSTANTS:
            local = datetime.fromisoformat(value).astimezone(ZoneInfo(ZONE))
            shown = page.evaluate(
                """([style, value]) => {
                    document.body.dataset.dateFormat = style;
                    const node = document.createElement("time");
                    node.setAttribute("data-local-instant", "");
                    node.setAttribute("data-day-time", "");
                    node.dateTime = value;
                    document.body.append(node);
                    ParishDates.localize(document);
                    const text = node.textContent;
                    node.remove();
                    return text;
                }""",
                [style, value],
            )
            assert shown == (
                f"{local:%A}, {dates.format_date(local.date(), style)}, "
                f"{dates.format_time(local.time(), style)}"
            )


# Every form an element can ask for (date-format-v1.js, localize).
FORMS = (
    "",
    "data-compact",
    "data-precise",
    "data-compact data-precise",
    "data-compact data-precise data-stacked",
    "data-day-only",
    "data-compact data-day-only",
    "data-day-time",
    "data-time-only",
    "data-time-only data-time-day",
)


def test_the_servers_first_text_is_the_scripts_own(page, component_origin):
    """In the parish's own zone the script finds nothing to change: the first
    text (web/first_times.py) is its text, in every form and style (#3840). Outside
    the US only the names of zones can differ: "CET" here, "GMT+1" there."""
    page.goto(component_origin + "/logs")
    now = datetime.now(UTC)
    moments = [*INSTANTS, *((now + timedelta(days=n)).isoformat() for n in (0, 1, 3))]
    raw = "".join(
        f'<p><time datetime="{at}" data-local-instant {form}>{at}</time></p>'
        for at in moments
        for form in FORMS
    )
    for style in dates.FORMATS:
        first = first_times.rewrite(raw.encode(), ZoneInfo(ZONE), style, now).decode()
        assert "+00:00</time>" not in first
        before, after = page.evaluate(
            """([style, html]) => {
                document.body.dataset.dateFormat = style;
                const box = document.createElement("div");
                box.innerHTML = html;
                const before = box.innerHTML;
                ParishDates.localize(box);
                return [before, box.innerHTML];
            }""",
            [style, first],
        )
        assert after == before


# The place of each campaign fact and of all that follows on Home.
PLACES = """() => [...document.querySelectorAll(
  '.home-facts > div, [data-getting-started], [data-next-steps], .site-footer'
)].map((node) => {
  const box = node.getBoundingClientRect();
  return [box.top + scrollY, box.height].map(Math.round);
})"""


def test_home_moves_nothing_when_its_times_are_localized(page, component_origin):
    """Home at 320 px, its scripts late: the times read well at once, and
    nothing moves when the script writes them (#3840)."""
    page.set_viewport_size({"width": 320, "height": 844})
    address = component_origin + HOME
    answer = page.request.get(address)
    body = first_times.rewrite(
        answer.body(), ZoneInfo(ZONE), "us_long", datetime.now(UTC)
    )
    page.route(
        address,
        lambda route: route.fulfill(status=200, headers=answer.headers, body=body),
    )
    held = []
    page.route("**/date-format-v1.js*", lambda route: held.append(route))
    page.goto(address, wait_until="commit")
    times = page.locator(".home-facts time[data-local-instant]")
    try:
        expect(page.locator(".site-footer")).to_be_visible()
        styled(page)
        eventually(page, "document.fonts.status", "loaded")
        first, places = times.all_text_contents(), page.evaluate(PLACES)
    finally:
        # A request left waiting would hang the page's closing.
        for route in held:
            route.continue_()
    assert held and first and not any("+00:00" in text for text in first)
    page.wait_for_load_state("load")
    assert page.evaluate("typeof ParishDates") == "object"
    assert times.all_text_contents() == first
    assert page.evaluate(PLACES) == places
