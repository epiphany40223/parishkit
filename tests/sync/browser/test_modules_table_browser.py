"""A module's collection table in a browser, and its states under axe
(#2216 task 2.4 and its part of 2.5, against the fake module's rules).

Sync UI spec, "Collection table"; UI-R-004, UI-R-010 to UI-R-013,
UI-R-030 to UI-R-032, UI-A-002, UI-A-004.
"""

import re
import time
from contextlib import contextmanager, suppress
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Error, expect

from parishkit.sync.modules import storage
from parishkit.sync.modules.views import UPGRADED_RELOAD as RELOAD

from ..test_modules_table import plant_rules
from .conftest import (
    ENGINES,
    LOST,
    PAGESHOW,
    axe_violations,
    description,
    marked,
    refill,
    visit,
    where,
)
from .test_modules_browser import (
    BLURS,
    HELD,
    SCHEMES,
    WATCH_NEW_LINE,
    WIDTHS,
    failed_upgrade,
    hold_history,
    until,
    waiting_for_change,
)
from .test_settings_browser import (
    AFTER_A_TASK,
    MAINTENANCE,
    MARK,
    MARKED,
    flag,
    hold_posts,
    record,
)

pytestmark = [
    pytest.mark.parametrize("browser_engine", ENGINES, indirect=True),
    pytest.mark.usefixtures("fake_module"),
]

NAME = "fake-module"
MODULE = f"/modules/{NAME}/"
ADMIN = "admin@example.org"
OTHER = "other@example.org"
IDLE = "Select rules to turn them on or off, or to delete them."
WAIT = "Wait for the current change to finish."


def add_rule(group, actor=ADMIN, **fields):
    """Add a rule through storage; return its id."""
    _, record_id = storage.add_record(
        NAME, "rules", {"group": group, **fields}, actor=actor
    )
    return record_id


def three():
    """Lectors (on), readers (off) and ushers (on), by id."""
    return {
        "lectors": add_rule("lectors@example.org", enabled=True),
        "readers": add_rule("readers@example.org"),
        "ushers": add_rule("ushers@example.org", enabled=True),
    }


def stored(record_id):
    """A rule as the newest revision stores it, or None."""
    return storage.find(storage.newest(NAME).document, "rules", record_id)[1]


def tick(page, label):
    """Ticks a rule's row (by its label's click target, as a person does)."""
    page.get_by_role("checkbox", name=f"Select {label}").check()


def choose(page, show):
    """Chooses All or Off in the table's Show filter (by its label)."""
    page.locator(".ct .segmented label", has_text=show).click()


def names(page):
    """The rules the table lists, in order."""
    return page.locator("#ct-rules tbody th.ct-name").all_inner_texts()


def bar(page):
    """Turn on, Turn off and Delete, the bar's actions."""
    return [page.locator(f"#ct-{action}-rules") for action in ("on", "off", "delete")]


def available(page):
    """Which of the bar's actions are available, in order."""
    return [each.get_attribute("aria-disabled") != "true" for each in bar(page)]


# ---- Selection and the bar (UI-R-011, UI-R-013, UI-A-004) ---------------------


def test_the_bar_follows_ticks_refilled_as_the_page_shows(page, app):
    """A row that the browser ticks without an event on Back counts as
    selected, and the bar's actions follow."""
    three()
    visit(page, app.url(MODULE))
    expect(page.locator("#ct-reason-rules")).to_have_text(IDLE)
    refill(page, ".ct-check >> nth=0", True)
    expect(page.locator("#ct-selected-rules")).to_have_text("1 selected")
    assert any(available(page))


def test_the_bar_follows_the_selection(page, app):
    """Each action is available only when it would change something, with
    the reason on the bar's line otherwise; the page's tickbox selects the
    page and shows a part selection as mixed."""
    three()
    visit(page, app.url(MODULE))
    reason = page.locator("#ct-reason-rules")
    expect(reason).to_have_text(IDLE)
    assert available(page) == [False, False, False]
    tick(page, "lectors@example.org")
    expect(page.locator("#ct-selected-rules")).to_have_text("1 selected")
    expect(reason).to_have_text("The selected rule is already on.")
    assert available(page) == [False, True, True]
    tick(page, "readers@example.org")
    expect(reason).to_have_text("")
    assert available(page) == [True, True, True]
    select_page = page.locator("#ct-page-rules")
    assert select_page.evaluate("box => box.indeterminate")
    select_page.check()
    expect(page.locator("#ct-selected-rules")).to_have_text(
        "3 selected, all on this page"
    )
    assert not select_page.evaluate("box => box.indeterminate")
    select_page.uncheck()
    expect(page.locator(".ct-check:checked")).to_have_count(0)
    expect(reason).to_have_text(IDLE)
    # The disabled actions do nothing.
    posts = record(page, "POST", "/bulk/")
    page.locator("#ct-on-rules").click(force=True)
    page.wait_for_timeout(200)
    assert posts == []


def test_a_repaint_that_changes_nothing_writes_nothing(page, app):
    """A reason given and lifted on the table repaints the bar, and the
    count, unchanged, is not written again: WebKit, drawing a rewritten
    count in the same frame as a line's new icon, laid the page out a
    line shorter for a moment, and a page scrolled to its end moved up
    behind an open dialog (UI-R-011; review r13). A tick still writes it."""
    three()
    visit(page, app.url(MODULE))
    page.evaluate(
        """() => { window.pkCounts = 0;
        new MutationObserver((records) => { window.pkCounts += records.length; })
          .observe(document.getElementById("ct-selected-rules"),
                   {childList: true, characterData: true, subtree: true}); }"""
    )
    page.evaluate(
        """() => { const sync = window.ParishKitSync;
        const go = document.getElementById("ct-on-rules");
        sync.addReason(go, "wait"); sync.removeReason(go, "wait"); }"""
    )
    page.wait_for_timeout(100)
    assert page.evaluate("window.pkCounts") == 0
    tick(page, "lectors@example.org")
    expect(page.locator("#ct-selected-rules")).to_have_text("1 selected")
    assert page.evaluate("window.pkCounts") > 0


def test_ticking_never_moves_the_table(page, app):
    """UI-R-011: the bar and its line keep their size whatever they say."""
    three()
    visit(page, app.url(MODULE))
    frame = page.locator("#ct-frame-rules")
    # Rounded to half a pixel: Firefox adds subpixel noise between reads.
    where = "el => Math.round((el.getBoundingClientRect().top + scrollY) * 2) / 2"
    top = frame.evaluate(where)
    tick(page, "lectors@example.org")
    expect(page.locator("#ct-reason-rules")).to_have_text(
        "The selected rule is already on."
    )
    assert frame.evaluate(where) == top
    tick(page, "readers@example.org")
    expect(page.locator("#ct-reason-rules")).to_have_text("")
    assert frame.evaluate(where) == top


@pytest.mark.parametrize("width", WIDTHS)
def test_tickboxes_are_full_size_targets(browser_engine, app, width):
    """UI-A-004: each tickbox's target (its label, filling the cell) is at
    least 24 x 24 px, and clicking anywhere on it ticks the row."""
    three()
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900}, reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(MODULE))
        sizes = page.locator("#ct-rules .ct-hit").evaluate_all(
            "els => els.map(el => [el.offsetWidth, el.offsetHeight])"
        )
        assert len(sizes) == 4 and min(min(size) for size in sizes) >= 24, sizes
        hit = page.locator("#ct-rules tbody .ct-hit").first
        hit.scroll_into_view_if_needed()
        box = hit.bounding_box()
        page.mouse.click(box["x"] + box["width"] - 3, box["y"] + box["height"] - 3)
        expect(page.locator(".ct-check").first).to_be_checked()
    finally:
        context.close()


# How tall the bulk bar is and where its buttons are within it.
# Rounded: Firefox's differences have noise in their last digits.
BAR_GEOMETRY = """() => {
  const bar = document.querySelector(".ct-bulk").getBoundingClientRect();
  const box = (el) => {
    const r = el.getBoundingClientRect();
    return [r.x - bar.x, r.y - bar.y, r.width, r.height]
      .map((each) => Math.round(each * 100) / 100);
  };
  return {
    bar: [bar.width, bar.height],
    buttons: [...document.querySelectorAll(".ct-bulk button")].map(box),
  };
}"""


@pytest.mark.parametrize("rows", [1, 3])
def test_the_count_never_moves_the_bar_at_320(browser_engine, app, rows):
    """UI-R-011 at 320 px (measured with Linux's fonts): the bulk bar's
    count has its own reserved row, so ticking every row of the page ("3
    selected, all on this page", or "1 selected, ..." on a one-row page)
    changes neither the bar's height nor where its buttons are."""
    for index in range(rows):
        add_rule(f"rule-{index}@example.org")
    context = browser_engine.new_context(
        viewport={"width": 320, "height": 900}, reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(MODULE))
        before = page.evaluate(BAR_GEOMETRY)
        page.locator("#ct-page-rules").check()
        expect(page.locator("#ct-selected-rules")).to_have_text(
            f"{rows} selected, all on this page"
        )
        assert page.evaluate(BAR_GEOMETRY) == before
    finally:
        context.close()


def test_a_change_never_carries_a_reads_questions(page, app):
    """A change posts with the page's address less the questions only a
    table's read asks (shown, search; module-requests.js carry()), so an
    address still holding them (a bookmarked read made without script)
    never asks the write about the state, and the change is done with no
    reload lock (review r8 #3)."""
    three()
    visit(page, app.url(MODULE + "?rows=50&shown=not_upgraded&search=1"))
    tick(page, "lectors@example.org")
    with page.expect_request(lambda r: "/bulk/" in r.url) as sent:
        page.locator("#ct-off-rules").click()
    query = parse_qs(urlparse(sent.value.url).query)
    assert query == {"rows": ["50"]}
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    expect(page.locator("[data-cf-reload]")).to_have_count(0)


def test_a_change_drops_a_tables_prefixed_search_too(page, app, settings):
    """On a page of several collections (the identity module's people and
    places) a table's search carries its table's prefix ("people.search",
    views.py prefix_of): a change drops it too, as it drops shown and an
    unprefixed search, and keeps the rest of the address (review r9 L2)."""
    from ..fake_module import MANIFEST_PATH as FAKE
    from ..fake_module.identity import MANIFEST, MANIFEST_PATH

    settings.SYNC_MODULES = [FAKE, MANIFEST_PATH]
    storage.add_record(MANIFEST.name, "people", {"name": "Pat"}, actor=ADMIN)
    query = "people.rows=50&people.search=Pat&places.search=Home&shown=x&search=1"
    visit(page, app.url(f"/modules/{MANIFEST.name}/?{query}"))
    page.locator('[id^="ct-delete-people-"]').click()  # the one person's row
    with page.expect_request(lambda r: r.method == "POST") as sent:
        page.locator("#ct-dialog-go-people").click()
    assert parse_qs(urlparse(sent.value.url).query) == {"people.rows": ["50"]}


def test_the_keyboard_selects_and_acts(page, app):
    """Space ticks a focused row's box; the bar's buttons take Enter."""
    rules = three()
    visit(page, app.url(MODULE))
    page.get_by_role("checkbox", name="Select readers@example.org").focus()
    page.keyboard.press("Space")
    page.locator("#ct-on-rules").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned on 1 rule.")
    assert stored(rules["readers"])["enabled"] is True


# ---- Reads in place (UI-R-010, UI-R-012) ---------------------------------------


