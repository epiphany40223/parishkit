"""Try this email as real Families acts in place (#519 PR 7c, #3227 PR C).

The page is served at its real addresses (family_test_components). Add and
Remove change the hidden list of chosen Families and post its check
quietly; a route answers that POST with the page the view renders. The
fixture server answers Send with its redirect back to the page. Each test
sets a mark outside every region, which only a full page load could lose,
and checks it, the reader's place and focus (UI-R-010), what moved
(UI-R-011) and the POSTs sent.
"""

from urllib.parse import parse_qs

import pytest

from .family_test_components import (
    ADDED_BLOCKED,
    ADDED_ONE,
    ADDED_TWO,
    CHECK,
    CHOSEN,
    CHOSEN_NONE,
    CHOSEN_ONE,
    DENIED,
    PENDING,
    PENDING_SETTLED,
    PICK,
    PICK_FIND,
    RECIPIENT,
    SEND,
    SEND_NONE,
    SEND_TWO,
    SENT,
    SETUP,
    SETUP_SETTLED,
    UNSENDABLE,
    one_answer,
    pick_answer,
)
from .test_components import axe_violations
from .test_in_place import MARK, MARKED, count_requests
from .waits import (
    eventually,
    focused,
    has_text,
    has_value,
    hidden,
    painted,
    recorded,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# ui-v1.js's words for an outage (CONFIRM_UNAVAILABLE).
OUTAGE = "This was not done: the server can't do it right now. Try again in a moment."
VIEWPORT = {"width": 1280, "height": 720}
FOCUSED = "selector => document.activeElement === document.querySelector(selector)"
# The live regions (statuses, alerts, aria-live) whose text holds ``words``.
SAYING = """(words) => [...document.querySelectorAll(
    '[role="status"], [role="alert"], [aria-live]')]
  .filter((node) => node.textContent.includes(words))
  .map((node) => node.textContent.trim())"""
ADD_FIRST = "Add Example 1, Anna and Ben"
ADD_SECOND = "Add Example 2, Anna and Ben"
# Where the controls the reader uses sit, to show a check moves none of them.
PLACES = """() => {
    const top = (selector) => {
        const node = document.querySelector(selector);
        return node ? Math.round(node.getBoundingClientRect().top + scrollY) : null;
    };
    return {
        search: top("#family-test-search"),
        status: top("[data-find-family-added]"),
        table: top("#family-test-chosen table"),
        results: top("#family-test-search-results"),
    };
}"""


def answer_checks(page, origin, address, *fixtures, hold=False):
    """Answer the page's checks (POSTs to ``address``) with ``fixtures`` in
    turn, as the view renders them; return each POST's fields.

    With ``hold`` the first answer waits until the test calls the returned
    release(), so a second Add can be made while a check is on its way.
    """
    posts = []
    waiting = []
    answers = list(fixtures)

    def answer(route):
        """Fulfil a POST with the next fixture; let the page's own load through."""
        if route.request.method != "POST":
            route.continue_()
            return
        posts.append(parse_qs(route.request.post_data or "", keep_blank_values=True))
        fixture = answers.pop(0) if len(answers) > 1 else answers[0]
        reply = route.fetch(url=origin + fixture, method="GET")
        if hold and not waiting and len(posts) == 1:
            waiting.append(lambda: route.fulfill(response=reply))
            return
        route.fulfill(response=reply)

    page.route(lambda url: url.split("#")[0] == origin + address, answer)

    def release():
        """Send the held first answer."""
        waiting.pop()()

    return posts, release


def answer_search(page, body=None):
    """Answer every Add a Family search with ``body``, or else the Add
    answer that lists several Families."""
    body = body or pick_answer()
    page.route(
        "**" + PICK_FIND + "*",
        lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=body
        ),
    )


def search(page, origin, address):
    """Open ``address``, mark it and search Add a Family for "examp"."""
    page.set_viewport_size(VIEWPORT)
    answer_search(page)
    page.goto(origin + address)
    page.evaluate(MARK)
    page.get_by_role("searchbox", name="Add a Family").fill("examp")
    results = page.locator("#family-test-search-results")
    visible(results)
    return results


