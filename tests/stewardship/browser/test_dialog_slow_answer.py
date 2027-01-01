"""A confirmed change whose answer is slow, late or never comes (#3785).

The confirmation and review dialogs (components/confirm-dialog.html) post
one change and cannot be dismissed until its answer. After a minute
(ui-v1.js CONFIRM_SLOW_MS) the dialog says that nobody knows yet whether it
was done and may be closed; the page then says so beside the control used,
and an answer that still comes changes nothing there. After 400 seconds
(CONFIRM_ANSWER_MS), past the proxy's own limit, no answer can come and the
dialog ends as for an unreachable server. The change is never posted twice.
The answers are held by a route and the minutes are a fake clock's. While
the change is unanswered its form sends nothing more, also after a redraw.
Looks and the server's part are checked in Chromium only; what the engines
may do differently (a dialog's Escape and focus) in all three.
"""

import json
import re

import pytest

from parishkit.stewardship.runtime_ingress import MAINTENANCE_PAGE

from .census_components import PATH as CENSUS
from .hosted_file_components import BULK
from .report_emails_components import PAGE as REPORTS
from .test_admin_notices import open_page
from .test_census_worklist import icon
from .test_components import axe_violations
from .test_dialog_refusal_levels import (
    ERROR_LINE,
    SAID_SINCE,
    SNAPSHOT_LIVE,
    UNREACHABLE,
    WARNING,
    ask,
    check_line,
)
from .test_review_dialog import fill_new, review
from .user_components import APPLY, DELETE, DELETED, LIST
from .waits import eventually, focused, has_count, has_text, hidden, styled, visible

every_engine = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
chromium = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)

SLOW = (
    "This is taking longer than usual, and it is not known yet whether it was "
    "done. You can keep waiting, or close this and reload the page later to "
    "check. Closing does not stop or undo anything."
)
LEFT = (
    "This had no answer yet when you closed it, so it is not known whether it "
    "was done. Wait a few minutes, then reload the page to check before you try "
    "again."
)
RECORDED = (
    "The server has recorded this, but it is taking longer than usual to show it. "
    "You can keep waiting, or close this and reload the page."
)
LEFT_RECORDED = (
    "The server had recorded this when you closed it, but this page may not show "
    "it yet. Reload the page to check."
)
HELD = (
    "An earlier change here has no answer yet, so nothing was sent now. Wait a "
    "few minutes, then reload the page to check."
)
DELETED_USER = "leader@example.org"
NOTE = "main [data-in-place-error]"
BUTTONS = "dialog[open] .dialog-actions button"
# Each button's place and size, to compare with later.
BOXES = f"""() => [...document.querySelectorAll('{BUTTONS}')].map((node) => {{
  const box = node.getBoundingClientRect();
  return [box.x, box.y, box.width, box.height].map((side) => Math.round(side));
}})"""


def in_view(locator):
    """Assert that ``locator`` comes to be whole in the window."""
    from playwright.sync_api import expect  # imported late: collection needs no browser

    expect(locator).to_be_in_viewport(ratio=0.99)


def start(page, origin, kind, *, width=1366, scheme="light"):
    """Open ``kind``'s dialog under a fake clock and send its change, whose
    answer is held: the held routes and the control that opened the dialog."""
    held = []
    page.clock.install()
    if kind == "confirm":
        open_page(page, origin, LIST, width=width, scheme=scheme)
        page.route("**" + DELETE, lambda route: held.append(route))
        name = f"Delete {DELETED_USER}"
        opener = page.get_by_role("button", name=name, exact=True)
        accept = ask(page, name)
    else:
        page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
        page.set_viewport_size({"width": width, "height": 900})
        fill_new(page, origin)
        page.route("**" + APPLY, lambda route: held.append(route))
        opener = page.get_by_role("button", name="Add the user", exact=True)
        accept = review(page).get_by_role("button", name="Apply")
    styled(page)
    with page.expect_request(lambda request: request.method == "POST"):
        accept.click()
    eventually(
        page,
        "document.querySelector('dialog[open] [data-confirm-status]')"
        ".textContent.endsWith('…')",
    )
    return held, opener


def hold_posts(page):
    """Hold every POST of the page: the held routes."""
    held = []
    page.route(
        "**/*",
        lambda route: (
            held.append(route) if route.request.method == "POST" else route.fallback()
        ),
    )
    return held


def close_slow(page, held, words=SLOW):
    """Wait until the open dialog says ``words`` and may be closed, and close it."""
    eventually(page, "document.querySelector('dialog[open] [aria-busy]') !== null")
    page.clock.fast_forward(61_000)
    check_line(page, WARNING, words)
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    has_count(page.locator("dialog[open]"), 0)
    assert len(held) == 1