def test_search_filter_sort_and_paging_read_in_place(page, app):
    """Each read swaps only the table, keeps the view in the address, and
    keeps ticked the rows still shown (and only those)."""
    for index in range(30):
        add_rule(f"rule-{index:02}@example.org", enabled=index % 2 == 0)
    visit(page, app.url(MODULE))
    page.evaluate(MARK)
    expect(page.locator("#ct-showing-rules")).to_have_text("Showing 1–25 of 30.")
    tick(page, "rule-01@example.org")
    tick(page, "rule-02@example.org")
    page.locator("#ct-off-rules").focus()
    # Show: Off keeps rule-01 (off) ticked; rule-02 (on) leaves and is
    # unticked, so the bar never acts on a row not shown.
    choose(page, "Off")
    expect(page.locator("#ct-showing-rules")).to_have_text(
        "Showing 1–15 of 15 (30 in all)."
    )
    expect(page).to_have_url(re.compile(r"\?status=off$"))
    expect(
        page.get_by_role("checkbox", name="Select rule-01@example.org")
    ).to_be_checked()
    expect(page.locator("#ct-selected-rules")).to_have_text("1 selected")
    page.locator("#ct-search-rules").fill("rule-1")
    expect(page.locator("#ct-showing-rules")).to_have_text(
        "Showing 1–5 of 5 (30 in all)."
    )
    expect(page).to_have_url(re.compile(r"\?q=rule-1&status=off$"))
    expect(page.locator("#ct-selected-rules")).to_have_text("0 selected")
    page.locator("#ct-sort-rules-record-name").click()
    expect(page.locator("#ct-rules th[aria-sort]")).to_have_attribute(
        "aria-sort", "descending"
    )
    assert names(page)[0] == "rule-19@example.org"
    expect(page.locator("#ct-sort-rules-record-name")).to_be_focused()
    expect(page).to_have_url(re.compile(r"sort=-record-name"))
    page.locator("#ct-search-rules").fill("")
    choose(page, "All")
    expect(page.locator("#ct-showing-rules")).to_have_text("Showing 1–25 of 30.")
    page.locator("#ct-next-rules").click()
    expect(page.locator("#ct-showing-rules")).to_have_text("Showing 26–30 of 30.")
    expect(page).to_have_url(re.compile(r"\?sort=-record-name&p=2$"))
    page.locator("#ct-rows-rules").select_option("50")
    expect(page.locator("#ct-showing-rules")).to_have_text("Showing 1–30 of 30.")
    expect(page).to_have_url(re.compile(r"\?sort=-record-name&per_page=50$"))
    assert page.evaluate(MARKED) == "kept"
    page.reload()
    expect(page.locator("#ct-showing-rules")).to_have_text("Showing 1–30 of 30.")
    assert names(page)[0] == "rule-29@example.org"


def test_an_empty_view_offers_to_clear_it(page, app):
    """UI-R-031: no match says so; its button clears the search and puts
    focus back in the search box."""
    three()
    visit(page, app.url(f"{MODULE}?q=zumba"))
    expect(page.locator(".ct-empty")).to_contain_text("No rules match “zumba”")
    page.locator("#ct-clear-rules").click()
    expect(page.locator("#ct-showing-rules")).to_have_text("Showing 1–3 of 3.")
    expect(page.locator("#ct-search-rules")).to_be_focused()
    expect(page.locator("#ct-search-rules")).to_have_value("")
    expect(page).to_have_url(app.url(MODULE))


def test_enter_in_the_search_keeps_the_sort(page, app):
    """Enter in the search box sends the view as shown: a heading's sort
    is never the form's default button (UI-R-012)."""
    three()
    visit(page, app.url(f"{MODULE}?sort=-priority"))
    sorted_by = page.locator("#ct-rules th:has(#ct-sort-rules-priority)")
    expect(sorted_by).to_have_attribute("aria-sort", "descending")
    page.locator("#ct-search-rules").fill("e")
    page.locator("#ct-search-rules").press("Enter")
    expect(page).to_have_url(re.compile(r"q=e"))
    expect(page).to_have_url(re.compile(r"sort=-priority"))
    expect(sorted_by).to_have_attribute("aria-sort", "descending")


def test_the_show_filter_keeps_focus_after_its_read(page, app):
    """Arrow keys in the Show filter read at once; focus stays on the
    choice made after the answer (UI-R-010), and so after Show all."""
    three()
    visit(page, app.url(MODULE))
    page.locator("#ct-show-rules-all").focus()
    page.keyboard.press("ArrowRight")
    expect(page.locator("#ct-showing-rules")).to_contain_text("(3 in all)")
    expect(page.locator("#ct-show-rules-off")).to_be_checked()
    expect(page.locator("#ct-show-rules-off")).to_be_focused()
    page.keyboard.press("ArrowLeft")
    expect(page.locator("#ct-showing-rules")).to_have_text("Showing 1–3 of 3.")
    expect(page.locator("#ct-show-rules-all")).to_be_focused()


def test_show_all_puts_focus_on_all(page, app):
    """The empty Off view's Show all reads; focus ends on All."""
    add_rule("lectors@example.org", enabled=True)
    visit(page, app.url(f"{MODULE}?status=off"))
    page.locator("#ct-clear-rules").click()
    expect(page.locator("#ct-showing-rules")).to_have_text("Showing 1–1 of 1.")
    expect(page.locator("#ct-show-rules-all")).to_be_focused()


@pytest.mark.parametrize("odd", ["\ufeff", "\u001f"])
def test_search_words_the_server_folds_differently_read_once(page, app, odd):
    """A character the browser and the server split words on differently
    (U+FEFF, U+001F) is read once, never again and again: what is
    compared is what was sent."""
    three()
    visit(page, app.url(MODULE))
    sent = reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill(f"lect{odd}")
    expect(page.locator("#ct-nav-status-rules")).not_to_contain_text("Loading")
    page.wait_for_timeout(1500)
    assert len(sent) == 1


def test_a_read_with_no_answer_puts_the_filter_back(page, app):
    """A Show choice whose read gets no answer goes back to the view the
    table shows."""
    three()
    visit(page, app.url(MODULE))
    page.route(
        f"**{MODULE}**",
        lambda route: (
            route.abort()
            if route.request.headers.get("x-parishkit-region") == "ct-rules"
            else route.continue_()
        ),
    )
    choose(page, "Off")
    expect(page.locator("#ct-nav-status-rules")).to_contain_text("didn't answer")
    expect(page.locator('[data-ct-filter][value="all"]')).to_be_checked()
    # Rows per page is held while its read is out (focus leaves it); with
    # no answer, focus goes back to it (UI-R-010).
    rows = page.locator("#ct-rows-rules")
    rows.focus()
    rows.select_option("50")
    expect(page.locator("#ct-nav-status-rules")).to_contain_text("didn't answer")
    expect(rows).to_be_focused()


# ---- Changes, Undo and Delete (UI-R-010, UI-R-011, UI-R-032) ------------------


def test_turning_on_saves_one_revision_and_undo_puts_it_back(page, app):
    """Turn on: one revision, said on the bar's line, focus kept on the
    button, the table and counts updated in place, and an Undo beside the
    outcome. Undo saves the revision back and focuses the table."""
    rules = three()
    visit(page, app.url(MODULE))
    page.evaluate(MARK)
    before = storage.newest(NAME).number
    tick(page, "readers@example.org")
    tick(page, "lectors@example.org")
    page.locator("#ct-on-rules").click()
    status = page.locator("#ct-status-rules")
    expect(status).to_have_text(
        f"Turned on 1 rule. Saved as revision {before + 1}; the next run uses it."
    )
    assert stored(rules["readers"])["enabled"] is True
    expect(page.locator("#ct-count-off-rules")).to_have_text("0")
    expect(page.locator(".ct-check:checked")).to_have_count(0)
    expect(page.locator("#ct-on-rules")).to_be_focused()
    expect(page.locator("#ct-reason-rules")).to_have_text(IDLE)
    undo = page.locator("#ct-undo-button-rules")
    expect(undo).to_be_visible()
    undo.click()
    expect(status).to_have_text(
        f"Undid revision {before + 1}. Saved as revision {before + 2}; "
        "the next run uses it."
    )
    assert stored(rules["readers"])["enabled"] is False
    expect(page.locator("#ct-frame-rules")).to_be_focused()
    expect(undo).to_have_count(0)
    expect(page.locator("#ct-count-off-rules")).to_have_text("1")
    assert page.evaluate(MARKED) == "kept"


def test_after_a_clicked_change_and_undo_the_keyboard_carries_on(page, app):
    """UI-R-010 with a mouse: after Turn off clicked, focus is on Turn off
    and Shift+Tab reaches Turn on; after Undo clicked (its button gone),
    focus is on the table and Shift+Tab reaches the bar's Delete. In WebKit
    focus() on the already-active button left Shift+Tab stuck."""
    three()
    visit(page, app.url(MODULE))
    tick(page, "lectors@example.org")
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    expect(page.locator("#ct-off-rules")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#ct-on-rules")).to_be_focused()
    page.locator("#ct-undo-button-rules").click()
    expect(page.locator("#ct-undo-button-rules")).to_have_count(0)
    expect(page.locator("#ct-frame-rules")).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(page.locator("#ct-delete-rules")).to_be_focused()


@pytest.mark.parametrize("how", ["enter", "assistive click"])
def test_a_change_pressed_without_a_pointer_keeps_its_focus(page, app, how):
    """Turn off pressed with Enter, or clicked by assistive technology
    (detail 0), after a mouse click on it: never blurred to put focus
    back, so a screen reader doesn't read it and its outcome again."""
    rules = three()
    visit(page, app.url(MODULE))
    tick(page, "lectors@example.org")
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    tick(page, "ushers@example.org")
    page.locator("#ct-off-rules").focus()
    page.evaluate(BLURS, "ct-off-rules")
    if how == "enter":
        page.keyboard.press("Enter")
    else:
        page.evaluate("document.getElementById('ct-off-rules').click()")
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    expect(page.locator("#ct-off-rules")).to_be_focused()
    until(page, lambda: stored(rules["ushers"])["enabled"] is False)
    assert page.evaluate("window.pkBlurs") == 0


def test_a_rows_delete_asks_then_deletes_and_focuses_the_table(page, app):
    """A row's Delete asks first in a dialog naming the rule; Cancel goes
    back to the button; Delete removes the row, focuses the table and
    says so on the bar's line."""
    rules = three()
    visit(page, app.url(MODULE))
    dialog = page.locator("#ct-dialog-rules")
    opener = page.get_by_role("button", name="Delete readers@example.org")
    opener.click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("heading")).to_have_text("Delete readers@example.org?")
    expect(page.locator("#ct-dialog-go-rules")).to_have_text("Delete rule")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    expect(opener).to_be_focused()
    assert stored(rules["readers"]) is not None
    opener.click()
    page.locator("#ct-dialog-go-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text(
        "Deleted readers@example.org. Saved as revision"
    )
    assert names(page) == ["lectors@example.org", "ushers@example.org"]
    expect(page.locator("#ct-frame-rules")).to_be_focused()
    expect(page.locator("#ct-dialog-rules")).to_be_hidden()
    assert stored(rules["readers"]) is None


def test_deleting_the_selection_lists_it_and_waits_in_the_dialog(page, app):
    """The bar's Delete names every selected rule; while its request is
    out the dialog stays open (Escape waits); then both rows go in one
    revision."""
    rules = three()
    visit(page, app.url(MODULE))
    tick(page, "lectors@example.org")
    tick(page, "ushers@example.org")
    page.locator("#ct-delete-rules").click()
    dialog = page.locator("#ct-dialog-rules")
    expect(dialog.get_by_role("heading")).to_have_text("Delete 2 rules?")
    expect(dialog.locator("li")).to_have_text(
        ["lectors@example.org", "ushers@example.org"]
    )
    held = hold_posts(page, "/bulk/")
    page.locator("#ct-dialog-go-rules").click()
    expect(page.locator("#ct-dialog-status-rules")).to_contain_text("Deleting…")
    cancel = dialog.get_by_role("button", name="Cancel")
    expect(cancel).to_have_attribute("aria-disabled", "true")
    # A browser may close a modal on a second Escape: it opens again.
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.wait_for_timeout(100)
    expect(dialog).to_be_visible()
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Deleted 2 rules.")
    assert names(page) == ["readers@example.org"]
    assert stored(rules["lectors"]) is None and stored(rules["ushers"]) is None
    assert storage.newest(NAME).kind == "bulk"


