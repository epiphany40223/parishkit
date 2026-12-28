"""Mail › Report emails in the browser (#1786, delivery plan item 5).

The table fits a 320 px phone without a page scroll, in light and dark; a
Paused status stands out in the Warning look (#1966); its
row actions are named icons, the unavailable ones staying in place with
their reason; each dialog names the report it acts on (Resume names its next
send's day in this browser's zone); a past sends list opens in place; Staff
see no actions.
"""

import json
import re
from uuid import UUID

import pytest

from parishkit.stewardship.jobs.delivery_reads import CHANGE_WAITING_TEXT

from .keyboard import tab_to_next, tab_to_previous
from .report_emails_components import DAILY, LATE, OWED, PAGE, STAFF, WAITS, WEEKLY
from .test_components import axe_violations
from .waits import focused, has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1280])
def test_the_list_fits_and_passes_axe(
    page, component_origin, axe_source, width, scheme
):
    """No page scroll at any width, and no accessibility violation."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PAGE)
    visible(page.get_by_role("heading", name="Report emails", level=1))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []


# A badge's colours beside the family's warning tokens, resolved in the
# same place, so either colour scheme compares like for like.
BADGE_LOOK = """(badge) => {
    const probe = document.createElement("span");
    probe.style.setProperty("color", "var(--warning)");
    probe.style.setProperty("background-color", "var(--warning-soft)");
    probe.style.setProperty("border-top-color", "var(--warning-border)");
    badge.after(probe);
    const read = (node) => {
        const style = getComputedStyle(node);
        return [style.color, style.backgroundColor, style.borderTopColor];
    };
    const tokens = read(probe);
    probe.remove();
    return [read(badge), tokens];
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1280])
def test_a_paused_status_stands_out(page, component_origin, axe_source, width, scheme):
    """A Paused report's status badge takes the Warning look (#1966): the
    warning icon before the word, which stays, and the family's warning
    badge colours on the converted page (#2771); an Upcoming one has an icon
    and colours of its own (#3419), and axe finds no contrast violation in
    either scheme."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PAGE)
    paused = page.locator('[data-state-badge="paused"]')
    visible(paused)
    assert paused.inner_text().strip() == "Paused"
    icon = paused.locator("svg.icon")
    assert icon.count() == 1 and icon.get_attribute("aria-hidden") == "true"
    look, tokens = paused.evaluate(BADGE_LOOK)
    assert look == tokens
    upcoming = page.locator('[data-state-badge="upcoming"]')
    assert upcoming.locator("use").get_attribute("href").endswith("#i-clock")
    assert "badge-warning" not in upcoming.get_attribute("class")
    assert upcoming.evaluate(BADGE_LOOK)[0] != tokens
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []


BUSY_NAME = "Finance council report"
IN_PROGRESS = "A send of this report is in progress"
TIP = ".admin-tip.is-shown"


def _busy(page, action):
    """The in-progress row's unavailable ``action`` icon (Send now, Pause or
    Delete)."""
    label = {"send": f"Send {BUSY_NAME} now"}.get(action, f"{action} {BUSY_NAME}")
    return page.get_by_role("button", name=label, exact=True)


def _boxes(page):
    """Every row action's box, to the pixel, from its table's corner, so a
    shown tip is seen to move nothing (UI-R-011); focus scrolling the table
    into view does not count."""
    return page.locator("td.table-actions .icon-button").evaluate_all(
        """nodes => nodes.map(node => {
            const box = node.getBoundingClientRect();
            const table = node.closest("table").getBoundingClientRect();
            return [box.left - table.left, box.top - table.top, box.width,
                    box.height].map(Math.round);
        })"""
    )


def test_unavailable_actions_stay_in_place_with_their_reason(page, component_origin):
    """A send in progress greys its row's actions; they open nothing. The
    reason is each one's description and its tip's words, never a
    hover-only title (#2613)."""
    from playwright.sync_api import expect

    page.goto(component_origin + PAGE)
    pause = _busy(page, "Pause")
    visible(pause)
    assert pause.get_attribute("aria-disabled") == "true"
    assert pause.get_attribute("title") is None
    assert pause.get_attribute("data-unavailable-tip") == (
        f"Pause {BUSY_NAME}: {IN_PROGRESS}"
    )
    # The browser computes the reason as the description from the hidden
    # span aria-describedby names, and keeps it out of the name, so a
    # screen reader hears it once.
    expect(pause).to_have_accessible_name(f"Pause {BUSY_NAME}")
    expect(pause).to_have_accessible_description(IN_PROGRESS)
    # No unavailable icon on the page keeps a native tooltip.
    assert page.locator("[aria-disabled=true][title]").count() == 0
    # aria-disabled keeps it focusable; Playwright waits on it unless forced.
    pause.click(force=True)
    assert not page.locator("#report-pause-dialog").evaluate("dialog => dialog.open")


@pytest.mark.parametrize("width", [320, 700, 1366])
def test_an_unavailable_actions_reason_shows_on_keyboard_focus(
    page, component_origin, axe_source, width
):
    """Tab reaches an unavailable icon and shows its reason at once; Enter
    and Space only keep showing it; Escape hides it with focus kept; Tab on
    moves the tip to the next icon's reason (#2613; UI-R-005, UI-R-013).
    Nothing moves, the page never scrolls sideways, and axe passes with the
    tip shown."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PAGE)
    send, pause = _busy(page, "send"), _busy(page, "Pause")
    visible(pause)
    before = _boxes(page)
    tip = page.locator(TIP)
    # Reach Send now from the control before it, by Tab.
    send.evaluate("node => node.previousElementSibling.focus()")
    tab_to_next(page)
    focused(send)
    has_text(tip, f"Send {BUSY_NAME} now: {IN_PROGRESS}")
    tab_to_next(page)
    focused(pause)
    has_text(tip, f"Pause {BUSY_NAME}: {IN_PROGRESS}")
    for key in ("Enter", "Space"):
        page.keyboard.press(key)
        has_text(tip, f"Pause {BUSY_NAME}: {IN_PROGRESS}")
        assert page.locator("dialog[open]").count() == 0
    # The tip sits inside the window, clear of the icon it explains.
    box, icon = tip.bounding_box(), pause.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    below = box["y"] >= icon["y"] + icon["height"]
    assert below or box["y"] + box["height"] <= icon["y"]
    assert _boxes(page) == before
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
    page.keyboard.press("Escape")
    hidden(tip)
    focused(pause)
    tab_to_previous(page)
    has_text(tip, f"Send {BUSY_NAME} now: {IN_PROGRESS}")
    page.locator("main h1").click()
    hidden(tip)


def test_an_unavailable_actions_reason_shows_on_hover_and_click(page, component_origin):
    """The pointer resting on an unavailable icon shows the same tip, and a
    click shows it at once in every engine (WebKit's click does not focus);
    an available icon shows no reason tip."""
    page.goto(component_origin + PAGE)
    pause = _busy(page, "Pause")
    visible(pause)
    tip = page.locator(TIP)
    pause.hover(force=True)
    has_text(tip, f"Pause {BUSY_NAME}: {IN_PROGRESS}")
    page.mouse.move(0, 0)
    hidden(tip)
    pause.click(force=True)
    has_text(tip, f"Pause {BUSY_NAME}: {IN_PROGRESS}")
    page.get_by_role("button", name="Preview Weekly report").hover()
    hidden(tip)


def test_an_unavailable_actions_reason_shows_on_tap(browser_engine, component_origin):
    """On a touch screen a tap shows the reason at once and opens nothing;
    a tap elsewhere hides it, and a tap on another unavailable icon shows
    only that one's (#2613)."""
    context = browser_engine.new_context(
        has_touch=True, viewport={"width": 320, "height": 844}
    )
    try:
        page = context.new_page()
        page.goto(component_origin + PAGE)
        pause, delete = _busy(page, "Pause"), _busy(page, "Delete")
        visible(pause)
        before = _boxes(page)
        tip = page.locator(TIP)
        # Playwright treats aria-disabled as disabled, so taps are forced.
        pause.tap(force=True)
        has_text(tip, f"Pause {BUSY_NAME}: {IN_PROGRESS}")
        assert page.locator("dialog[open]").count() == 0
        assert _boxes(page) == before
        page.locator("main h1").tap()
        hidden(tip)
        pause.tap(force=True)
        has_text(tip, f"Pause {BUSY_NAME}: {IN_PROGRESS}")
        delete.tap(force=True)
        has_text(tip, f"Delete {BUSY_NAME}: {IN_PROGRESS}")
        assert page.locator(TIP).count() == 1
    finally:
        context.close()


def test_each_dialog_names_its_report(page, component_origin):
    """Send now names the report and its recipients; Resume its next send's day."""
    page.goto(component_origin + PAGE)
    page.get_by_role("button", name="Send Weekly report now").click()
    dialog = page.locator("#report-send-now-dialog")
    visible(dialog.get_by_role("heading", name="Send Weekly report now?"))
    assert "3 recipients" in dialog.inner_text()
    dialog.get_by_role("button", name="Cancel").click()
    page.get_by_role("button", name="Resume Daily report").click()
    dialog = page.locator("#report-resume-dialog")
    visible(dialog.get_by_role("heading", name="Resume Daily report?"))
    text = dialog.inner_text()
    # The instant is written as this browser's day, never as UTC text.
    assert "Its next scheduled send is on" in text and "T11:00" not in text
    hidden(dialog.locator("[data-irreversible-caution]"))


@pytest.mark.parametrize(
    ("name", "dialog", "title", "caution"),
    [
        (
            "Resume Daily report",
            "report-resume-send-dialog",
            "Resume Daily report and send email now?",
            "goes out right after this change is applied",
        ),
        (
            "Resume Weekly report",
            "report-resume-dialog",
            "Resume Weekly report?",
            "Once that email goes out, it cannot be recalled.",
        ),
    ],
)
def test_a_resume_that_owes_an_email_cautions_as_it_opens(
    page, component_origin, axe_source, name, dialog, title, caution
):
    """The caution is shown and is part of the dialog's description, so it is
    heard as the dialog opens (UI-R-024, #3779)."""
    from playwright.sync_api import expect

    page.goto(component_origin + OWED)
    page.get_by_role("button", name=name, exact=True).click()
    opened = page.locator(f"#{dialog}")
    visible(opened.get_by_role("heading", name=title))
    shown = opened.locator("[data-irreversible-caution]")
    visible(shown)
    assert caution in shown.inner_text()
    expect(opened).to_have_accessible_description(re.compile(re.escape(caution)))
    assert axe_violations(page, axe_source) == []


def test_send_now_says_that_it_waits_for_a_change(page, component_origin, axe_source):
    """Unavailable, with the reason as its tip; the line under the list names the
    change and links its status (#4129)."""
    page.goto(component_origin + WAITS)
    send = page.get_by_role("button", name="Send Weekly report now")
    assert send.get_attribute("aria-disabled") == "true"
    send.hover()
    has_text(page.locator(TIP), f"Send Weekly report now: {CHANGE_WAITING_TEXT}")
    send.click(force=True)
    assert page.locator("dialog[open]").count() == 0
    line = page.locator("#report-send-change")
    visible(line.get_by_role("link", name="Change status"))
    table = page.locator(".report-email-table").bounding_box()
    assert line.bounding_box()["y"] >= table["y"] + table["height"]
    assert axe_violations(page, axe_source) == []


def test_send_now_warns_apart_from_its_words_of_an_overdue_change(
    page, component_origin, axe_source
):
    """The warning is a notice of its own in the dialog, heard as it opens, and none
    is drawn where no change is overdue (#4129)."""
    from playwright.sync_api import expect

    words = "still not been applied. Email sent now goes out without it."
    page.goto(component_origin + LATE)
    page.get_by_role("button", name="Send Weekly report now").click()
    dialog = page.locator("#report-send-now-dialog")
    warning = dialog.locator("[data-confirm-warning]")
    visible(warning)
    assert words in warning.inner_text()
    assert "applied" not in dialog.locator("[data-confirm-body]").inner_text()
    expect(dialog).to_have_accessible_description(re.compile(re.escape(words)))
    assert axe_violations(page, axe_source) == []
    dialog.get_by_role("button", name="Cancel").click()
    visible(page.locator("#report-emails-table [data-resume-change]"))

    page.goto(component_origin + PAGE)
    page.get_by_role("button", name="Send Weekly report now").click()
    visible(dialog)
    hidden(warning)


REFUSED = json.dumps(
    {
        "errors": [{"code": "stale", "field_id": None, "message": "Stale."}],
        "refusal": {"message": "Read the page again.", "fix": None, "link": None},
    }
)


@pytest.mark.parametrize(
    ("address", "name", "dialog", "fields"),
    [
        (
            PAGE,
            "Pause Weekly report",
            "report-pause-dialog",
            {"base_digest": "0" * 64, "operation": "pause", "report": str(WEEKLY)},
        ),
        (
            PAGE,
            "Resume Daily report",
            "report-resume-dialog",
            {
                "base_digest": "0" * 64,
                "operation": "resume",
                "report": str(DAILY),
                "mode": "production",
            },
        ),
        (
            OWED,
            "Resume Daily report",
            "report-resume-send-dialog",
            {
                "base_digest": "0" * 64,
                "operation": "resume",
                "report": str(DAILY),
                "mode": "production",
                "sends": "now",
            },
        ),
        (
            PAGE,
            "Delete Daily report",
            "report-delete-dialog",
            {"base_digest": "0" * 64, "operation": "delete", "report": str(DAILY)},
        ),
        (
            PAGE,
            "Send Weekly report now",
            "report-send-now-dialog",
            {
                "command_id": str(UUID(int=9)),
                "configuration_id": str(UUID(int=8)),
                "revision": str(UUID(int=7)),
                "report": str(WEEKLY),
            },
        ),
    ],
)
def test_each_dialog_posts_its_rows_form_once(
    page, component_origin, address, name, dialog, fields
):
    """A row's action, now a real submitter of its form (#2779), still only
    opens its dialog: nothing is submitted until it is confirmed, the page
    never loads again, and the confirmation posts the form the row's button
    names with its report's id, each field once (Send now: the report's own
    form, with the revision the page drew)."""
    from urllib.parse import parse_qs

    from playwright.sync_api import expect

    posted = []

    def answer(request_route):
        """Keep what was posted, then refuse it, as a stale page would be."""
        posted.append(request_route.request.post_data or "")
        request_route.fulfill(status=409, body=REFUSED, content_type="application/json")

    page.route(component_origin + "/admin/mail/report-emails/**", answer)
    page.goto(component_origin + address)
    page.evaluate("window.parishNoReload = true")
    page.get_by_role("button", name=name, exact=True).click()
    opened = page.locator(f"#{dialog}")
    visible(opened.get_by_role("heading"))
    assert posted == []
    opened.locator("[data-confirm-accept]").click()
    expect(opened.locator("[data-confirm-error]")).to_contain_text(
        "Read the page again."
    )
    assert len(posted) == 1
    sent = parse_qs(posted[0])
    sent.pop("csrfmiddlewaretoken", None)
    assert sent == {key: [value] for key, value in fields.items()}
    assert page.evaluate("window.parishNoReload") is True


def test_past_sends_open_in_place(page, component_origin):
    """A report's past sends are a disclosure under its row, with their count;
    three need no paging controls (#3147)."""
    page.goto(component_origin + PAGE)
    summary = page.get_by_text("Past sends of Weekly report (3)")
    visible(summary)
    summary.click()
    sends = page.locator(f"#report-sends-{'00000000-0000-0000-0000-000000000065'}")
    visible(sends.get_by_text("12 open requests"))
    assert sends.get_by_role("link", name="Saved copy").count() == 3
    visible(sends.get_by_text("Showing 1–3 of 3"))
    assert sends.get_by_role("navigation").count() == 0


def test_past_sends_page_in_place(page, component_origin):
    """A Past sends Rows per page choice re-pages the list in place (#2112):
    no reload, the disclosure stays open, focus stays on the choice and
    the address names the report's own size and page."""
    from parishkit.stewardship.reports.report_email_list import sends_prefix

    from .report_emails_components import LONG, WEEKLY
    from .test_in_place import MARK, MARKED
    from .waits import eventually

    page.goto(component_origin + LONG)
    page.evaluate(MARK)
    sends = page.locator(f"#report-sends-{WEEKLY}")
    sends.locator("summary").click()
    # The shared row navigator pages them, above and below (#2112).
    pages = sends.get_by_role("navigation", name="Past sends pages of Weekly report")
    assert pages.count() == 2
    visible(pages.first.get_by_text("Page 1 of 3"))
    size = sends.locator("[data-page-size]").first
    visible(size)
    size.select_option("50")
    prefix = sends_prefix(WEEKLY)
    eventually(
        page,
        "() => !document.querySelector('[aria-busy=true]')"
        f" && document.activeElement.matches('#report-sends-{WEEKLY} [data-page-size]')"
        " && document.activeElement.value === '50'",
    )
    assert page.evaluate(MARKED) == "kept"
    assert sends.evaluate("node => node.open")
    assert f"{prefix}size=50" in page.url and f"{prefix}page=1" in page.url
    region = page.locator("#report-emails-table")
    assert f"{prefix}size=50" in region.get_attribute("data-refresh-url")


def test_staff_see_no_actions(page, component_origin):
    """Staff read the list and past sends only."""
    page.goto(component_origin + STAFF)
    visible(page.get_by_role("heading", name="Report emails", level=1))
    assert page.locator("[data-confirm-open]").count() == 0
    assert page.get_by_role("columnheader", name="Recipients").count() == 0