def search_one(page, origin, address=CHECK, index=1):
    """Open ``address``, mark it and search for a name only Example ``index``
    has; return the open results, the search field and the status line."""
    page.set_viewport_size(VIEWPORT)
    answer_search(page, one_answer(index))
    page.goto(origin + address)
    page.evaluate(MARK)
    field = page.get_by_role("searchbox", name="Add a Family")
    field.fill(f"example {index}")
    results = page.locator("#family-test-search-results")
    visible(results)
    return results, field, page.locator("[data-find-family-added]")


def families_posted(post):
    """The DUIDs a check posted, in order."""
    return post["families"][0].split()


def test_add_checks_the_family_in_place(page, component_origin):
    """Add posts one quiet check and swaps in the Chosen Families row, Ready,
    and Send with its count: no reload, focus kept where it was, the search
    and its results where they were, and the status line naming the
    Family."""
    results = search(page, component_origin, CHECK)
    posts, _ = answer_checks(page, component_origin, CHECK, ADDED_ONE)
    before = page.evaluate(PLACES)
    add = results.get_by_role("button", name=ADD_FIRST)
    add.click()
    has_text(page.locator("[data-find-family-added]"), "Added Example 1, Anna and Ben.")
    row = page.locator("#family-test-chosen tbody tr")
    has_text(row.locator("th"), "Example 1, Anna and Ben")
    visible(row.get_by_text("Ready"))
    visible(page.get_by_role("button", name="Send 1 test email"))
    has_text(page.locator("#family-test-count"), "1 of 10 chosen")
    # Several Families are listed, so the list stays open for the next one.
    visible(results)
    has_value(page.get_by_role("searchbox", name="Add a Family"), "examp")
    # A press on a result keeps focus where it was (find-family-v1.js), so
    # the next Family can be typed at once; the quiet check keeps it there.
    focused(page.get_by_role("searchbox", name="Add a Family"))
    assert page.evaluate(PLACES) == before
    assert page.evaluate(MARKED) == "kept"
    assert len(posts) == 1 and posts[0]["action"] == ["preview"]
    assert families_posted(posts[0]) == ["101"]
    assert page.url == component_origin + CHECK


def test_adding_the_only_family_listed_closes_the_list(page, component_origin):
    """When the list shows one Family, it stays open until the check's
    answer confirms the Add, then closes: the field is emptied and keeps
    focus, the status line says "Added …", and nothing else on the page
    moves or scrolls. Focus and Down arrow do not reopen it; a new search
    does (the Administrator's batch 11 change to #3240)."""
    results, field, status = search_one(page, component_origin)
    posts, release = answer_checks(page, component_origin, CHECK, ADDED_ONE, hold=True)
    before = page.evaluate(PLACES)
    scrolled = page.evaluate("scrollY")
    results.get_by_role("button", name=ADD_FIRST).click()
    recorded(page, posts, 1)
    has_text(status, "Checking Example 1, Anna and Ben…")
    # Not on the press: the check has not answered yet.
    visible(results)
    has_value(field, "example 1")
    release()
    hidden(results)
    has_value(field, "")
    focused(field)
    has_text(status, "Added Example 1, Anna and Ben.")
    visible(page.locator("#family-test-chosen").get_by_text("Ready"))
    after = page.evaluate(PLACES)
    # The hidden list has no place; every control keeps its own.
    assert after | {"results": None} == before | {"results": None}
    assert page.evaluate("scrollY") == scrolled
    field.press("ArrowDown")
    field.blur()
    field.focus()
    painted(page)
    hidden(results)
    field.fill("example 1")
    visible(results)
    assert page.evaluate(MARKED) == "kept"
    assert len(posts) == 1


def test_the_keyboard_adds_the_only_family_and_returns_to_the_field(
    page, component_origin
):
    """Enter on the only Add closes the list once the Family is added, and
    focus, which was on that Add, moves to the emptied field."""
    results, field, status = search_one(page, component_origin)
    answer_checks(page, component_origin, CHECK, ADDED_ONE)
    field.press("ArrowDown")
    focused(results.get_by_role("button", name=ADD_FIRST))
    page.keyboard.press("Enter")
    hidden(results)
    focused(field)
    has_value(field, "")
    has_text(status, "Added Example 1, Anna and Ben.")