def test_a_change_out_holds_the_table_and_its_other_changes(page, app):
    """While a change is out: the table's tickboxes are held, every other
    change on the page is unavailable with the reason (UI-R-013), the
    acting button is busy, and nothing else is sent; then all come back.
    Reads (a heading's sort) are never held: they wait their turn."""
    three()
    visit(page, app.url(MODULE))
    page.locator("#f-retries").fill("4")
    tick(page, "readers@example.org")
    tick(page, "lectors@example.org")
    held = hold_posts(page, "/bulk/")
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turning off 1 rule…")
    expect(page.locator("#ct-off-rules")).to_have_attribute("aria-busy", "true")
    expect(page.locator("#ct-reason-rules")).to_have_text(WAIT)
    assert available(page) == [False, False, False]
    assert page.locator("#ct-page-rules").evaluate(HELD)
    assert not page.locator("#ct-sort-rules-priority").evaluate(HELD)
    for control in ("#cf-save", "[data-ct-delete]"):
        expect(page.locator(control).first).to_have_attribute("aria-disabled", "true")
    # Add is a link to another page: it changes nothing, so it never waits.
    expect(page.locator("#ct-add-rules")).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#cf-status")).to_have_text(WAIT)
    # Each is described by exactly why it is unavailable (UI-R-013): the
    # acting button by its working words (on the bar's status line, as
    # its reason line is the bar's own), the others by the wait.
    assert description(page, "#ct-off-rules") == ["Turning off 1 rule…"]
    assert description(page, "#ct-on-rules") == [WAIT]
    assert description(page, "#cf-save") == [WAIT]
    page.locator("#ct-delete-rules").click(force=True)
    expect(page.locator("#ct-dialog-rules")).to_be_hidden()
    assert len(held) == 1
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    expect(page.locator("#ct-off-rules")).not_to_have_attribute("aria-busy", "true")
    expect(page.locator("#ct-reason-rules")).to_have_text(IDLE)
    assert not page.locator("#ct-page-rules").evaluate(HELD)
    for control in ("#cf-save", "#ct-add-rules", "[data-ct-delete]"):
        expect(page.locator(control).first).not_to_have_attribute(
            "aria-disabled", "true"
        )
    expect(page.locator("#cf-status")).to_have_text("")
    assert description(page, "#cf-save") == []


def test_the_outcome_is_said_after_a_new_focus_target_exists(page, app):
    """Delete's answer brings a new table frame to focus; the outcome goes
    on the bar's line, which is not replaced, so it is announced; the
    frame's own line is the bar's (data-inplace-status)."""
    three()
    visit(page, app.url(MODULE))
    page.evaluate(WATCH_NEW_LINE, "ct-status-rules")
    page.get_by_role("button", name="Delete readers@example.org").click()
    page.locator("#ct-dialog-go-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Deleted")
    assert page.evaluate("window.firstWords") == []  # the line stayed
    frame = page.locator("#ct-frame-rules")
    expect(frame).to_be_focused()
    assert frame.get_attribute("aria-describedby") is None
    assert frame.get_attribute("data-inplace-status") == "ct-status-rules"


# ---- Two sessions (UI-R-004) --------------------------------------------------


def second_session(context, app):
    """Another signed-in browser on the module page."""
    other = context.browser.new_context(reduced_motion="reduce")
    app.sign_in(other)
    page = other.new_page()
    visit(page, app.url(MODULE))
    return other, page


def test_a_bulk_change_on_a_stale_row_is_refused_naming_who(page, app, context):
    """Another session changed a selected rule first: the change is
    refused as a whole, naming who and when, and nothing is saved."""
    rules = three()
    other, second = second_session(context, app)
    try:
        visit(page, app.url(MODULE))
        tick(second, "lectors@example.org")
        second.locator("#ct-off-rules").click()
        expect(second.locator("#ct-status-rules")).to_contain_text("Turned off")
        before = storage.newest(NAME).number
        tick(page, "lectors@example.org")
        tick(page, "ushers@example.org")
        page.locator("#ct-delete-rules").click()
        page.locator("#ct-dialog-go-rules").click()
        line = page.locator("#ct-dialog-status-rules")
        expect(line).to_contain_text("Not saved: this page is out of date.")
        expect(line).to_contain_text(f"{ADMIN} saved a change")
        expect(line).to_contain_text("Reload the page, then try again.")
        expect(page.locator("#ct-dialog-rules")).to_be_visible()
        assert storage.newest(NAME).number == before
        assert stored(rules["ushers"]) is not None
    finally:
        other.close()


def test_changes_to_different_rules_in_two_sessions_are_both_saved(page, app, context):
    """Each row carries its own token: one session turns readers on, the
    other turns ushers off, and both are saved."""
    rules = three()
    other, second = second_session(context, app)
    try:
        visit(page, app.url(MODULE))
        tick(second, "readers@example.org")
        second.locator("#ct-on-rules").click()
        expect(second.locator("#ct-status-rules")).to_contain_text("Turned on")
        tick(page, "ushers@example.org")
        page.locator("#ct-off-rules").click()
        expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
        assert stored(rules["readers"])["enabled"] is True
        assert stored(rules["ushers"])["enabled"] is False
        # The answer shows the other session's change too.
        readers = page.locator('tr[data-ct-label="readers@example.org"]')
        expect(readers.locator(".ct-state")).to_have_text("On")
    finally:
        other.close()


# ---- What locks the table (UI-R-013) -------------------------------------------


def test_every_table_change_is_unavailable_during_an_update(
    page, app, settings, tmp_path
):
    """Under the update barrier the bar's actions, row Deletes and Add are
    unavailable with its reason, even with rows selected; nothing is
    sent."""
    three()
    flag(settings, tmp_path)
    visit(page, app.url(MODULE))
    posts = record(page, "POST", MODULE)
    tick(page, "readers@example.org")
    expect(page.locator("#ct-reason-rules")).to_have_text(MAINTENANCE)
    assert available(page) == [False, False, False]
    delete = page.get_by_role("button", name="Delete readers@example.org")
    expect(delete).to_have_attribute("aria-disabled", "true")
    assert (
        delete.get_attribute("aria-describedby").split()[0] == "ct-reason-rules-reason"
    )
    page.locator("#ct-on-rules").focus()
    page.keyboard.press("Enter")
    delete.focus()
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    expect(page.locator("#ct-dialog-rules")).to_be_hidden()
    assert posts == []


def test_the_upgrade_reload_lock_reaches_the_table(page, app):
    """The switch's retry saved an upgrade: every table action, including
    those of a later read, is unavailable with the reload reason."""
    add_rule("lectors@example.org", enabled=True)
    from .test_modules_browser import save

    save(retries=6)
    visit(page, app.url(MODULE))
    failed_upgrade()
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    expect(page.locator(f"#switch-status-{NAME}")).to_have_text(f"Turned on. {RELOAD}")
    tick(page, "lectors@example.org")
    expect(page.locator("#ct-reason-rules")).to_have_text(RELOAD)
    assert available(page) == [False, False, False]
    page.locator("#ct-search-rules").fill("lect")
    expect(page).to_have_url(re.compile(r"q=lect"))
    delete = page.get_by_role("button", name="Delete lectors@example.org")
    expect(delete).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#ct-add-rules")).to_have_attribute("aria-disabled", "true")


def test_config_not_upgraded_shows_the_table_actions_unavailable(page, app):
    """Not upgraded: no rows can be listed; Add and the bar say why."""
    from parishkit.sync.modules import storage as store

    from ..revisions import rewrite_revision

    add_rule("lectors@example.org")
    revision = store.newest(NAME)
    revision.config_version = 2
    rewrite_revision(revision)
    visit(page, app.url(MODULE))
    expect(page.locator("#ct-reason-rules")).to_have_text(store.NOT_UPGRADED)
    assert available(page) == [False, False, False]
    expect(page.locator(".ct-empty")).to_contain_text("can't be listed")


# ---- One request queue for the page (UI-R-010) --------------------------------


def hold_reads(page, region):
    """Hold every in-place read of ``region`` (a GET the helper sends for
    it) until the test continues it; others go through. Returns the held
    routes."""
    held = []

    def handler(route):
        """Keep a read of the region; let anything else through."""
        asked = route.request.headers.get("x-parishkit-region")
        if route.request.method == "GET" and asked == region:
            held.append(route)
        else:
            route.continue_()

    page.route(f"**{MODULE}**", handler)
    return held


def reads(page, region):
    """Records each in-place read of ``region`` the page sends."""
    sent = []
    page.on(
        "request",
        lambda request: (
            sent.append(request.url)
            if request.headers.get("x-parishkit-region") == region
            else None
        ),
    )
    return sent


def test_a_search_typed_before_a_save_waits_for_it(page, app):
    """Words typed just before Save would read the table while Save is
    out, its answer replacing the whole page: the read waits, then goes
    with the words typed (put back in the search box Save's answer
    drew); nothing fails."""
    three()
    visit(page, app.url(MODULE))
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    sent = reads(page, "ct-rules")
    held = hold_posts(page, MODULE)
    page.locator("#f-retries").fill("4")
    page.locator("#ct-search-rules").fill("lect")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saving")
    page.wait_for_timeout(600)  # the search's pause, twice over
    assert sent == []
    held[0].continue_()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    expect(page.locator("#ct-showing-rules")).to_contain_text("of 1 (3 in all)")
    expect(page.locator("#ct-search-rules")).to_have_value("lect")
    assert len(sent) == 1 and "q=lect" in sent[0] and errors == []
    assert storage.newest(NAME).document["retries"] == 4


# In the page, with no round trips: words typed (the search's pause
# starts), Save at once; once Save's answer drew the page again, a newer
# read of the table with other words, before the old pause ends.
TYPED_THEN_SAVED_THEN_READ = """async () => {
  const box = () => document.querySelector("#ct-search-rules");
  const retries = document.querySelector("#f-retries");
  retries.value = "4";
  retries.dispatchEvent(new Event("input", { bubbles: true }));
  box().value = "lect";
  box().dispatchEvent(new Event("input", { bubbles: true }));
  document.querySelector("#cf-save").click();
  const old = box();
  // Save's answer draws the line again: look it up each time.
  const line = () => document.getElementById("cf-status").textContent;
  const saved = () => /Saved as revision/.test(line());
  for (let waited = 0; box() === old || !saved(); waited += 5) {
    if (waited > 5000) throw new Error("Save never answered");
    await new Promise((done) => setTimeout(done, 5));
  }
  box().value = "read";
  window.ParishKitRequests.read(document.querySelector("#ct-nav-rules"));
}"""


def test_a_newer_read_calls_off_a_pause_the_old_table_started(page, app):
    """Words typed just before Save start the search's pause on the table
    Save's answer replaces; a newer read of the new table (Enter, Show)
    calls that pause off, so its words never come back over the newer
    choice (the pause is the table's, not one drawing's)."""
    three()
    visit(page, app.url(MODULE))
    sent = table_reads(page)
    page.evaluate(TYPED_THEN_SAVED_THEN_READ)
    page.wait_for_timeout(700)  # the old pause, twice over
    expect(page.locator("#ct-search-rules")).to_have_value("read")
    expect(page).to_have_url(re.compile(r"q=read"))
    assert sent and all("q=lect" not in url for url in sent), sent