@chromium
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("kind", ["confirm", "review"])
def test_a_slow_answer_lets_the_dialog_be_closed(
    page, component_origin, axe_source, kind, width, scheme
):
    """Nothing before a minute; then the words, said once, below buttons
    that keep their place and size, with focus where it was."""
    held, _ = start(page, component_origin, kind, width=width, scheme=scheme)
    close = page.locator("dialog[open] [data-confirm-cancel]")
    page.clock.fast_forward(55_000)
    hidden(page.locator(ERROR_LINE))
    assert close.is_disabled()
    before = page.evaluate(BOXES)
    focus = page.evaluate_handle("document.activeElement")
    page.evaluate(SNAPSHOT_LIVE)
    page.clock.fast_forward(6_000)
    check_line(page, WARNING, SLOW)
    assert page.evaluate(SAID_SINCE) == [SLOW]
    has_text(close, "Close")
    assert close.is_enabled()
    assert page.evaluate(BOXES) == before
    assert focus.evaluate("(node) => node === document.activeElement")
    assert len(held) == 1
    assert axe_violations(page, axe_source) == []


@every_engine
@pytest.mark.parametrize("kind", ["confirm", "review"])
def test_a_late_answer_in_the_open_dialog_is_shown_as_ever(
    page, component_origin, kind
):
    """The reader kept waiting: the change ends as any other does."""
    held, opener = start(page, component_origin, kind)
    page.clock.fast_forward(61_000)
    visible(page.locator(ERROR_LINE))
    held[0].continue_()
    if kind == "confirm":
        has_count(page.locator("dialog[open]"), 0)
        has_count(opener, 0)
        has_count(page.locator(NOTE), 0)
    else:
        page.wait_for_url(re.compile(re.escape(LIST) + "$"))
    assert len(held) == 1


@every_engine
@pytest.mark.parametrize("kind,way", [("confirm", "Close"), ("review", "Escape")])
def test_a_late_answer_after_closing_changes_nothing(
    page, component_origin, axe_source, kind, way
):
    """Closed without an answer: focus on the control, a note beside it that
    the outcome is not known, and no second request. The late answer then
    neither moves, opens nor redraws anything, and the note stays."""
    held, opener = start(page, component_origin, kind)
    page.clock.fast_forward(61_000)
    visible(page.locator(ERROR_LINE))
    if way == "Close":
        page.locator("dialog[open]").get_by_role("button", name="Close").click()
    else:
        page.keyboard.press("Escape")
    has_count(page.locator("dialog[open]"), 0)
    focused(opener)
    note = page.locator(NOTE)
    has_text(note, LEFT)
    in_view(note)
    assert page.locator(ERROR_LINE).count() == 0
    assert axe_violations(page, axe_source) == []
    # While the first may still be done, the same change is not asked for.
    opener.click()
    page.clock.run_for(1_000)
    has_count(page.locator("dialog[open]"), 0)
    address = page.url
    place = opener.bounding_box()
    with page.expect_response(lambda answer: answer.request.method == "POST"):
        held[0].continue_()
    page.clock.run_for(5_000)
    has_count(page.locator("dialog[open]"), 0)
    assert page.url == address
    assert opener.bounding_box() == place
    has_text(note, LEFT)
    assert len(held) == 1
    # Answered: the control works again, and its dialog starts afresh.
    opener.click()
    dialog = page.locator("dialog[open]")
    visible(dialog.get_by_role("button", name="Cancel", exact=True))
    hidden(page.locator(ERROR_LINE))
    has_count(note, 0)


@chromium
@pytest.mark.parametrize("kind", ["confirm", "review"])
def test_no_answer_at_all_ends_the_wait(page, component_origin, kind):
    """Past every limit of the server's: the unreachable server's words,
    focus on the button that closes, one request, and the note after."""
    held, opener = start(page, component_origin, kind)
    page.clock.fast_forward(61_000)
    visible(page.locator(ERROR_LINE))
    page.clock.fast_forward(340_000)
    check_line(page, WARNING, UNREACHABLE)
    close = page.locator("dialog[open] [data-confirm-cancel]")
    focused(close)
    assert len(held) == 1
    close.click()
    focused(opener)
    has_text(page.locator(NOTE), LEFT)


@chromium
@pytest.mark.parametrize("status,body", [(504, ""), (503, MAINTENANCE_PAGE)])
def test_the_proxys_own_answer_is_no_refusal(page, component_origin, status, body):
    """The server never answered the proxy, or stopped in mid-request: the
    change may have been made, so the dialog must not say that it was not."""
    held, _ = start(page, component_origin, "confirm")
    held[0].fulfill(status=status, content_type="text/html", body=body)
    check_line(page, WARNING, UNREACHABLE)