def test_escape_during_the_check_closes_the_list_for_good(page, component_origin):
    """Escape closes the one-Family list at once; the answer then empties the
    field, which has focus, and does not open the list again."""
    results, field, status = search_one(page, component_origin)
    posts, release = answer_checks(page, component_origin, CHECK, ADDED_ONE, hold=True)
    results.get_by_role("button", name=ADD_FIRST).press("Enter")
    recorded(page, posts, 1)
    page.keyboard.press("Escape")
    hidden(results)
    focused(field)
    release()
    has_text(status, "Added Example 1, Anna and Ben.")
    has_value(field, "")
    focused(field)
    hidden(results)


def test_typing_during_the_check_keeps_the_new_search(page, component_origin):
    """A reader who types the next name while the check is on its way keeps
    it: the answer says the Family was added but neither empties the field
    nor closes the list the new search opens."""
    results, field, status = search_one(page, component_origin)
    posts, release = answer_checks(page, component_origin, CHECK, ADDED_ONE, hold=True)
    results.get_by_role("button", name=ADD_FIRST).click()
    recorded(page, posts, 1)
    field.fill("example 1, a")
    release()
    has_text(status, "Added Example 1, Anna and Ben.")
    has_value(field, "example 1, a")
    page.evaluate("() => new Promise((done) => setTimeout(done, 600))")
    visible(results)
    has_value(field, "example 1, a")
    focused(field)


def test_a_refused_add_keeps_the_list_open(page, component_origin):
    """A check the server refuses adds nothing: the one-Family list stays
    open with the search text, the status line says so and why (the list
    covers the refusal), the refusal shows under the Chosen Families table,
    which does not move (UI-R-011), and Send is released with the list the
    page still shows. Add works again then."""
    results, field, status = search_one(page, component_origin, SEND, index=2)
    posts = []

    def answer(route):
        """Refuse the first check (an outage), answer the next."""
        if route.request.method != "POST":
            route.continue_()
            return
        posts.append(parse_qs(route.request.post_data or ""))
        if len(posts) == 1:
            route.fulfill(
                status=503, content_type="application/json", body='{"errors": []}'
            )
            return
        reply = route.fetch(url=component_origin + SEND_TWO, method="GET")
        route.fulfill(response=reply)

    page.route(lambda url: url.split("#")[0] == component_origin + SEND, answer)
    before = page.evaluate(PLACES)
    add = results.get_by_role("button", name=ADD_SECOND)
    add.click()
    has_text(status, f"Couldn't add Example 2, Anna and Ben. {OUTAGE}")
    visible(page.locator("#family-test-chosen [data-in-place-refusal]"))
    assert page.evaluate(PLACES) == before
    visible(results)
    has_value(field, "example 2")
    focused(field)
    has_value(page.locator("[data-duid-list]"), "101")
    send = page.get_by_role("button", name="Send 1 test email")
    assert send.get_attribute("aria-disabled") is None
    add.click()
    hidden(results)
    has_text(status, "Added Example 2, Anna and Ben.")
    visible(page.get_by_role("button", name="Send 2 test emails"))
    hidden(page.locator("#family-test-chosen [data-in-place-refusal]"))
    assert [families_posted(post) for post in posts] == [["101", "102"]] * 2


def test_a_refusal_drops_a_second_add_and_says_so(page, component_origin):
    """A second Add waiting for a check that is refused is dropped with it:
    nothing more is posted, the list is as it was, and the status line says
    the list was not changed rather than naming only the second Family."""
    results = search(page, component_origin, CHECK)
    waiting = []
    page.route(
        lambda url: url.split("#")[0] == component_origin + CHECK,
        lambda route: waiting.append(route),
    )
    results.get_by_role("button", name=ADD_FIRST).click()
    recorded(page, waiting, 1)
    results.get_by_role("button", name=ADD_SECOND).click()
    status = page.locator("[data-find-family-added]")
    has_text(status, "Checking Example 2, Anna and Ben…")
    waiting[0].fulfill(
        status=503, content_type="application/json", body='{"errors": []}'
    )
    has_text(status, f"Couldn't change the chosen Families. {OUTAGE}")
    visible(results)
    has_value(page.locator("[data-duid-list]"), "")
    painted(page)
    assert len(waiting) == 1


def test_an_add_that_cannot_be_tried_keeps_the_list_open(page, component_origin):
    """A Family that stopped being testable after the search is on the list
    but can't be tried: the status line says why, and the one-Family list
    and its text stay."""
    results, field, status = search_one(page, component_origin)
    answer_checks(page, component_origin, CHECK, ADDED_BLOCKED)
    results.get_by_role("button", name=ADD_FIRST).click()
    has_text(
        status,
        "Example 1, Anna and Ben can't be tried: waiting for the next "
        "ParishSoft update.",
    )
    visible(results)
    has_value(field, "example 1")