def release(held):
    """Answers every held request, in order, one at a time: each reaches
    the server only once the one before it was answered. The test server
    shares one in-memory database connection between its threads, so two
    requests at once (a read the page called off still reaches it) can
    lose the session and answer 401. One the page called off can't be
    answered (its request is gone)."""
    for route in held:
        with suppress(Error):
            route.fulfill(response=route.fetch())


def thirty():
    """Thirty rules, every other one on: more than a page."""
    for index in range(30):
        add_rule(f"rule-{index:02}@example.org", enabled=index % 2 == 0)


@pytest.mark.parametrize("how", ["sort", "next"])
def test_a_sort_or_page_asked_during_a_read_goes_instead(page, app, how):
    """A heading's sort or Next while the table's read is out: the newer
    read of the same form goes at once (the latest wins), with the search
    typed; the first is called off and never shown."""
    thirty()
    visit(page, app.url(MODULE))
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("rule")
    until(page, lambda: len(held) == 1)
    if how == "sort":
        page.locator("#ct-sort-rules-record-name").click()
    else:
        page.locator("#ct-next-rules").click()
    until(page, lambda: len(held) == 2)
    asked = held[1].request.url
    assert "q=rule" in asked
    assert ("sort=-record-name" if how == "sort" else "p=2") in asked
    release(held)
    if how == "sort":
        expect(page.locator("#ct-rules th[aria-sort]")).to_have_attribute(
            "aria-sort", "descending"
        )
        assert names(page)[0] == "rule-29@example.org"
    else:
        expect(page.locator("#ct-showing-rules")).to_contain_text("26–30")
    expect(page).to_have_url(re.compile(r"q=rule"))


def test_rows_per_page_chosen_twice_ends_on_the_last(page, app):
    """Rows per page 50, then 100 before the answer: the table ends on
    100 (the first read's answer, which would have put back 50, is never
    shown)."""
    thirty()
    visit(page, app.url(MODULE))
    held = hold_reads(page, "ct-rules")
    rows = page.locator("#ct-rows-rules")
    rows.select_option("50")
    until(page, lambda: len(held) == 1)
    rows.select_option("100")
    until(page, lambda: len(held) == 2)
    release(held)
    expect(page).to_have_url(re.compile(r"per_page=100"))
    page.wait_for_timeout(300)
    expect(rows).to_have_value("100")
    assert len(held) == 2


def test_show_off_during_a_slow_read_ends_on_off(page, app):
    """A search's read out, then Show: Off: the table ends on Off, with
    the search (the first answer never puts All back)."""
    three()
    visit(page, app.url(MODULE))
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("e")
    until(page, lambda: len(held) == 1)
    choose(page, "Off")
    until(page, lambda: len(held) == 2)
    release(list(reversed(held)))  # the newer answer first
    expect(page).to_have_url(re.compile(r"q=e&status=off"))
    page.wait_for_timeout(300)
    expect(page.locator('[data-ct-filter][value="off"]')).to_be_checked()
    expect(page.locator("#ct-showing-rules")).to_contain_text("(3 in all)")


# Records every write of a Show filter radio's checked attribute (its
# default), a same-value write included, in window.filterWrites.
FILTER_WRITES = """() => {
  window.filterWrites = [];
  const observer = new MutationObserver((records) => {
    records.forEach((record) => window.filterWrites.push(record.target.value));
  });
  document.querySelectorAll("[data-ct-filter]").forEach((radio) => {
    observer.observe(radio, { attributes: true, attributeFilter: ["checked"] });
  });
}"""


def test_show_off_called_off_by_a_change_is_read_again(page, app):
    """Show: Off, then Turn off before the read is answered: the change
    calls the read off, which is no refusal (nothing puts All back), and
    the table is read again with Off once the change is answered. While
    that read waits, the change's answer (drawn with All, the page's
    address) leaves the filter alone: Off stays checked, and no radio's
    default is written, so no engine can reset a radio from it."""
    three()
    visit(page, app.url(MODULE))
    tick(page, "lectors@example.org")
    held = hold_reads(page, "ct-rules")
    page.evaluate(FILTER_WRITES)
    choose(page, "Off")
    until(page, lambda: len(held) == 1)
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    expect(page.locator('[data-ct-filter][value="off"]')).to_be_checked()
    assert page.evaluate("window.filterWrites") == []
    until(page, lambda: len(held) == 2)
    assert "status=off" in held[1].request.url
    release(held)
    expect(page).to_have_url(re.compile(r"status=off"))
    expect(page.locator('[data-ct-filter][value="off"]')).to_be_checked()


def test_history_asked_during_a_table_read_both_land(page, app):
    """History's Compare while the table's read is out (whose answer also
    redraws History): Compare goes first and lands; the table's read is
    called off and goes again after it, and lands too, History still
    showing the comparison."""
    three()
    visit(page, app.url(MODULE))
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("lect")
    until(page, lambda: len(held) == 1)
    page.get_by_role("tab", name="History").click()
    page.locator("#compare-2").click()
    expect(page.locator(".cf-diff-panel")).to_be_visible()
    until(page, lambda: len(held) == 2)
    release(held)
    expect(page).to_have_url(re.compile(r"q=lect"))
    page.get_by_role("tab", name="Settings").click()
    expect(page.locator("#ct-showing-rules")).to_contain_text("of 1 (3 in all)")
    page.get_by_role("tab", name="History").click()
    expect(page.locator(".cf-diff-panel")).to_be_visible()


def table_reads(page):
    """Records the URL of each read of the rules table the page sends."""
    sent = []
    page.on(
        "request",
        lambda request: (
            sent.append(request.url)
            if request.method == "GET"
            and request.headers.get("x-parishkit-region") == "ct-rules"
            else None
        ),
    )
    return sent


def test_a_sort_then_show_during_its_read_keeps_the_sort(page, app):
    """A heading's sort goes into the reads' form (no submitter carries
    it): Show: Off chosen while the sort's read is out goes instead, with
    the sort, and the table ends sorted, on Off."""
    thirty()
    visit(page, app.url(MODULE))
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-sort-rules-record-name").click()
    until(page, lambda: len(held) == 1)
    choose(page, "Off")
    until(page, lambda: len(held) == 2)
    asked = held[1].request.url
    assert "sort=-record-name" in asked and "status=off" in asked, asked
    release(held)
    expect(page).to_have_url(re.compile(r"sort=-record-name"))
    expect(page.locator("#ct-rules th[aria-sort]")).to_have_attribute(
        "aria-sort", "descending"
    )
    assert names(page)[0] == "rule-29@example.org"


@pytest.mark.parametrize("answered", [True, False], ids=["answered", "no answer"])
def test_a_read_called_off_by_a_save_says_its_words_when_read_again(
    page, app, answered
):
    """Show: Off, then Save before the read is answered: Save's answer
    redraws the whole page region, the table's status line with it. The
    read again follows its line there: it says "Loading…" and then its
    outcome, the table shown or, with no answer, why (and the filter goes
    back to what the table shows), never nothing."""
    three()
    visit(page, app.url(MODULE))
    held = []

    def handler(route):
        """Hold the first read of the table; answer or drop the second."""
        if route.request.headers.get("x-parishkit-region") != "ct-rules":
            route.continue_()
        elif not held:
            held.append(route)
        elif answered:
            route.fulfill(response=route.fetch())
        else:
            route.abort()

    page.route(f"**{MODULE}**", handler)
    choose(page, "Off")
    until(page, lambda: len(held) == 1)
    expect(page.locator("#ct-nav-status-rules")).to_contain_text("Loading")
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    line = page.locator("#ct-nav-status-rules")
    if answered:
        expect(line).to_have_text("Showing 1–1 of 1 (3 in all).")
        expect(page).to_have_url(re.compile(r"status=off"))
    else:
        expect(line).to_contain_text("didn't answer")
        expect(page.locator('[data-ct-filter][value="all"]')).to_be_checked()
    with suppress(Error):
        held[0].abort()


def test_enter_soon_after_typing_reads_the_first_page(page, app):
    """On page 2, new words and Enter before the typing's pause ends: the
    read is a new search, so it starts on the first page (the address
    names no page), never page 2 of the new words."""
    thirty()
    visit(page, app.url(MODULE))
    sent = table_reads(page)
    page.locator("#ct-next-rules").click()
    expect(page.locator("#ct-showing-rules")).to_contain_text("26–30")
    expect(page).to_have_url(re.compile(r"[?&]p=2"))
    box = page.locator("#ct-search-rules")
    box.fill("rule")
    box.press("Enter")  # well within the 300 ms pause
    expect(page).to_have_url(re.compile(r"q=rule"))
    expect(page.locator("#ct-showing-rules")).to_contain_text("1–25 of 30")
    assert not re.search(r"[?&]p=", page.url), page.url
    page.wait_for_timeout(400)  # the pause, called off: no second read
    assert len(sent) == 2 and not re.search(r"[?&]p=\d", sent[1]), sent


def test_words_typed_then_a_save_answered_in_the_pause_are_kept(page, app):
    """Words typed, then Save answered before the typing's pause ends (the
    page's clock is held, so the pause can't): Save's answer draws the
    search box again with the old view's words, so the words typed go in
    it, and a read asked before the pause ends (Rows per page) asks for
    them, from the first page."""
    three()
    page.clock.install()
    visit(page, app.url(MODULE))
    sent = table_reads(page)
    page.clock.pause_at(page.evaluate("Date.now()") + 10)
    page.locator("#ct-search-rules").fill("ush")
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    # Polled from here: the page's CSP refuses wait_for_function's eval.
    retries = page.locator("#f-retries")
    until(page, lambda: retries.evaluate("el => el.defaultValue") == "4")
    expect(page.locator("#ct-search-rules")).to_have_value("ush")
    assert sent == []  # the pause is still running
    page.locator("#ct-rows-rules").select_option("50")
    until(page, lambda: len(sent) == 1)
    assert "q=ush" in sent[0] and not re.search(r"[?&]p=\d", sent[0]), sent[0]


def test_words_typed_after_a_read_waits_are_what_save_reads_again(page, app):
    """A sort waiting behind a page of History, then words typed, then
    Save (the page's clock is held, so the typing's pause can't end):
    Save calls both reads off, and the table is read again with the sort
    and the words typed, which are newer than the words the sort was
    asked with."""
    three()
    page.clock.install()
    visit(page, app.url(MODULE))
    history = hold_history(page)
    sent = table_reads(page)
    page.locator("#tab-history").click()
    page.locator("#rev-rows").select_option("50")
    until(page, lambda: len(history) == 1)
    page.locator("#tab-settings").click()
    page.locator("#ct-sort-rules-priority").click()
    page.wait_for_timeout(100)
    assert sent == []  # it waits: one read at a time
    page.clock.pause_at(page.evaluate("Date.now()") + 10)
    page.locator("#ct-search-rules").fill("ush")
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()

    def table_read() -> bool:
        """History's reads go on as they come; whether the table's went."""
        while history:
            with suppress(Error):
                history.pop(0).continue_()
        return bool(sent)

    until(page, table_read)
    assert "q=ush" in sent[0] and "sort=priority" in sent[0], sent[0]


def test_next_then_a_search_during_a_change_starts_on_page_one(page, app):
    """Next, then words typed, while Turn off is out: both wait, the
    latest wins, and a new search starts on the first page (it clears the
    page control Next set), so no match is skipped."""
    thirty()
    visit(page, app.url(MODULE))
    tick(page, "rule-00@example.org")
    held = hold_posts(page, "/bulk/")
    sent = table_reads(page)
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turning off")
    page.locator("#ct-next-rules").click()
    page.locator("#ct-search-rules").fill("rule")
    page.wait_for_timeout(600)  # the search's pause, twice over
    assert sent == []
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    until(page, lambda: len(sent) == 1)
    assert "q=rule" in sent[0] and not re.search(r"[?&]p=\d", sent[0]), sent[0]
    expect(page.locator("#ct-showing-rules")).to_contain_text("1–25")
    page.wait_for_timeout(300)
    assert len(sent) == 1


