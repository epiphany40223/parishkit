"""The Users page's ParishSoft Ministry leaders table in real browsers (#952 slice 6).

The page's Leaders to add tab (#3146): a selection column, Member, Member
DUID, Email and Ministries led (the whole list, #2342). The bulk bar is the
shared one (table-selection.html, #879), its reason visible text in a
reserved line (Administrator decision B2): ticking a row enables Import
selected and hides the reason without moving anything. With nobody to import,
both buttons are unavailable and the same line gives the empty-table reason.
Import selected posts only the ticked addresses, and the answer, the Import
Ministry leaders review, opens in the shared review dialog (#750; its Apply
is in test_review_dialog). An Import selected that imports every ticked row
is a confirmation instead (#1356), and the same dialog shows a full review
again afterwards.
Pages and POST answers are user_components'.
"""

from urllib.parse import parse_qs

import pytest

from .test_components import axe_violations
from .user_components import IMPORT, LEADERS, LEADERS_TAB, LIST, LIST_CONFIRM, SINGLE
from .waits import eventually, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
REASON = "#leaders-import-reason"


def region(page):
    """The leaders table's region."""
    return page.locator("#leaders-table")


def boxes(page):
    """Where the bulk bar's buttons and the table's first row sit."""
    return page.evaluate(
        """() => [
          ...document.querySelectorAll('#leaders-table .bulk-bar button:not([hidden])'),
          document.querySelector('#leaders-table tbody tr'),
        ].map(node => {
          const box = node.getBoundingClientRect();
          const x = box.x + window.scrollX, y = box.y + window.scrollY;
          return [Math.round(x), Math.round(y)];
        })"""
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_the_leaders_table_and_review_are_accessible(
    page, component_origin, axe_source, width
):
    """No sideways page scroll and no axe violation, with or without
    leaders, and with the review open in its dialog."""
    page.set_viewport_size({"width": width, "height": 900})
    for path in (LIST, SINGLE):
        page.goto(component_origin + path + LEADERS_TAB)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        ), path
        assert axe_violations(page, axe_source) == [], path
    page.goto(component_origin + LIST + LEADERS_TAB)
    page.get_by_role("button", name="Import all").click()
    visible(page.get_by_role("dialog", name="Import 2 Ministry leaders?"))
    assert axe_violations(page, axe_source) == []


def test_columns_follow_the_shared_order(page, component_origin):
    """Selection, Member, Member DUID, Email, Ministries led; Member sorted.

    No Role column: the import makes every one a Ministry leader (#3146)."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST + LEADERS_TAB)
    # A sortable heading's text may carry its direction arrow after the name.
    headings = [
        text.strip().split("\n")[0].strip()
        for text in region(page).locator("thead th").all_inner_texts()
    ]
    assert headings[1:] == ["Member", "Member DUID", "Email", "Ministries led"]
    visible(
        region(page).get_by_role("checkbox", name="Select every leader on this page")
    )
    assert (
        region(page).locator('th[data-sort-column="name"]').get_attribute("aria-sort")
        == "ascending"
    )
    names = [
        text.strip()
        for text in region(page).locator("tbody th[scope=row]").all_inner_texts()
    ]
    assert names == [row["name"] for row in LEADERS]
    # Each Member's DUID in its own column right after the name (#932).
    assert region(page).locator("tbody td.numeric").all_inner_texts() == [
        str(row["member_duid"]) for row in LEADERS
    ]
    # A long Ministry list is shown whole, never cut short (#2342).
    assert region(page).locator(".name-list").all_inner_texts() == [
        ", ".join(row["ministry_names"]) for row in LEADERS
    ]
    visible(page.get_by_text("2 ParishSoft Ministry leaders have no email address"))


def test_ticking_a_row_enables_import_selected_without_moving_anything(
    page, component_origin
):
    """The reason is visible text in a reserved line; ticking clears it in place."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST + LEADERS_TAB)
    selected = page.get_by_role("button", name="Import selected")
    everyone = page.get_by_role("button", name="Import all")
    reason = page.locator(REASON)
    eventually(page, f"document.querySelector('{REASON}').textContent.trim() !== ''")
    assert selected.is_disabled() and everyone.is_enabled()
    assert reason.inner_text() == "Select at least one leader to use Import selected."
    # Visible, not a visually hidden hint, and named by the button.
    assert reason.is_visible() and reason.bounding_box()["width"] > 1
    assert "leaders-import-reason" in selected.get_attribute("aria-describedby")
    assert selected.get_attribute("title") is None
    height = reason.bounding_box()["height"]
    before = boxes(page)
    page.get_by_role(
        "checkbox", name="Select Jones, Ann (ann.jones@example.org)"
    ).check()
    eventually(
        page, "!document.querySelector('#leaders-table [data-bulk-action]').disabled"
    )
    # The shared line (table-selection.html) only hides its text.
    assert not reason.is_visible()
    assert reason.get_attribute("data-cleared") is not None
    assert abs(reason.bounding_box()["height"] - height) <= 1
    assert boxes(page) == before
    assert "leaders-import-reason" not in (
        selected.get_attribute("aria-describedby") or ""
    )
    visible(region(page).get_by_text("1 selected"))
    page.get_by_role(
        "checkbox", name="Select Jones, Ann (ann.jones@example.org)"
    ).uncheck()
    eventually(
        page, "document.querySelector('#leaders-table [data-bulk-action]').disabled"
    )
    assert reason.inner_text() == "Select at least one leader to use Import selected."
    assert boxes(page) == before