def test_a_late_search_answer_does_not_reopen_the_closed_list(page, component_origin):
    """A search still on its way when the one-Family list closes is dropped:
    its answer neither reopens the list nor fills it."""
    results, field, status = search_one(page, component_origin)
    answer_checks(page, component_origin, CHECK, ADDED_ONE)
    searches = []
    page.unroute("**" + PICK_FIND + "*")
    page.route("**" + PICK_FIND + "*", lambda route: searches.append(route))
    field.press("End")
    field.press_sequentially(",")
    recorded(page, searches, 1)
    # The one Family of the earlier search is still listed, so it can be added.
    results.get_by_role("button", name=ADD_FIRST).click()
    hidden(results)
    has_text(status, "Added Example 1, Anna and Ben.")
    searches.pop().fulfill(
        status=200, content_type="text/html; charset=utf-8", body=pick_answer()
    )
    painted(page)
    page.evaluate("() => new Promise((done) => setTimeout(done, 300))")
    hidden(results)
    has_value(field, "")
    assert results.locator("li").count() == 0


def test_closing_the_list_keeps_focus_where_the_reader_moved(page, component_origin):
    """A reader who left the box while the check was on its way keeps their
    place: the answer empties the field but does not take focus back."""
    results, field, status = search_one(page, component_origin)
    posts, release = answer_checks(page, component_origin, CHECK, ADDED_ONE, hold=True)
    results.get_by_role("button", name=ADD_FIRST).click()
    recorded(page, posts, 1)
    heading = page.locator("#family-tests-heading")
    heading.evaluate("node => { node.tabIndex = -1; node.focus(); }")
    hidden(results)
    release()
    has_text(status, "Added Example 1, Anna and Ben.")
    has_value(field, "")
    focused(heading)


def test_a_second_press_where_add_was_does_nothing(page, component_origin):
    """Closing the list uncovers the table, where Remove can lie just where
    Add was. A second press at that place at once (a double click) removes
    nothing; a press elsewhere, or later, works (UI-R-011)."""
    results, _field, status = search_one(page, component_origin)
    posts, _ = answer_checks(page, component_origin, CHECK, ADDED_ONE, CHOSEN_NONE)
    box = results.get_by_role("button", name=ADD_FIRST).bounding_box()
    place = [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2]
    # In the page, so the second press is sure to come at once: as soon as
    # the list closes, press the new row's Remove at Add's place.
    page.evaluate(
        """([x, y]) => {
            const results = document.querySelector("#family-test-search-results");
            new MutationObserver((_, watch) => {
                const remove = document.querySelector("[data-family-remove]");
                if (!results.hidden || !remove) return;
                watch.disconnect();
                window.pressed = true;
                remove.dispatchEvent(new MouseEvent("click", {
                    bubbles: true, cancelable: true, detail: 2, clientX: x, clientY: y,
                }));
            }).observe(results, {attributes: true, attributeFilter: ["hidden"]});
        }""",
        place,
    )
    page.mouse.click(*place)
    has_text(status, "Added Example 1, Anna and Ben.")
    assert page.evaluate("window.pressed") is True
    painted(page)
    assert len(posts) == 1
    # The reader's own Remove, at its own place, is not held.
    page.get_by_role("button", name="Remove Example 1, Anna and Ben").click()
    has_text(status, "Removed Example 1, Anna and Ben.")
    assert [families_posted(post) for post in posts] == [["101"], []]


def test_a_second_add_during_a_check_is_kept(page, component_origin):
    """A second Add while the first check is on its way is not lost: once
    the first answer is in, the list is checked again with both."""
    results = search(page, component_origin, CHECK)
    posts, release = answer_checks(
        page, component_origin, CHECK, ADDED_ONE, ADDED_TWO, hold=True
    )
    results.get_by_role("button", name=ADD_FIRST).click()
    recorded(page, posts, 1)
    status = page.locator("[data-find-family-added]")
    has_text(status, "Checking Example 1, Anna and Ben…")
    results.get_by_role("button", name=ADD_SECOND).click()
    has_text(status, "Checking Example 2, Anna and Ben…")
    release()
    visible(page.get_by_role("button", name="Send 2 test emails"))
    has_text(status, "Added Example 2, Anna and Ben.")
    assert [families_posted(post) for post in posts] == [["101"], ["101", "102"]]
    # Adding a Family already chosen says so and posts nothing.
    results.get_by_role("button", name=ADD_FIRST).click()
    has_text(
        page.locator("[data-find-family-added]"),
        "Example 1, Anna and Ben is already chosen.",
    )
    painted(page)
    assert len(posts) == 2