# Each change control's description, state and reasons, by id.
CONTROLS = """() => Object.fromEntries(
  [...document.querySelectorAll("[data-cf-action][id]")]
  .map((el) => [el.id, [el.getAttribute("aria-describedby"),
    el.getAttribute("aria-disabled"), el.getAttribute("data-unavailable"),
    el.inert]]))"""


def test_a_change_leaves_every_other_control_as_it_was(page, app):
    """While Turn off is out every other change waits with the reason on
    its line, none of them inert (one layer: the coordinator's lock); its
    end restores each exactly. Add, a link that changes nothing, never
    waits and keeps no description of its own (UI-R-013)."""
    three()
    visit(page, app.url(MODULE))
    page.locator("#f-retries").fill("4")  # Save has a change to save
    before = page.evaluate(CONTROLS)
    assert before["ct-add-rules"][0] is None
    tick(page, "lectors@example.org")
    held = hold_posts(page, "/bulk/")
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turning off")
    for selector in ("#cf-save", "#revert-1"):
        assert waiting_for_change(page, selector), selector
    assert not waiting_for_change(page, "#ct-add-rules")  # a link: no change
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    after = page.evaluate(CONTROLS)
    assert {key: after.get(key) for key in before} == before


def test_saves_outcome_waits_with_a_table_change_and_stays(page, app):
    """Save's outcome stays on its line through a table change: the line
    says the outcome and to wait while Turn off is out, then the outcome
    and its own reason again; the change never erases it (audit M1,
    sequence A; UI-R-010, UI-R-013)."""
    three()
    visit(page, app.url(MODULE))
    status = page.locator("#cf-status")
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    expect(status).to_contain_text("Saved as revision")
    saved = status.text_content()
    assert saved.endswith(" No changes to save.")
    outcome = saved.removesuffix(" No changes to save.")
    tick(page, "lectors@example.org")
    held = hold_posts(page, "/bulk/")
    page.locator("#ct-off-rules").click()
    expect(status).to_have_text(f"{outcome} {WAIT}")
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    expect(status).to_have_text(saved)


def test_the_switchs_outcome_survives_another_change(page, app):
    """The switch's "Saved: … is off." stays through a table change: its
    line says it and to wait while Turn on is out, then it alone again
    (audit M1, sequence B)."""
    three()
    visit(page, app.url(MODULE))
    switch = page.locator(f"#switch-status-{NAME}")
    page.locator(f"#switch-{NAME}-on").focus()
    page.keyboard.press("Space")
    expect(switch).to_have_text("Saved: Fake module is on.")
    page.locator(f"#switch-{NAME}-off").focus()
    page.keyboard.press("Space")
    expect(switch).to_have_text("Saved: Fake module is off.")
    tick(page, "readers@example.org")
    held = hold_posts(page, "/bulk/")
    page.locator("#ct-on-rules").click()
    expect(switch).to_have_text(f"Saved: Fake module is off. {WAIT}")
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned on 1 rule.")
    expect(switch).to_have_text("Saved: Fake module is off.")


def test_the_acting_button_is_busy_never_waiting(page, app):
    """Turn on pressed with the keyboard: the button is busy for its own
    change (aria-busy, the spinner, the busy reason alone) and described
    by its working words, never by "Wait…"; the other actions wait
    (audit M3; UI-R-023)."""
    three()
    visit(page, app.url(MODULE))
    tick(page, "readers@example.org")
    held = hold_posts(page, "/bulk/")
    on = page.locator("#ct-on-rules")
    on.focus()
    page.keyboard.press("Enter")
    until(page, lambda: len(held) == 1)
    expect(on).to_have_attribute("aria-busy", "true")
    expect(on).to_have_attribute("data-unavailable", "busy")
    assert on.locator(".spinner").count() == 1
    described = on.get_attribute("aria-describedby")
    words = page.evaluate(
        "(ids) => ids.split(' ').map((id) => document.getElementById(id).textContent)"
        ".join(' ')",
        described,
    )
    assert words == "Turning on 1 rule…"
    assert WAIT not in words
    expect(page.locator("#ct-off-rules")).to_have_attribute(
        "data-unavailable", re.compile("wait")
    )
    expect(on).to_be_focused()
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned on 1 rule.")
    expect(on).not_to_have_attribute("aria-busy", "true")


@pytest.mark.parametrize("edited", [False, True], ids=["unchanged", "edited"])
def test_a_change_out_holds_save_and_the_switch_whatever_their_reasons(
    page, app, edited
):
    """While Turn off is out, Save waits even with "No changes to save."
    of its own, and the reason shown is the wait (the higher one, sync.js's
    REASONS); an edit lifting its own reason leaves it waiting. The
    switch's choices wait too, on its line, and pressing one keeps the
    saved choice. Once the change ends exactly the wait goes: Save shows
    its own reason again, or is available after the edit, and the words
    are nowhere (UI-R-013)."""
    three()
    visit(page, app.url(MODULE))
    status, switch = page.locator("#cf-status"), page.locator(f"#switch-status-{NAME}")
    expect(status).to_have_text("No changes to save.")
    tick(page, "lectors@example.org")
    held = hold_posts(page, "/bulk/")
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turning off")
    for selector in ("#cf-save", f"#switch-{NAME}-on", f"#switch-{NAME}-off"):
        assert waiting_for_change(page, selector), selector
    expect(status).to_have_text(WAIT)
    expect(switch).to_have_text(WAIT)
    unchecked = page.locator(f"#switch-{NAME} input[type=radio]:not(:checked)")
    chosen = unchecked.get_attribute("id")
    unchecked.click(force=True)  # aria-disabled: Playwright would wait
    expect(page.locator(f"#{chosen}")).not_to_be_checked()
    if edited:
        page.locator("#f-retries").fill("4")
        assert waiting_for_change(page, "#cf-save")
        expect(status).to_have_text(WAIT)
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    expect(switch).to_have_text("")
    if edited:
        expect(page.locator("#cf-save")).not_to_have_attribute("aria-disabled", "true")
        expect(status).to_have_text("")
    else:
        expect(page.locator("#cf-save")).to_have_attribute("aria-disabled", "true")
        expect(status).to_have_text("No changes to save.")
    for radio in ("on", "off"):
        expect(page.locator(f"#switch-{NAME}-{radio}")).not_to_have_attribute(
            "aria-disabled", "true"
        )
    assert WAIT not in page.locator("body").text_content()


def test_focus_a_reads_hold_took_comes_back(page, app):
    """A read sent while a row's tickbox has focus holds that tickbox
    (inert: focus leaves it); once answered, focus is on that row's
    tickbox again, the one the answer drew (by its id; UI-R-010)."""
    rules = three()
    visit(page, app.url(MODULE))
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("e")
    box = page.locator(f"#ct-check-rules-{rules['readers']}")
    box.focus()  # before the search's pause ends
    until(page, lambda: len(held) == 1)
    expect(box).not_to_be_focused()
    release(held)
    expect(page.locator("#ct-showing-rules")).to_contain_text("(3 in all)")
    expect(page.locator(f"#ct-check-rules-{rules['readers']}")).to_be_focused()


def test_a_change_during_a_change_is_refused_with_the_reason(page, app):
    """With Turn off out, Enter in a module field sends no Save: it is
    refused at once with the reason on Save's line, never queued, so one
    POST is all that goes. After the answer, Save goes and keeps the
    rule turned off."""
    rules = three()
    visit(page, app.url(MODULE))
    held = hold_posts(page, "/bulk/")
    posts = record(page, "POST", MODULE)
    tick(page, "lectors@example.org")
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turning off")
    page.locator("#f-retries").fill("4")
    page.locator("#f-retries").press("Enter")
    expect(page.locator("#cf-status")).to_have_text(WAIT)
    page.wait_for_timeout(300)
    assert len(posts) == 1 and "/bulk/" in posts[0].url
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    page.wait_for_timeout(300)
    assert len(posts) == 1  # nothing was queued
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    assert stored(rules["lectors"])["enabled"] is False
    assert storage.newest(NAME).document["retries"] == 4


def disabled_log(page):
    """Starts recording every change control that becomes unavailable
    (aria-disabled="true"), whatever its region; read with
    ``page.evaluate("window.disabledLog")``."""
    page.evaluate(
        """() => {
          window.disabledLog = [];
          const changes = "#cf-save, #ct-add-rules, [data-ct-bulk], [data-ct-delete], "
            + "[data-revert], form[data-cf-switch] input";
          new MutationObserver(records => records.forEach(record => {
            const el = record.target;
            const off = el.getAttribute("aria-disabled") === "true";
            if (el.matches && el.matches(changes) && off) {
              window.disabledLog.push(el.id || el.outerHTML.slice(0, 60));
            }
          })).observe(document.body, {subtree: true, attributes: true,
                                      attributeFilter: ["aria-disabled"]});
        }"""
    )


def test_typing_a_search_never_makes_changes_unavailable(page, app):
    """Reads never disable a change: typing a search, through its pause,
    its read and the answer, leaves Save, the bar, Add and the rows'
    Delete available the whole time."""
    three()
    visit(page, app.url(MODULE))
    sent = reads(page, "ct-rules")
    page.locator("#f-retries").fill("4")
    tick(page, "lectors@example.org")
    tick(page, "readers@example.org")
    assert available(page) == [True, True, True]
    disabled_log(page)
    page.locator("#ct-search-rules").press_sequentially("e", delay=50)
    expect(page.locator("#ct-showing-rules")).to_contain_text("(3 in all)")
    page.wait_for_timeout(500)
    assert len(sent) == 1
    assert page.evaluate("window.disabledLog") == []
    assert available(page) == [True, True, True]


def test_a_change_during_a_read_calls_it_off_and_reads_again(page, app):
    """Turn off while a search's read is out: the change goes at once, the
    read is called off (its answer never lands), and once the change is
    answered the table is read again as the controls now ask: the final
    view is current."""
    rules = three()
    visit(page, app.url(MODULE))
    first = []

    def handler(route):
        """Hold the first read of the table; let everything else through."""
        asked = route.request.headers.get("x-parishkit-region")
        if route.request.method == "GET" and asked == "ct-rules" and not first:
            first.append(route)
        else:
            route.continue_()

    page.route(f"**{MODULE}**", handler)
    sent = reads(page, "ct-rules")
    tick(page, "readers@example.org")
    tick(page, "ushers@example.org")
    page.locator("#ct-search-rules").fill("ers")
    expect(page.locator("#ct-nav-status-rules")).to_contain_text("Loading")
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    expect(page.locator("#ct-showing-rules")).to_contain_text("of 2 (3 in all)")
    assert names(page) == ["readers@example.org", "ushers@example.org"]
    sent = [url for url in sent if "/bulk/" not in url]  # the change's own POST
    assert len(sent) == 2 and "q=ers" in sent[1], sent
    expect(page).to_have_url(re.compile(r"q=ers"))
    assert stored(rules["ushers"])["enabled"] is False
    expect(
        page.locator('tr[data-ct-label="ushers@example.org"] .ct-state')
    ).to_have_text("Off")