def test_nothing_to_import_says_why(page, component_origin):
    """With no rows both buttons are unavailable, the reason shown."""
    page.goto(component_origin + SINGLE + LEADERS_TAB)
    assert page.get_by_role("button", name="Import selected").is_disabled()
    everyone = page.get_by_role("button", name="Import all")
    assert everyone.is_disabled()
    assert everyone.get_attribute("aria-describedby") == "leaders-import-reason"
    eventually(
        page,
        f"document.querySelector('{REASON}').textContent.includes('Nothing to import')",
    )
    # Visible text, also named by Import selected, which the script disabled.
    assert page.locator(REASON).is_visible()
    assert "leaders-import-reason" in (
        page.get_by_role("button", name="Import selected").get_attribute(
            "aria-describedby"
        )
        or ""
    )
    visible(
        page.get_by_text(
            "No ParishSoft Ministry leader is waiting for a user, so there is nothing"
        )
    )


def test_import_selected_posts_only_the_ticked_addresses(page, component_origin):
    """The form posts its scope and ticked addresses; the review answers."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST + LEADERS_TAB)
    page.get_by_role(
        "checkbox", name="Select Smith, Bob (bob.smith@example.org)"
    ).check()
    with page.expect_request(lambda request: request.method == "POST") as sent:
        page.get_by_role("button", name="Import selected").click()
    fields = parse_qs(sent.value.post_data or "")
    assert fields["scope"] == ["selected"]
    assert fields["email"] == ["bob.smith@example.org"]
    assert set(fields) == {"csrfmiddlewaretoken", "scope", "email"}
    dialog = page.get_by_role("dialog", name="Import 2 Ministry leaders?")
    visible(dialog)
    visible(dialog.get_by_role("heading", name="2 new users"))
    visible(dialog.get_by_role("heading", name="Skipped"))
    visible(dialog.get_by_role("button", name="Apply"))
    # The review shows each new user's Member DUID in its own column right
    # after the Member (Administrator, 2026-10-12, #932).
    added = dialog.locator("table.leaders-table").first
    assert added.locator("thead th").all_inner_texts() == [
        "Member",
        "Member DUID",
        "Email",
        "Role",
    ]
    assert added.locator("tbody td.numeric").all_inner_texts() == [
        str(row["member_duid"]) for row in LEADERS[:2]
    ]


def test_header_checkbox_selects_every_leader(page, component_origin):
    """The shared Select all: every row ticked, the count after the buttons."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST + LEADERS_TAB)
    before = boxes(page)
    region(page).get_by_role(
        "checkbox", name="Select every leader on this page"
    ).check()
    visible(region(page).get_by_text(f"{len(LEADERS)} selected"))
    assert page.get_by_role("button", name="Import selected").is_enabled()
    assert boxes(page) == before


def test_importing_every_ticked_leader_is_a_confirmation(
    page, component_origin, axe_source
):
    """Nobody skipped or left over (#1356): the dialog asks "Import 1
    Ministry leader?" with one sentence, its description, and lists none of
    the ticked rows; a full review after it has its own question (#2419)
    and no description."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST_CONFIRM + LEADERS_TAB)
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.get_by_role(
        "checkbox", name="Select Smith, Bob (bob.smith@example.org)"
    ).check()
    page.get_by_role("button", name="Import selected").click()
    dialog = page.get_by_role("dialog", name="Import 1 Ministry leader?")
    visible(dialog)
    assert page.evaluate("document.activeElement.id") == "leader-review-title"
    assert dialog.get_attribute("aria-describedby") == "leader-import-summary"
    summary = dialog.locator("#leader-import-summary")
    assert summary.inner_text() == (
        "This adds the chosen leader as a user with the role Ministry leader."
    )
    assert dialog.locator("table").count() == 0
    assert LEADERS[0]["email"] not in dialog.inner_text()
    visible(dialog.get_by_role("button", name="Apply"))
    assert axe_violations(page, axe_source) == []
    dialog.get_by_role("button", name="Cancel").click()
    hidden(dialog)
    # The same form answered with the full review (a skipped row).
    page.evaluate(
        f"document.getElementById('leader-import').setAttribute('action', '{IMPORT}')"
    )
    page.get_by_role("button", name="Import all").click()
    full = page.get_by_role("dialog", name="Import 2 Ministry leaders?")
    visible(full)
    visible(full.get_by_role("heading", name="Skipped"))
    assert full.get_attribute("aria-describedby") is None
    assert not failures