def test_remove_checks_in_place_and_moves_focus(page, component_origin):
    """Remove, named for its row (UI-R-032), posts the list without that
    Family; focus moves to the Remove in its place, and after the last one
    to Add a Family. Nothing above the table moves."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + CHOSEN)
    page.evaluate(MARK)
    posts, _ = answer_checks(page, component_origin, CHOSEN, CHOSEN_ONE, CHOSEN_NONE)
    before = page.evaluate(PLACES)
    first = page.get_by_role("button", name="Remove Example 1, Anna and Ben")
    assert first.get_attribute("title") == "Remove Example 1, Anna and Ben"
    first.click()
    status = page.locator("[data-find-family-added]")
    has_text(status, "Removed Example 1, Anna and Ben.")
    second = page.get_by_role("button", name="Remove Example 2, Anna and Ben")
    focused(second)
    hidden(page.get_by_role("button", name="Remove Example 1, Anna and Ben"))
    visible(page.get_by_role("button", name="Send 1 test email"))
    page.keyboard.press("Enter")
    has_text(status, "Removed Example 2, Anna and Ben.")
    visible(page.get_by_text("No Families chosen yet. Find one above and select Add."))
    eventually(page, FOCUSED, arg="#family-test-search")
    send = page.get_by_role("button", name="Send test emails")
    assert send.get_attribute("aria-disabled") == "true"
    has_text(page.locator("#family-test-reason"), "Choose at least one Family first.")
    assert send.get_attribute("aria-describedby") == "family-test-reason"
    after = page.evaluate(PLACES)
    assert (after["search"], after["status"], after["table"]) == (
        before["search"],
        before["status"],
        before["table"],
    )
    assert page.evaluate(MARKED) == "kept"
    assert [families_posted(post) for post in posts] == [["102"], []]


def test_send_is_unavailable_with_its_reason(page, component_origin):
    """With nothing chosen, Send test emails is unavailable, described by
    "Choose at least one Family first." (UI-R-013). A chosen Family that
    can't be tried shows a warning badge with its reason, and Send waits
    until it is removed (#3227 D7, D16); the allowance shows when fewer than
    ten remain (D13)."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + PICK)
    send = page.get_by_role("button", name="Send test emails")
    # Unavailable but focusable (aria-disabled, never disabled).
    assert send.get_attribute("aria-disabled") == "true"
    assert send.get_attribute("disabled") is None
    send.focus()
    focused(send)
    assert send.get_attribute("aria-describedby") == "family-test-reason"
    has_text(page.locator("#family-test-reason"), "Choose at least one Family first.")
    assert page.locator("#family-test-available").count() == 0
    page.goto(component_origin + UNSENDABLE)
    row = page.locator("#family-test-chosen tbody tr").nth(1)
    visible(row.get_by_text("Can't be tried"))
    has_text(row.locator("td .help"), "Waiting for the next ParishSoft update.")
    send = page.get_by_role("button", name="Send test emails")
    assert send.get_attribute("aria-disabled") == "true"
    has_text(
        page.locator("#family-test-reason"),
        "Remove the Families marked Can't be tried, then send.",
    )
    has_text(
        page.locator("#family-test-available"),
        "You can send 3 more now; at most 10 can be on their way at once.",
    )


def test_send_follows_its_redirect_in_place(page, component_origin):
    """Send posts once (a double click included), follows the redirect back
    to the page and swaps in Open and try: no reload, the requested notice
    focused, which reads it, and said by no live region (it has no role and
    Send's form is data-in-place-spoken; UI-R-025, #3117, #3360), each test
    by name with its status, the Next panel and Try more Families. The step
    indicator is outside the regions, so only a reload would change it."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + SEND)
    page.evaluate(MARK)
    posts = count_requests(page, "POST", SEND)
    # No acknowledgement checkbox holds Send (#3227): it is ready at once.
    assert page.locator("main input[type=checkbox]").count() == 0
    page.get_by_role("button", name="Send 1 test email").dblclick()
    notice = (
        f"4 test emails requested for {RECIPIENT}. Their progress updates below "
        "by itself."
    )
    eventually(page, FOCUSED, arg="#family-test-sent")
    has_text(page.locator("#family-test-sent"), notice)
    assert page.locator("#family-test-sent").get_attribute("role") is None
    # Past ui-v1.js's short announcement delay: no live region says it.
    page.wait_for_timeout(300)
    assert page.evaluate(SAYING, notice) == []
    hidden(page.get_by_role("heading", name="Choose Families"))
    tests = page.locator("#family-tests")
    visible(tests.get_by_role("heading", name="Test emails"))
    for words in ("Delivered", "Still sending", "Not sure it arrived", "Waiting"):
        visible(tests.get_by_text(words, exact=True))
    visible(
        tests.get_by_role(
            "link", name="record on Sent mail whether it arrived", exact=True
        )
    )
    visible(tests.get_by_role("link", name="Settle it on Sent mail", exact=True))
    visible(page.get_by_role("heading", name="Next: open the email and try the form"))
    visible(page.get_by_text("When you're done, delete these emails"))
    visible(page.get_by_role("button", name="Try more Families"))
    assert page.evaluate(MARKED) == "kept"
    assert posts == [component_origin + SEND]
    assert page.url == component_origin + SENT + "#family-test-review"


def test_send_waits_for_a_check_on_its_way(page, component_origin):
    """Send pressed while an Add's check is on its way sends nothing (#3227
    review): Send is held, still focusable (aria-disabled) and described by
    the status line's "Checking …", until the answer for the list asked
    for is in; then it sends that list. After the send, Try more Families
    posts only its own empty check: no earlier list comes back by itself.
    """
    page.set_viewport_size(VIEWPORT)
    answer_search(page)
    posts = []
    held = []

    def answer(route):
        """Hold the Add's check; answer Try more Families' empty one; let
        Send through to the fixture server, which redirects it."""
        if route.request.method != "POST":
            route.continue_()
            return
        fields = parse_qs(route.request.post_data or "", keep_blank_values=True)
        posts.append(fields)
        if fields["action"] == ["confirm"]:
            route.continue_()
        elif fields["families"] == [""]:
            reply = route.fetch(url=component_origin + SEND_NONE, method="GET")
            route.fulfill(response=reply)
        else:
            reply = route.fetch(url=component_origin + SEND_TWO, method="GET")
            held.append(lambda: route.fulfill(response=reply))

    page.route(lambda url: url.split("#")[0] == component_origin + SEND, answer)
    page.goto(component_origin + SEND)
    page.evaluate(MARK)
    page.get_by_role("searchbox", name="Add a Family").fill("examp")
    results = page.locator("#family-test-search-results")
    visible(results)
    results.get_by_role("button", name=ADD_SECOND).click()
    recorded(page, posts, 1)
    status = page.locator("[data-find-family-added]")
    has_text(status, "Checking Example 2, Anna and Ben…")
    send = page.get_by_role("button", name="Send 1 test email")
    assert send.get_attribute("aria-disabled") == "true"
    assert send.get_attribute("aria-describedby") == "family-test-added"
    # Neither a click nor Enter sends while the check is on its way.
    send.click(force=True)
    send.focus()
    page.keyboard.press("Enter")
    painted(page)
    assert [post["action"] for post in posts] == [["preview"]]
    held.pop()()
    has_text(status, "Added Example 2, Anna and Ben.")
    send = page.get_by_role("button", name="Send 2 test emails")
    visible(send)
    assert send.get_attribute("aria-disabled") is None
    assert send.get_attribute("aria-describedby") is None
    send.click()
    more = page.get_by_role("button", name="Try more Families")
    visible(more)
    more.click()
    visible(page.get_by_role("heading", name="Choose Families"))
    visible(page.get_by_text("No Families chosen yet. Find one above and select Add."))
    # Long enough for a stray re-check (posted from a timer after the swap).
    painted(page)
    page.evaluate("() => new Promise((done) => setTimeout(done, 300))")
    assert [(post["action"][0], post.get("families")) for post in posts] == [
        ("preview", ["101 102"]),
        ("confirm", None),
        ("preview", [""]),
    ]
    # Send sent the review of the list the reader asked for (SEND_TWO's).
    assert posts[1]["preview"] == ["signed-review-two"]
    assert page.evaluate(MARKED) == "kept"


def test_try_more_families_returns_to_choose_in_place(page, component_origin):
    """Try more Families posts an empty check whose answer is Choose and
    send: no reload, and Add a Family takes focus, ready for the next."""
    page.set_viewport_size(VIEWPORT)
    answer_search(page)
    page.goto(component_origin + SENT)
    page.evaluate(MARK)
    posts, _ = answer_checks(page, component_origin, SEND, PICK)
    page.get_by_role("button", name="Try more Families").click()
    visible(page.get_by_role("heading", name="Choose Families"))
    eventually(page, FOCUSED, arg="#family-test-search")
    hidden(page.get_by_role("heading", name="Next: open the email and try the form"))
    assert page.evaluate(MARKED) == "kept"
    assert len(posts) == 1 and posts[0]["families"] == [""]
    # The box the answer brought is set up: it searches and adds.
    page.get_by_role("searchbox", name="Add a Family").fill("examp")
    visible(page.locator("#family-test-search-results"))


def test_a_refused_send_shows_the_error_page_whole(page, component_origin):
    """A Send the server refuses (403, its error page, which has no region
    of this page) is shown whole, as a native submission would show it, and
    was sent once."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + DENIED)
    posts = count_requests(page, "POST", DENIED)
    page.get_by_role("button", name="Send 1 test email").click()
    visible(page.get_by_role("heading", name="Not allowed", level=1))
    hidden(page.locator("#family-test-review"))
    assert posts == [component_origin + DENIED]