def test_a_search_waits_for_a_page_of_history(page, app):
    """A read of the table also answers for History: while a page of
    History is out, the search's read waits, then goes, keeping History's
    view in the address."""
    three()
    visit(page, app.url(MODULE))
    held = hold_reads(page, "history-region")
    sent = reads(page, "ct-rules")
    page.get_by_role("tab", name="History").click()
    page.locator("#rev-rows").select_option("50")
    expect(page.locator("#cf-history-status")).to_contain_text("Loading")
    page.get_by_role("tab", name="Settings").click()
    page.locator("#ct-search-rules").fill("lect")
    page.wait_for_timeout(600)
    assert sent == []
    held[0].continue_()
    expect(page.locator("#ct-showing-rules")).to_contain_text("of 1 (3 in all)")
    assert len(sent) == 1
    assert names(page) == ["lectors@example.org"]
    expect(page).to_have_url(re.compile(r"rows=50.*q=lect|q=lect.*rows=50"))


def test_an_open_delete_dialog_holds_back_a_search(page, app):
    """Words typed just before a row's Delete would read behind its
    dialog, the answer removing it: the read waits while it is open, as
    does one sent as Enter would, and goes once it is closed."""
    three()
    visit(page, app.url(MODULE))
    sent = reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("lect")
    page.get_by_role("button", name="Delete readers@example.org").click()
    dialog = page.locator("#ct-dialog-rules")
    expect(dialog).to_be_visible()
    # The modal keeps focus from the search box: its form is submitted as
    # Enter in it would.
    page.evaluate("document.getElementById('ct-nav-rules').requestSubmit()")
    page.wait_for_timeout(600)
    assert sent == []
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.locator("#ct-showing-rules")).to_contain_text("of 1 (3 in all)")
    assert names(page) == ["lectors@example.org"]


def test_a_rows_delete_during_a_read_calls_it_off(page, app):
    """A row's Delete while a read is out: the dialog opens and stays (the
    read, whose answer would replace it, is called off); Cancel reads
    again with the words typed."""
    three()
    visit(page, app.url(MODULE))
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("r")
    expect(page.locator("#ct-nav-status-rules")).to_contain_text("Loading")
    page.get_by_role("button", name="Delete readers@example.org").click()
    dialog = page.locator("#ct-dialog-rules")
    expect(dialog).to_be_visible()
    assert len(held) == 1
    page.unroute(f"**{MODULE}**")
    # An answer, if the read were still out, would land (and take the
    # dialog away); the page called it off, so continuing it may fail.
    with suppress(Error):
        held[0].continue_()
    page.wait_for_timeout(300)
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Cancel").click()
    expect(page.locator("#ct-showing-rules")).to_contain_text("(3 in all)")
    expect(page).to_have_url(re.compile(r"q=r"))


def damaged_config():
    """Config whose shape is broken, with three rules: only Revert and
    Reset change it."""
    three()
    damage_elsewhere()


# The focused element, named: its id, its focus key, else its tag.
FOCUSED = """() => { const el = document.activeElement;
  return el.id || el.getAttribute("data-focus-key") || el.tagName; }"""


def open_confirm(page, app, which):
    """Opens Revert's, Reset's or a row's Delete dialog from the keyboard;
    returns (its opener, the dialog, its confirm button, its outcome's
    line)."""
    if which == "reset":
        damaged_config()
    else:
        three()
    visit(page, app.url(MODULE))
    if which == "revert":
        page.get_by_role("tab", name="History").click()
        opener, dialog = page.locator("[data-revert]").first, "#revert-dialog"
        go, line = "#revert-go", "#cf-history-status"
    elif which == "reset":
        opener, dialog = page.locator("#reset-open"), "#reset-dialog"
        go, line = "#reset-go", "#cf-status"
    else:
        opener = page.get_by_role("button", name="Delete readers@example.org")
        dialog, go, line = "#ct-dialog-rules", "#ct-dialog-go-rules", "#ct-status-rules"
    opener.focus()
    page.keyboard.press("Enter")
    expect(page.locator(dialog)).to_be_visible()
    return opener, page.locator(dialog), page.locator(go), page.locator(line)


@pytest.mark.parametrize("how", ["cancel", "escape", "answer"])
@pytest.mark.parametrize("which", ["revert", "reset", "delete"])
def test_a_confirm_dialogs_close_leaves_focus_by_the_rule(page, app, which, how):
    """A module page's confirm dialog closed by Cancel or Escape puts
    focus ON its opener (sync.js's close handler, by its focus rule).
    "answer": the answer replaces the region the dialog sits in, so the
    dialog goes with it and sync.js's close handler never sees a close;
    this covers only that focus is where the page's focus owner put it
    (History's table, the Settings tab, the table) and that nothing a
    task later moves it (review r8, worker 1; review r9 L1). A close of
    a dialog still on the page after an answer is covered on Settings
    (test_focus_a_script_puts_elsewhere_survives_the_close)."""
    opener, dialog, go, line = open_confirm(page, app, which)
    key = opener.evaluate(
        "el => el.id || el.getAttribute('data-focus-key') || el.tagName"
    )
    if how == "cancel":
        dialog.get_by_role("button", name="Cancel").click()
    elif how == "escape":
        page.keyboard.press("Escape")
    else:
        go.click()
        expect(line).to_contain_text("Saved as revision")
    expect(dialog).to_be_hidden()
    placed = page.evaluate(FOCUSED)
    page.evaluate(AFTER_A_TASK)
    page.wait_for_timeout(100)
    assert page.evaluate(FOCUSED) == placed
    if how == "answer":
        assert placed != key and placed != "BODY"
    else:
        assert placed == key


@pytest.mark.parametrize("which", ["revert", "reset"])
def test_a_confirm_dialog_holds_reads_and_cancel_sends_nothing(page, app, which):
    """A search's read that comes while Revert's or Reset's dialog is open
    waits (it would land behind the dialog); Cancel sends no change, ever,
    and the read goes once the dialog is closed."""
    if which == "reset":
        damaged_config()
    else:
        three()
    visit(page, app.url(MODULE))
    sent = reads(page, "ct-rules")
    posts = record(page, "POST", MODULE)
    if which == "reset":
        page.locator("#ct-search-rules").fill("lect")  # its pause still running
        page.locator("#reset-open").click()
        dialog = page.locator("#reset-dialog")
    else:
        page.locator("#ct-search-rules").fill("lect")
        page.get_by_role("tab", name="History").click()
        page.locator("[data-revert]").first.click()
        dialog = page.locator("#revert-dialog")
    expect(dialog).to_be_visible()
    page.evaluate("document.getElementById('ct-nav-rules').requestSubmit()")
    page.wait_for_timeout(600)
    expect(dialog).to_be_visible()
    reads_open = len(sent)
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    page.wait_for_timeout(600)
    assert posts == []
    assert len(sent) > reads_open and "q=lect" in sent[-1]


@pytest.mark.parametrize("which", ["revert", "reset"])
def test_a_confirm_goes_while_a_read_waits(page, app, which):
    """Confirming Revert or Reset while a read waits for the dialog: the
    change goes at once (a change never waits behind a read) and is
    saved."""
    if which == "reset":
        damaged_config()
    else:
        three()
    visit(page, app.url(MODULE))
    before = storage.newest(NAME).number
    if which == "reset":
        page.locator("#ct-search-rules").fill("lect")
        page.locator("#reset-open").click()
        go, line = page.locator("#reset-go"), page.locator("#cf-status")
    else:
        page.get_by_role("tab", name="History").click()
        page.locator("[data-revert]").first.click()
        go, line = page.locator("#revert-go"), page.locator("#cf-history-status")
    page.evaluate("document.getElementById('ct-nav-rules').requestSubmit()")
    go.click()
    expect(line).to_contain_text(f"Saved as revision {before + 1}")
    assert storage.newest(NAME).kind == which


# ---- What depends on the newest revision (views.page_state) -------------------


def test_a_revert_after_a_table_change_needs_no_reload(page, app):
    """Turn off answers with History and the Revert token for its
    revision: History shows it at once, and reverting to the first
    revision from the same page is saved, not refused as out of date."""
    rules = three()
    visit(page, app.url(MODULE))
    tick(page, "lectors@example.org")
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    newest = storage.newest(NAME).number
    page.get_by_role("tab", name="History").click()
    expect(page.locator("#history-table tbody tr").first).to_contain_text(str(newest))
    page.locator(f"#revert-{newest - 1}").click()
    expect(page.locator("#revert-dialog")).to_contain_text(
        f"as a new revision {newest + 1}"
    )
    page.locator("#revert-go").click()
    expect(page.locator("#cf-history-status")).to_have_text(
        f"Reverted to revision {newest - 1}. Saved as revision {newest + 1}; "
        "the next run uses it."
    )
    assert stored(rules["lectors"])["enabled"] is True


def damage_elsewhere():
    """Another session's save leaves the config damaged (a group stored
    as a flag), as a newer revision."""
    from ..revisions import plant_revision

    sound = storage.newest(NAME)
    plant_revision(
        module=NAME,
        number=sound.number + 1,
        actor=OTHER,
        config_version=sound.config_version,
        document={**sound.document, "options": True},
        kind="save",
        touched={"module": True, "records": []},
        collections=["rules"],
    )


def actions_unavailable(page):
    """Whether Save, Add, the bar's actions and every row's Delete are
    unavailable."""
    actions = page.locator(
        "#cf-save, #ct-add-rules, #ct-on-rules, #ct-off-rules, #ct-delete-rules,"
        " [data-ct-delete]"
    )
    return actions.count() >= 5 and all(
        each.get_attribute("aria-disabled") == "true" for each in actions.all()
    )


def test_a_read_finding_the_config_damaged_locks_the_page(page, app):
    """Damaged by another session after the page was drawn: the next read
    of the table makes every action unavailable with the reload words, as
    storage now refuses them, and redraws the switch."""
    from parishkit.sync.modules.views import STATE_RELOAD

    three()
    visit(page, app.url(MODULE))
    damage_elsewhere()
    assert storage.can_change(NAME, storage.newest(NAME)).code == "damaged"
    page.locator("#f-retries").fill("4")
    page.locator("#ct-search-rules").fill("u")
    expect(page.locator("#ct-showing-rules")).to_contain_text("(3 in all)")
    expect(page.locator("#cf-status")).to_have_text(STATE_RELOAD)
    assert actions_unavailable(page)
    expect(page.locator("#ct-reason-rules")).to_have_text(STATE_RELOAD)
    expect(page.locator(f"#switch-{NAME}-on")).to_have_attribute(
        "aria-disabled", "true"
    )
    # Typed edits stay (UI-R-010).
    expect(page.locator("#f-retries")).to_have_value("4")


def test_a_read_finding_the_config_upgraded_locks_the_page(page, app):
    """Drawn for config not upgraded, upgraded meanwhile (by a restart, or
    another session): the read's answer locks the page for a reload, as
    what it shows (the notice, no rows) is no longer so."""
    from parishkit.sync.modules.views import STATE_RELOAD

    from ..revisions import rewrite_revision

    add_rule("lectors@example.org", enabled=True)
    revision = storage.newest(NAME)
    version = revision.config_version
    revision.config_version = version - 1
    rewrite_revision(revision)
    visit(page, app.url(MODULE))
    revision.config_version = version
    rewrite_revision(revision)
    assert storage.can_change(NAME, storage.newest(NAME)) is None
    page.locator("#ct-search-rules").fill("lect")
    expect(page.locator("#ct-reason-rules")).to_have_text(STATE_RELOAD)
    assert actions_unavailable(page)


# ---- Focus after an answer (UI-R-010, UI-R-012) --------------------------------


def row_link(page, which, row=0):
    """A row's name, Edit or Duplicate link, by its stable focus key (the
    links have no id), and that key."""
    record = page.locator("tr[data-ct-row]").nth(row).get_attribute("data-ct-row")
    key = f"row-rules-{record}-{which}"
    return page.locator(f'[data-focus-key="{key}"]'), key


