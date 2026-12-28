"""Where a save that got no answer says so (UI-R-011, #3780).

ui-v1.js puts the warning after the whole row that holds the pressed button.
On these pages the button's form is itself laid out beside something: a
notice's text (Dismiss a key change's result), a panel's foot (Send test
emails) or the campaign load's button slot. The button must keep its place
and its size, and the words must be said by one live region.
"""

import pytest

from .family_test_components import SEND, SEND_TWO
from .live_status_components import INTEGRATION
from .send_progress_components import STOP_PREVIEW
from .stepper_components import LOAD, LOAD_FAILED
from .test_family_test_in_place import answer_search, one_answer
from .test_in_place import TRY_AGAIN, UNREACHABLE
from .waits import eventually, has_text, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

NOTE = "[data-in-place-error]"
# The outermost live regions that now hold the words given.
SAYING = """(words) => [...document.querySelectorAll(
    '[role=status], [role=alert], [aria-live=polite], [aria-live=assertive]')]
    .filter((node) => node.textContent.includes(words)
      && !node.parentElement.closest('[role=status], [aria-live=polite]')).length"""


def no_answer(page):
    """Let every read through and give no POST an answer."""
    page.route(
        "**/*",
        lambda route: (
            route.abort() if route.request.method == "POST" else route.fallback()
        ),
    )


@pytest.mark.parametrize("width", [320, 1280])
@pytest.mark.parametrize(
    ("address", "name", "row"),
    [
        (INTEGRATION, "Dismiss", ".notice"),
        (SEND, "Send 1 test email", "#family-test-footer"),
        (LOAD, "Load the campaign's ParishSoft data", ".campaign-load-action"),
        (LOAD_FAILED, "Try again", ".campaign-load-action"),
    ],
    ids=["dismiss", "send", "load", "load-again"],
)
def test_the_pressed_button_keeps_its_place(
    page, component_origin, address, name, row, width
):
    """The warning stands under the button's whole row, inside the page's
    width; the button's box is unchanged after one press and after two, which
    leave one warning, said once. The campaign load's form has a request key,
    so its words are to try again, not to reload (#4081)."""
    words = TRY_AGAIN if address in (LOAD, LOAD_FAILED) else UNREACHABLE
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + address)
    no_answer(page)
    button = page.get_by_role("button", name=name, exact=True)
    visible(button)
    button.scroll_into_view_if_needed()
    before = button.bounding_box()
    for _press in range(2):
        button.click()
        note = page.locator(f"{row} + {NOTE}")
        visible(note)
        has_text(note, words)
        assert page.locator(NOTE).count() == 1
        eventually(page, SAYING + " === 1", arg=words)
        assert same_place(button.bounding_box(), before)
    said = note.bounding_box()
    assert said["y"] >= before["y"] + before["height"]
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_two_forms_in_one_row_share_one_warning(page, component_origin):
    """Stop this send and Cancel are two forms in one row: when neither gets
    an answer, the row has one warning, not two alike."""
    page.goto(component_origin + STOP_PREVIEW)
    no_answer(page)
    stop = page.get_by_role("button", name="Stop this send", exact=True)
    cancel = page.get_by_role("button", name="Cancel", exact=True)
    stop.scroll_into_view_if_needed()
    before = [stop.bounding_box(), cancel.bounding_box()]
    stop.click()
    note = page.locator(f".actions + {NOTE}")
    visible(note)
    page.evaluate(f"document.querySelector('{NOTE}').dataset.old = 1")
    cancel.click()
    visible(page.locator(f".actions + {NOTE}:not([data-old])"))
    assert page.locator(NOTE).count() == 1
    assert same_place([stop.bounding_box(), cancel.bounding_box()], before)


def test_a_redraw_of_the_form_takes_its_warning_too(page, component_origin):
    """The warning for Send stands outside the panel's foot, which an Add's
    check redraws alone: the old Send's warning goes with it."""
    answer_search(page, one_answer(2))
    page.goto(component_origin + SEND)
    posts = []

    def answer(route):
        """Give Send no answer, then draw the longer list for the check."""
        if route.request.method != "POST":
            route.fallback()
            return
        posts.append(route.request.post_data)
        if len(posts) == 1:
            route.abort()
            return
        reply = route.fetch(url=component_origin + SEND_TWO, method="GET")
        route.fulfill(response=reply)

    page.route(lambda url: url.split("#")[0] == component_origin + SEND, answer)
    page.get_by_role("button", name="Send 1 test email").click()
    visible(page.locator(NOTE))
    page.get_by_role("searchbox", name="Add a Family").fill("example 2")
    page.locator("#family-test-search-results").get_by_role(
        "button", name="Add Example 2, Anna and Ben"
    ).click()
    visible(page.get_by_role("button", name="Send 2 test emails"))
    assert page.locator(NOTE).count() == 0
