"""Census changes says when a Family took back an entered answer (#3281) or
report about a Member (#3292).

In every engine, on the real page ``census_components`` serves. The line under
the Stage is text, so these tests check what surrounds it: which rows have it,
that ParishSoft's value is shown once a refresh has read it, and that the row
is decided like any other and fits a phone.
"""

import pytest

from .census_components import REPORTS_BACK, TAKEN_BACK
from .test_bulk_bar import assert_accessible
from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

WITHDRAWN = "Withdrawn by the Family after it was entered"
TURNED_DOWN = "Turned down by the Family after it was entered"
HELD = "ParishSoft already holds this value."
CHANGE = "Check ParishSoft and correct it if needed."
MOVED = (
    "14 Example Avenue, Saint Joseph Retirement Residence, Apartment 214, "
    "Louisville, KY, 40223, United States"
)
# Each row's stage, the line under it and whether it shows ParishSoft now.
ROWS = {
    0: ("Entered by hand", f"Accepted. {WITHDRAWN}.", False),
    1: ("To review", f"{WITHDRAWN}: Yes. {CHANGE}", False),
    2: ("To review", f"{WITHDRAWN}: Yes. {CHANGE}", True),
    3: ("To review", f"{WITHDRAWN}: Yes. {HELD}", True),
    4: ("Entered by hand", f"Accepted. {WITHDRAWN}.", False),
    5: ("To review", f"{WITHDRAWN}: {MOVED}. {CHANGE}", True),
    6: ("To review", f"{TURNED_DOWN}: Dr. {CHANGE}", False),
}


REPORTS = {
    0: ("Entered by hand", f"Accepted. {WITHDRAWN}.", False),
    1: ("To review", f"{WITHDRAWN}: Yes. {CHANGE}", False),
    2: ("Entered by hand", f"Accepted. {WITHDRAWN}.", False),
    3: ("To review", f"{WITHDRAWN}: 2026-08-01. {CHANGE}", False),
    4: ("To review", f"{WITHDRAWN}: Yes. {CHANGE}", True),
    5: ("To review", f"{WITHDRAWN}: Yes. {CHANGE}", False),
    6: ("To review", f"{WITHDRAWN}: Yes. {HELD}", True),
    7: ("To review", f"{WITHDRAWN}: Added Example. {CHANGE}", False),
}
PAGES = [(TAKEN_BACK, "t", ROWS), (REPORTS_BACK, "r", REPORTS)]
both_pages = pytest.mark.parametrize(
    ("path", "letter", "rows"), PAGES, ids=["answers", "reports"]
)


def row(page, index, letter="t"):
    """Row ``index`` of ``TAKEN_BACK``, or with ``r`` of ``REPORTS_BACK``."""
    return page.locator(f"#census-row-{letter}{index}")


@both_pages
def test_each_row_says_what_the_family_took_back(
    page, component_origin, path, letter, rows
):
    """The entered row and the one To review say it, in words, and only a
    value read since is shown as ParishSoft's now."""
    page.goto(component_origin + path)
    for index, (stage, note, now) in rows.items():
        cell = row(page, index, letter).locator(".stage-cell")
        assert cell.locator(".status-word").inner_text() == stage
        words = cell.locator(".help").text_content()
        assert " ".join(words.split()) == note, index
        shown = row(page, index, letter).locator(".values-cell").text_content()
        assert ("ParishSoft now" in shown) is now, index


def test_the_row_is_decided_like_any_other(page, component_origin):
    """Accept and Ignore are offered on the row To review. The entered one has
    no undo, since a later answer replaced it."""
    page.goto(component_origin + TAKEN_BACK)
    assert row(page, 0).locator("[data-row-undo]").count() == 0
    for action in ("accept", "ignore"):
        assert row(page, 1).locator(f'[data-row-action="{action}"]').count() == 1
    row(page, 1).locator('[data-row-action="accept"]').first.click()
    visible(page.locator("dialog[open]"))


def test_ignore_says_what_stays_in_parishsoft(page, component_origin):
    """The dialog opens with the words, so nothing in it moves, and the next
    row's dialog does not keep them."""
    page.goto(component_origin + TAKEN_BACK)
    for index, said in ((1, True), (3, False)):
        row(page, index).locator('[data-row-action="ignore"]').first.click()
        dialog = page.locator("dialog[open]")
        visible(dialog)
        words = dialog.locator("p[data-confirm-body]").inner_text()
        assert ("If ParishSoft still shows Yes, it stays there." in words) is said
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")


def test_a_report_taken_back_is_decided_without_a_member_duid(page, component_origin):
    """Accept and Ignore, whose dialog says what stays in ParishSoft. Both name the
    row for what it is: "Ignore Deceased?" would read as the opposite. A New
    Member taken back is named, and is never asked for a DUID."""
    page.goto(component_origin + REPORTS_BACK)
    added = row(page, 7, "r")
    assert "New Member: Added Example" in " ".join(added.text_content().split())
    assert "Removed by the Family" in added.locator(".values-cell").text_content()
    said = {
        1: "If ParishSoft still shows this Member as deceased, that stays.",
        3: "If ParishSoft still shows 2026-08-01, it stays there.",
        5: "still shows this Member as no longer in the household, that stays.",
        7: "If ParishSoft still lists this person, they stay there.",
    }
    names = {
        1: "Deceased (taken back by the Family) for Member 01 (Family DUID 1001)",
        3: "Death date (taken back by the Family) for Member 01 (Family DUID 1001)",
        5: "No longer in this household (taken back by the Family) for Member 01 "
        "(Family DUID 1001)",
        7: "New Member (removed by the Family): Added Example (Family DUID 1001)",
    }
    for index, words in said.items():
        accept = row(page, index, "r").locator('[data-row-action="accept"]')
        assert accept.count() == 1
        assert accept.get_attribute("aria-label") == f"Accept {names[index]}"
        row(page, index, "r").locator('[data-row-action="ignore"]').first.click()
        dialog = page.locator("dialog[open]")
        visible(dialog)
        assert dialog.locator("h2").inner_text() == f"Ignore {names[index]}?"
        assert words in dialog.locator("p[data-confirm-body]").inner_text()
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")


@both_pages
@pytest.mark.parametrize("width", [320, 390, 768, 1366])
def test_the_lines_fit(page, component_origin, axe_source, width, path, letter, rows):
    """A long entered address wraps in its cell: no sideways scroll on a phone,
    and no text or badge outside its cell at any width."""
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(component_origin + path)
    if width < 600:
        assert page.evaluate(
            "document.documentElement.scrollWidth <= "
            "document.documentElement.clientWidth"
        )
    for index in rows:
        cell = row(page, index, letter).locator(".stage-cell")
        outer, inner = cell.bounding_box(), cell.locator(".help").bounding_box()
        assert inner["x"] >= outer["x"] - 1
        assert inner["x"] + inner["width"] <= outer["x"] + outer["width"] + 1
    # A Member's ParishSoft status wraps in its own cell, not over the next one.
    badges = page.locator("[data-source-status]").all()
    assert len(badges) == (1 if letter == "r" else 0)
    for badge in badges:
        cell = badge.locator("xpath=ancestor::*[self::td or self::th][1]")
        outer, inner = cell.bounding_box(), badge.bounding_box()
        assert inner["x"] + inner["width"] <= outer["x"] + outer["width"] + 1
    assert_accessible(page, axe_source)