@pytest.mark.parametrize("which", ["name", "edit", "duplicate"])
def test_a_reads_answer_gives_a_row_link_its_focus_back(page, app, which):
    """Focus on a row's link (Tab into the table while the search's read is
    out) comes back to the same row's link after the answer redraws the
    table: the coordinator finds it by its key (audit M5, sequence A)."""
    three()
    visit(page, app.url(MODULE))
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("e")
    until(page, lambda: len(held) == 1)
    link, key = row_link(page, which)
    link.focus()
    held[0].continue_()
    expect(page.locator("#ct-showing-rules")).to_contain_text("(3 in all)")
    assert page.evaluate("document.activeElement.getAttribute('data-focus-key')") == key


def test_a_read_that_redraws_the_switch_leaves_focus_on_the_row(page, app):
    """As above, with the config changed in another session: the answer
    also redraws the switch (the reload lock), and focus stays on the
    row's link, never the switch's choice (audit M5, sequence B)."""
    from parishkit.sync.modules.views import STATE_RELOAD

    three()
    visit(page, app.url(MODULE))
    damage_elsewhere()
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("e")
    until(page, lambda: len(held) == 1)
    link, key = row_link(page, "name")
    link.focus()
    held[0].continue_()
    expect(page.locator("#ct-reason-rules")).to_have_text(STATE_RELOAD)
    assert page.evaluate("document.activeElement.getAttribute('data-focus-key')") == key


@pytest.mark.parametrize("elsewhere", [False, True], ids=["read", "switch-redrawn"])
def test_focus_the_person_moved_away_stays_away(page, app, elsewhere):
    """Typing in the search, then pressing empty page space while its read
    is out: the answer leaves focus where the person put it (the body),
    never back in the search box (audit L8; UI-R-012), nor on the switch's
    choice when the answer redraws the switch too (the config changed in
    another session; audit M5)."""
    three()
    visit(page, app.url(MODULE))
    if elsewhere:
        damage_elsewhere()
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("e")
    until(page, lambda: len(held) == 1)
    # A press on words outside any control; where nothing around them
    # takes focus (main does here), it goes to the body.
    page.locator(".page-header h1").click()
    page.evaluate("document.activeElement.blur()")
    assert page.evaluate("document.activeElement === document.body")
    held[0].continue_()
    expect(page.locator("#ct-showing-rules")).to_contain_text("(3 in all)")
    page.wait_for_timeout(100)
    assert page.evaluate("document.activeElement === document.body")


def record_reads(page):
    """Records each in-place read that the person's choices make the page
    send (a GET for a region). The Preview panel's own are left out: it
    reads every few seconds, and at once after each change, as anyone may
    have asked for a Preview meanwhile."""
    sent = []

    def note(request):
        """Keep the address of a read that the panel didn't send."""
        headers = request.headers
        if (
            request.method == "GET"
            and headers.get("x-parishkit-region")
            and headers.get("x-parishkit-read") != "passive"
        ):
            sent.append(request.url)

    page.on("request", note)
    return sent


def test_reads_wait_behind_the_leave_dialog_and_stay_gives_focus_back(page, app):
    """With unsaved edits, a row's link pressed while the search's pause
    runs opens the leave dialog: no read is sent behind it (its answer
    would remove the link), Stay gives focus back to the link, and the
    read goes then, focus staying on the same row's link (audit M4)."""
    three()
    visit(page, app.url(MODULE))
    page.locator("#f-retries").fill("4")
    sent = record_reads(page)
    page.locator("#ct-search-rules").fill("e")
    link, key = row_link(page, "name")
    link.click()
    expect(page.locator("#leave-dialog")).to_be_visible()
    page.wait_for_timeout(600)  # the pause (300 ms) is long over
    assert sent == []
    page.locator("#leave-dialog").get_by_role(
        "button", name="Stay on this page"
    ).click()
    expect(page.locator("#leave-dialog")).to_be_hidden()
    until(page, lambda: len(sent) == 1)
    expect(page.locator("#ct-showing-rules")).to_contain_text("(3 in all)")
    until(
        page,
        lambda: (
            page.evaluate("document.activeElement.getAttribute('data-focus-key')")
            == key
        ),
    )
    expect(page.locator("#f-retries")).to_have_value("4")


def test_any_modal_dialog_pauses_the_reads(page, app):
    """A modal dialog any script opened (a bare showModal()) pauses the
    reads as the page's own do: the coordinator asks the page whether a
    modal is open, never a list of dialogs (audit M4)."""
    three()
    visit(page, app.url(MODULE))
    sent = record_reads(page)
    page.evaluate(
        "() => { const dialog = document.createElement('dialog');"
        " dialog.id = 'bare'; document.body.appendChild(dialog);"
        " dialog.showModal();"
        " window.ParishKitRequests.read(document.getElementById('ct-nav-rules')); }"
    )
    page.wait_for_timeout(300)
    assert sent == []
    page.evaluate("document.getElementById('bare').close()")
    until(page, lambda: len(sent) == 1)


@pytest.mark.parametrize("kind", ["idle", "read", "change"])
def test_a_page_back_from_the_cache_has_no_request_out(page, app, kind):
    """Leaving with a read or a change out, then coming back (audit L7):
    whether the engine kept the page in its back/forward cache or loaded
    it anew, the page has no request out, nothing locked and Save not
    waiting. Under Playwright no engine has kept it so far, so the cached
    page's own case is checked with the event itself
    (test_a_page_back_from_the_cache_ends_what_was_out)."""
    three()
    visit(page, app.url(MODULE))
    held = []
    if kind == "change":
        tick(page, "lectors@example.org")
        held = hold_posts(page, "/bulk/")
        page.locator("#ct-off-rules").click()
        until(page, lambda: len(held) == 1)
    elif kind == "read":
        held = hold_reads(page, "ct-rules")
        page.locator("#ct-search-rules").fill("e")
        until(page, lambda: len(held) == 1)
    page.goto(app.url("/modules/"))
    page.go_back()
    expect(page.locator("#ct-rules")).to_be_visible()
    page.wait_for_timeout(300)
    state = page.evaluate("window.ParishKitRequests.state()")
    assert state["out"] == [] and state["locked"] == 0
    assert not waiting_for_change(page, "#cf-save")


@pytest.mark.parametrize("kind", ["read", "change"])
def test_a_page_back_from_the_cache_ends_what_was_out(page, app, kind):
    """The page comes back from the back/forward cache (the event a kept
    page gets) with a read out, or a change out and a read waiting behind
    it: each request out ends as failed, saying so on its own line;
    nothing is out, waiting, called off or locked, Save isn't waiting, no
    read goes again, nothing on the page moves and focus stays where it
    was. An answer that comes after changes nothing (audit L7)."""
    three()
    visit(page, app.url(MODULE))
    reads = hold_reads(page, "ct-rules")
    posts = []
    if kind == "change":
        tick(page, "lectors@example.org")
        posts = hold_posts(page, "/bulk/")
        page.locator("#ct-off-rules").click()
        until(page, lambda: len(posts) == 1)
        choose(page, "Off")  # waits behind the change
        line = "#ct-status-rules"
    else:
        page.locator("#ct-search-rules").fill("e")
        until(page, lambda: len(reads) == 1)
        line = "#ct-nav-status-rules"
    page.locator("#f-retries").focus()
    # History's table is on a hidden tab panel: no position to keep.
    still = ["#ct-rules", "#cf-save", ".cf-main h2"]
    before = where(page, still)
    page.evaluate(PAGESHOW)
    expect(page.locator(line)).to_contain_text(LOST)
    state = page.evaluate("window.ParishKitRequests.state()")
    assert state["out"] == []
    assert (state["queued"], state["called"], state["handles"], state["locked"]) == (
        0,
        0,
        0,
        0,
    )
    assert not waiting_for_change(page, "#cf-save")
    assert page.evaluate("document.activeElement.id") == "f-retries"
    assert where(page, still) == before
    sent = len(reads)
    late = marked(page, **{"X-ParishKit-Status": "Late."})
    for route in posts + reads:
        with suppress(Error):
            route.fulfill(status=204, headers=late)
    page.wait_for_timeout(300)
    assert len(reads) == sent
    expect(page.locator(line)).to_contain_text(LOST)
    if kind == "change":
        expect(page.locator("#ct-show-rules-all")).to_be_checked()
        assert page.locator("#ct-off-rules").get_attribute("aria-busy") is None


TICKBOX = '[aria-label="Select lectors@example.org"]'


def read_holding_the_focused_tickbox(page, app):
    """A table read out (held) that was sent while a row's tickbox had
    focus, with nothing moving focus: the read's hold makes the tickbox
    inert, so the hold took focus (the browser drops it to the body, or
    leaves it on the inert box). Returns the tickbox once the hold has
    recorded that it took focus and the browser has dropped focus to the
    body: lost while focus still sat on the inert box, releasing the hold
    would leave focus there by itself, and the tests would show nothing
    of the focus rule (engines drop it a frame or more later)."""
    three()
    visit(page, app.url(MODULE))
    reads = hold_reads(page, "ct-rules")
    box = page.locator(TICKBOX)
    box.focus()
    page.evaluate("document.getElementById('ct-nav-rules').requestSubmit()")
    until(page, lambda: len(reads) == 1)
    expect(box).to_have_attribute("inert", "")
    out = page.evaluate("window.ParishKitRequests.state().out")
    assert [each["took"] for each in out] == [[box.get_attribute("id")]], out
    until(page, lambda: page.evaluate("document.activeElement === document.body"))
    return box


def lose_the_read(page):
    """The page comes back from the cache; the table's read ends lost."""
    page.evaluate(PAGESHOW)
    expect(page.locator("#ct-nav-status-rules")).to_contain_text(LOST)
    page.evaluate(AFTER_A_TASK)


def test_focus_the_hold_took_goes_back_when_the_page_comes_back(page, app):
    """Focus the read's hold took (recorded as it took it) goes back to
    that control, by its key, when the read is lost to the back/forward
    cache (sync.js's focus rule; review r8 #4 b)."""
    box = read_holding_the_focused_tickbox(page, app)
    lose_the_read(page)
    expect(box).to_be_focused()


@pytest.mark.parametrize("moved", ["focused", "pressed", "outside"])
def test_focus_moved_after_the_hold_stays_when_the_page_comes_back(page, app, moved):
    """Focus the person moved after the hold took it stays where they put
    it: on a live control, or on the body after a press on the page
    around the controls (review r8 #4 a)."""
    read_holding_the_focused_tickbox(page, app)
    if moved == "focused":
        page.locator("#f-retries").focus()
    elif moved == "pressed":
        page.locator(".cf-main h1, .cf-main h2").first.click()
    else:  # the sidebar's empty space, outside the page's main region
        side = page.locator("aside.sidebar")
        side.click(position={"x": 4, "y": side.bounding_box()["height"] - 4})
    before = page.evaluate(FOCUSED)
    lose_the_read(page)
    assert page.evaluate(FOCUSED) == before
    # Focused: the field; pressed: the page's main region, which a press
    # in it focuses (it takes focus for the skip link); outside it: the
    # body, where only the record of the press keeps focus put.
    assert (
        before == {"focused": "f-retries", "pressed": "main", "outside": "BODY"}[moved]
    )


@pytest.mark.parametrize("gone", ["removed", "hidden", "disabled"])
def test_focus_is_left_alone_when_its_control_cannot_take_it(page, app, gone):
    """The control the hold took focus from is gone, hidden or disabled by
    the time the page comes back: focus is left where it is, with no
    other target (review r8 #4 b)."""
    box = read_holding_the_focused_tickbox(page, app)
    box.evaluate(
        {
            "removed": "el => el.remove()",
            "hidden": "el => { el.style.display = 'none'; }",
            "disabled": "el => { el.disabled = true; }",
        }[gone]
    )
    page.wait_for_timeout(50)
    before = page.evaluate(FOCUSED)
    lose_the_read(page)
    assert page.evaluate(FOCUSED) == before


