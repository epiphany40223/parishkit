"""Census changes on the review worklist decides in place (#1683).

In Chromium and WebKit. The real page is served by ``census_components``;
each POST is answered with the fixture page after it. A mark outside every
region shows the page never reloaded. The shared worklist's general
behaviour (selected icons, bulk gates, the reopen note) is tested on its
own fixture page (``test_review_worklist``); these tests check what Census
changes adds: its filters and sorts, By hand rows reviewed like the rest,
Entered by hand, Entered incorrectly's two fixes, the address editor and
a refusal at its fields, and a New Member's ParishSoft Member DUID (#1749)
and its correction (#1773).
"""

import json
import re

import pytest

from parishkit.stewardship.reports.census_worklist import (
    ACCEPT_FAMILYS,
    ACCEPTS_REVIEWED,
    BULK_ACCEPTS_REVIEWED,
)
from parishkit.stewardship.web.review_worklist import BULK_BODY

from .census_components import (
    ACCEPTED,
    ACCEPTED_BY_HAND,
    ACCEPTED_BY_HAND_NOTICE,
    ACCEPTED_NOTICE,
    BULK_NOTICE,
    BULKED,
    EDIT_UNDONE,
    EDITED,
    EDITED_NOTICE,
    EDITED_PHONE,
    EDITED_PHONE_NOTICE,
    ENTERED,
    ENTERED_NOTICE,
    INCORRECT,
    LONGEST,
    MEMBER_CORRECTED,
    MEMBER_CORRECTED_NOTICE,
    MEMBER_ENTERED,
    MEMBER_ENTERED_NO_DUID,
    MEMBER_ENTERED_NOTICE,
    NEW_MEMBER,
    PATH,
    REENTERED,
    REENTERED_NOTICE,
    RETURNED,
    RETURNED_NOTICE,
    STALE,
    STALE_NOTICE,
    TESTING,
    UNDONE,
    UNDONE_NOTICE,
    WRONG,
)
from .test_bulk_bar import assert_accessible
from .test_table_sorting import MARK, MARKED, fulfil_post_with, sort_heading
from .waits import (
    available,
    greyed,
    has_attribute,
    has_count,
    has_text,
    hidden,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

# The row editor's own body, which the Edit icon must not replace (R40c F1).
BODY = (
    "Record this value as the reviewer's value. The item is Accepted (edited), "
    "and the Family's answer stays beside it. The Family will see this value "
    "the next time it signs in."
)


def name(index):
    """How the page names row ``index``'s change (its Who is the Member)."""
    if index == 2:
        return "Home address for Family 02 (Family DUID 1002)"
    return f"Mobile phone for Member {index:02d} (Family DUID {1000 + index})"


def row(page, index):
    """Row ``index`` of the table."""
    return page.locator(f"#census-row-{index}")


# The row action each test names an icon by; "Send" is the row's undo, its
# pressed icon (#2131), whose name says what choosing it does.
ACTIONS = {
    "Accept": '[data-row-action="accept"]',
    "Edit": '[data-row-action="edit"]',
    "Ignore": '[data-row-action="ignore"]',
    "Mark": '[data-row-action="entered_by_hand"]',
    "Send": "[data-row-undo]",
}


def icon(page, index, label):
    """Row ``index``'s ``label`` icon (Accept, Edit, Ignore, Mark or Send)."""
    return row(page, index).locator(f"button{ACTIONS[label]}").first


def posts(page, origin, answer):
    """Answer every POST to the page with the fixture ``answer``; the bodies."""
    sent = []

    def choose(request):
        """Keep the body and answer with the fixture page."""
        sent.append(request.post_data)
        return answer(request.post_data) if callable(answer) else answer

    fulfil_post_with(page, "**" + PATH, origin, choose)
    return sent


def test_filters_page_and_sort_in_place(page, component_origin):
    """The filters are open above the table, Stage first; Next and a heading
    page and sort in place, with the filters in the POST body only, and the
    download sits below the table."""
    page.goto(component_origin + "/census-changes")
    page.evaluate(MARK)
    filters = page.locator("#table-filters")
    assert filters.locator("xpath=ancestor::details").count() == 0
    assert filters.locator("label").first.inner_text() == "Stage"
    export = page.locator("#table-export").bounding_box()
    assert export["y"] > page.locator(".table-scroll").bounding_box()["y"]
    sent = posts(
        page,
        component_origin,
        lambda body: (
            "/census-changes-page-2" if "page=2" in body else "/census-changes-who"
        ),
    )
    page.locator("#table").get_by_role("button", name="Next").first.click()
    # The row header's first line is the name; its Family DUID follows on
    # the line under it (#2124).
    has_text(page.locator("#table tbody th").first, re.compile(r"^Family 25(?!\d)"))
    assert "page=2" in sent[-1] and "stage=all" in sent[-1]
    page.locator("#table").get_by_role("button", name="Who (sort ascending)").click()
    has_attribute(sort_heading(page, "who"), "aria-sort", "descending")
    assert page.evaluate(MARKED) == "kept"
    assert "stage" not in page.url and page.url.endswith("/census-changes")


def test_staff_accept_an_automatic_change_in_place(page, component_origin):
    """Accept asks in the shared dialog, posts the row's decision with the
    page's filters, and the redrawn row shows Accept pressed, its undo
    (#2131), with the notice announced."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts(page, component_origin, ACCEPTED)
    icon(page, 0, "Accept").click()
    dialog = page.locator("#census-decide-dialog")
    has_text(dialog.locator("h2"), f"Accept {name(0)}?")
    dialog.get_by_role("button", name="Record").click()
    has_text(page.locator("#census-notice"), ACCEPTED_NOTICE)
    hidden(dialog)
    assert icon(page, 0, "Accept").get_attribute("aria-pressed") == "true"
    has_text(row(page, 0).locator(".stage-chip .status-word"), "Ready to update")
    body = sent[-1]
    assert "decide=accept" in body and "item=0" in body and "version=1" in body
    assert "stage=all" in body and "route=any" in body
    assert page.evaluate(MARKED) == "kept"


def test_entered_by_hand_follows_an_accept(page, component_origin):
    """A To review By hand row offers Accept, Edit and Ignore, its Entered by
    hand unavailable (#1890, decision 2 reversed; drawn, #2131); once
    accepted, in place, it offers Entered by hand, whose dialog says to
    check ParishSoft first and that choosing it again undoes the mark, and
    the redrawn row is Entered by hand with its mark pressed and Back to
    review its box's one kind (#1840)."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts(page, component_origin, ACCEPTED_BY_HAND)
    assert [name for name, _ in actions(page, 1)] == [
        "accept",
        "edit",
        "ignore",
        "entered_by_hand",
    ]
    assert icon(page, 1, "Mark").get_attribute("aria-disabled") == "true"
    icon(page, 1, "Accept").click()
    page.locator("#census-decide-dialog").get_by_role("button", name="Record").click()
    has_text(page.locator("#census-notice"), ACCEPTED_BY_HAND_NOTICE)
    assert "decide=accept" in sent[-1] and "item=1" in sent[-1]
    assert actions(page, 1) == [
        ("accept", "true"),
        ("edit", None),
        ("ignore", "false"),
        ("entered_by_hand", "false"),
    ]
    sent = posts(page, component_origin, ENTERED)
    icon(page, 1, "Mark").click()
    dialog = page.locator("#census-decide-dialog")
    has_text(dialog.locator("h2"), f"Mark {name(1)} entered by hand?")
    has_text(
        dialog.locator("[data-confirm-body]"),
        "Record that you typed this into ParishSoft. Check ParishSoft first; "
        "choose Entered again to undo the mark.",
    )
    dialog.get_by_role("button", name="Record").click()
    has_text(page.locator("#census-notice"), ENTERED_NOTICE)
    assert "decide=entered_by_hand" in sent[-1]
    has_text(row(page, 1).locator(".stage-chip .status-word"), "Entered by hand")
    box = row(page, 1).locator("input[data-select-row]")
    assert box.get_attribute("data-confirm-kind") == "back_to_review"
    assert page.evaluate(MARKED) == "kept"


def test_back_to_review_undoes_entered_by_hand_with_a_note(page, component_origin):
    """An Entered by hand row offers Back to review (#1840), its pressed mark
    chosen again (#2131): its dialog says
    the mark is undone and where the change goes, the note is required
    before Record is available, and the redrawn row is To enter by hand,
    Accepted, in place."""
    page.goto(component_origin + ENTERED)
    page.evaluate(MARK)
    sent = posts(page, component_origin, UNDONE)
    # The mark is the undo, so it carries no Back to review beside it.
    assert actions(page, 1) == [
        ("accept", "true"),
        ("ignore", "false"),
        ("entered_by_hand", "true"),
    ]
    assert icon(page, 1, "Send").get_attribute("data-row-action") == ("entered_by_hand")
    icon(page, 1, "Send").click()
    dialog = page.locator("#census-decide-dialog")
    has_text(dialog.locator("h2"), f"Send {name(1)} back to To enter by hand?")
    has_text(
        dialog.locator("[data-confirm-body]"),
        "Entered by hand is undone: the item goes back to To enter by hand, "
        "with its decision kept. Say why.",
    )
    record = dialog.get_by_role("button", name="Record")
    assert record.get_attribute("aria-disabled") == "true" or record.is_disabled()
    has_text(dialog.locator("[data-complete-hint]"), "Say why this item goes back.")
    dialog.get_by_label("Note (required)").fill("Typed the wrong number")
    available(record)
    record.click()
    has_text(page.locator("#census-notice"), UNDONE_NOTICE)
    hidden(dialog)
    assert "decide=back_to_review" in sent[-1] and "item=1" in sent[-1]
    assert "note=Typed+the+wrong+number" in sent[-1]
    has_text(row(page, 1).locator(".stage-chip .status-word"), "To enter by hand")
    assert page.evaluate(MARKED) == "kept"


def test_bulk_accept_covers_automatic_and_by_hand_rows(page, component_origin):
    """Every To review row has a box, By hand ones too, so one bulk Accept
    covers both kinds; the dialog counts them."""
    page.goto(component_origin + PATH)
    sent = posts(page, component_origin, BULKED)
    page.get_by_label(f"Select {name(0)}").check()
    page.get_by_label(f"Select {name(1)}").check()
    accept = page.locator(".bulk-bar").get_by_role("button", name="Accept", exact=True)
    available(accept)
    accept.click()
    dialog = page.locator("#census-bulk-dialog")
    has_text(dialog.locator("h2"), "Accept 2 changes?")
    dialog.get_by_role("button", name="Record").click()
    has_text(page.locator("#census-notice"), BULK_NOTICE)
    assert "bulk=accept" in sent[-1] and "item=0%3A1" in sent[-1]
    assert "item=1%3A1" in sent[-1]


def test_accept_says_when_it_takes_the_reviewers_value(page, component_origin):
    """A change whose Edit was undone still holds the Reviewer's value: its
    Accept says so, and so does the bulk Accept while it is ticked, alone or
    with others. Any other change's Accept says nothing of it (#4374)."""
    page.goto(component_origin + EDIT_UNDONE)
    decide = "Record this decision. Choose the same button again to undo it."
    dialog = page.locator("#census-decide-dialog")
    body = dialog.locator("[data-confirm-body]")
    for index, words in (
        (0, f"{decide} {ACCEPTS_REVIEWED} {ACCEPT_FAMILYS}"),
        (1, decide),
    ):
        icon(page, index, "Accept").click()
        has_text(body, words)
        dialog.get_by_role("button", name="Cancel").click()
        hidden(dialog)
    bulk = page.locator("#census-bulk-dialog")
    body = bulk.locator("[data-confirm-body]")
    bar = page.locator(".bulk-bar")
    accept = bar.get_by_role("button", name="Accept", exact=True)
    ignore = bar.get_by_role("button", name="Ignore", exact=True)
    held, other = (page.get_by_label(f"Select {name(index)}") for index in (0, 1))
    both = f"{BULK_BODY} {BULK_ACCEPTS_REVIEWED}"
    held.check()
    for button, words in ((accept, both), (ignore, BULK_BODY)):
        available(button)
        button.click()
        has_text(body, words)
        bulk.get_by_role("button", name="Cancel").click()
        hidden(bulk)
    other.check()
    accept.click()
    has_text(body, both)
    bulk.get_by_role("button", name="Cancel").click()
    hidden(bulk)
    held.uncheck()
    accept.click()
    has_text(body, BULK_BODY)


def test_a_stale_decision_is_announced_as_such(page, component_origin):
    """A row someone else changed first answers with the current page and a
    notice naming the row; that notice is announced."""
    page.goto(component_origin + PATH)
    posts(page, component_origin, STALE)
    icon(page, 0, "Ignore").click()
    page.locator("#census-decide-dialog").get_by_role("button", name="Record").click()
    has_text(page.locator("#census-notice"), STALE_NOTICE)
    has_text(
        page.get_by_role("status").filter(
            has_text="not recorded, changed by someone else"
        ),
        STALE_NOTICE,
    )


def test_an_address_is_edited_part_by_part(page, component_origin):
    """A Family address's Edit holds its parts, starting from the Family's
    answer; a refusal is shown in the dialog at the refused part, and the
    accepted edit answers with the page redrawn."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    refusal = {
        "errors": [
            {
                "code": "invalid",
                "field_id": "value_postal_code",
                "message": "Check this value.",
            }
        ],
        "refusal": {
            "message": "Enter a ZIP code like 40202 or 40202-1234.",
            "fix": "Correct the value, then save it again.",
            "link": None,
        },
    }
    sent = []

    def answer(route):
        """Refuse the first save at its ZIP code; answer the next with the page."""
        if route.request.method != "POST":
            route.continue_()
            return
        sent.append(route.request.post_data)
        if len(sent) == 1:
            route.fulfill(
                status=400, content_type="application/json", body=json.dumps(refusal)
            )
            return
        route.fulfill(response=route.fetch(url=component_origin + EDITED, method="GET"))

    page.route("**" + PATH, answer)
    icon(page, 2, "Edit").click()
    editor = page.locator("#census-edit-dialog-2")
    has_text(editor.locator("[data-confirm-body]"), BODY)
    street = editor.get_by_label("Street", exact=True)
    assert street.input_value() == "9 Census Way"
    assert editor.get_by_label("Country").input_value() == "US"
    zip_code = editor.get_by_label("ZIP code")
    zip_code.fill("402")
    editor.get_by_role("button", name="Save").click()
    has_text(
        editor.locator(".errorlist"),
        "Enter a ZIP code like 40202 or 40202-1234. "
        "Correct the value, then save it again.",
    )
    assert zip_code.get_attribute("aria-invalid") == "true"
    assert "value_postal_code=402" in sent[0] and "decide=edit" in sent[0]
    zip_code.fill("40224")
    save = editor.get_by_role("button", name="Save")
    available(save)
    save.click()
    has_text(page.locator("#census-notice"), EDITED_NOTICE)
    assert page.evaluate(MARKED) == "kept"


def box(locator):
    """The vertical place and height of ``locator`` on the page."""
    found = locator.bounding_box()
    return round(found["y"]), round(found["height"])


def test_an_address_edit_asks_for_country_first(page, component_origin):
    """The address editor asks for Country first, as the Family form does
    (#1785): for the United States a State drop-down of named choices and a
    ZIP code; for another country free text and a Postal code, swapped in
    the same place, each State control keeping its value meanwhile. Only
    the shown State is sent."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    sent = posts(page, component_origin, EDITED)
    icon(page, 2, "Edit").click()
    editor = page.locator("#census-edit-dialog-2")
    country = editor.get_by_label("Country")
    labels = editor.locator("label:visible").all_inner_texts()
    assert labels[:6] == [
        "Country",
        "Street",
        "Street, second line (optional)",
        "City",
        "State",
        "ZIP code",
    ]
    assert editor.get_by_role("textbox", name="ZIP code", exact=True).count() == 1
    state = editor.get_by_label("State", exact=True)
    assert state.evaluate("(node) => node.tagName") == "SELECT"
    assert state.input_value() == "KY"
    assert state.evaluate("(node) => node.selectedOptions[0].text") == "Kentucky (KY)"
    postal = editor.locator('[name="value_postal_code"]')
    before = (box(state), box(postal))
    country.select_option("CA")
    region = editor.get_by_label("State, province or region")
    visible(region)
    hidden(state)
    assert region.input_value() == ""
    # The postal code's accessible name is its shown wording only.
    named = editor.get_by_role("textbox", name="Postal code", exact=True)
    assert named.input_value() == "40223"
    assert editor.get_by_role("textbox", name="ZIP code", exact=True).count() == 0
    # The swap moves nothing: the State control and the postal code below
    # it keep their places.
    assert (box(region), box(postal)) == before
    region.fill("ON")
    country.select_option("US")
    visible(state)
    assert state.input_value() == "KY"
    country.select_option("CA")
    assert region.input_value() == "ON"
    save = editor.get_by_role("button", name="Save")
    available(save)
    save.click()
    has_text(page.locator("#census-notice"), EDITED_NOTICE)
    assert sent[-1].count("value_region=") == 1
    assert "value_region=ON" in sent[-1] and "value_country=CA" in sent[-1]
    assert page.evaluate(MARKED) == "kept"


def test_a_refused_state_is_marked_where_it_is_shown(page, component_origin):
    """A refusal naming State (both State controls share its name) marks
    the drop-down shown, never the hidden free text (#1785)."""
    page.goto(component_origin + PATH)
    refusal = {
        "errors": [
            {"code": "invalid", "field_id": "value_region", "message": "Check."}
        ],
        "refusal": {
            "message": "Choose a state from the list.",
            "fix": "Correct the value, then save it again.",
            "link": None,
        },
    }
    page.route(
        "**" + PATH,
        lambda route: (
            route.continue_()
            if route.request.method != "POST"
            else route.fulfill(
                status=400, content_type="application/json", body=json.dumps(refusal)
            )
        ),
    )
    icon(page, 2, "Edit").click()
    editor = page.locator("#census-edit-dialog-2")
    state = editor.get_by_label("State", exact=True)
    state.select_option("IN")
    editor.get_by_role("button", name="Save").click()
    has_text(
        editor.locator(".errorlist"),
        "Choose a state from the list. Correct the value, then save it again.",
    )
    assert state.get_attribute("aria-invalid") == "true"
    assert (
        editor.locator('[name="value_region"]:not(select)').get_attribute(
            "aria-invalid"
        )
        is None
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_the_page_fits_and_has_no_wcag_violation(
    page, component_origin, axe_source, width
):
    """The census worklist, filters and download pane included, keeps the
    phone width without a page scroll and has no WCAG violation; so does an
    open address editor."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # A Member who left the Family (#1738): the shared badge beside the name.
    badge = page.locator('[data-source-status="moved"]')
    has_text(badge, "Not in ParishSoft")
    assert "Member 01" in badge.locator("xpath=..").inner_text()
    assert_accessible(page, axe_source)
    icon(page, 2, "Edit").click()
    visible(page.locator("#census-edit-dialog-2"))
    assert_accessible(page, axe_source)


def actions(page, index):
    """Row ``index``'s icons: (action, pressed) in drawing order."""
    return [
        (node.get_attribute("data-row-action"), node.get_attribute("aria-pressed"))
        for node in row(page, index).locator(".table-actions button").all()
    ]


def test_entered_by_hand_again_on_an_entered_incorrectly_row(page, component_origin):
    """An Entered incorrectly row shows ParishSoft's value and offers its two
    fixes beside the Accept in force (#1737): the mark is worded "again", its
    dialog says the next refresh checks it, and the redrawn row is Entered by
    hand, in place."""
    page.goto(component_origin + INCORRECT)
    page.evaluate(MARK)
    sent = posts(page, component_origin, REENTERED)
    has_text(row(page, 3).locator(".stage-chip"), "Entered incorrectly")
    visible(row(page, 3).get_by_text(WRONG, exact=True))
    assert actions(page, 3) == [
        ("accept", "true"),
        ("ignore", "false"),
        ("entered_by_hand", "false"),
    ]
    # Both fixes are bulk kinds of its box.
    assert (
        row(page, 3)
        .locator("input[data-select-row]")
        .get_attribute("data-confirm-kind")
        == "back_to_review entered_by_hand"
    )
    icon(page, 3, "Mark").click()
    dialog = page.locator("#census-decide-dialog")
    has_text(dialog.locator("h2"), f"Mark {name(3)} entered by hand again?")
    has_text(
        dialog.locator("[data-confirm-body]"),
        "Record that you corrected this in ParishSoft. Check ParishSoft first: "
        "the next refresh checks it again.",
    )
    available(dialog.get_by_role("button", name="Record"))
    dialog.get_by_role("button", name="Record").click()
    has_text(page.locator("#census-notice"), REENTERED_NOTICE)
    hidden(dialog)
    assert "decide=entered_by_hand" in sent[-1] and "item=3" in sent[-1]
    assert "version=2" in sent[-1]
    has_text(row(page, 3).locator(".stage-chip .status-word"), "Entered by hand")
    assert page.evaluate(MARKED) == "kept"


def test_back_to_review_on_an_entered_incorrectly_row(page, component_origin):
    """Back to review on an Entered incorrectly row (its pressed Accept,
    #2131) undoes the mark (#1840):
    its dialog says the change goes back to To enter by hand with its
    decision kept, the note is required, and the redrawn row is To enter by
    hand, in place."""
    page.goto(component_origin + INCORRECT)
    page.evaluate(MARK)
    sent = posts(page, component_origin, RETURNED)
    icon(page, 3, "Send").click()
    dialog = page.locator("#census-decide-dialog")
    has_text(dialog.locator("h2"), f"Send {name(3)} back to To enter by hand?")
    has_text(
        dialog.locator("[data-confirm-body]"),
        "Entered incorrectly is undone: the item goes back to To enter by hand, "
        "with its decision kept. Say why.",
    )
    record = dialog.get_by_role("button", name="Record")
    assert record.get_attribute("aria-disabled") == "true" or record.is_disabled()
    dialog.get_by_label("Note (required)").fill("Wrong value")
    available(record)
    record.click()
    has_text(page.locator("#census-notice"), RETURNED_NOTICE)
    hidden(dialog)
    assert "decide=back_to_review" in sent[-1] and "item=3" in sent[-1]
    has_text(row(page, 3).locator(".stage-chip .status-word"), "To enter by hand")
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("width", [390, 1280])
def test_apply_follows_the_last_filter_with_no_line_between(
    page, component_origin, width
):
    """Census changes has no submitted-date filter (#1888): no date input,
    zone field or zone note. Apply filters with Clear filters follow the
    last filter, Kind of change: beside it on its row, or (when the four
    fields fill the row, as at 1280 px) on the next one, with no line
    between (R38 findings 8 and 9); the step chosen is the shared rule's,
    test_filter_actions_place. The page never scrolls sideways."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    form = page.locator("#table-filters")
    assert form.locator("[data-browser-zone-note]").count() == 0
    assert form.locator("input[type=date], [name=zone]").count() == 0
    last = form.locator("#census-kind").locator("xpath=..").bounding_box()
    actions = form.locator(".filter-actions").bounding_box()
    beside = actions["x"] >= last["x"] + last["width"] and (
        abs((actions["y"] + actions["height"]) - (last["y"] + last["height"])) <= 2
    )
    assert beside or last["y"] + last["height"] <= actions["y"]
    # Nothing sits between the last filter's row and the pair.
    assert actions["y"] - (last["y"] + last["height"]) <= 16
    assert page.evaluate("document.documentElement.scrollWidth") <= width


def test_an_edited_value_shows_as_the_reviewers_value(page, component_origin):
    """Edit's Save waits until the value changes (saving the Family's answer
    would record a plain Accept), and the answer shows the edited value in
    Reviewer's value, not only in Last decision (R38 finding 4)."""
    page.goto(component_origin + PATH)
    sent = posts(page, component_origin, EDITED_PHONE)
    icon(page, 0, "Edit").click()
    editor = page.locator("#census-edit-dialog-0")
    save = editor.get_by_role("button", name="Save")
    assert save.is_disabled()
    has_text(
        editor.locator("[data-complete-hint]"),
        "Change the value to save it; Accept keeps it as it is.",
    )
    editor.get_by_label("Reviewer's value").fill("555-9999")
    available(save)
    save.click()
    has_text(page.locator("#census-notice"), EDITED_PHONE_NOTICE)
    assert "decide=edit" in sent[-1] and "value=555-9999" in sent[-1]
    # The Reviewer's value is a labelled line of the row's values cell
    # (#2124).
    reviewer = row(page, 0).locator(
        ".values-cell .stack-line", has_text="Reviewer's value"
    )
    assert "555-9999" in reviewer.inner_text()


def test_a_new_members_entered_by_hand_asks_for_its_member_id(
    page, component_origin, axe_source
):
    """A New Member's Entered by hand opens its own dialog with an optional
    ParishSoft Member DUID (#1749); a refused ID is shown at the field, and
    the recorded mark answers with the row Entered by hand, naming the ID,
    in place, its ID correction added without widening the Actions column
    (#2768). A refresh Conflict row says why under its stage."""
    page.goto(component_origin + NEW_MEMBER)
    page.evaluate(MARK)
    actions = page.locator(".review-table thead th").last
    width = actions.evaluate("node => node.getBoundingClientRect().width")
    has_text(
        row(page, 5).locator(".help"),
        "ParishSoft no longer holds the update.",
    )
    refusal = {
        "errors": [{"code": "invalid", "field_id": "value_member", "message": "x"}],
        "refusal": {
            "message": "Enter the ParishSoft Member DUID as a whole number.",
            "fix": "Correct the Member DUID, or leave it blank, then record it again.",
            "link": None,
        },
    }
    sent = []

    def answer(route):
        """Refuse the first mark at its Member DUID; answer the next with the
        page after it."""
        if route.request.method != "POST":
            route.continue_()
            return
        sent.append(route.request.post_data)
        if len(sent) == 1:
            route.fulfill(
                status=400, content_type="application/json", body=json.dumps(refusal)
            )
            return
        route.fulfill(
            response=route.fetch(url=component_origin + MEMBER_ENTERED, method="GET")
        )

    page.route("**" + PATH, answer)
    row(page, 4).locator('[data-row-action="entered_by_hand"]').click()
    dialog = page.locator("#census-entered-dialog-4")
    visible(dialog)
    has_text(
        dialog.locator("h2"),
        "Mark New Member for New Member: Newly Sample (Family DUID 1004) "
        "entered by hand?",
    )
    has_text(
        dialog.locator("[data-confirm-body]"),
        "Record that you typed this into ParishSoft. Check ParishSoft first; "
        "choose Entered again to undo the mark.",
    )
    member_id = dialog.get_by_label("ParishSoft Member DUID (optional)")
    assert member_id.input_value() == ""
    assert_accessible(page, axe_source)
    member_id.fill("seven")
    dialog.get_by_role("button", name="Record").click()
    has_text(
        dialog.locator(".errorlist"),
        "Enter the ParishSoft Member DUID as a whole number. Correct the Member DUID, "
        "or leave it blank, then record it again.",
    )
    assert member_id.get_attribute("aria-invalid") == "true"
    assert "value_member=seven" in sent[0] and "decide=entered_by_hand" in sent[0]
    member_id.fill("7")
    record = dialog.get_by_role("button", name="Record")
    available(record)
    record.click()
    has_text(page.locator("#census-notice"), MEMBER_ENTERED_NOTICE)
    hidden(dialog)
    assert "value_member=7" in sent[-1] and "item=4" in sent[-1]
    has_text(row(page, 4).locator(".stage-chip .status-word"), "Entered by hand")
    has_text(row(page, 4).locator(".help"), "Accepted. ParishSoft Member DUID 7.")
    assert page.evaluate(MARKED) == "kept"
    words = row(page, 4).locator(".decision-word").all_inner_texts()
    assert words[-1] == "Fix DUID", words
    assert actions.evaluate("node => node.getBoundingClientRect().width") == width


# The Actions column's width, the table's narrowest width (min-content,
# measured by sizing it so for a moment), its box's, and row 4's words.
# With ``alone``, row 4 is the table's only row: no row with Edit over
# Entered then sets the width its own buttons must keep.
ACTIONS_COLUMN = """(alone) => {
  const table = document.querySelector('.review-table');
  const shown = document.querySelector('#census-row-4');
  if (alone) shown.parentNode.replaceChildren(shown);
  const width = table.tHead.rows[0].lastElementChild.getBoundingClientRect().width;
  const button = shown.querySelector('.decision-buttons > *');
  const height = button.getBoundingClientRect().height;
  table.style.width = 'min-content';
  const narrowest = table.getBoundingClientRect().width;
  table.style.width = '';
  return {width, height, narrowest, box: table.closest('.table-scroll').clientWidth,
          words: [...shown.querySelectorAll('.decision-word')].map(
            (word) => word.textContent)};
}"""


@pytest.mark.parametrize("width", [1366, 1280])
@pytest.mark.parametrize(
    "path,word", [(MEMBER_ENTERED, "Fix DUID"), (MEMBER_ENTERED_NO_DUID, "Add DUID")]
)
def test_the_member_id_correction_never_widens_the_actions_column(
    page, component_origin, path, word, width
):
    """A New Member's row keeps the room for Fix DUID and Add DUID (#3262),
    which are wider than its other words, before it is marked: gaining
    either leaves the Actions column its width (UI-R-011) and its buttons
    their height, and the table still fits its box. At 1366 px the buttons
    draw their icons and words, at 1280 px the words alone."""
    page.set_viewport_size({"width": width, "height": 900})
    for alone in (False, True):
        found = []
        for shown in (NEW_MEMBER, path):
            page.goto(component_origin + shown)
            page.evaluate("document.fonts.ready.then(() => true)")
            found.append(page.evaluate(ACTIONS_COLUMN, alone))
        before, after = found
        assert before["words"] == ["Accept", "Ignore", "Entered"], before
        assert after["words"] == [*before["words"], word], after
        assert abs(after["width"] - before["width"]) < 0.5, (alone, before, after)
        assert abs(after["height"] - before["height"]) < 0.5, (alone, before, after)
        assert after["narrowest"] <= after["box"], (alone, after)


def test_correcting_a_new_members_member_id(page, component_origin, axe_source):
    """An entered New Member keeps Entered by hand selected and offers
    Correct the ParishSoft Member DUID after it (#1773): its own dialog asks
    for the ID, required and filled in with the mark's; the same ID is
    refused at the field; a new one answers with the row naming it, in
    place, focus back on the selected mark."""
    page.goto(component_origin + MEMBER_ENTERED)
    page.evaluate(MARK)
    marks = row(page, 4).locator('[data-row-action="entered_by_hand"]')
    assert marks.count() == 2
    assert marks.nth(0).get_attribute("aria-pressed") == "true"
    label = (
        "Correct the ParishSoft Member DUID of New Member for New Member: "
        "Newly Sample (Family DUID 1004)"
    )
    correct = row(page, 4).get_by_role("button", name=label)
    assert correct.get_attribute("aria-pressed") is None
    refusal = {
        "errors": [{"code": "invalid", "field_id": "value_member", "message": "x"}],
        "refusal": {
            "message": "That is the ParishSoft Member DUID already recorded. "
            "Enter the corrected DUID.",
            "fix": "Correct the Member DUID, then record it again.",
            "link": None,
        },
    }
    sent = []

    def answer(route):
        """Refuse the first correction at its Member DUID; answer the next
        with the page after it."""
        if route.request.method != "POST":
            route.continue_()
            return
        sent.append(route.request.post_data)
        if len(sent) == 1:
            route.fulfill(
                status=400, content_type="application/json", body=json.dumps(refusal)
            )
            return
        route.fulfill(
            response=route.fetch(url=component_origin + MEMBER_CORRECTED, method="GET")
        )

    page.route("**" + PATH, answer)
    correct.click()
    dialog = page.locator("#census-entered-dialog-4")
    visible(dialog)
    has_text(dialog.locator("h2"), f"{label}?")
    has_text(
        dialog.locator("[data-confirm-body]"),
        "Record the DUID of the Member you added. Check the Member in ParishSoft "
        "first: the next refresh checks the entry again.",
    )
    member_id = dialog.get_by_label("ParishSoft Member DUID", exact=True)
    assert member_id.input_value() == "7"
    assert member_id.get_attribute("required") is not None
    assert_accessible(page, axe_source)
    record = dialog.get_by_role("button", name="Record")
    record.click()
    has_text(
        dialog.locator(".errorlist"),
        "That is the ParishSoft Member DUID already recorded. Enter the corrected "
        "DUID. Correct the Member DUID, then record it again.",
    )
    assert "value_member=7" in sent[0] and "decide=entered_by_hand" in sent[0]
    member_id.fill("9")
    record.click()
    has_text(page.locator("#census-notice"), MEMBER_CORRECTED_NOTICE)
    hidden(dialog)
    assert "value_member=9" in sent[-1] and "item=4" in sent[-1]
    has_text(row(page, 4).locator(".stage-chip .status-word"), "Entered by hand")
    has_text(row(page, 4).locator(".help"), "Accepted. ParishSoft Member DUID 9.")
    focused = page.evaluate(
        "() => [document.activeElement.dataset.rowAction,"
        " document.activeElement.getAttribute('aria-pressed')]"
    )
    assert focused == ["entered_by_hand", "true"]
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("choice", ["filter", "page"])
def test_a_choice_on_a_page_drawn_before_go_live_loads_the_page_again(
    page, component_origin, choice
):
    """#3151: once go-live ends the rehearsal, the server refuses an in-place
    read of a page drawn with its answers with 410 and a line of text
    (``drawn_answers.refusal``). Applying a filter or choosing a page then
    loads the page again with that choice, by the form's ordinary
    submission, rather than showing the bare line in place of the portal."""
    page.goto(component_origin + TESTING)
    page.evaluate(MARK)
    fresh = page.request.get(component_origin + "/census-changes").text()
    sent = []

    def answer(route):
        """Refuse the script's read; draw Production for a page load."""
        request = route.request
        if request.method != "POST":
            route.continue_()
            return
        fetched = request.headers.get("x-requested-with") == "fetch"
        sent.append((fetched, request.post_data))
        if fetched:
            route.fulfill(
                status=410,
                content_type="text/plain; charset=utf-8",
                headers={"X-ParishKit-Answers": "changed"},
                body="The answers shown on this page changed. Reload the page.\n",
            )
        else:
            route.fulfill(content_type="text/html; charset=utf-8", body=fresh)

    page.route("**" + PATH, answer)
    if choice == "filter":
        page.locator("#census-stage").select_option("ignored")
        page.get_by_role("button", name="Apply filters").click()
    else:
        page.locator("#table").get_by_role("button", name="Next").first.click()
    has_count(page.locator("[data-testing-answers]"), 0)
    visible(page.get_by_role("heading", level=1, name="Census changes"))
    assert page.evaluate(MARKED) is None
    assert "Reload the page" not in page.locator("body").inner_text()
    assert [fetched for fetched, _ in sent] == [True, False]
    wanted = "stage=ignored" if choice == "filter" else "page=2"
    assert wanted in sent[1][1]


def test_testing_changes_are_reviewed_under_the_notice(
    page, component_origin, axe_source
):
    """#3151: a Testing rehearsal's changes are listed under the shared
    notice at the top of the table region, with the row actions, boxes and
    bulk bar live ones have, and Update ParishSoft opens; the export is
    offered as in Production. The page is accessible and fits a 320 px
    phone."""
    page.goto(component_origin + TESTING)
    region = page.locator("[data-table-region]")
    notice = region.locator("p.notice.notice-warning[data-testing-answers]")
    visible(notice)
    assert "Nothing is written to ParishSoft." in notice.inner_text()
    assert "can't be reviewed" not in notice.inner_text()
    assert notice.bounding_box()["y"] < region.locator("table").bounding_box()["y"]
    assert region.locator("tbody tr").count() == 25
    assert page.locator("[data-row-action]").count() > 25
    assert page.locator("[data-select-row]").count() > 0
    page.locator('[data-row-action="accept"]').first.click()
    visible(page.locator("#census-decide-dialog"))
    page.keyboard.press("Escape")
    assert page.locator("#census-export-testing").count() == 0
    buttons = page.locator("#census-export-buttons button")
    assert buttons.count() == 3
    for button in buttons.all():
        assert button.is_enabled()
    update = page.get_by_role("link", name="Update ParishSoft")
    assert update.get_attribute("aria-disabled") is None
    assert update.get_attribute("href")
    assert_accessible(page, axe_source)
    page.set_viewport_size({"width": 320, "height": 640})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    box = notice.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 320


def test_a_pdf_the_server_would_refuse_is_not_offered(page, component_origin):
    """Past 1,000 changes Export PDF is unavailable from the start, with its
    reason (#4464); it is back, in place, once the filters leave fewer."""
    page.goto(component_origin + LONGEST)
    pdf = page.locator("#census-export-buttons button", has_text="PDF")
    reason = page.locator("#census-export-pdf-limit")
    greyed(pdf)
    assert pdf.get_attribute("aria-describedby") == "census-export-pdf-limit"
    assert reason.inner_text() == (
        "Export PDF is limited to 1,000 changes: choose CSV or XLSX, or narrow"
        " the filters."
    )
    available(page.locator("#census-export-buttons button", has_text="CSV"))
    fulfil_post_with(page, f"**{PATH}", component_origin, lambda request: PATH)
    page.get_by_role("button", name="Apply filters").click()
    available(pdf)
    hidden(reason)