@chromium
def test_an_unanswered_send_is_never_sent_twice(page, component_origin):
    """Report emails' Send now: each drawing of its form is a new send to the
    server. So while one is unanswered the page's own reads wait, and after
    a redraw the note is back and the button still sends nothing."""
    page.clock.install()
    open_page(page, component_origin, REPORTS, width=1366)
    held = hold_posts(page)
    reads = []

    def list_again(route):
        """The page as another drawing of it: its forms have a new key."""
        if route.request.method != "GET":
            route.fallback()
            return
        reads.append(route.request.url)
        answer = route.fetch(url=component_origin + REPORTS)
        text = answer.text().replace(
            'name="command_id" value="', 'name="command_id" data-new value="'
        )
        route.fulfill(response=answer, body=text)

    page.route("**" + REPORTS + "*", list_again)
    send = page.get_by_role("button", name="Send Weekly report now")
    send.click()
    page.locator("dialog[open]").get_by_role("button", name="Send now").click()
    close_slow(page, held)
    note = page.locator(NOTE)
    has_text(note, LEFT)
    page.clock.run_for(95_000)
    assert reads == []
    # A redraw the reader asks for is not held back. (The link names the
    # product's address, which is not the fixture page's own.)
    page.evaluate("window.notReloaded = true")
    page.locator("a[data-reread-every]").evaluate(
        "(link, path) => { link.href = path; link.click(); }",
        f"{REPORTS}#report-emails-table",
    )
    has_count(page.locator("input[name=command_id][data-new]").first, 1)
    has_text(note, LEFT)
    assert page.evaluate("window.notReloaded === true")
    # Under the same report's row, in view once the button is used.
    row = page.locator("tr", has=send)
    has_text(row.locator("xpath=following-sibling::tr[1]"), LEFT)
    send.click()
    page.clock.run_for(1_000)
    in_view(note)
    has_count(page.locator("dialog[open]"), 0)
    assert len(held) == 1
    held[0].fulfill(status=409, content_type="application/json", body='{"errors": []}')
    page.clock.run_for(1_000)
    send.click()
    visible(page.locator("dialog[open]"))
    has_count(note, 0)


@chromium
def test_another_rows_button_says_why_it_waits(page, component_origin):
    """The rows share one form, so none sends meanwhile; the one used says
    why under its own row, and nothing above it moves."""
    held, _ = start(page, component_origin, "confirm")
    close_slow(page, held)
    other = page.get_by_role("button", name="Delete second@example.org", exact=True)
    other.scroll_into_view_if_needed()
    top = "(node) => Math.round(node.getBoundingClientRect().top + window.scrollY)"
    place = other.evaluate(top)
    other.click()
    under = page.locator("tr", has=other).locator("xpath=following-sibling::tr[1]")
    has_text(under, HELD)
    in_view(under)
    has_count(page.locator("dialog[open]"), 0)
    assert other.evaluate(top) == place
    assert len(held) == 1


@chromium
@pytest.mark.parametrize("width", [320, 1366])
def test_a_bulk_actions_note_leaves_its_bar_alone(page, component_origin, width):
    """The note stands under the bar, never among its buttons."""
    page.clock.install()
    open_page(page, component_origin, BULK, width=width)
    held = hold_posts(page)
    page.get_by_role("button", name="Select all").click()
    bar = page.locator(".bulk-bar")
    before = bar.bounding_box()
    page.get_by_role("button", name="Delete selected").click()
    page.locator("dialog[open]").get_by_role("button", name="Delete").click()
    close_slow(page, held)
    has_text(page.locator(".bulk-bar + [data-in-place-error]"), LEFT)
    after = bar.bounding_box()
    assert (after["width"], after["height"]) == (before["width"], before["height"])
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@chromium
def test_a_change_sent_again_has_a_minute_of_its_own(page, component_origin):
    """Refused at a field, corrected and sent again from the same dialog:
    the first request's minute is over with it."""
    page.clock.install()
    page.goto(component_origin + CENSUS)
    held = hold_posts(page)
    icon(page, 2, "Edit").click()
    editor = page.locator("#census-edit-dialog-2")
    save = editor.get_by_role("button", name="Save")
    code = editor.get_by_role("textbox", name="ZIP code", exact=True)
    code.fill("4")
    save.click()
    eventually(page, "document.querySelector('dialog[open] [aria-busy]') !== null")
    refusal = {
        "errors": [{"code": "invalid", "field_id": "value_postal_code"}],
        "refusal": {"message": "Enter a ZIP code like 40202 or 40202-1234.", "fix": ""},
    }
    held[0].fulfill(
        status=400, content_type="application/json", body=json.dumps(refusal)
    )
    focused(code)
    page.clock.fast_forward(40_000)
    code.fill("40299")
    save.click()
    eventually(page, "document.querySelector('dialog[open] [aria-busy]') !== null")
    page.clock.fast_forward(40_000)
    hidden(page.locator(ERROR_LINE))
    assert editor.locator("[data-confirm-cancel]").is_disabled()
    page.clock.fast_forward(21_000)
    check_line(page, WARNING, SLOW)


@chromium
def test_words_after_the_answer_say_that_it_was_recorded(page, component_origin):
    """The answer came and only the page's own read is slow: neither the
    dialog nor the page says that there was no answer."""
    held, opener = start(page, component_origin, "confirm")
    reads = []
    page.route("**" + DELETED + "*", lambda route: reads.append(route))
    page.clock.fast_forward(30_000)
    with page.expect_request(lambda request: DELETED in request.url):
        held[0].continue_()
    # Past the dialog's minute, and not past the read's own.
    page.clock.fast_forward(31_000)
    check_line(page, WARNING, RECORDED)
    page.locator("dialog[open]").get_by_role("button", name="Close").click()
    has_text(page.locator(NOTE), LEFT_RECORDED)
    # Answered, so the button is not held.
    opener.click()
    visible(page.locator("dialog[open]"))