def test_focus_on_the_body_when_a_read_is_sent_stays_there_when_lost(page, app):
    """A read sent with focus on the body (a WebKit mouse click on a pager
    button leaves it there; here the button is clicked from a script, in
    every engine): no hold took focus, so when the read is lost to the
    back/forward cache focus stays on the body. giveFocusBack would have
    put it on the pager button the coordinator noted (review r9 M2)."""
    plant_rules(30)
    visit(page, app.url(MODULE))
    reads = hold_reads(page, "ct-rules")
    page.evaluate(
        "document.activeElement.blur();"
        " document.getElementById('ct-next-rules').click()"
    )
    until(page, lambda: len(reads) == 1)
    out = page.evaluate("window.ParishKitRequests.state().out")
    assert [each["took"] for each in out] == [[]], out
    assert page.evaluate("document.activeElement === document.body")
    lose_the_read(page)
    assert page.evaluate("document.activeElement === document.body")


def test_a_waiting_read_refused_when_sent_puts_its_controls_back(page, app):
    """A read waiting behind a change and refused by sync.js when it is
    finally sent (its form has a reason; none has one today, so the test
    gives it one) is no silent loss: nothing is read, and the Show filter
    goes back to the view the table shows (audit L9)."""
    three()
    visit(page, app.url(MODULE))
    sent = record_reads(page)
    tick(page, "lectors@example.org")
    held = hold_posts(page, "/bulk/")
    page.locator("#ct-off-rules").click()
    until(page, lambda: len(held) == 1)
    choose(page, "Off")
    until(
        page,
        lambda: page.evaluate(
            "window.ParishKitRequests.waiting(document.getElementById('ct-nav-rules'))"
        ),
    )
    page.evaluate(
        "window.ParishKitSync.addReason("
        "document.getElementById('ct-nav-rules'), 'prerequisite')"
    )
    held[0].continue_()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    page.wait_for_timeout(300)
    assert sent == []
    expect(page.locator("#ct-show-rules-all")).to_be_checked()
    state = page.evaluate("window.ParishKitRequests.state()")
    assert (state["queued"], state["called"], state["out"]) == (0, 0, [])


# ---- The view in the address (UI-R-012) ----------------------------------------


def test_save_and_history_keep_the_tables_view(page, app):
    """Saving with the table filtered and searched keeps both, in the table
    and the address; so do a page of History and coming back."""
    three()
    visit(page, app.url(MODULE + "?status=off&q=read"))
    assert names(page) == ["readers@example.org"]
    page.locator("#f-retries").fill("4")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved as revision")
    assert names(page) == ["readers@example.org"]
    expect(page.locator("#ct-search-rules")).to_have_value("read")
    expect(page).to_have_url(re.compile(r"\?q=read&status=off$"))
    page.get_by_role("tab", name="History").click()
    page.locator("#rev-rows").select_option("50")
    expect(page).to_have_url(re.compile(r"tab=history&rows=50&q=read&status=off$"))
    page.get_by_role("tab", name="Settings").click()
    expect(page).to_have_url(re.compile(r"\?rows=50&q=read&status=off$"))
    page.reload()
    assert names(page) == ["readers@example.org"]


# ---- Values stored in another kind ------------------------------------------------


@pytest.mark.parametrize("value", ["maybe", None])
def test_an_on_off_that_is_neither_can_be_turned_off(page, app, value):
    """Shown as stored, never as Off; both Turn on and Turn off repair it.
    (A record failing today's checks is named by its place: "Rule 1".)"""
    from ..test_modules_table import a_rule, plant_document

    (odd, _) = plant_document(
        [a_rule("odd@example.org", enabled=value), a_rule("off@example.org")]
    )
    visit(page, app.url(MODULE))
    row = page.locator(f'tr[data-ct-row="{odd}"]')
    expect(row).to_have_attribute("data-ct-state", "invalid")
    expect(row.locator(".ct-state")).to_contain_text("(not a valid choice)")
    row.locator(".ct-check").check()
    assert available(page) == [True, True, True]
    page.locator("#ct-off-rules").click()
    expect(page.locator("#ct-status-rules")).to_contain_text("Turned off 1 rule.")
    expect(row.locator(".ct-state")).to_have_text("Off")


# ---- Scale (the real configs: 102 group rules, 76 rosters) ---------------------

# A generous bound for each action at that size: not a benchmark, a guard
# against a table that crawls (a request per row, a quadratic repaint).
QUICK_S = 5


@contextmanager
def quick(what):
    """Fails when the block (an action and the wait for its outcome) takes
    longer than QUICK_S seconds."""
    started = time.monotonic()
    yield
    took = time.monotonic() - started
    assert took < QUICK_S, f"{what} took {took:.1f} s"


def test_a_hundred_rules_stay_correct_and_quick(page, app):
    """102 rules, as Google Groups has: search, sort, every page size,
    selecting a page, Turn off and Undo each give the right table and
    finish within a few seconds."""
    ids = plant_rules(102)
    with quick("opening the page"):
        visit(page, app.url(MODULE))
        expect(page.locator("#ct-showing-rules")).to_have_text("Showing 1–25 of 102.")
    page.evaluate(MARK)
    showing = page.locator("#ct-showing-rules")
    for size, rows in (("50", 50), ("100", 100), ("all", 102), ("25", 25)):
        with quick(f"{size} rows a page"):
            page.locator("#ct-rows-rules").select_option(size)
            expect(showing).to_have_text(f"Showing 1–{rows} of 102.")
        expect(page.locator("#ct-rules tbody tr")).to_have_count(rows)
    with quick("the last page"):
        for first in (26, 51, 76, 101):
            page.locator("#ct-next-rules").click()
            expect(showing).to_have_text(re.compile(f"^Showing {first}–"))
        expect(showing).to_have_text("Showing 101–102 of 102.")
    with quick("a search"):
        page.locator("#ct-search-rules").fill("rule-09")
        expect(showing).to_have_text("Showing 1–10 of 10 (102 in all).")
    assert names(page) == [f"rule-{n:03}@example.org" for n in range(90, 100)]
    with quick("sorting"):
        page.locator("#ct-sort-rules-priority").click()
        expect(
            page.locator("#ct-rules th:has(#ct-sort-rules-priority)")
        ).to_have_attribute("aria-sort", "ascending")
    priorities = page.locator("#ct-rules tbody td.num").all_inner_texts()
    assert priorities == sorted(priorities, key=int)
    page.locator("#ct-search-rules").fill("")
    expect(showing).to_have_text(re.compile("of 102"))
    with quick("100 rows a page, every one selected"):
        page.locator("#ct-rows-rules").select_option("100")
        expect(showing).to_have_text("Showing 1–100 of 102.")
        page.locator("#ct-page-rules").check()
        expect(page.locator("#ct-selected-rules")).to_have_text(
            "100 selected, all on this page"
        )
    on = page.locator('#ct-rules tr[data-ct-state="on"]').count()
    with quick("turning 100 rules off"):
        page.locator("#ct-off-rules").click()
        expect(page.locator("#ct-status-rules")).to_contain_text(
            f"Turned off {on} rules."
        )
    expect(page.locator("#ct-count-off-rules")).to_have_text(str(51 + on))
    with quick("its Undo"):
        page.locator("#ct-undo-button-rules").click()
        expect(page.locator("#ct-status-rules")).to_contain_text("Undid revision")
    expect(page.locator("#ct-count-off-rules")).to_have_text("51")
    assert [stored(i)["enabled"] for i in ids] == [n % 2 == 0 for n in range(102)]
    assert page.evaluate(MARKED) == "kept"


# ---- axe (UI-A-002) -------------------------------------------------------------


def show_selected(page):
    """Two rows ticked."""
    tick(page, "lectors@example.org")
    tick(page, "readers@example.org")
    expect(page.locator("#ct-reason-rules")).to_have_text("")


def show_changed(page):
    """A change saved, its outcome and Undo beside the bar."""
    tick(page, "readers@example.org")
    page.locator("#ct-on-rules").click()
    expect(page.locator("#ct-undo-button-rules")).to_be_visible()


def show_dialog(page):
    """The Delete dialog for the selection, open."""
    tick(page, "lectors@example.org")
    tick(page, "readers@example.org")
    page.locator("#ct-delete-rules").click()
    expect(page.locator("#ct-dialog-rules")).to_be_visible()


STATES = {
    "rows": ("", None),
    "selected": ("", show_selected),
    "changed": ("", show_changed),
    "dialog": ("", show_dialog),
    "no-match": ("?q=zumba&status=off", None),
    "sorted": ("?sort=-priority", None),
    "maintenance": ("", lambda page: tick(page, "readers@example.org")),
}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(STATES))
def test_table_states_have_no_axe_violations(
    browser_engine, app, axe_source, settings, tmp_path, state, width, scheme
):
    """Each state, at each width, in each scheme; no page scrolls sideways
    (only the table, inside its frame)."""
    three()
    if state == "maintenance":
        flag(settings, tmp_path)
    query, show = STATES[state]
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(MODULE + query))
        if show:
            show(page)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


# Stands in for sync.js refusing a change the coordinator let go (a
# reason it doesn't mirror): the next change submitted after
# ``window.pkRefuse`` is set stops before sync.js's listener, which then
# never sends it (as when the session is already known to have ended).
# Two stand-ins for sync.js refusing a change the coordinator let go and
# called the reads off for (``window.pkRefuse``, once): "before" stops it
# before sync.js's listener (and the coordinator's after it) sees it;
# "by" makes sync.js's own listener refuse it, by giving the form a
# reason for that moment only, so the coordinator sees it not sent.
REFUSE = {
    "before": """document.addEventListener("submit", (event) => {
  if (window.pkRefuse && (event.target.method || "").toLowerCase() === "post") {
    window.pkRefuse = false;
    event.preventDefault();
    event.stopImmediatePropagation();
  }
});""",
    "by": """document.addEventListener("submit", (event) => {
  const form = event.target;
  if (window.pkRefuse && (form.method || "").toLowerCase() === "post") {
    window.pkRefuse = false;
    window.ParishKitSync.addReason(form, "maintenance");
    setTimeout(() => window.ParishKitSync.removeReason(form, "maintenance"), 0);
  }
}, true);""",
}


@pytest.mark.parametrize("where", ["before", "by"])
def test_a_change_refused_by_sync_js_lets_the_reads_go_again(page, app, where):
    """A change calls off the reads out before sync.js decides; when sync.js
    then refuses it (before its listener sees it, or in it), its call-off
    is released all the same, so the read called off goes again and
    nothing is left called off or held (review F5)."""
    ids = three()
    page.add_init_script(REFUSE[where])
    visit(page, app.url(MODULE))
    tick(page, "lectors@example.org")
    held = hold_reads(page, "ct-rules")
    page.locator("#ct-search-rules").fill("ushers")
    until(page, lambda: len(held) == 1)
    page.evaluate("window.pkRefuse = true")
    page.locator("#ct-off-rules").click()
    # The read called off is read again (held too), then answered.
    until(page, lambda: len(held) == 2)
    held[1].continue_()
    expect(page.locator("#ct-showing-rules")).to_contain_text("1 of 1 (3 in all)")
    state = page.evaluate("window.ParishKitRequests.state()")
    assert (state["out"], state["queued"], state["called"], state["handles"]) == (
        [],
        0,
        0,
        0,
    )
    assert state["writes"] == 0
    assert stored(ids["lectors"])["enabled"]