def test_tests_update_without_touching_the_search(page, component_origin):
    """The tests update by themselves while one is on its way, and the page
    has no Refresh status link (#1586). Only their section is replaced, so
    the Add a Family search being typed is kept."""
    from .test_live_status_in_place import answer_reads, refresh_controls

    page.set_viewport_size(VIEWPORT)
    reads = answer_reads(page, component_origin, PENDING, PENDING_SETTLED)
    page.goto(component_origin + PENDING)
    page.evaluate(MARK)
    assert refresh_controls(page).count() == 0
    field = page.get_by_role("searchbox", name="Add a Family")
    field.fill("Exa")
    hidden(page.get_by_text("Sending test emails…"))
    assert len(reads) == 1
    assert field.input_value() == "Exa"
    assert page.evaluate(MARKED) == "kept"


def test_a_delivered_test_completes_the_setup_step_in_place(page, component_origin):
    """In Campaign setup the page draws the stepper and Return to Preview and test
    email (#4168). When the test is delivered, the list's badge says Done for
    go-live and its quiet follow-up marks the step done, with no reload."""
    from playwright.sync_api import expect  # imported late: collection needs no browser

    from .test_live_status_in_place import answer_reads

    page.set_viewport_size(VIEWPORT)
    answer_reads(page, component_origin, SETUP, SETUP_SETTLED)
    page.goto(component_origin + SETUP)
    page.evaluate(MARK)
    count = page.locator("#campaign-stepper .setup-stepper-count")
    before = count.text_content()
    tests = page.locator("#family-tests")
    expect(tests).to_contain_text("Needed to go live")
    back = page.get_by_role("link", name="Return to Preview and test email")
    expect(back).to_have_count(1)
    expect(tests).to_contain_text(
        "Done for go-live: tested with the invitation", timeout=10000
    )
    expect(tests).to_contain_text("Counts for go-live.")
    expect(count).not_to_have_text(before, timeout=10000)
    # Open and try stays as it was: the follow-up re-read the stepper alone.
    expect(page.get_by_role("button", name="Try more Families")).to_be_visible()
    expect(back).to_have_attribute("href", "/setup-mail-test")
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("width", [320, 700, 1440])
@pytest.mark.parametrize("address", [PICK, CHOSEN, UNSENDABLE, SENT, SETUP])
def test_each_step_fits_and_passes_axe(
    page, component_origin, axe_source, width, address
):
    """Choose and send (empty, chosen, a Family that can't be tried) and
    Open and try fit the window with no sideways scroll and pass axe, at a
    phone, a narrow desktop (641 to 760 px) and a wide one."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + address)
    painted(page)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
