"""An empty worklist's exports are unavailable, with a reason, and follow it (#3427).

On Additional information's worklist, served by ``information_components``:
an empty list draws Export XLSX, CSV and PDF unavailable (UI-R-013), each
reachable by keyboard and described by "Nothing to export yet." for a
screen reader, and activating one sends nothing. An in-place Apply that
brings rows makes them available, and one that empties the list again makes
them unavailable, with no reload; the empty table's own row is what the
in-place answer announces, since the count line no longer says "No rows"
(UI-R-031). The history box follows the buttons, unavailable with the same
reason (UI-R-014) and keeping its tick, and a quiet in-place answer that
redraws the buttons leaves focus on the one that had it.
"""

import pytest
from django.urls import reverse

from .information_components import PATH
from .keyboard import tab_to_next, tab_to_previous
from .test_table_sorting import MARK, MARKED, fulfil_post_with
from .waits import available, focused, greyed, has_attribute, has_text, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

REASON = "Nothing to export yet."
EXPORTS = ("Export XLSX", "Export CSV", "Export PDF")
HISTORY = "Include complete Staff workflow history"
# A quiet in-place re-read of this page, as the portal's own hidden
# follow-up links make: it redraws every synced node without the reader
# acting, so it must leave focus where it is.
QUIET_READ = """() => {
  const link = document.createElement("a");
  link.hidden = true;
  link.setAttribute("data-in-place", "");
  link.setAttribute("data-in-place-quiet", "");
  link.href = window.location.pathname + "#table";
  document.body.append(link);
  link.click();
}"""


def export_buttons(page):
    """The export row's three buttons, in order."""
    row = page.get_by_role("group", name="Export complete results")
    return [row.get_by_role("button", name=name, exact=True) for name in EXPORTS]


def assert_unavailable(page):
    """Every export button is unavailable and described by the reason."""
    from playwright.sync_api import expect

    visible(page.locator("#information-export-empty"))
    has_text(page.locator("#information-export-empty"), REASON)
    for button in export_buttons(page):
        has_attribute(button, "aria-disabled", "true")
        expect(button).to_have_attribute("type", "button")
        expect(button).to_have_accessible_description(REASON)
    history = page.get_by_label(HISTORY)
    greyed(history)
    expect(history).to_have_accessible_description(REASON)


def assert_available(page):
    """Every export button posts its format again, and no reason shows."""
    from playwright.sync_api import expect

    expect(page.locator("#information-export-empty")).to_be_hidden()
    for button in export_buttons(page):
        expect(button).to_have_attribute("type", "submit")
        expect(button).not_to_have_attribute("aria-disabled", "true")
        expect(button).to_have_accessible_description("")
    history = page.get_by_label(HISTORY)
    available(history)
    expect(history).to_have_accessible_description("")


def test_exports_follow_the_list_in_place(page, component_origin):
    """Unavailable but reachable while empty; available once an in-place
    Apply brings rows; unavailable again once one empties the list. A
    quiet answer that redraws them leaves focus on the one that had it."""
    from playwright.sync_api import expect

    exported = []
    export_path = reverse("admin:information_export")
    page.route(
        f"**{export_path}",
        lambda route: (exported.append(route.request.method), route.abort()),
    )
    page.goto(component_origin + "/information-none")
    page.evaluate(MARK)
    # Said once: the table's row says why, the count line says nothing.
    visible(page.get_by_text("Nothing to review yet."))
    assert page.get_by_text("No rows", exact=True).count() == 0
    assert_unavailable(page)
    # Keyboard: Shift+Tab from Export CSV reaches Export XLSX (the history
    # box before it is unavailable now), which keeps focus; Enter and Space
    # on it send nothing.
    first, second = export_buttons(page)[:2]
    second.focus()
    tab_to_previous(page)
    focused(first)
    page.keyboard.press("Enter")
    page.keyboard.press("Space")
    focused(first)
    # A quiet answer redraws the buttons (the old row, marked, goes): Export
    # XLSX keeps focus.
    page.evaluate(
        "() => document.getElementById('information-export-buttons')"
        ".dataset.old = 'yes'"
    )
    page.evaluate(QUIET_READ)
    expect(page.locator("#information-export-buttons[data-old]")).to_have_count(0)
    focused(first)

    # Rows arrive in place: an Apply answered with the full list.
    answers = iter(["/information-all", "/information-none"])
    fulfil_post_with(page, f"**{PATH}", component_origin, lambda request: next(answers))
    page.get_by_role("button", name="Apply filters").click()
    visible(page.locator("#table tbody").get_by_text("Family 00"))
    assert_available(page)
    # The history box is reachable again by Tab, and its tick is kept by
    # every answer, even one that makes it unavailable for a while.
    page.get_by_label(HISTORY).check()
    tab_to_next(page)
    focused(export_buttons(page)[0])

    # The list empties in place again: the exports follow it, and the
    # in-place answer announces the empty table's own words.
    page.get_by_role("button", name="Apply filters").click()
    visible(page.get_by_role("cell", name="Nothing to review yet."))
    assert_unavailable(page)
    has_text(
        page.get_by_role("status").filter(has_text="Nothing to review yet"),
        "Nothing to review yet. Items are listed here as Families' answers "
        "report them.",
    )
    expect(page.get_by_label(HISTORY)).to_be_checked()
    assert page.evaluate(MARKED) == "kept"
    # Neither unavailable activation, nor anything since, posted an export.
    assert exported == []
